"""Harness side of a multi-turn session: the per-turn checker and the activate_app hook, both run in the VM.

The session runner (``grounder-planner converse``) calls these as plain commands, so the planner never imports
the bench and never sees a checker result:

    python -m demo.macapps.session_hooks check <session id> <turn index> <answer>
    python -m demo.macapps.session_hooks activate_app <app>
"""
from __future__ import annotations

import json
import shlex
import sys

from demo.macapps.vm import VMConfig, remote_json


def remote_op(operation: str, target: str, *extra: str) -> list[str]:
    line = 'cd "$HOME/bench-macapps" && "$HOME/tg/.venv/bin/python" remote.py ' + " ".join(
        shlex.quote(part) for part in (operation, target, *extra))
    return ["sh", "-c", line]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(json.dumps({"ok": False, "message": "usage: check <session> <turn> <answer> | activate_app <app>"}))
        return 2
    vm = VMConfig.from_env_or_args()
    if args[0] == "check" and len(args) >= 3:
        answer = args[3] if len(args) > 3 else ""
        out = remote_json(vm, remote_op("check-turn", args[1], "--turn", args[2], "--answer", answer), timeout=60)
    elif args[0] == "activate_app" and len(args) >= 2:
        out = remote_json(vm, remote_op("activate", args[1]), timeout=30)
    else:
        out = {"ok": False, "message": f"unknown hook {args[0]!r}"}
    out.pop("stderr", None)
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
