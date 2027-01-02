"""The test VMs' locks (tools/vm_mcp.py's /tmp/tg-*.lock), seen from the engine. Development only: the product's
local target never takes or reads one. A VM target holds its lock for one request (turn commit to done, stop or
error), so other sessions' VM runs get their turn between requests."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

# the per-VM locks of tools/vm_mcp.py (development only: the product's local target never takes one)
VM_LOCKS = {"mac-vm": Path("/tmp/tg-macvm.lock"), "win-vm": Path("/tmp/tg-winvm.lock")}


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        # os.kill(pid, 0) is not a liveness probe on Windows: an unknown pid raises WinError 87 rather than
        # ProcessLookupError (and an existing one is a termination API, not a query). Ask the process table instead.
        if pid > 0xFFFFFFFF:
            return False
        import psutil

        try:
            return psutil.pid_exists(pid)
        except (OverflowError, ValueError):
            return False
        except OSError:
            return True  # exists but not ours to query
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OverflowError:
        return False
    return True


def vm_lock_holder(target: str) -> str | None:
    """Who holds the VM lock for ``target`` ("t3/voice-model-size"), or None when it is free. A lock whose owner pid
    is dead counts as free (vm_mcp reclaims it); a lock without a pid (older writers) counts as held."""
    lock = VM_LOCKS.get(target)
    if lock is None or not lock.exists():
        return None
    try:
        text = (lock / "owner").read_text(encoding="utf-8").strip()
    except OSError:
        return "another session"  # being written or removed
    m = re.search(r"\bpid=(\d+)\s*$", text)
    if m and not _alive(int(m.group(1))):
        return None
    label = re.sub(r"\s+\d{4}-\d\d-\d\d\b.*$", "", text).strip()
    return label or "another session"


class VMBusy(Exception):
    """The VM lock stayed with another session for the whole wait."""
