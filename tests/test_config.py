from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnigent.community.sandbox.msb_bridge.config import (
    DEFAULT_CPUS,
    DEFAULT_IDLE_TIMEOUT_S,
    DEFAULT_MEMORY_MIB,
    MsbBridgeConfig,
    SecretSpec,
)


def test_defaults():
    config = MsbBridgeConfig()
    assert config.cpus == DEFAULT_CPUS
    assert config.memory_mib == DEFAULT_MEMORY_MIB
    assert config.idle_timeout_s == DEFAULT_IDLE_TIMEOUT_S
    assert config.msb_path is None
    assert config.net_rules == []
    assert config.env is None
    assert config.secrets == []
    assert config.root_disk is None
    assert config.max_memory_mib is None


def test_max_memory_below_boot_memory_rejected():
    with pytest.raises(ValidationError, match="max_memory_mib"):
        MsbBridgeConfig(memory_mib=8192, max_memory_mib=4096)


def test_max_memory_defaults_to_boot_memory_ok():
    config = MsbBridgeConfig(memory_mib=4096, max_memory_mib=4096)
    assert config.max_memory_mib == 4096


class TestSecretSpec:
    def test_token_plain(self):
        spec = SecretSpec(env="GIT_TOKEN", hosts=["github.com", "api.github.com"])
        assert spec.token() == "GIT_TOKEN@github.com,api.github.com"

    def test_token_with_options(self):
        spec = SecretSpec(
            env="T",
            hosts=["h"],
            options=["no-headers", "headers=[X-Tok]", "passthrough=other.example"],
        )
        assert spec.token() == "T:no-headers,headers=[X-Tok],passthrough=other.example@h"

    def test_hosts_required(self):
        with pytest.raises(ValidationError):
            SecretSpec(env="T", hosts=[])

    def test_bad_env_name_rejected(self):
        with pytest.raises(ValidationError):
            SecretSpec(env="not a name", hosts=["h"])

    def test_unknown_option_rejected(self):
        with pytest.raises(ValidationError, match="unknown --secret option"):
            SecretSpec(env="T", hosts=["h"], options=["bogus=1"])

    def test_duplicate_secret_envs_rejected(self):
        with pytest.raises(ValidationError, match="unique"):
            MsbBridgeConfig(
                secrets=[
                    SecretSpec(env="T", hosts=["a"]),
                    SecretSpec(env="T", hosts=["b"]),
                ]
            )


def test_full_block():
    config = MsbBridgeConfig(
        msb_path="/mnt/c/msb.exe",
        image="docker.io/me/host:latest",
        cpus=4,
        memory_mib=8192,
        env=["GIT_TOKEN"],
        secrets=[SecretSpec(env="CLAUDE_CODE_OAUTH_TOKEN", hosts=["api.anthropic.com"])],
        network_mode="public",
        net_rules=["allow@172.29.0.0/16"],
        net_default="deny",
        idle_timeout_s=0,
    )
    assert config.net_rules == ["allow@172.29.0.0/16"]
    assert config.idle_timeout_s == 0
    assert config.secrets[0].token() == "CLAUDE_CODE_OAUTH_TOKEN@api.anthropic.com"


def test_unknown_keys_rejected():
    with pytest.raises(ValidationError, match="extra"):
        MsbBridgeConfig(cpus=2, typo_key=1)