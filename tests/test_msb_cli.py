from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from omnigent.community.sandbox.msb_bridge import msb_cli
from omnigent.community.sandbox.msb_bridge.msb_cli import MsbError, resolve_msb_executable, run_msb


class TestResolveMsbExecutable:
    def test_explicit_path_wins(self, tmp_path: Path, monkeypatch):
        exe = tmp_path / "msb.exe"
        exe.write_text("")
        monkeypatch.setattr(msb_cli, "MSB_EXE_GLOB", "/nonexistent/*")
        assert resolve_msb_executable(str(exe)) == str(exe)

    def test_explicit_missing_path_raises(self, tmp_path: Path):
        with pytest.raises(MsbError, match="configured path"):
            resolve_msb_executable(str(tmp_path / "nope.exe"))

    def test_interop_glob_found(self, tmp_path: Path, monkeypatch):
        users = tmp_path / "Users"
        install = users / "alice" / ".microsandbox" / "bin"
        install.mkdir(parents=True)
        exe = install / "msb.exe"
        exe.write_text("")
        monkeypatch.setattr(msb_cli, "MSB_EXE_GLOB", str(users / "*" / ".microsandbox/bin/msb.exe"))
        assert resolve_msb_executable() == str(exe)

    def test_path_fallback(self, tmp_path: Path, monkeypatch):
        monkeypatch.setattr(msb_cli, "MSB_EXE_GLOB", "/nonexistent/*")
        monkeypatch.setattr(msb_cli.shutil, "which", lambda name: "/usr/bin/msb")
        assert resolve_msb_executable() == "/usr/bin/msb"

    def test_nothing_resolves(self, monkeypatch):
        monkeypatch.setattr(msb_cli, "MSB_EXE_GLOB", "/nonexistent/*")
        monkeypatch.setattr(msb_cli.shutil, "which", lambda name: None)
        with pytest.raises(MsbError, match="could not resolve"):
            resolve_msb_executable()


class TestRunMsb:
    def test_success(self):
        completed = run_msb("/bin/echo", ["hello"], timeout=10)
        assert completed.returncode == 0
        assert completed.stdout.strip() == "hello"

    def test_failure_raises_with_stderr(self):
        script = "import sys; sys.stderr.write('boom'); sys.exit(3)"
        with pytest.raises(MsbError, match=r"exit 3.*boom"):
            run_msb("/usr/bin/env", [__import__("sys").executable, "-c", script], timeout=10)

    def test_no_check_returns_result(self):
        completed = run_msb("/bin/false", [], timeout=10, check=False)
        assert completed.returncode != 0

    def test_timeout_raises(self):
        with pytest.raises(MsbError, match="timed out"):
            run_msb("/bin/sleep", ["5"], timeout=0.1)

    def test_missing_exe_raises(self):
        with pytest.raises(MsbError, match="could not run"):
            run_msb("/nonexistent/msb", ["ls"], timeout=5)

    def test_extra_env_merges_into_child_env(self, monkeypatch):
        monkeypatch.setenv("MSB_CLI_BASE_VAR", "base")
        monkeypatch.delenv("WSLENV", raising=False)
        completed = run_msb(
            "/usr/bin/env", [], timeout=10, extra_env={"WSLENV": "GIT_TOKEN"}
        )
        env_lines = completed.stdout.splitlines()
        assert "MSB_CLI_BASE_VAR=base" in env_lines
        assert "WSLENV=GIT_TOKEN" in env_lines