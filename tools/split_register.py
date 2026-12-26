"""Register new task families in the frozen split, append only.

``configs/planner-splits.json`` was frozen once (``tools.planner_data_freeze --write-split``) and its existing
assignments never change. Tasks added later are unassigned until registered here. For every family that has task
ids the split does not know yet:

* a family already in the split (same family id, or sharing a task hash) keeps its split and gains the new hashes;
* a new family from a held-out benchmark becomes ``held_out``;
* any other new family is placed by its own hash, the frozen rule's ranking key read as a fraction:
  ``u = int(sha256(salt:family_id)[:8], 16) / 2**32``; ``u < 0.20`` confirmation, ``u < 0.35`` validation, else
  dev. A family's split therefore does not depend on which other families are registered with it or in what order.

    uv run python -m tools.split_register --platform windows            # dry run: what would be added
    uv run python -m tools.split_register --platform windows --write    # append to configs/planner-splits.json
"""
from __future__ import annotations

import argparse
import collections
import datetime
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from tools.task_families import Family, build_families, default_roots, load_specs

REPO = Path(__file__).resolve().parents[1]
SPLIT_PATH = REPO / "configs/planner-splits.json"
SALT = "tiny-grounder-planner-split-2026-12-25"
FRACTIONS = {"confirmation": 0.20, "validation": 0.15}
APPEND_RULE = ("append only: a family already in the split keeps its split; a new family is held_out if from a "
               "held-out benchmark, else u = int(sha256(salt:family_id)[:8], 16) / 2**32 places it: u < 0.20 "
               "confirmation, u < 0.35 validation, else dev")


def hash_fraction(family_id: str, salt: str = SALT) -> float:
    return int(hashlib.sha256(f"{salt}:{family_id}".encode()).hexdigest()[:8], 16) / 2**32


def new_family_split(family_id: str, salt: str = SALT) -> str:
    u = hash_fraction(family_id, salt)
    conf = FRACTIONS["confirmation"]
    return "confirmation" if u < conf else "validation" if u < conf + FRACTIONS["validation"] else "dev"


def register(doc: dict[str, Any], families: list[Family], platform: str = "") -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return (new document, changes). Existing entries are never reassigned or removed."""
    out = json.loads(json.dumps(doc))
    entries: dict[str, Any] = out["families"]
    owner = {h: fid for fid, entry in entries.items() for h in entry["task_hashes"]}
    salt = str(out.get("salt", SALT))
    changes = []
    for fam in families:
        if platform and fam.platform != platform:
            continue
        missing = [h for h in fam.task_hashes if h not in owner]
        if not missing:
            continue
        known = [owner[h] for h in fam.task_hashes if h in owner]
        target = fam.family_id if fam.family_id in entries else (known[0] if known else "")
        if target:
            entries[target]["task_hashes"] = sorted(set(entries[target]["task_hashes"]) | set(missing))
            changes.append({"family_id": target, "split": entries[target]["split"], "added_hashes": len(missing), "new": False})
        else:
            split = "held_out" if fam.held_out else new_family_split(fam.family_id, salt)
            entries[fam.family_id] = {"platform": fam.platform, "split": split,
                                      **({"benchmark": fam.held_out} if fam.held_out else {}),
                                      "task_hashes": sorted(missing)}
            changes.append({"family_id": fam.family_id, "split": split, "added_hashes": len(missing), "new": True,
                            "u": round(hash_fraction(fam.family_id, salt), 4)})
        for h in missing:
            owner[h] = target or fam.family_id
    if changes:
        out["families"] = dict(sorted(entries.items()))
        counts: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
        for entry in out["families"].values():
            counts[entry["platform"]][entry["split"]] += 1
        out["counts"] = {p: dict(sorted(c.items())) for p, c in sorted(counts.items())}
        fresh = sorted(c["family_id"] for c in changes if c["new"])
        if fresh:
            out.setdefault("appended", []).append({"date": datetime.date.today().isoformat(), "rule": APPEND_RULE,
                                                   "source": "tools/split_register.py", "families": fresh})
    return out, changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--split", type=Path, default=SPLIT_PATH)
    parser.add_argument("--platform", default="", help="register only this platform's families (web, mac, windows)")
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    doc = json.loads(args.split.read_text(encoding="utf-8"))
    # the same spec roots the freeze reads: held-out task files (WAA, macOSWorld) living in other checkouts can join
    # a new family into a held-out one, and registering without them would file it as a fresh dev family
    specs, _ = load_specs(default_roots())
    new_doc, changes = register(doc, build_families(specs), args.platform)
    for row in changes:
        print(json.dumps(row))
    if args.write and changes:
        args.split.write_text(json.dumps(new_doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"appended {len(changes)} families to {args.split}", file=sys.stderr)
    elif not changes:
        print("nothing to register", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
