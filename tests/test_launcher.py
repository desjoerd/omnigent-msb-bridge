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
    def test_flags(self):
        caps = MsbBridgeLauncher().capabilities
        assert caps.managed_launch is True
        assert caps.programmatic_terminate is True
        assert caps.cli_bootstrap is False
        assert caps.local_port_forward is False
        assert caps.resume_stopped is True
        assert caps.file_copy is True
        assert caps.streaming_exec is True
        assert caps.foreground_exec is True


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
        assert "--max-memory" not in create_args
        assert "--root-disk" not in create_args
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

    def test_provision_root_disk_flag(self, fake_msb: FakeMsb):
        launcher = MsbBridgeLauncher(
            config=MsbBridgeConfig(
                msb_path=fake_msb.path, image="alpine", root_disk="14G"
            )
        )
        launcher.provision("managed-disk")
        (create_args,) = fake_msb.recorded()
        assert create_args[create_args.index("--root-disk") + 1] == "14G"

    def test_provision_max_memory_flag(self, fake_msb: FakeMsb):
        launcher = MsbBridgeLauncher(
            config=MsbBridgeConfig(
                msb_path=fake_msb.path,
                image="alpine",
                memory_mib=4096,
                max_memory_mib=12288,
            )
        )
        launcher.provision("managed-memcap")
        (create_args,) = fake_msb.recorded()
        assert create_args[create_args.index("--memory") + 1] == "4096M"
        assert create_args[create_args.index("--max-memory") + 1] == "12288M"

    def test_provision_boot_command(self, fake_msb: FakeMsb):
        launcher = MsbBridgeLauncher(
            config=MsbBridgeConfig(
                msb_path=fake_msb.path,
                image="alpine",
                boot_command=["/usr/local/bin/omnigent-init.sh"],
            )
        )
        sandbox_id = launcher.provision("managed-boot")
        commands = [args[0] for args in fake_msb.recorded()]
        assert commands == ["create", "exec"]
        (exec_args,) = [a for a in fake_msb.recorded() if a[0] == "exec"]
        assert exec_args[1] == "-d"
        assert exec_args[2] == sandbox_id
        assert exec_args[3:] == ["--", "/usr/local/bin/omnigent-init.sh"]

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

    def test_provision_secret_flags_and_env_exclusion(
        self, fake_msb: FakeMsb, monkeypatch
    ):
        from omnigent.community.sandbox.msb_bridge.config import SecretSpec

        monkeypatch.setenv("GIT_TOKEN", "s3cret")
        monkeypatch.setenv("OTHER_VAR", "other")
        launcher = MsbBridgeLauncher(
            config=MsbBridgeConfig(
                msb_path=fake_msb.path,
                env=["GIT_TOKEN", "OTHER_VAR"],
                secrets=[
                    SecretSpec(
                        env="GIT_TOKEN",
                        hosts=["github.com", "api.github.com"],
                        options=["no-headers"],
                    )
                ],
            )
        )
        launcher.provision("managed-sec")
        (create_args,) = fake_msb.recorded()
        assert create_args[create_args.index("--secret") + 1] == (
            "GIT_TOKEN:no-headers@github.com,api.github.com"
        )
        # the secret-managed name is excluded from plain -e injection
        env_pairs = [
            create_args[i + 1] for i, a in enumerate(create_args) if a == "-e"
        ]
        assert env_pairs == ["OTHER_VAR=other"]
        assert "s3cret" not in create_args

    def test_provision_literal_env_entry(self, fake_msb: FakeMsb, monkeypatch):
        monkeypatch.setenv("QWEN4_BASE_URL", "http://127.0.0.1:8642/v1")
        monkeypatch.setenv("PLAIN_VAR", "p")
        launcher = MsbBridgeLauncher(
            config=MsbBridgeConfig(
                msb_path=fake_msb.path,
                env=[
                    "QWEN4_BASE_URL=http://host.microsandbox.internal:8642/v1",
                    "PLAIN_VAR",
                ],
            )
        )
        launcher.provision("managed-lit")
        (create_args,) = fake_msb.recorded()
        env_pairs = [
            create_args[i + 1] for i, a in enumerate(create_args) if a == "-e"
        ]
        # the literal wins over the server-env value of the same name
        assert env_pairs == [
            "QWEN4_BASE_URL=http://host.microsandbox.internal:8642/v1",
            "PLAIN_VAR=p",
        ]

    def test_provision_empty_literal_name_fails(self, fake_msb: FakeMsb):
        launcher = MsbBridgeLauncher(
            config=MsbBridgeConfig(msb_path=fake_msb.path, env=["=oops"])
        )
        with pytest.raises(click.ClickException, match="no variable name"):
            launcher.provision("managed-lit2")

    def test_provision_unset_secret_env_fails(self, fake_msb: FakeMsb, monkeypatch):
        from omnigent.community.sandbox.msb_bridge.config import SecretSpec

        monkeypatch.delenv("GIT_TOKEN", raising=False)
        launcher = MsbBridgeLauncher(
            config=MsbBridgeConfig(
                msb_path=fake_msb.path,
                secrets=[SecretSpec(env="GIT_TOKEN", hosts=["github.com"])],
            )
        )
        with pytest.raises(click.ClickException, match="GIT_TOKEN"):
            launcher.provision("managed-x")
        assert fake_msb.recorded() == []

    def test_provision_secret_wslenv_passthrough(self, fake_msb: FakeMsb, monkeypatch):
        from omnigent.community.sandbox.msb_bridge.config import SecretSpec

        monkeypatch.setenv("GIT_TOKEN", "s3cret")
        monkeypatch.setenv("WSLENV", "PRESERVME/p")
        launcher = MsbBridgeLauncher(
            config=MsbBridgeConfig(
                msb_path=fake_msb.path,
                secrets=[SecretSpec(env="GIT_TOKEN", hosts=["github.com"])],
            )
        )
        sandbox_id = launcher.provision("managed-wslenv")
        # msb.exe must see GIT_TOKEN through interop, keeping pre-existing
        # WSLENV entries (with flags) intact
        wslenv = fake_msb.state()["sandboxes"][sandbox_id]["wslenv"]
        assert "PRESERVME/p" in wslenv.split(":")
        assert "GIT_TOKEN" in wslenv.split(":")

    def test_provision_no_secrets_leaves_wslenv_alone(self, launcher, fake_msb: FakeMsb, monkeypatch):
        monkeypatch.setenv("WSLENV", "ONLY/p")
        sandbox_id = launcher.provision("managed-nowslenv")
        assert fake_msb.state()["sandboxes"][sandbox_id]["wslenv"] == "ONLY/p"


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

class TestPut:
    def test_put_copies_into_sandbox(self, launcher, fake_msb: FakeMsb, tmp_path):
        sandbox_id = launcher.provision("managed-put")
        local = tmp_path / "file.txt"
        local.write_text("hello")
        launcher.put(sandbox_id, local, "/tmp/file.txt")
        (cp_args,) = [a for a in fake_msb.recorded() if a[0] == "cp"]
        assert cp_args == ["cp", str(local), f"{sandbox_id}:/tmp/file.txt"]
        assert fake_msb.state()["sandboxes"][sandbox_id]["files"] == [
            f"{sandbox_id}:/tmp/file.txt"
        ]

    def test_put_missing_sandbox_raises(self, launcher, tmp_path):
        local = tmp_path / "file.txt"
        local.write_text("hello")
        with pytest.raises(click.ClickException, match="cp"):
            launcher.put("gone-123", local, "/tmp/file.txt")


class TestStreamExec:
    def test_stream_exec_yields_lines_and_exit_code(self, launcher, fake_msb):
        sandbox_id = launcher.provision("managed-stream")
        proc = launcher.stream_exec(sandbox_id, "echo hi")
        lines = list(proc.lines)
        assert any("fake-exec" in line for line in lines)
        assert proc.lines is not None  # same underlying iterator semantics
        assert proc.wait() == 0
        proc.close()
        proc.close()  # idempotent

    def test_stream_exec_propagates_exit_code(self, launcher, fake_msb):
        sandbox_id = launcher.provision("managed-stream2")
        proc = launcher.stream_exec(sandbox_id, "exit 3")
        list(proc.lines)
        assert proc.wait() == 3
        proc.close()

    def test_stream_exec_merges_stderr_non_pty(self, launcher, fake_msb):
        sandbox_id = launcher.provision("managed-stream3")
        proc = launcher.stream_exec(sandbox_id, "echo hi")
        combined = "".join(proc.lines)
        assert "simulated stderr output" in combined
        proc.wait()
        proc.close()


class TestExecForeground:
    def test_exec_foreground_returns_exit_code(self, launcher, fake_msb, capsys):
        sandbox_id = launcher.provision("managed-fg")
        rc = launcher.exec_foreground(sandbox_id, "echo hi")
        assert rc == 0
        (exec_args,) = [a for a in fake_msb.recorded() if a[0] == "exec"]
        assert exec_args[1] == sandbox_id
        assert exec_args[-3:] == ["sh", "-c", "echo hi"]

    def test_exec_foreground_missing_sandbox_nonzero(self, launcher):
        assert launcher.exec_foreground("gone-123", "true") != 0


class TestKeepAlive:
    def test_keep_alive_touches(self, launcher, fake_msb):
        sandbox_id = launcher.provision("managed-ka")
        assert launcher.keep_alive(sandbox_id) is True
        (touch_args,) = [a for a in fake_msb.recorded() if a[0] == "touch"]
        assert touch_args == ["touch", sandbox_id]

    def test_keep_alive_soft_fail(self, launcher):
        assert launcher.keep_alive("gone-123") is False


class TestResumeAndStatus:
    def test_resume_starts_stopped_sandbox(self, launcher, fake_msb):
        sandbox_id = launcher.provision("managed-resume")
        run_msb = __import__(
            "omnigent.community.sandbox.msb_bridge.msb_cli", fromlist=["run_msb"]
        ).run_msb
        run_msb(launcher._cli(), ["stop", sandbox_id], timeout=5)
        assert launcher.is_running(sandbox_id) is False
        launcher.resume(sandbox_id)
        assert launcher.is_running(sandbox_id) is True

    def test_resume_secret_wslenv_passthrough(self, fake_msb, monkeypatch):
        # `msb start` re-validates the stored secret config against the
        # environment msb.exe sees; WSL interop only forwards names listed
        # in WSLENV, so resume must extend it like provision does.
        from omnigent.community.sandbox.msb_bridge.config import SecretSpec

        monkeypatch.setenv("GIT_TOKEN", "s3cret")
        monkeypatch.setenv("WSLENV", "PRESERVME/p")
        launcher = MsbBridgeLauncher(
            config=MsbBridgeConfig(
                msb_path=fake_msb.path,
                secrets=[SecretSpec(env="GIT_TOKEN", hosts=["github.com"])],
            )
        )
        sandbox_id = launcher.provision("managed-resume-wslenv")
        run_msb = __import__(
            "omnigent.community.sandbox.msb_bridge.msb_cli", fromlist=["run_msb"]
        ).run_msb
        run_msb(launcher._cli(), ["stop", sandbox_id], timeout=5)
        launcher.resume(sandbox_id)
        wslenv = fake_msb.state()["sandboxes"][sandbox_id]["start_wslenv"].split(":")
        assert "PRESERVME/p" in wslenv
        assert "GIT_TOKEN" in wslenv

    def test_stop_keeps_sandbox_resumable(self, launcher, fake_msb):
        sandbox_id = launcher.provision("managed-stop")
        launcher.stop(sandbox_id)
        state = fake_msb.state()["sandboxes"]
        assert state[sandbox_id]["status"] == "Stopped"
        # The sandbox is parked, not deleted: resume brings it back.
        launcher.resume(sandbox_id)
        assert launcher.is_running(sandbox_id) is True

    def test_stop_already_stopped_is_success(self, launcher, fake_msb):
        sandbox_id = launcher.provision("managed-stop-twice")
        run_msb = __import__(
            "omnigent.community.sandbox.msb_bridge.msb_cli", fromlist=["run_msb"]
        ).run_msb
        run_msb(launcher._cli(), ["stop", sandbox_id], timeout=5)
        launcher.stop(sandbox_id)
        assert fake_msb.state()["sandboxes"][sandbox_id]["status"] == "Stopped"

    def test_stop_missing_sandbox_gone(self, launcher):
        from omnigent.onboarding.sandboxes.base import SandboxGoneError

        with pytest.raises(SandboxGoneError):
            launcher.stop("gone-123")

    def test_resume_no_secrets_leaves_wslenv_alone(self, launcher, fake_msb, monkeypatch):
        monkeypatch.setenv("WSLENV", "ONLY/p")
        sandbox_id = launcher.provision("managed-resume-nowslenv")
        run_msb = __import__(
            "omnigent.community.sandbox.msb_bridge.msb_cli", fromlist=["run_msb"]
        ).run_msb
        run_msb(launcher._cli(), ["stop", sandbox_id], timeout=5)
        launcher.resume(sandbox_id)
        assert fake_msb.state()["sandboxes"][sandbox_id]["start_wslenv"] == "ONLY/p"

    def test_resume_missing_sandbox_gone(self, launcher):
        from omnigent.onboarding.sandboxes.base import SandboxGoneError

        with pytest.raises(SandboxGoneError):
            launcher.resume("gone-123")

    def test_is_running_unknown_cli_result(self, launcher):
        # status of a nonexistent sandbox is reported as not running
        assert launcher.is_running("gone-123") is False


class TestCaptureLogs:
    def test_capture_logs_returns_text(self, launcher, fake_msb):
        sandbox_id = launcher.provision("managed-logs")
        logs = launcher.capture_logs(sandbox_id)
        assert logs is not None
        assert "fake log line" in logs

    def test_capture_logs_missing_sandbox_none(self, launcher):
        assert launcher.capture_logs("gone-123") is None


class TestSandboxProfiles:
    def _config_with_profiles(self, fake_msb: FakeMsb, **extra):
        from omnigent.community.sandbox.msb_bridge.config import SandboxProfileSpec

        return MsbBridgeConfig(
            msb_path=fake_msb.path,
            image="alpine",
            profiles=[
                SandboxProfileSpec(
                    id="default", name="Default", description="base image"
                ),
                SandboxProfileSpec(
                    id="rust", name="Rust dev", image="docker.io/me/rust:1", cpus=4
                ),
            ],
            **extra,
        )

    def test_profiles_not_advertised(self):
        # Profiles need accounts mode (a real authenticated user) plus the
        # sandbox_profiles feature flag; until then metadata and launcher
        # must agree on False or the server rejects every managed launch.
        from omnigent.community.sandbox.msb_bridge.launcher import MsbBridgeLauncher
        from omnigent.community.sandbox.msb_bridge.plugin import get_contribution

        meta = get_contribution().providers["msb-bridge"]
        assert meta.manages_profiles is False
        assert MsbBridgeLauncher.manages_profiles is False

    def test_list_profiles(self, fake_msb: FakeMsb):
        launcher = MsbBridgeLauncher(config=self._config_with_profiles(fake_msb))
        profiles = launcher.list_profiles(None)
        assert [p.id for p in profiles] == ["default", "rust"]
        assert all(p.revision for p in profiles)

    def test_select_profile_applies_overrides(self, fake_msb: FakeMsb):
        launcher = MsbBridgeLauncher(config=self._config_with_profiles(fake_msb))
        (rust,) = [p for p in launcher.list_profiles(None) if p.id == "rust"]
        launcher.select_profile(None, rust)
        assert launcher._config.image == "docker.io/me/rust:1"
        assert launcher._config.cpus == 4
        # unset fields inherit the base config
        assert launcher._config.memory_mib == 4096
        # and the override reaches provisioning
        sandbox_id = launcher.provision("managed-prof")
        (create_args,) = fake_msb.recorded()
        assert create_args[1] == "docker.io/me/rust:1"
        assert create_args[create_args.index("--cpus") + 1] == "4"

    def test_select_profile_applies_secret_overrides(self, fake_msb: FakeMsb, monkeypatch):
        from omnigent.community.sandbox.msb_bridge.config import SandboxProfileSpec, SecretSpec

        monkeypatch.setenv("PROF_TOK", "p")
        config = MsbBridgeConfig(
            msb_path=fake_msb.path,
            image="alpine",
            secrets=[SecretSpec(env="BASE_TOK", hosts=["base.example"])],
            profiles=[
                SandboxProfileSpec(
                    id="sec",
                    name="Secrets",
                    secrets=[SecretSpec(env="PROF_TOK", hosts=["prof.example"])],
                )
            ],
        )
        launcher = MsbBridgeLauncher(config=config)
        (sec,) = launcher.list_profiles(None)
        launcher.select_profile(None, sec)
        # the override replaces the base list and re-validates into specs
        assert [s.token() for s in launcher._config.secrets] == ["PROF_TOK@prof.example"]
        launcher.provision("managed-secren")
        (create_args,) = fake_msb.recorded()
        assert create_args[create_args.index("--secret") + 1] == "PROF_TOK@prof.example"

    def test_select_profile_changed_revision(self, fake_msb: FakeMsb):
        from omnigent.onboarding.sandboxes.profiles import SandboxProfileChanged

        launcher = MsbBridgeLauncher(config=self._config_with_profiles(fake_msb))
        (rust,) = [p for p in launcher.list_profiles(None) if p.id == "rust"]
        stale = rust.model_copy(update={"revision": "f" * 32})
        with pytest.raises(SandboxProfileChanged):
            launcher.select_profile(None, stale)

    def test_select_profile_removed(self, fake_msb: FakeMsb):
        from omnigent.onboarding.sandboxes.profiles import SandboxProfileChanged

        launcher = MsbBridgeLauncher(config=self._config_with_profiles(fake_msb))
        (rust,) = [p for p in launcher.list_profiles(None) if p.id == "rust"]
        launcher._config = launcher._config.model_copy(update={"profiles": []})
        with pytest.raises(SandboxProfileChanged):
            launcher.select_profile(None, rust)

    def test_revision_changes_with_settings(self, fake_msb: FakeMsb):
        from omnigent.community.sandbox.msb_bridge.config import SandboxProfileSpec

        a = SandboxProfileSpec(id="x", name="X")
        b = SandboxProfileSpec(id="x", name="X", cpus=8)
        assert a.revision() != b.revision()

    def test_duplicate_profile_ids_rejected(self, fake_msb: FakeMsb):
        from omnigent.community.sandbox.msb_bridge.config import SandboxProfileSpec
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            MsbBridgeConfig(
                msb_path=fake_msb.path,
                profiles=[
                    SandboxProfileSpec(id="dup", name="A"),
                    SandboxProfileSpec(id="dup", name="B"),
                ],
            )
