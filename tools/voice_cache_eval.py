"""Split and re-plan prompt timing on the local E4B server, old vs shared-prefix re-plan prompts (voice-v4).

    planner/.venv/bin/python tools/voice_cache_eval.py [--config planner/configs/voice-v1.toml] [--rounds 2]

With --slots (a server with 3 slots, planner/configs/voice-v4.toml), a third variant gives the split and the
re-plan a server slot each. Each round runs, per request, the split and then one re-plan of its first step (as a session does after a step that
does not settle), first with the voice-v3 re-plan prompt (its own system prompt) and then with the shared prefix
(the split's system + few-shot). Prints prompt tokens, cached tokens (llama-server's timings.cache_n), prefill and
decode ms. The requests are generic, written for this tool (no benchmark text).
"""
from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "planner" / "src"))

from grounder_planner.assistant import split as sp  # noqa: E402
from grounder_planner.cli import build_provider  # noqa: E402
from grounder_planner.config import load_config  # noqa: E402

REQUESTS = [("macos", "open the grocery list in notes and add oat milk"),
            ("windows", "show me the weather in porto"),
            ("macos", "rename the holiday photos folder on my desktop to trip 2025"),
            ("windows", "find hiking boots on an online shop"),
            ("macos", "set a timer for seven minutes"),
            ("windows", "open the settings page for night light")]


def old_recovery(platform, request, done, failed, reason, front, labels):
    msgs = [{"role": "system", "content": sp.RECOVERY}]
    for turn, reply in sp.RECOVERY_SHOTS:
        msgs += [{"role": "user", "content": sp.recovery_turn(**turn)}, {"role": "assistant", "content": sp.dumps(reply)}]
    return msgs + [{"role": "user", "content": sp.recovery_turn(platform, request, done, failed, reason, front, labels)}]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "planner" / "configs" / "voice-v4.toml"))
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--slots", action="store_true", help="also the slotted variant (a server started with -np 3)")
    args = ap.parse_args()
    provider = build_provider(load_config(args.config), "")
    rows: dict[tuple[str, str], list] = {}
    variants = [("v3 re-plan prompt", old_recovery, None), ("v4 shared prefix", sp.recovery_messages, None)]
    if args.slots:
        variants.append(("v4 prefix + slots", sp.recovery_messages, (0, 1)))
    for variant, build, slots in variants:
        for _ in range(args.rounds):
            for platform, request in REQUESTS:
                for i, (kind, msgs) in enumerate((("split", sp.messages(request, platform)),
                                   ("replan", build(platform, request, [], {"type": "open", "args": {"app": "Notes"}},
                                                    "not_found: nothing here matches it", "Finder", ["Recents", "Desktop", "Search"])))):
                    kw = {"slot": slots[i]} if slots else {"slot": 0}
                    u = provider.chat(msgs, [], thinking=False, grammar=sp.GRAMMAR, **kw).usage
                    rows.setdefault((variant, kind), []).append((u.prompt_tokens, u.cached_tokens, u.prefill_ms, u.decode_ms))
    print(f"{'variant':20s} {'call':7s} {'n':>3s} {'prompt tok':>10s} {'cached tok':>10s} {'prefill ms med/p90':>20s} {'decode ms med':>14s}")
    for (variant, kind), xs in rows.items():
        pre = sorted(x[2] for x in xs)
        print(f"{variant:20s} {kind:7s} {len(xs):3d} {statistics.median(x[0] for x in xs):10.0f} {statistics.median(x[1] for x in xs):10.0f} "
              f"{statistics.median(pre):9.0f} / {pre[int(0.9 * (len(pre) - 1))]:7.0f} {statistics.median(x[3] for x in xs):14.0f}")


if __name__ == "__main__":
    main()
