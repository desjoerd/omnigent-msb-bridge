from __future__ import annotations

import json

import click
import pytest

from omnigent.community.sandbox.msb_bridge.config import MsbBridgeConfig
from omnigent.community.sandbox.msb_bridge.launcher import MsbBridgeLauncher
from omnigent.community.sandbox.msb_bridge.msb_cli import MsbError

from conftest import FakeMsb


@pytest.fixture
def launcher(fake_msb: FakeMsb) -> MsbBridgeLauncher:
    return MsbBridgeLauncher(
        config=MsbBridgeConfig(msb_path=fake_msb.path, image="alpine")
    )


class TestCapabilities:
    def test_phase1_flags(self):
        caps = MsbBridgeLauncher().capabilities
        assert caps.managed_launch is True
        assert caps.programmatic_terminate is True
        assert caps.cli_bootstrap is False
        assert caps.local_port_forward is False
        assert caps.resume_stopped is False
        assert caps.file_copy is False
        assert caps.streaming_exec is False
        assert caps.foreground_exec is False


class TestPrepare:
    def test_prepare_ok(self, launcher):
        launcher.prepare()

    def test_prepare_missing_exe_raises(self, tmp_path):
        launcher = MsbBridgeLauncher(
            config=MsbBridgeConfig(msb_path=str(tmp_path / "nope"), image="alpine")
        )
        with pytest.raises(click.ClickException, match="not usable"):
            launcher.prepare()


class TestProvision:
    def test_provision_builds_expected_argv(self, launcher, fake_msb: FakeMsb):
        sandbox_id = launcher.provision("managed-abc")
        assert sandbox_id.startswith("managed-abc-")
        assert len(sandbox_id) == len("managed-abc-") + 6

        (create_args,) = fake_msb.recorded()
        assert create_args[0] == "create"
        assert create_args[1] == "alpine"
        assert "--name" in create_args
        assert create_args[create_args.index("--name") + 1] == sandbox_id
        assert create_args[create_args.index("--cpus") + 1] == "2"
        assert create_args[create_args.index("--memory") + 1] == "4096M"
        assert create_args[create_args.index("--idle-timeout") + 1] == "86400s"
        assert "omnigent-name=managed-abc" in create_args
        # The sandbox exists and is running in fake state
        assert fake_msb.state()["sandboxes"][sandbox_id]["status"] == "Running"

    def test_provision_net_and_env_flags(self, fake_msb: FakeMsb, monkeypatch):
        monkeypatch.setenv("GIT_TOKEN", "s3cret")
        launcher = MsbBridgeLauncher(
            config=MsbBridgeConfig(
                msb_path=fake_msb.path,
                image="alpine",
                env=["GIT_TOKEN"],
                network_mode="public",
                net_rules=["allow@172.29.0.0/16"],
                net_default="deny",
            )
        )
        launcher.provision("managed-net")
        (create_args,) = fake_msb.recorded()
        assert "-e" in create_args
        assert create_args[create_args.index("-e") + 1] == "GIT_TOKEN=s3cret"
        assert create_args[create_args.index("--net") + 1] == "public"
        assert create_args[create_args.index("--net-rule") + 1] == "allow@172.29.0.0/16"
        assert create_args[create_args.index("--net-default") + 1] == "deny"

    def test_provision_unset_env_name_fails(self, fake_msb: FakeMsb):
        launcher = MsbBridgeLauncher(
            config=MsbBridgeConfig(msb_path=fake_msb.path, env=["ABSENT_VAR_XYZ"])
        )
        with pytest.raises(click.ClickException, match="ABSENT_VAR_XYZ"):
            launcher.provision("managed-x")

    def test_provision_failure_cleans_up(self, fake_msb: FakeMsb, monkeypatch):
        monkeypatch.setenv("FAKE_MSB_CREATE_FAIL", "1")
        launcher = MsbBridgeLauncher(config=MsbBridgeConfig(msb_path=fake_msb.path))
        with pytest.raises(click.ClickException, match="creation failed"):
            launcher.provision("managed-fail")
        # best-effort cleanup issued stop + rm for the id
        commands = [args[0] for args in fake_msb.recorded()]
        assert commands == ["create", "stop", "rm"]


class TestRun:
    def test_run_success(self, launcher, fake_msb: FakeMsb):
        sandbox_id = launcher.provision("managed-run")
        result = launcher.run(sandbox_id, "echo hi")
        assert result.returncode == 0
        assert "fake-exec:sh -c echo hi" in result.stdout
        (exec_args,) = [a for a in fake_msb.recorded() if a[0] == "exec"]
        assert exec_args[1] == sandbox_id
        assert "--no-tty" in exec_args
        assert exec_args[-4:] == ["--", "sh", "-c", "echo hi"]

    def test_run_nonzero_check_raises_with_stderr_tail(self, launcher, fake_msb: FakeMsb):
        sandbox_id = launcher.provision("managed-run2")
        with pytest.raises(click.ClickException, match=r"exit 42.*boom"):
            launcher.run(sandbox_id, "echo boom >&2; exit 42")

    def test_run_nonzero_no_check_returns(self, launcher, fake_msb: FakeMsb):
        sandbox_id = launcher.provision("managed-run3")
        result = launcher.run(sandbox_id, "exit 7", check=False)
        assert result.returncode == 7

    def test_run_missing_sandbox_raises(self, launcher):
        with pytest.raises(click.ClickException, match="Remote command failed"):
            launcher.run("gone-sandbox", "echo hi")


class TestTerminate:
    def test_terminate_stops_then_removes(self, launcher, fake_msb: FakeMsb):
        sandbox_id = launcher.provision("managed-term")
        launcher.terminate(sandbox_id)
        assert sandbox_id not in fake_msb.state()["sandboxes"]
        commands = [args[0] for args in fake_msb.recorded()]
        assert commands[-2:] == ["stop", "rm"]

    def test_terminate_absent_is_success(self, launcher):
        launcher.terminate("never-existed")