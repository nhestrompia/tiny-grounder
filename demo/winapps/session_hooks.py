"""Harness side of a Windows multi-turn session: the per-turn checker, run in the VM.

``grounder-planner converse`` calls it as a plain command, so the planner never imports the bench and never sees
a checker result:

    python -m demo.winapps.session_hooks check <session id> <turn index> <answer JSON>
"""
from __future__ import annotations

import json
import sys

from demo.winapps.vm import VMConfig, run_helper


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) >= 3 and args[0] == "check":
        answer = args[3] if len(args) > 3 else ""
        out = run_helper(VMConfig.from_env_or_args(), "check-turn", args[1], answer, timeout=60, turn=int(args[2]))
    else:
        out = {"ok": False, "passed": False, "message": "usage: check <session> <turn> <answer>"}
    out.pop("stderr", None)
    out.pop("stdout", None)
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
