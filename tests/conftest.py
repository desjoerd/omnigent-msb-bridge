from __future__ import annotations

import json
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

FAKE_MSB_SRC = Path(__file__).parent / "fake_msb.py"


@dataclass
class FakeMsb:
    path: str
    state_file: Path
    log_file: Path

    def recorded(self) -> list[list[str]]:
        if not self.log_file.exists():
            return []
        return [json.loads(line) for line in self.log_file.read_text().splitlines() if line]

    def state(self) -> dict:
        return json.loads(self.state_file.read_text())


@pytest.fixture
def fake_msb(tmp_path: Path) -> FakeMsb:
    shim = tmp_path / "msb"
    shim.write_text(f"#!{sys.executable}\n" + FAKE_MSB_SRC.read_text())
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    state_file = tmp_path / "state.json"
    log_file = tmp_path / "calls.jsonl"
    os.environ["FAKE_MSB_STATE"] = str(state_file)
    os.environ["FAKE_MSB_LOG"] = str(log_file)
    return FakeMsb(path=str(shim), state_file=state_file, log_file=log_file)