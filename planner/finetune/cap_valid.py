"""Subsample a native valid set to at most N examples per family, stratified by target tool (round-robin over tools,
seeded), so one long family cannot dominate the offline score. Train is not touched. Also prints the macro score
(mean over families) of offline_eval_native result files on the capped set.

  python planner/finetune/cap_valid.py cap --data valid.jsonl --out valid-cap25.jsonl [--cap 25 --seed 17]
  python planner/finetune/cap_valid.py macro --data valid.jsonl RESULT.json...   (results scored on that data)
  python planner/finetune/cap_valid.py promote --data valid.jsonl --stock STOCK.json CANDIDATE.json...
     promotion rule: macro exact > stock, done recall >= stock, no family loses more than 2 exact matches
"""
from __future__ import annotations

import argparse
import collections
import json
import random
from pathlib import Path


def cap(rows: list[dict], n: int, seed: int) -> list[dict]:
    rng = random.Random(seed)
    by_fam: dict[str, dict[str, list[dict]]] = collections.defaultdict(lambda: collections.defaultdict(list))
    for r in rows:
        by_fam[r["family"]][r["tool"]].append(r)
    out = []
    for fam in sorted(by_fam):
        pools = {t: rng.sample(v, len(v)) for t, v in sorted(by_fam[fam].items())}
        picked: list[dict] = []
        while len(picked) < n and any(pools.values()):
            for t in sorted(pools):
                if pools[t] and len(picked) < n:
                    picked.append(pools[t].pop())
        out += picked
    return out


def macro(rows: list[dict], per: list[dict]) -> dict[str, float]:
    fams: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for r, p in zip(rows, per, strict=True):
        f = fams[r["family"]]
        f["n"] += 1
        for k in ("call", "tool", "refs", "exact"):
            f[k] += p[k] in (True, "True")
    return {k: round(sum(f[k] / f["n"] for f in fams.values()) / len(fams), 3) for k in ("call", "tool", "refs", "exact")}


def ok(p: dict, k: str) -> bool:
    return p[k] in (True, "True")


def recall(rows: list[dict], per: list[dict], tool: str) -> tuple[int, int]:
    hits = [ok(p, "tool") for r, p in zip(rows, per) if r["tool"] == tool]
    return sum(hits), len(hits)


def promote(rows: list[dict], stock: list[dict], cand: list[dict]) -> dict:
    fam_s, fam_c = collections.Counter(), collections.Counter()
    for r, s, c in zip(rows, stock, cand, strict=True):
        fam_s[r["family"]] += ok(s, "exact")
        fam_c[r["family"]] += ok(c, "exact")
    regress = {f: fam_c[f] - fam_s[f] for f in fam_s if fam_c[f] - fam_s[f] < -2}
    ms, mc = macro(rows, stock), macro(rows, cand)
    ds, dc = recall(rows, stock, "done"), recall(rows, cand, "done")
    checks = {"macro_exact": mc["exact"] > ms["exact"], "done_recall": dc[0] >= ds[0], "no_family_regress_gt2": not regress}
    return {"macro": mc, "stock_macro": ms, "done_recall": dc, "stock_done_recall": ds, "find_recall": recall(rows, cand, "find"),
            "stock_find_recall": recall(rows, stock, "find"), "family_regressions": regress, "checks": checks, "promote": all(checks.values())}


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("cap")
    c.add_argument("--data", required=True)
    c.add_argument("--out", required=True)
    c.add_argument("--cap", type=int, default=25)
    c.add_argument("--seed", type=int, default=17)
    m = sub.add_parser("macro")
    m.add_argument("--data", required=True)
    m.add_argument("results", nargs="+")
    pr = sub.add_parser("promote")
    pr.add_argument("--data", required=True)
    pr.add_argument("--stock", required=True)
    pr.add_argument("results", nargs="+")
    a = ap.parse_args()
    rows = [json.loads(line) for line in Path(a.data).open(encoding="utf-8")]
    if a.cmd == "cap":
        out = cap(rows, a.cap, a.seed)
        Path(a.out).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in out), encoding="utf-8")
        print(json.dumps({"in": len(rows), "out": len(out), "families": len({r["family"] for r in out}),
                          "by_tool": dict(collections.Counter(r["tool"] for r in out).most_common())}))
    elif a.cmd == "promote":
        stock = json.load(open(a.stock))["per"]
        for res in a.results:
            print(res, json.dumps(promote(rows, stock, json.load(open(res))["per"])))
    else:
        for res in a.results:
            print(res, json.dumps(macro(rows, json.load(open(res))["per"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
