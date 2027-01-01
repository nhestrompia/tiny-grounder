"""The engine daemon on a benchmark VM, end to end (opt-in): a fake app client, clip audio, the VM as the target.

    VOICE_ENGINE_LIVE=mac-vm  planner/.venv/bin/python -m pytest planner/tests/test_engine_live.py
    VOICE_ENGINE_LIVE=win-vm  ...

Needs the VM environment (MACVM_* / WINVM_*), the repo's .venv (tools/vm_mcp.py) and a local E4B (the shared server
on 8091 is reused when healthy). Never targets this computer (the check passes --no-local).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

TARGET = os.environ.get("VOICE_ENGINE_LIVE", "")
REPO = Path(__file__).resolve().parents[2]
REQUESTS = {"mac-vm": "could you please open the calculator application for me",
            "win-vm": "what's the weather in Lisbon"}

pytestmark = pytest.mark.skipif(TARGET not in REQUESTS or sys.platform != "darwin",
                                reason="set VOICE_ENGINE_LIVE=mac-vm|win-vm (macOS host with the VMs)")


def test_full_session_on_the_vm():
    proc = subprocess.run([sys.executable, str(REPO / "tools" / "voice_engine_check.py"), "--target", TARGET,
                           "--say", REQUESTS[TARGET], "--want-verified"], capture_output=True, text=True, timeout=1500)
    line = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else "{}"
    out = json.loads(line)
    assert out.get("checks") and all(out["checks"].values()), (out.get("checks"), proc.stderr[-2000:])
    assert out["daemon_exit"] == 0 and out["verified"] is True
