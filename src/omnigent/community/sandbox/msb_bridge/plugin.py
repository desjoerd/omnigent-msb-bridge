"""Entry-point registration for the ``omnigent.sandbox_providers`` group."""

from __future__ import annotations

from omnigent.onboarding.sandboxes.registry import (
    SandboxProviderContribution,
    SandboxProviderMetadata,
)

from .config import MsbBridgeConfig


def get_contribution() -> SandboxProviderContribution:
    """Return this package's contribution to the sandbox provider registry."""
    return SandboxProviderContribution(
        name="omnigent-msb-bridge",
        providers={
            "msb-bridge": SandboxProviderMetadata(
                name="msb-bridge",
                launcher_class=(
                    "omnigent.community.sandbox.msb_bridge.launcher:MsbBridgeLauncher"
                ),
                config_model=MsbBridgeConfig,
                manages_profiles=True,
            )
        },
    )