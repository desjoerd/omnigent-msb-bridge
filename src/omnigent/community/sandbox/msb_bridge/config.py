"""Pydantic config model for the ``sandbox.msb-bridge`` server config block."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

# Defaults mirror the built-in microsandbox provider so a bridge config only
# needs to state what differs.
DEFAULT_CPUS = 2
DEFAULT_MEMORY_MIB = 4096
DEFAULT_IDLE_TIMEOUT_S = 24 * 3600

# Environment variable consulted for the image when the config block omits
# one (mirrors OMNIGENT_MICROSANDBOX_HOST_IMAGE on the built-in provider).
HOST_IMAGE_ENV_VAR = "OMNIGENT_MSB_BRIDGE_HOST_IMAGE"

# Comma-separated server-env var names injected into sandboxes when the
# config block omits ``env`` (mirrors OMNIGENT_MICROSANDBOX_SANDBOX_ENV).
SANDBOX_ENV_PASSTHROUGH_ENV_VAR = "OMNIGENT_MSB_BRIDGE_SANDBOX_ENV"


class MsbBridgeConfig(BaseModel):
    """Validates the ``sandbox.msb-bridge`` block of the server config.

    Unknown keys are rejected (``extra="forbid"``) so operator typos stop
    server startup instead of surfacing on first launch.
    """

    model_config = ConfigDict(extra="forbid")

    msb_path: str | None = None
    """Path to the msb executable. ``None`` resolves via WSL interop
    (``/mnt/c/Users/*/.microsandbox/bin/msb.exe``), then falls back to
    ``msb`` on PATH."""

    image: str | None = None
    """OCI image for managed hosts. ``None`` resolves
    :data:`HOST_IMAGE_ENV_VAR`, then the core Omnigent default host image."""

    cpus: int = DEFAULT_CPUS
    """vCPUs per sandbox (``msb create -c``)."""

    memory_mib: int = DEFAULT_MEMORY_MIB
    """Memory per sandbox in MiB (``msb create -m <N>M``)."""

    env: list[str] | None = None
    """Names of server-process environment variables to inject into every
    sandbox (``msb create -e KEY=value``). ``None`` resolves
    :data:`SANDBOX_ENV_PASSTHROUGH_ENV_VAR` (comma-separated)."""

    network_mode: str | None = None
    """High-level ``--net`` profile: ``public``, ``private``, ``host``,
    ``all`` or ``none``. ``None`` uses the msb default (public egress)."""

    net_rules: list[str] = []
    """Raw ``--net-rule`` tokens, e.g. ``["allow@172.29.0.0/16"]``. The
    msb default policy denies private destinations, so reaching an Omnigent
    server inside WSL needs an explicit rule for the WSL address."""

    net_default: str | None = None
    """``--net-default`` action (``allow`` or ``deny``). ``None`` keeps the
    msb default."""

    idle_timeout_s: int = DEFAULT_IDLE_TIMEOUT_S
    """Seconds of inactivity after which msb stops the sandbox
    (``--idle-timeout``); ``0`` disables it."""

    provision_timeout_s: float = 900.0
    """Wall-clock cap for ``msb create`` (image pulls can be slow)."""

    run_timeout_s: float = 600.0
    """Wall-clock cap for a single ``msb exec``."""

    terminate_timeout_s: float = 120.0
    """Wall-clock cap for the ``msb stop`` / ``msb rm`` pair."""