#!/usr/bin/env python3
"""Fake ``msb`` CLI shim for unit tests — simulates the subset of the
microsandbox CLI (v0.8.4 surface) that the msb-bridge launcher uses.

Environment:
  FAKE_MSB_STATE  JSON file tracking sandboxes (name -> {image, status, args})
  FAKE_MSB_LOG    JSONL file recording every invocation's argv
  FAKE_MSB_CREATE_FAIL  when set, ``create`` exits 1 (simulates pull failure)
"""

import json
import os
import re
import sys


def _state_path() -> str:
    return os.environ["FAKE_MSB_STATE"]


def _load() -> dict:
    try:
        with open(_state_path()) as fh:
            return json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"sandboxes": {}}


def _save(state: dict) -> None:
    with open(_state_path(), "w") as fh:
        json.dump(state, fh)


def main(argv: list[str]) -> int:
    log_path = os.environ.get("FAKE_MSB_LOG")
    if log_path:
        with open(log_path, "a") as fh:
            fh.write(json.dumps(argv) + "\n")

    if argv[:1] == ["--version"]:
        print("msb 0.8.4-fake")
        return 0

    state = _load()
    cmd, rest = (argv[0], argv[1:]) if argv else (None, [])

    if cmd == "create":
        if os.environ.get("FAKE_MSB_CREATE_FAIL"):
            print("error: failed to pull image", file=sys.stderr)
            return 1
        name = None
        for i, arg in enumerate(rest):
            if arg in ("-n", "--name") and i + 1 < len(rest):
                name = rest[i + 1]
        if name is None:
            print("error: sandbox name required", file=sys.stderr)
            return 1
        if name in state["sandboxes"]:
            print(f"error: sandbox '{name}' already exists", file=sys.stderr)
            return 1
        state["sandboxes"][name] = {
            "image": rest[0] if rest and not rest[0].startswith("-") else None,
            "status": "Running",
            "args": rest,
            "wslenv": os.environ.get("WSLENV", ""),
        }
        _save(state)
        print(name)
        return 0

    if cmd == "exec":
        # Real msb accepts flags (e.g. -d) before the sandbox name.
        while rest and rest[0].startswith("-"):
            rest = rest[1:]
        if not rest:
            print("error: sandbox name required", file=sys.stderr)
            return 1
        name, rest = rest[0], rest[1:]
        box = state["sandboxes"].get(name)
        if box is None:
            print(f"error: sandbox '{name}' not found", file=sys.stderr)
            return 1
        if box["status"] != "Running":
            print(f"error: sandbox '{name}' is not running", file=sys.stderr)
            return 1
        # Find the guest command after `--`
        guest_cmd = rest[rest.index("--") + 1 :] if "--" in rest else rest
        joined = " ".join(guest_cmd)
        # Simulate stderr via `>&2` / `2>&1` and `exit N` codes in the
        # guest command
        if ">&2" in joined or "2>&1" in joined:
            print("simulated stderr output", file=sys.stderr)
        match = re.search(r"\bexit\s+(\d+)\b", joined)
        if match:
            return int(match.group(1))
        print(f"fake-exec:{joined}")
        return 0

    if cmd == "stop":
        name = rest[0] if rest else None
        box = state["sandboxes"].get(name)
        if box is None:
            print(f"error: sandbox '{name}' not found", file=sys.stderr)
            return 1
        box["status"] = "Stopped"
        _save(state)
        return 0

    if cmd == "rm":
        name = rest[0] if rest else None
        box = state["sandboxes"].get(name)
        if box is None:
            print(f"error: sandbox '{name}' not found", file=sys.stderr)
            return 1
        if box["status"] == "Running":
            print(
                f"error: sandbox still running: cannot remove sandbox '{name}': still running",
                file=sys.stderr,
            )
            return 1
        del state["sandboxes"][name]
        _save(state)
        return 0

    if cmd == "status":
        if "--format" in rest:
            name = rest[0]
            box = state["sandboxes"].get(name)
            if box is None:
                print(f"error: sandbox '{name}' not found", file=sys.stderr)
                return 1
            print(json.dumps({"name": name, "status": box["status"], "image": box["image"]}))
            return 0
        print(json.dumps([{"name": n, **b} for n, b in state["sandboxes"].items()]))
        return 0

    if cmd == "start":
        name = rest[0] if rest else None
        box = state["sandboxes"].get(name)
        if box is None:
            print(f"error: sandbox '{name}' not found", file=sys.stderr)
            return 1
        box["status"] = "Running"
        # Record the WSLENV seen by `start` so tests can assert the
        # secret passthrough the launcher extends for the wake.
        box["start_wslenv"] = os.environ.get("WSLENV", "")
        _save(state)
        return 0

    if cmd == "touch":
        for name in rest:
            if name not in state["sandboxes"]:
                print(f"error: sandbox '{name}' not found", file=sys.stderr)
                return 1
        return 0

    if cmd == "ping":
        for name in rest:
            if name not in state["sandboxes"]:
                print(f"error: sandbox '{name}' not found", file=sys.stderr)
                return 1
            if state["sandboxes"][name]["status"] != "Running":
                print(f"error: sandbox '{name}' is not running", file=sys.stderr)
                return 1
        return 0

    if cmd == "logs":
        name = rest[0] if rest else None
        if name not in state["sandboxes"]:
            print(f"error: sandbox '{name}' not found", file=sys.stderr)
            return 1
        print(f"fake log line 1 for {name}")
        print("fake log line 2")
        return 0

    if cmd == "cp":
        # `cp <local> <sandbox>:<remote>` — record the copy target only.
        if len(rest) != 2:
            print("error: cp requires source and destination", file=sys.stderr)
            return 1
        dst = rest[1]
        name = dst.split(":", 1)[0] if ":" in dst else None
        if name not in state["sandboxes"]:
            print(f"error: sandbox '{name}' not found", file=sys.stderr)
            return 1
        state["sandboxes"][name].setdefault("files", []).append(dst)
        _save(state)
        return 0

    print(f"error: unknown command '{cmd}'", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))