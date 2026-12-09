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

Verified working config (this machine, mirrored-mode WSL):

```yaml
sandbox:
  provider: msb-bridge
  server_url: http://host.microsandbox.internal:6767  # msb relays this to the host loopback
  msb-bridge:
    # msb_path: /mnt/c/Users/you/.microsandbox/bin/msb.exe  # optional; auto-resolved
    image: localhost:5000/clear-tariff-omnigent:latest     # delivered via the WSL-side registry
    network_mode: public              # msb --net profile
    net_rules:                        # raw --net-rule tokens
      - "allow@host"                  # REQUIRED: msb default policy denies
                                      # host.microsandbox.internal otherwise
    secrets:                          # protected secrets, see below
      - env: GIT_TOKEN
        hosts: [github.com, api.github.com]
    env:
      - CODEX_AUTH_JSON               # server-env name injected as-is
      - QWEN4_BASE_URL=http://host.microsandbox.internal:8642/v1  # NAME=VALUE literal
```

Optional keys: `cpus` (2), `memory_mib` (4096), `root_disk` (msb default;
`msb create --root-disk` spec, e.g. `"14G"` for the guest scratch disk),
`env` (server env var names
injected into sandboxes, or `NAME=VALUE` literals for values that differ
per side — the guest-only relay URLs above are the worked example),
`secrets` (see below), `net_default`, `idle_timeout_s` (86400), plus the
three timeout knobs.

`msb_path` resolution order: explicit config → `/mnt/c/Users/*/\.microsandbox/bin/msb.exe`
(glob, no hardcoded username) → `msb` on PATH.

## Secrets (msb protected secrets)

`secrets:` entries hand a server-env variable to msb as a **protected
secret** (`msb create --secret 'ENV[:OPTIONS]@HOST[,HOST...]'`). The guest
only ever sees a placeholder; msb substitutes the real value — read from
the host environment at start time — into requests to the listed hosts
only. Headers are substituted by default (including HTTP Basic auth);
`query` and `body` substitution is opt-in. The real value never appears
in the sandbox config, in argv, or in the guest environment.

```yaml
    secrets:
      - env: GIT_TOKEN                       # server-env var holding the value
        hosts: [github.com, api.github.com]  # substitution targets
        options: []                          # optional raw msb tokens:
                                             # no-headers, headers=[X-F,...],
                                             # query, body, passthrough=HOST
```

- The host image's git credential helper turns `GIT_TOKEN` into Basic
  auth for `git clone`/`fetch`/`push`, which msb substitutes for the
  allowed hosts — private-repo clones work without the token ever
  entering the VM.
- **WSLENV passthrough**: WSL interop does not pass the WSL environment
  to Windows processes unless the name is listed in `WSLENV`. The
  launcher extends `WSLENV` with every secret env name for its
  `msb.exe` children (preserving pre-existing entries, flags intact) —
  that is how msb receives the values to read at start time.
- Names in `secrets:` are excluded from plain `-e` injection even when
  `env:` also lists them, so the real value never rides in argv.
- Keep values that must land verbatim inside the guest (e.g.
  `CODEX_AUTH_JSON`, materialized to a file by `boot_command`) in
  `env:` — substitution rewrites requests, not files.
- An unset secret env var fails the launch with an actionable error
  before any `msb` call.

## Sandbox profiles (per-project images)

The provider manages Omnigent **sandbox profiles** — the first-class
mechanism for per-project sandbox variation. Profiles live in the config
block; each overrides base settings (`image`, `cpus`, `memory_mib`,
`root_disk`, `env`,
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
  Windows side pulls with `msb pull --force --insecure localhost:5000/<name>:<tag>`
  (msb otherwise forces HTTPS, and `msb create` has no insecure flag — the
  image must be pre-pulled so create hits the cache). Windows `localhost:5000`
  reaches the WSL registry container through mirrored-mode shared loopback.
  Profile `image:` fields reference `localhost:5000/...`. A host image must
  put `omnigent` on PATH and set `IS_SANDBOX=1` (see `.devcontainer/Dockerfile.omnigent`
  in the CLEAR-Tariff repo for a worked example).

## Networking (mirrored-mode WSL + msb host relay)

The VMs run on Windows; the Omnigent server runs in WSL. WSL runs in
**mirrored-mode networking** on this machine, so loopback is shared
between WSL and Windows in both directions:

- The server binds `127.0.0.1` only. Windows-side tools and WSL-side
  services each reach the other's loopback ports via `localhost`.
- Guests reach loopback-bound host services through msb's
  **`host.microsandbox.internal`** name (172.16.0.13): msb relays it to
  the *host's* loopback. `server_url` therefore points at
  `http://host.microsandbox.internal:6767`, and `net_rules` needs
  `allow@host` (msb's default policy denies the target otherwise).
- Services with Host-header checks (DNS-rebinding protection, e.g.
  llama-server) must allowlist the `.internal` Host header for guest
  traffic to work.
- No WSL IP refresh is needed anymore: mirrored mode has no per-boot
  NAT subnet to track, and Windows-originated traffic to the WSL LAN IP
  does not work anyway — use `localhost` (shared loopback) instead.
- `omnigent host` (local mode) hardcodes its server child to `127.0.0.1`,
  so managed sandboxes need the server run separately:

  ```bash
  ~/run-omnigent-server.sh   # binds 127.0.0.1, keeps single-user mode
  ```

  The browser UI keeps working on `http://localhost:6767`.

## End-to-end validation (this machine)

`POST /v1/sessions` with `host_type: "managed"`, `sandbox_provider:
"msb-bridge"` and a git repo as workspace: server → `msb create` (image
pre-pulled under the `localhost:5000/...` ref so create hits the cache) →
guest boots, clones the repo, dials back to the server via
`host.microsandbox.internal` → host and runner come online → session
delete → `msb stop` + `msb rm`. All verified working.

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