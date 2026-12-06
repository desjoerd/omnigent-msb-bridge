# omnigent-msb-bridge

An [Omnigent](https://omnigent.ai) community sandbox provider that runs agent
hosts in **microsandbox (msb) VMs on the Windows side of a WSL2 machine**,
driven through the `msb.exe` CLI over WSL interop.

- Provider id: `msb-bridge`
- Entry point: `omnigent.sandbox_providers` →
  `omnigent.community.sandbox.msb_bridge.plugin:get_contribution`
- Phase 1 (MVP): managed launch only — `prepare`, `provision`, `run`,
  `terminate` with `managed_launch=True`, `programmatic_terminate=True`.

This exists because the built-in `microsandbox` provider needs a local
embedded libkrun runtime with `/dev/kvm`, which WSL2 without nested
virtualization cannot provide. The msb CLI on Windows runs its VMs on the
Windows Hypervisor Platform instead, and there is no self-hostable msb
server — so the bridge shells out to the CLI rather than an API.

## Install

```bash
# into an existing omnigent install (WSL side):
uv tool install omnigent --with <path-to-or-name-of-this-package>
```

## Config

Server `config.yaml` block (validated by a pydantic model with
`extra="forbid"` — typos stop server startup):

```yaml
sandbox:
  provider: msb-bridge
  server_url: http://172.29.156.219:8000   # the WSL-side address, see caveat
  msb-bridge:
    # msb_path: /mnt/c/Users/you/.microsandbox/bin/msb.exe  # optional; auto-resolved
    image: ghcr.io/omnigent-ai/omnigent-host:latest          # default
    cpus: 2
    memory_mib: 4096
    env: [GIT_TOKEN]                # server env vars injected into sandboxes
    network_mode: public            # msb --net profile
    net_rules:                      # raw --net-rule tokens
      - "allow@172.29.0.0/16"       # REQUIRED to reach the WSL-side server
    idle_timeout_s: 86400
```

`msb_path` resolution order: explicit config → `/mnt/c/Users/*/\.microsandbox/bin/msb.exe`
(glob, no hardcoded username) → `msb` on PATH.

## Networking caveat (WSL2 NAT)

The VMs run on Windows; the Omnigent server runs in WSL. Validated on this
machine (msb 0.8.4, WSL2 NAT mode):

- A guest **can** reach the WSL distro IP, but msb's default network policy
  **denies private destinations** — you must add an explicit `--net-rule`
  (via `net_rules`) allowing the WSL address or subnet.
- The Omnigent server must listen on `0.0.0.0`, not just `127.0.0.1` —
  guest traffic arrives NATed via the Windows WSL vEthernet adapter.
- The WSL NAT subnet (`172.29.x.x` here) is re-randomized on WSL restarts,
  so `server_url` and the allow rule may need updating after a reboot.
  No Windows-side changes are required.

## Smoke test

Unit tests run against a fake `msb` shim (no Windows required):

```bash
uv run --group dev pytest
```

Live smoke test on a WSL2 machine with the Windows msb CLI installed:

```bash
ID=$(msb create <small-image> --name msb-bridge-smoke -q && echo msb-bridge-smoke)
# via the launcher:
python - <<'EOF'
from omnigent.community.sandbox.msb_bridge.config import MsbBridgeConfig
from omnigent.community.sandbox.msb_bridge.launcher import MsbBridgeLauncher

l = MsbBridgeLauncher(config=MsbBridgeConfig(image="alpine"))
l.prepare()
sid = l.provision("msb-bridge-smoke")
r = l.run(sid, "echo hello && exit 0")
print(r.returncode, r.stdout)
l.terminate(sid)
EOF
msb ls   # should list nothing
```

## Layout

```
src/omnigent/community/sandbox/msb_bridge/
  __init__.py    # namespace subtree only — never ships omnigent/__init__.py
  config.py      # MsbBridgeConfig pydantic model
  msb_cli.py     # executable resolution + subprocess wrapper
  launcher.py    # MsbBridgeLauncher(ExecModelHostLauncher)
  plugin.py      # get_contribution() entry point
tests/           # fake msb shim + unit tests
```