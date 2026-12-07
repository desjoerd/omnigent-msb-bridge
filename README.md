# omnigent-msb-bridge

An [Omnigent](https://omnigent.ai) community sandbox provider that runs agent
hosts in **microsandbox (msb) VMs on the Windows side of a WSL2 machine**,
driven through the `msb.exe` CLI over WSL interop.

- Provider id: `msb-bridge`
- Entry point: `omnigent.sandbox_providers` →
  `omnigent.community.sandbox.msb_bridge.plugin:get_contribution`
- Supports: `prepare`, `provision`, `run`, `terminate` (managed launch), plus
  `put`, `stream_exec`, `exec_foreground`, `keep_alive`, `resume`,
  `is_running`, and `capture_logs`.
- `forward_local_port` is **not** implemented (would need `msb ssh serve` +
  OpenSSH `-L` through the Windows side; left off until validated).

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

Verified working config (this machine):

```yaml
sandbox:
  provider: msb-bridge
  server_url: http://172.29.156.219:6767   # the WSL-side address, see caveat
  msb-bridge:
    # msb_path: /mnt/c/Users/you/.microsandbox/bin/msb.exe  # optional; auto-resolved
    image: ghcr.io/omnigent-ai/omnigent-host:latest          # default
    network_mode: public              # msb --net profile
    net_rules:                        # raw --net-rule tokens
      - "allow@172.29.144.0/20"       # REQUIRED: msb default denies private
                                      # destinations; /20 covers WSL IP changes
```

Optional keys: `cpus` (2), `memory_mib` (4096), `env` (server env var names
injected into sandboxes), `net_default`, `idle_timeout_s` (86400), plus the
three timeout knobs.

`msb_path` resolution order: explicit config → `/mnt/c/Users/*/\.microsandbox/bin/msb.exe`
(glob, no hardcoded username) → `msb` on PATH.

## Sandbox profiles (per-project images)

The provider manages Omnigent **sandbox profiles** — the first-class
mechanism for per-project sandbox variation. Profiles live in the config
block; each overrides base settings (`image`, `cpus`, `memory_mib`, `env`,
network keys, `idle_timeout_s`) and inherits everything else:

```yaml
sandbox:
  provider: msb-bridge
  default_profile_id: default     # preselected for new sessions
  msb-bridge:
    image: ghcr.io/omnigent-ai/omnigent-host:latest
    profiles:
      - id: default
        name: Default
        description: Standard Omnigent host image
      - id: rust
        name: Rust dev
        image: docker.io/<you>/omnigent-host-rust:latest
        cpus: 4
```

Requirements and semantics:

- **Currently disabled.** Profiles require a real authenticated account
  (the server rejects the single-user `local` identity with 401), so while
  the server runs in local single-user mode the provider ships with
  `manages_profiles=False` in both the plugin metadata and the launcher.
  To re-enable: run the server in accounts mode, set
  `manages_profiles=True` in `plugin.py` + `launcher.py`, restore
  `sandbox.default_profile_id` in the config, and set the feature flag.
- The server feature flag must be on: `OMNIGENT_FEATURES=sandbox_profiles`
  (the boot script `~/run-omnigent-server.sh` used to set it).
- With profiles advertised, **every managed launch requires a profile
  selection** — set `default_profile_id` or pick one per session in the UI
  (`GET /v1/sandbox-profiles` lists them).
- Revisions are content hashes of each profile's settings. Editing a
  profile invalidates sessions pinned to its old revision, which then
  report "profile changed; choose it again" rather than silently drifting.
- Custom images are delivered through a **local registry in WSL** (never a
  public package): a `registry:2` container runs under podman on port 5000
  (the boot script starts it as `msb-registry`), images are pushed with
  `podman push --tls-verify=false localhost:5000/<name>:<tag>`, and the
  Windows side pulls with `msb pull --insecure <wsl-ip>:5000/<name>:<tag>`
  (msb otherwise forces HTTPS). Profile `image:` fields reference
  `<wsl-ip>:5000/...`; the boot script refreshes that IP after a WSL
  reboot, like `server_url`. A host image must put `omnigent` on PATH and
  set `IS_SANDBOX=1` (see `.devcontainer/Dockerfile.omnigent` in the
  CLEAR-Tariff repo for a worked example).

## Networking caveat (WSL2 NAT)

The VMs run on Windows; the Omnigent server runs in WSL. Validated on this
machine (msb 0.8.4, WSL2 NAT mode):

- A guest **can** reach the WSL distro IP, but msb's default network policy
  **denies private destinations** — you must add an explicit `--net-rule`
  (via `net_rules`) allowing the WSL address or subnet.
- The Omnigent server must listen on `0.0.0.0`, not just `127.0.0.1` —
  guest traffic arrives NATed via the Windows WSL vEthernet adapter.
- The WSL NAT subnet (`172.29.x.x` here) is re-randomized on WSL restarts,
  so `server_url` may need updating after a reboot. No Windows-side changes
  are required.
- `omnigent host` (local mode) hardcodes its server child to `127.0.0.1`,
  so managed sandboxes need the server run separately:

  ```bash
  ~/run-omnigent-server.sh   # refreshes server_url with the current WSL IP,
                             # binds 0.0.0.0, keeps single-user mode
  ```

  The browser UI keeps working on `http://localhost:6767` via WSL localhost
  forwarding.
- `--net host` on msb.exe does **not** share the Windows loopback (the guest
  stays on msb's private NAT), so there is no loopback shortcut.

## End-to-end validation (this machine)

`POST /v1/sessions` with `host_type: "managed"`, `sandbox_provider:
"msb-bridge"` and a git repo as workspace: server → `msb create` (pulls the
prebaked host image) → guest boots, clones the repo, dials back to the server
through the WSL NAT → host and runner come online → session delete →
`msb stop` + `msb rm`. All verified working.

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