"""Offline comparison of control pickers on recorded voice-v0 pick cases (no VM).

    .venv/bin/python -m tools.pick_compare CASES.json [--server http://127.0.0.1:8091] [--dist DIR]

CASES.json: [{"request", "step", "want", "labels": [...], "gold": "<label>" | "none"}]. Pickers:
  e2b        the E2B pick as voice-v0 does it (json_schema enum of the labels + "none"), same prompt
  lexical    tiny-grounder's deployed desktop ranking (exact + BM25), top-1 when it matched anything
  <ranker>   a tiny-grounder ranker spec (model:<dir>, blend:<dir>:<alpha>) on the same labels, top-1 only when its
             score beats the ranker's own no-match probability
  <ranker>+e2b  that ranker's top-3, E2B choosing among only those 3 (or "none")
Each picker is scored on the query = the request phrase. Correct = the gold label (or "none" when gold is none);
ask = picked "none" while gold is a label; wrong = picked a label that is not gold.
"""
from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

from grounder.records import validate_element
from grounder_tool.rankers import make_ranker

PROMPT = ("Request: {request}\nStep: {step} {want!r}\nControls on screen:\n{listing}\n"
          'Which control is the same thing the step names? A broader section that might contain it is not it. '
          'Reply {{"pick": "<label>"}}, or {{"pick": "none"}} if no control here is that thing.')


_PROVIDER = None


def e2b(server: str, case: dict, labels: list[str]) -> str:
    """The pick through the planner's own provider (the same chat template and json_schema path voice-v0 uses)."""
    global _PROVIDER
    from grounder_planner.cli import build_provider
    from grounder_planner.config import load_config
    from grounder_planner.skills.registry import response_format
    if _PROVIDER is None:
        _PROVIDER = build_provider(load_config("planner/configs/voice-v0.toml"), server)
    schema = {"type": "object", "properties": {"pick": {"type": "string", "enum": labels + ["none"]}},
              "required": ["pick"], "additionalProperties": False}
    turn = _PROVIDER.chat([{"role": "system", "content": "You match a step of a request to one on-screen control."},
                           {"role": "user", "content": PROMPT.format(listing="\n".join(f"- {x}" for x in labels), **case)}],
                          [], thinking=False, response_format=response_format(schema))
    return json.loads(turn.content).get("pick", "none")


def elements(labels: list[str]):
    return [validate_element({"id": i, "role": "button", "text": t, "source": "ax"}) for i, t in enumerate(labels)]


def ranked(ranker, query: str, labels: list[str]):
    r = ranker.rank(query, elements(labels))
    return [(labels[i], s) for i, s in zip(r.ids, r.scores)], getattr(r, "null_prob", None)


def score(rows: list[tuple[str, str]]) -> dict:
    n = len(rows)
    right = sum(p == g for p, g in rows)
    ask = sum(p == "none" and g != "none" for p, g in rows)
    wrong = sum(p != "none" and p != g for p, g in rows)
    return {"n": n, "correct": right, "ask": ask, "wrong": wrong}


def main(argv: list[str]) -> int:
    cases = json.loads(Path(argv[0]).read_text())
    server = argv[argv.index("--server") + 1] if "--server" in argv else "http://127.0.0.1:8091"
    specs = [a for a in argv[1:] if a.startswith(("model:", "blend:"))]
    picks: dict[str, list] = {"e2b": [], "lexical": []}
    lexical = make_ranker("exact")
    rankers = {s: make_ranker(s) for s in specs}
    for s in specs:
        picks[s], picks[s + "+e2b"] = [], []
    per_case = []
    for c in cases:
        labels, gold = c["labels"], c["gold"]
        row = {"want": c["want"], "gold": gold}
        p = e2b(server, c, labels)
        picks["e2b"].append((p, gold)); row["e2b"] = p
        lx, _ = ranked(lexical, c["request"], labels)
        p = lx[0][0] if lx and lx[0][1] > 0 else "none"
        picks["lexical"].append((p, gold)); row["lexical"] = p
        for s, rk in rankers.items():
            top, null = ranked(rk, c["request"], labels)
            p = top[0][0] if top and (null is None or top[0][1] > null) else "none"
            picks[s].append((p, gold)); row[s] = f"{p} ({top[0][1]:.2f} vs null {null:.2f})" if top and null is not None else p
            three = [t for t, _ in top[:3]]
            p3 = e2b(server, c, three) if three else "none"
            picks[s + "+e2b"].append((p3, gold)); row[s + "+e2b"] = p3
        per_case.append(row)
    for r in per_case:
        print(json.dumps(r, ensure_ascii=False))
    print()
    print("| picker | cases | correct | ask (none, gold was a label) | wrong |")
    print("|---|---|---|---|---|")
    for k, rows in picks.items():
        s = score(rows)
        print(f"| {k} | {s['n']} | {s['correct']} | {s['ask']} | {s['wrong']} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
