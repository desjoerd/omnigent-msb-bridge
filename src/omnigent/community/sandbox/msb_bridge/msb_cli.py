"""Resolution and invocation of the Windows ``msb.exe`` CLI from WSL.

The msb executable lives on the Windows side of this machine and is reached
through WSL interop (``/mnt/c/...`` paths execute Windows binaries). Its
stdout/stderr are plain UTF-8 text over the interop pipes; ``--format json``
is available on the inspection commands (``status``, ``jobs``).
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
from pathlib import Path

import click

# Where the Windows-side microsandbox CLI installs itself, relative to each
# Windows user profile. Resolved by glob so the Windows username is never
# hardcoded.
MSB_EXE_GLOB = "/mnt/c/Users/*/.microsandbox/bin/msb.exe"


class MsbError(click.ClickException):
    """The msb CLI failed or could not be located."""


def resolve_msb_executable(configured: str | None = None) -> str:
    """Resolve the msb executable path.

    Order: explicit *configured* path → the Windows-side install found via
    interop (``/mnt/c/Users/*/.microsandbox/bin/msb.exe``) → ``msb`` on PATH.

    :param configured: Explicit path from config, if any.
    :returns: An executable path usable from this (WSL) process.
    :raises MsbError: When no candidate resolves to an executable file.
    """
    if configured:
        path = Path(configured).expanduser()
        if not path.is_file():
            raise MsbError(f"msb executable not found at configured path '{configured}'")
        return str(path)
    matches = sorted(glob.glob(MSB_EXE_GLOB))
    if matches:
        return matches[0]
    on_path = shutil.which("msb")
    if on_path:
        return on_path
    raise MsbError(
        "could not resolve the microsandbox CLI: no explicit path configured, "
        f"no interop install matching '{MSB_EXE_GLOB}', and no 'msb' on PATH"
    )


def run_msb(
    exe: str,
    args: list[str],
    *,
    timeout: float,
    check: bool = True,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the msb CLI and capture its output.

    :param exe: Resolved msb executable path.
    :param args: Arguments after ``msb`` (no shell involved).
    :param timeout: Wall-clock seconds before the process is killed.
    :param check: When ``True``, raise :class:`MsbError` on non-zero exit
        or timeout.
    :param extra_env: Extra environment variables for the child. WSL
        interop only forwards WSL variables to Windows processes when
        they are listed in ``WSLENV``, so callers passing secrets must
        extend ``WSLENV`` here (msb reads secret values from its own
        environment).
    :returns: The completed process with decoded stdout/stderr.
    """
    env = {**os.environ, **extra_env} if extra_env else None
    try:
        completed = subprocess.run(
            [exe, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        if check:
            raise MsbError(f"msb {' '.join(args)} timed out after {timeout:.0f}s") from exc
        raise
    except OSError as exc:
        raise MsbError(f"could not run msb executable '{exe}': {exc}") from exc
    if check and completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise MsbError(
            f"msb {' '.join(args)} failed (exit {completed.returncode})"
            + (f": {detail}" if detail else "")
        )
    return completed