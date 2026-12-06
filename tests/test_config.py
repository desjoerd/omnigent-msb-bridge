from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnigent.community.sandbox.msb_bridge.config import (
    DEFAULT_CPUS,
    DEFAULT_IDLE_TIMEOUT_S,
    DEFAULT_MEMORY_MIB,
    MsbBridgeConfig,
)


def test_defaults():
    config = MsbBridgeConfig()
    assert config.cpus == DEFAULT_CPUS
    assert config.memory_mib == DEFAULT_MEMORY_MIB
    assert config.idle_timeout_s == DEFAULT_IDLE_TIMEOUT_S
    assert config.msb_path is None
    assert config.net_rules == []
    assert config.env is None


def test_full_block():
    config = MsbBridgeConfig(
        msb_path="/mnt/c/msb.exe",
        image="docker.io/me/host:latest",
        cpus=4,
        memory_mib=8192,
        env=["GIT_TOKEN"],
        network_mode="public",
        net_rules=["allow@172.29.0.0/16"],
        net_default="deny",
        idle_timeout_s=0,
    )
    assert config.net_rules == ["allow@172.29.0.0/16"]
    assert config.idle_timeout_s == 0


def test_unknown_keys_rejected():
    with pytest.raises(ValidationError, match="extra"):
        MsbBridgeConfig(cpus=2, typo_key=1)