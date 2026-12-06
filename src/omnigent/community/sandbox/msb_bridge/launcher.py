"""Managed-host launcher bridging Omnigent to the Windows microsandbox CLI.

The sandbox VMs run on the Windows side of a WSL2 machine (Windows
Hypervisor Platform) and are driven through ``msb.exe`` over WSL interop.
This is the exec model: provision creates a detached VM, ``run`` execs into
it, and the base class composes ``start_host`` from ``run`` / ``run_background``.
"""

from __future__ import annotations

import contextlib
import os
import secrets
from typing import ClassVar

import click

from omnigent.onboarding.sandboxes.base import (
    DEFAULT_HOST_IMAGE,
    ExecModelHostLauncher,
    RemoteCommandResult,
)
from omnigent.onboarding.sandboxes.types import SandboxCapabilities

from .config import (
    SANDBOX_ENV_PASSTHROUGH_ENV_VAR,
    HOST_IMAGE_ENV_VAR,
    MsbBridgeConfig,
)
from .msb_cli import MsbError, resolve_msb_executable, run_msb


class MsbBridgeLauncher(ExecModelHostLauncher):
    """Exec-model launcher driving ``msb.exe`` through WSL interop."""

    provider: ClassVar[str] = "msb-bridge"

    def __init__(self, *, config: MsbBridgeConfig | None = None) -> None:
        self._config = config or MsbBridgeConfig()
        self._exe: str | None = None

    @property
    def capabilities(self) -> SandboxCapabilities:
        return SandboxCapabilities(
            cli_bootstrap=False,
            managed_launch=True,
            local_port_forward=False,
            resume_stopped=False,
            programmatic_terminate=True,
            file_copy=False,
            streaming_exec=False,
            foreground_exec=False,
        )

    # ── Config resolution ──────────────────────────────

    def _cli(self) -> str:
        """The resolved msb executable, resolved lazily on first use."""
        if self._exe is None:
            self._exe = resolve_msb_executable(self._config.msb_path)
        return self._exe

    def _resolve_image(self) -> str:
        """Resolve the image ref: explicit config → env override → default."""
        return (
            self._config.image
            or os.environ.get(HOST_IMAGE_ENV_VAR)
            or DEFAULT_HOST_IMAGE
        )

    def _resolve_sandbox_env(self) -> dict[str, str]:
        """Resolve env vars to inject, failing loud on an unset name.

        Mirrors the built-in microsandbox provider: explicit config names
        win, otherwise the comma-separated passthrough env var applies.
        """
        if self._config.env is not None:
            names = self._config.env
        else:
            names = [
                name.strip()
                for name in os.environ.get(SANDBOX_ENV_PASSTHROUGH_ENV_VAR, "").split(",")
                if name.strip()
            ]
        resolved: dict[str, str] = {}
        for name in names:
            value = os.environ.get(name)
            if value is None:
                raise click.ClickException(
                    f"sandbox env passthrough names '{name}' but it is not set in "
                    "the server's environment - set it (or remove it from "
                    f"sandbox.msb-bridge.env / {SANDBOX_ENV_PASSTHROUGH_ENV_VAR})."
                )
            resolved[name] = value
        return resolved

    # ── SandboxLifecycle primitives ────────────────────

    def prepare(self) -> None:
        """Preflight: locate the msb CLI and verify it runs through interop."""
        try:
            run_msb(self._cli(), ["--version"], timeout=30.0)
        except MsbError as exc:
            raise click.ClickException(
                f"the microsandbox CLI is not usable on this machine: {exc.message}"
            ) from exc

    def provision(self, name: str) -> str:
        """Create a detached msb sandbox from the host image.

        :param name: Human-readable label, e.g. ``"managed-a1b2c3d4"``.
        :returns: The sandbox name/id, e.g. ``"managed-a1b2c3d4-9f01ab"``.
        :raises click.ClickException: If creation fails.
        """
        config = self._config
        image = self._resolve_image()
        sandbox_env = self._resolve_sandbox_env()
        sandbox_id = f"{name}-{secrets.token_hex(3)}"
        click.echo(f"▸ Creating msb sandbox '{sandbox_id}' from {image}")

        args = [
            "create",
            image,
            "--name",
            sandbox_id,
            "--cpus",
            str(config.cpus),
            "--memory",
            f"{config.memory_mib}M",
            "--label",
            f"omnigent-name={name}",
        ]
        for key, value in sandbox_env.items():
            args += ["-e", f"{key}={value}"]
        if config.network_mode:
            args += ["--net", config.network_mode]
        for rule in config.net_rules:
            args += ["--net-rule", rule]
        if config.net_default:
            args += ["--net-default", config.net_default]
        if config.idle_timeout_s > 0:
            args += ["--idle-timeout", f"{config.idle_timeout_s}s"]

        try:
            run_msb(self._cli(), args, timeout=config.provision_timeout_s)
        except MsbError as exc:
            self._best_effort_remove(sandbox_id)
            raise click.ClickException(f"msb sandbox creation failed: {exc.message}") from exc
        click.echo(f"  → created {sandbox_id}")
        return sandbox_id

    def _best_effort_remove(self, sandbox_id: str) -> None:
        """Stop and remove a sandbox by name, swallowing every error."""
        exe = self._cli()
        with contextlib.suppress(Exception):
            run_msb(exe, ["stop", sandbox_id], timeout=30.0, check=False)
        with contextlib.suppress(Exception):
            run_msb(exe, ["rm", sandbox_id], timeout=30.0, check=False)

    def run(self, sandbox_id: str, command: str, *, check: bool = True) -> RemoteCommandResult:
        """Run a shell command in the sandbox via ``msb exec``.

        :param sandbox_id: Target sandbox name.
        :param command: Shell command executed under the guest's ``sh -c``.
        :param check: When ``True``, raise on non-zero exit.
        :returns: Exit code plus captured stdout/stderr.
        :raises click.ClickException: If the sandbox is gone or the command
            fails under *check*.
        """
        args = ["exec", sandbox_id, "--no-tty", "--", "sh", "-c", command]
        try:
            completed = run_msb(
                self._cli(), args, timeout=self._config.run_timeout_s, check=False
            )
        except MsbError as exc:
            raise click.ClickException(
                f"Remote command failed to execute on msb sandbox "
                f"'{sandbox_id}': {exc.message}"
            ) from exc
        stdout = completed.stdout
        stderr = completed.stderr
        if stdout:
            click.echo(stdout, nl=False)
        if stderr:
            click.echo(stderr, nl=False, err=True)
        if check and completed.returncode != 0:
            stderr_tail = stderr.strip()[-800:]
            detail = f" - {stderr_tail}" if stderr_tail else ""
            raise click.ClickException(
                f"Remote command failed on msb sandbox '{sandbox_id}' "
                f"(exit {completed.returncode}): {command}{detail}"
            )
        return RemoteCommandResult(
            returncode=completed.returncode, stdout=stdout, stderr=stderr
        )

    def terminate(self, sandbox_id: str) -> None:
        """Stop and remove a sandbox; an already-absent sandbox is success.

        ``msb rm`` refuses to remove a running sandbox, so stop first and
        tolerate its failure (the sandbox may already be stopped).
        """
        exe = self._cli()
        with contextlib.suppress(MsbError):
            run_msb(exe, ["stop", sandbox_id], timeout=30.0, check=False)
        try:
            run_msb(exe, ["rm", sandbox_id], timeout=self._config.terminate_timeout_s)
        except MsbError as exc:
            if "not found" in exc.message.lower():
                return
            raise click.ClickException(
                f"could not remove msb sandbox '{sandbox_id}': {exc.message}"
            ) from exc