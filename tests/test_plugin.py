from __future__ import annotations

from omnigent.onboarding.sandboxes import registry
from omnigent.onboarding.sandboxes.base import ExecModelHostLauncher

from omnigent.community.sandbox.msb_bridge.config import MsbBridgeConfig
from omnigent.community.sandbox.msb_bridge.launcher import MsbBridgeLauncher
from omnigent.community.sandbox.msb_bridge.plugin import get_contribution


def test_contribution_metadata():
    contribution = get_contribution()
    assert contribution.name == "omnigent-msb-bridge"
    meta = contribution.providers["msb-bridge"]
    assert meta.name == "msb-bridge"
    assert meta.config_model is MsbBridgeConfig
    assert meta.launcher_class == (
        "omnigent.community.sandbox.msb_bridge.launcher:MsbBridgeLauncher"
    )


def test_entry_point_discoverable():
    """The installed distribution's entry point resolves through the registry."""
    meta = registry.get_provider_metadata("msb-bridge")
    assert meta is not None
    assert meta.launcher_class.endswith("MsbBridgeLauncher")


def test_registry_instantiates_with_config():
    launcher = registry.instantiate("msb-bridge", config={"cpus": 3})
    assert isinstance(launcher, MsbBridgeLauncher)
    assert isinstance(launcher, ExecModelHostLauncher)
    assert launcher.provider == "msb-bridge"