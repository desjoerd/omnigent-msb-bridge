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
                # Profiles require a real authenticated account (the server
                # rejects the single-user ``local`` identity) and the
                # ``sandbox_profiles`` feature flag; until this deployment
                # runs accounts mode, keep the provider profile-free.
                manages_profiles=False,
            )
        },
    )