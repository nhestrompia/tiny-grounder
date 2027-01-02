"""tools/vm_mcp.py: a VM lock whose holder died (SIGKILL: no release ran) is reclaimed; a live or pid-less one is not."""
from __future__ import annotations

import os
import subprocess
import sys

from tools import vm_mcp


def test_dead_holders_lock_is_reclaimed_live_and_old_ones_are_not(tmp_path, monkeypatch):
    lock = tmp_path / "tg-winvm.lock"
    monkeypatch.setattr(vm_mcp, "LOCKS", {"win": lock})
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    lock.mkdir()
    (lock / "owner").write_text(f"t3/voice-v0 voice 2027-01-01 18:29:26 pid={dead.pid}\n")
    got = vm_mcp.take_lock("win", "test", wait_seconds=1)
    assert got == lock and (lock / "owner").read_text().endswith(f"pid={os.getpid()}\n")
    assert not vm_mcp.reclaim_if_dead(lock)  # held by this live process
    (lock / "owner").write_text("t3/voice-v0 voice 2027-01-01 18:29:26\n")  # an older writer: no pid
    assert not vm_mcp.reclaim_if_dead(lock) and lock.exists()
    vm_mcp.release(lock)
    assert not lock.exists()
