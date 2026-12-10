"""Managed-host launcher bridging Omnigent to the Windows microsandbox CLI.

The sandbox VMs run on the Windows side of a WSL2 machine (Windows
Hypervisor Platform) and are driven through ``msb.exe`` over WSL interop.
This is the exec model: provision creates a detached VM, ``run`` execs into
it, and the base class composes ``start_host`` from ``run`` / ``run_background``.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import subprocess
from pathlib import Path
from typing import ClassVar, Iterator

import click

from omnigent.onboarding.sandboxes.base import (
    DEFAULT_HOST_IMAGE,
    ExecModelHostLauncher,
    RemoteCommandResult,
    RemoteProcess,
    SandboxGoneError,
)
from omnigent.onboarding.sandboxes.profiles import SandboxProfileChanged
from omnigent.onboarding.sandboxes.types import SandboxCapabilities

from .config import (
    SANDBOX_ENV_PASSTHROUGH_ENV_VAR,
    HOST_IMAGE_ENV_VAR,
    MsbBridgeConfig,
    SandboxProfileSpec,
    SecretSpec,
)
from .msb_cli import MsbError, resolve_msb_executable, run_msb


def _secret_wslenv(names: list[str]) -> dict[str, str] | None:
    """Build the ``WSLENV`` passthrough for secret env names, or ``None``.

    WSL interop does not pass the WSL environment to Windows processes
    unless the variable is listed in ``WSLENV``; msb reads secret values
    from its own environment at start time, so every secret env name must
    be listed for the ``msb.exe`` children. Existing entries (possibly
    carrying flags like ``NAME/p``) are preserved and de-duplicated by
    name.
    """
    if not names:
        return None
    entries = [entry for entry in os.environ.get("WSLENV", "").split(":") if entry]
    known = {entry.split("/", 1)[0] for entry in entries}
    for name in names:
        if name not in known:
            entries.append(name)
            known.add(name)
    return {"WSLENV": ":".join(entries)}


class MsbBridgeLauncher(ExecModelHostLauncher):
    """Exec-model launcher driving ``msb.exe`` through WSL interop."""

    provider: ClassVar[str] = "msb-bridge"

    # Must match the plugin metadata: with profiles unadvertised the server
    # rejects any launch that expects a profile selection. Flip back to True
    # (together with the ``sandbox_profiles`` feature flag) under accounts
    # mode, where a real authenticated user can pick profiles.
    manages_profiles: ClassVar[bool] = False

    def __init__(self, *, config: MsbBridgeConfig | None = None) -> None:
        self._config = config or MsbBridgeConfig()
        self._exe: str | None = None

    @property
    def capabilities(self) -> SandboxCapabilities:
        return SandboxCapabilities(
            cli_bootstrap=False,
            managed_launch=True,
            # Forwarding would need `msb ssh serve` + OpenSSH -L through the
            # Windows side; left off until validated end-to-end.
            local_port_forward=False,
            resume_stopped=True,
            programmatic_terminate=True,
            file_copy=True,
            streaming_exec=True,
            foreground_exec=True,
        )

    # ── Sandbox profiles ───────────────────────────────

    def list_profiles(self, context) -> list | None:
        """Advertise the configured profiles to the Omnigent profile catalog.

        Configuration lives in the server config block (this deployment's
        "provider-owned" store). This is a single-user machine, so every
        caller is authorized for every profile.

        :param context: Trusted caller context (unused here).
        :returns: One :class:`ProviderSandboxProfile` per configured profile.
        """
        from omnigent.onboarding.sandboxes.profiles import ProviderSandboxProfile

        return [
            ProviderSandboxProfile(
                id=spec.id,
                name=spec.name,
                description=spec.description,
                revision=spec.revision(),
            )
            for spec in self._config.profiles
        ]

    def select_profile(self, context, profile) -> None:
        """Pin the launcher to one configured profile before launch.

        Re-reads the config (the source of truth), rejects a stale revision,
        and applies the profile's overrides over the base config on this
        instance.

        :param context: Trusted caller context (unused here).
        :param profile: The exact ``{id, name, description, revision}``
            selection saved with the session.
        :raises SandboxProfileChanged: When no profile with that id exists
            anymore, or its settings changed since the selection was saved.
        """
        spec = next((p for p in self._config.profiles if p.id == profile.id), None)
        if spec is None or spec.revision() != profile.revision:
            raise SandboxProfileChanged(
                f"msb-bridge profile '{profile.id}' changed or no longer exists; "
                "choose it again"
            )
        # Validate the merged config rather than raw-copying: profile
        # overrides arrive as plain dicts (``model_dump``) and nested
        # models like ``secrets`` must be re-parsed into their spec types.
        overrides = spec.overrides()
        self._config = MsbBridgeConfig.model_validate(
            {**self._config.model_dump(), **overrides}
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

        Mirrors the built-in microsandbox provider: explicit config
        entries win, otherwise the comma-separated passthrough env var
        applies. Config entries are env var *names*, or ``NAME=VALUE``
        literals for values that differ per side — e.g. a URL only
        resolvable from inside the msb guest network, where the server
        process itself needs a different one.
        """
        if self._config.env is not None:
            entries = self._config.env
        else:
            entries = [
                name.strip()
                for name in os.environ.get(SANDBOX_ENV_PASSTHROUGH_ENV_VAR, "").split(",")
                if name.strip()
            ]
        resolved: dict[str, str] = {}
        for entry in entries:
            if "=" in entry:
                name, _, value = entry.partition("=")
                name = name.strip()
                if not name:
                    raise click.ClickException(
                        f"sandbox env entry '{entry}' has no variable name "
                        "before '='."
                    )
                resolved[name] = value
                continue
            name = entry
            value = os.environ.get(name)
            if value is None:
                raise click.ClickException(
                    f"sandbox env passthrough names '{name}' but it is not set in "
                    "the server's environment - set it (or remove it from "
                    f"sandbox.msb-bridge.env / {SANDBOX_ENV_PASSTHROUGH_ENV_VAR})."
                )
            resolved[name] = value
        return resolved

    def _resolve_secrets(self) -> list[SecretSpec]:
        """Validate the configured secrets, failing loud on an unset host env.

        The launcher never touches the real values: msb reads them from
        the host environment at start time (via the ``WSLENV`` passthrough
        :meth:`provision` builds for the ``msb.exe`` children). Checking
        here turns a typo'd or missing variable into an actionable launch
        error instead of an obscure msb failure.
        """
        for spec in self._config.secrets:
            if os.environ.get(spec.env) is None:
                raise click.ClickException(
                    f"sandbox secret env '{spec.env}' but it is not set in "
                    "the server's environment - set it (or remove it from "
                    "sandbox.msb-bridge.secrets)."
                )
        return self._config.secrets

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
        secret_specs = self._resolve_secrets()
        secret_names = {spec.env for spec in secret_specs}
        # Secret-managed names win over plain injection: the real value
        # must not ride in argv or the guest environment.
        sandbox_env = {
            key: value
            for key, value in self._resolve_sandbox_env().items()
            if key not in secret_names
        }
        secret_env = _secret_wslenv([spec.env for spec in secret_specs])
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
        if config.max_memory_mib is not None:
            args += ["--max-memory", f"{config.max_memory_mib}M"]
        if config.root_disk:
            args += ["--root-disk", config.root_disk]
        for key, value in sandbox_env.items():
            args += ["-e", f"{key}={value}"]
        for spec in secret_specs:
            args += ["--secret", spec.token()]
        if config.network_mode:
            args += ["--net", config.network_mode]
        for rule in config.net_rules:
            args += ["--net-rule", rule]
        if config.net_default:
            args += ["--net-default", config.net_default]
        if config.idle_timeout_s > 0:
            args += ["--idle-timeout", f"{config.idle_timeout_s}s"]

        try:
            run_msb(
                self._cli(),
                args,
                timeout=config.provision_timeout_s,
                extra_env=secret_env,
            )
        except MsbError as exc:
            self._best_effort_remove(sandbox_id)
            raise click.ClickException(f"msb sandbox creation failed: {exc.message}") from exc
        click.echo(f"  → created {sandbox_id}")

        if config.boot_command:
            # The guest boots into the msb agent only; the image CMD never
            # runs. Fire the boot command as a detached job so daemons the
            # workload depends on (e.g. dockerd) are up before `omnigent
            # host` starts.
            try:
                run_msb(
                    self._cli(),
                    ["exec", "-d", sandbox_id, "--", *config.boot_command],
                    timeout=config.run_timeout_s,
                    extra_env=secret_env,
                )
            except MsbError as exc:
                self._best_effort_remove(sandbox_id)
                raise click.ClickException(
                    f"msb boot command failed: {exc.message}"
                ) from exc
            click.echo(f"  → boot command started: {' '.join(config.boot_command)}")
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

    # ── Phase 2: transport + lifecycle extras ─────────

    def put(self, sandbox_id: str, local_path: Path, remote_path: str) -> None:
        """Copy a local file into the sandbox via ``msb cp``.

        :param sandbox_id: Target sandbox name.
        :param local_path: File on this (WSL) machine.
        :param remote_path: Absolute destination path inside the sandbox.
        :raises click.ClickException: If the copy fails.
        """
        args = ["cp", str(local_path), f"{sandbox_id}:{remote_path}"]
        try:
            run_msb(self._cli(), args, timeout=self._config.run_timeout_s)
        except MsbError as exc:
            raise click.ClickException(
                f"msb cp into sandbox '{sandbox_id}' failed: {exc.message}"
            ) from exc

    def stream_exec(
        self, sandbox_id: str, command: str, *, pty: bool = False
    ) -> RemoteProcess:
        """Stream a command's output via ``msb exec --stream``.

        Non-PTY commands merge guest stderr into stdout (``2>&1``), matching
        the combined-stream convention; PTY output is already merged in-guest.
        The msb CLI itself exits with the guest command's exit code.

        :param sandbox_id: Target sandbox name.
        :param command: Shell command executed under the guest's ``sh -c``.
        :param pty: Allocate a guest TTY (interactive output).
        :returns: A :class:`RemoteProcess` over the live stream.
        """
        args = ["exec", sandbox_id]
        if not pty:
            args.append("--no-tty")
        args += ["--stream", "--", "sh", "-c", command if pty else f"{command} 2>&1"]
        proc = subprocess.Popen(
            [self._cli(), *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return _MsbRemoteProcess(proc)

    def exec_foreground(self, sandbox_id: str, command: str) -> int:
        """Run a command with this terminal's stdio; block until it exits.

        Killing the WSL-side ``msb`` process tears down the guest job, so
        Ctrl-C detaches and cleans up (msb kills the guest job with it).

        :param sandbox_id: Target sandbox name.
        :param command: Shell command executed under the guest's ``sh -c``.
        :returns: The guest command's exit code.
        """
        args = [self._cli(), "exec", sandbox_id, "--", "sh", "-c", command]
        proc = subprocess.Popen(args)
        try:
            return proc.wait()
        except KeyboardInterrupt:
            with contextlib.suppress(OSError):
                proc.kill()
            proc.wait()
            raise

    def keep_alive(self, sandbox_id: str) -> bool | None:
        """Refresh the sandbox idle timer via ``msb touch``.

        :param sandbox_id: Target sandbox name.
        :returns: ``True`` on success, ``False`` if the refresh could not be
            confirmed (warning already logged).
        """
        try:
            run_msb(self._cli(), ["touch", sandbox_id], timeout=60.0)
        except MsbError as exc:
            click.echo(
                f"warning: msb touch on '{sandbox_id}' failed: {exc.message}",
                err=True,
            )
            return False
        return True

    def resume(self, sandbox_id: str) -> None:
        """Restart a stopped sandbox in place via ``msb start``.

        The writable layer survives a stop, so the sandbox comes back with
        its state intact.

        ``msb start`` re-validates the sandbox's stored secret config
        against the environment msb.exe sees, so the secret env names must
        ride through WSL interop via ``WSLENV`` — the same passthrough
        :meth:`provision` builds for ``create``. Without it msb fails with
        ``invalid config: secret <NAME>: host environment variable <NAME>
        is not set`` whenever a stopped sandbox is woken.

        :param sandbox_id: Target sandbox name.
        :raises SandboxGoneError: If the sandbox no longer exists.
        :raises click.ClickException: If the start fails.
        """
        try:
            run_msb(
                self._cli(),
                ["start", sandbox_id],
                timeout=300.0,
                extra_env=_secret_wslenv([spec.env for spec in self._config.secrets]),
            )
        except MsbError as exc:
            if "not found" in exc.message.lower():
                raise SandboxGoneError(
                    f"msb sandbox '{sandbox_id}' no longer exists"
                ) from exc
            raise click.ClickException(
                f"could not start msb sandbox '{sandbox_id}': {exc.message}"
            ) from exc

    def stop(self, sandbox_id: str) -> None:
        """Stop a sandbox's compute without deleting it.

        ``msb stop`` keeps the writable layer, so disk state and the
        stored secret config survive the stop — :meth:`resume` brings the
        same sandbox back under the same id. An already-stopped sandbox
        counts as success; a sandbox that no longer exists raises
        :class:`SandboxGoneError`.
        """
        try:
            run_msb(
                self._cli(),
                ["stop", sandbox_id],
                timeout=self._config.terminate_timeout_s,
            )
        except MsbError as exc:
            message = exc.message.lower()
            if "not found" in message:
                raise SandboxGoneError(
                    f"msb sandbox '{sandbox_id}' no longer exists"
                ) from exc
            if "not running" in message or "already" in message:
                return
            raise click.ClickException(
                f"could not stop msb sandbox '{sandbox_id}': {exc.message}"
            ) from exc

    def is_running(self, sandbox_id: str) -> bool | None:
        """Whether the sandbox is running, via ``msb status --format json``.

        :param sandbox_id: Target sandbox name.
        :returns: ``True`` running, ``False`` stopped or gone, ``None`` when
            the CLI could not answer (warning already logged).
        """
        try:
            completed = run_msb(
                self._cli(),
                ["status", sandbox_id, "--format", "json"],
                timeout=60.0,
                check=False,
            )
        except (MsbError, subprocess.TimeoutExpired) as exc:
            click.echo(
                f"warning: msb status on '{sandbox_id}' failed: {exc.message}",
                err=True,
            )
            return None
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).strip().lower()
            if "not found" in detail:
                return False
            click.echo(
                f"warning: msb status on '{sandbox_id}' exited "
                f"{completed.returncode}: {detail}",
                err=True,
            )
            return None
        try:
            state = json.loads(completed.stdout).get("status", "")
        except ValueError:
            return None
        return state.lower() == "running"

    def capture_logs(self, sandbox_id: str) -> str | None:
        """Tail captured sandbox output via ``msb logs``.

        :param sandbox_id: Target sandbox name.
        :returns: The last 100 log entries as text, or ``None`` when no
            logs are available.
        """
        try:
            completed = run_msb(
                self._cli(),
                ["logs", sandbox_id, "--tail", "100"],
                timeout=60.0,
                check=False,
            )
        except (MsbError, subprocess.TimeoutExpired):
            return None
        if completed.returncode != 0:
            return None
        output = completed.stdout.strip()
        return output or None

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

class _MsbRemoteProcess(RemoteProcess):
    """RemoteProcess wrapping a live ``msb exec --stream`` subprocess.

    The msb CLI merges guest output onto its own stdout and exits with the
    guest command's exit code, so ``wait()`` is the process exit code.
    """

    def __init__(self, proc: subprocess.Popen[str]) -> None:
        self._proc = proc
        self._lines: Iterator[str] | None = None
        self._exit_code: int | None = None

    @property
    def lines(self) -> Iterator[str]:
        """Same iterator on every access, so callers can pause and resume."""
        if self._lines is None:
            self._lines = iter(self._proc.stdout or ())
        return self._lines

    def wait(self) -> int:
        if self._exit_code is None:
            self._exit_code = self._proc.wait()
        return self._exit_code

    def close(self) -> None:
        if self._proc.poll() is None:
            with contextlib.suppress(OSError):
                self._proc.kill()
            self._proc.wait()
        if self._exit_code is None:
            self._exit_code = self._proc.returncode
