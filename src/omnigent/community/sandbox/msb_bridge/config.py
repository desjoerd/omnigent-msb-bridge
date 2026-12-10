"""Pydantic config model for the ``sandbox.msb-bridge`` server config block."""

from __future__ import annotations

import hashlib
import json
import re

from pydantic import BaseModel, ConfigDict, Field, model_validator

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

SECRET_EXACT_OPTIONS = ("no-headers", "query", "body")
"""Standalone msb ``--secret`` option tokens."""

SECRET_OPTION_VALUE_PREFIXES = ("headers=", "passthrough=")
"""msb ``--secret`` option tokens that carry a value (``OPTION=...``)."""


PROFILE_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"
"""Same id shape the core Omnigent profile contract enforces."""

ENV_NAME_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]*$"
"""Shell-safe environment variable name."""


class SecretSpec(BaseModel):
    """One host secret exposed to sandboxes as an msb protected secret.

    msb reads the real value from the host environment variable *env* at
    start time — never inlined in the sandbox config — and substitutes it
    into requests to *hosts* only; the guest sees a placeholder. That
    keeps real credentials out of the sandbox config, the guest
    environment and process argument lists.
    """

    model_config = ConfigDict(extra="forbid")

    env: str = Field(pattern=ENV_NAME_PATTERN)
    """Name of the server-process environment variable holding the value."""

    hosts: list[str] = Field(min_length=1)
    """Destinations msb may substitute the placeholder for (host matches)."""

    options: list[str] = []
    """Raw msb option tokens: ``no-headers``, ``headers=[FIELD,...]``,
    ``query``, ``body`` or ``passthrough=HOST``. Headers are substituted
    by default; query and body substitution are opt-in."""

    @model_validator(mode="after")
    def _validate_options(self) -> SecretSpec:
        for opt in self.options:
            if opt not in SECRET_EXACT_OPTIONS and not opt.startswith(
                SECRET_OPTION_VALUE_PREFIXES
            ):
                raise ValueError(
                    f"unknown --secret option '{opt}' (expected one of "
                    f"{', '.join(SECRET_EXACT_OPTIONS)} or a token starting "
                    f"with {', '.join(SECRET_OPTION_VALUE_PREFIXES)})"
                )
        return self

    def token(self) -> str:
        """Render as one msb ``--secret`` argument value."""
        suffix = f":{','.join(self.options)}" if self.options else ""
        return f"{self.env}{suffix}@{','.join(self.hosts)}"


class SandboxProfileSpec(BaseModel):
    """One provider-managed sandbox profile: base config + per-profile overrides.

    Profiles are the first-class Omnigent mechanism for per-project sandbox
    variation (image, resources, ...). Fields left ``None`` inherit the
    value from the enclosing :class:`MsbBridgeConfig`.
    """

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=PROFILE_ID_PATTERN)
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)

    image: str | None = None
    cpus: int | None = None
    memory_mib: int | None = None
    max_memory_mib: int | None = None
    root_disk: str | None = None
    env: list[str] | None = None
    secrets: list[SecretSpec] | None = None
    network_mode: str | None = None
    net_rules: list[str] | None = None
    net_default: str | None = None
    idle_timeout_s: int | None = None

    def revision(self) -> str:
        """Content-hash revision of this profile's effective settings.

        Omnigent treats revisions as opaque: a saved session selection pins
        an exact revision, and :meth:`omnigent.community.sandbox.msb_bridge
        .launcher.MsbBridgeLauncher.select_profile` fails with
        ``SandboxProfileChanged`` when the config no longer matches. Hashing
        the settings gives that semantics for free — editing any field here
        changes the revision.
        """
        payload = json.dumps(self.model_dump(), sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()[:32]

    def overrides(self) -> dict[str, object]:
        """The set (non-``None``) config fields to apply over the base config."""
        meta = {"id", "name", "description"}
        return {
            k: v
            for k, v in self.model_dump().items()
            if v is not None and k not in meta
        }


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

    max_memory_mib: int | None = None
    """Boot-time maximum hotpluggable memory in MiB (``msb create
    --max-memory <N>M``). ``None`` keeps the msb default. A small
    ``memory_mib`` with a high ceiling lets sandboxes grow into what they
    actually use instead of committing the full size up front — useful
    when several sandboxes share one Windows host's commit limit."""

    root_disk: str | None = None
    """Root-disk size for OCI images (``msb create --root-disk <SPEC>``,
    e.g. ``"14G"``). ``None`` keeps the msb default."""

    env: list[str] | None = None
    """Names of server-process environment variables to inject into every
    sandbox (``msb create -e KEY=value``). ``None`` resolves
    :data:`SANDBOX_ENV_PASSTHROUGH_ENV_VAR` (comma-separated). Entries may
    instead be ``NAME=VALUE`` literals for values that differ per side —
    e.g. a guest-only relay URL the server process itself must not use;
    the server environment is not consulted for those."""

    secrets: list[SecretSpec] = []
    """Host secrets handed to msb as protected secrets (``msb create
    --secret``). The guest receives a placeholder per name; msb
    substitutes the real value — read from the server environment at
    start time — for the configured hosts only. Names listed here are
    excluded from plain ``-e`` injection even when ``env`` also names
    them, so the real value never rides in argv or the guest
    environment. Keep values that must land verbatim in the guest (e.g.
    a JSON blob materialized to a file by ``boot_command``) in ``env``
    instead: substitution rewrites requests, not files."""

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

    boot_command: list[str] | None = None
    """Command started as a detached msb job (``msb exec -d``) right
    after provisioning, e.g. a Docker daemon for Testcontainers. The
    image's own CMD does not run: msb guests boot into the msb agent
    (``/init.krun``) and only spawn processes on demand."""

    profiles: list[SandboxProfileSpec] = []
    """Provider-managed sandbox profiles advertised to Omnigent. When
    non-empty the launcher requires a profile selection at launch
    (server-side ``sandbox.default_profile_id`` preselects one). Profile
    ids must be unique."""

    @model_validator(mode="after")
    def _unique_ids(self) -> MsbBridgeConfig:
        ids = [p.id for p in self.profiles]
        if len(ids) != len(set(ids)):
            raise ValueError("sandbox.msb-bridge.profiles ids must be unique")
        envs = [s.env for s in self.secrets]
        if len(envs) != len(set(envs)):
            raise ValueError("sandbox.msb-bridge.secrets env names must be unique")
        return self

    @model_validator(mode="after")
    def _memory_ceiling(self) -> MsbBridgeConfig:
        if self.max_memory_mib is not None and self.max_memory_mib < self.memory_mib:
            raise ValueError(
                f"sandbox.msb-bridge.max_memory_mib ({self.max_memory_mib}) must be "
                f">= memory_mib ({self.memory_mib})"
            )
        return self