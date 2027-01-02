"""Freeze the planner data split, write the exclusion ledger and summarize the training pool (Step 0/4).

    uv run python -m tools.trajectory_inventory --out runs/planner-data/inventory
    uv run python -m tools.planner_data_freeze --write-split    # once; afterwards the split file is frozen
    uv run python -m tools.planner_data_freeze                  # ledger + pool summary against the frozen split

Split rule: every family that holds a held-out benchmark task (WebArena TEST, Windows Agent Arena, macOSWorld,
invoice demo) is ``held_out``. The rest are ranked inside each stratum (platform x whether the family has a usable
run) by ``sha256(salt + ":" + family_id)``; the first ``ceil(20%)`` go to ``confirmation``, the next ``ceil(15%)``
to ``validation`` and the remainder to ``dev``. The committed file ``configs/planner-splits.json`` lists family ids
and task-id hashes only.

Ledger: every inventory record (distinct runs and the duplicates and transcript-less records the inventory
dropped) gets a primary reason and the list of all reasons that apply. A record is ``usable_dev`` only when none
applies. Output goes to ``runs/planner-data/freeze/`` (not committed).
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import math
import re
import subprocess
from pathlib import Path
from typing import Any, Iterable

from tools.split_guard import Guard
from tools.task_families import (
    Family,
    attach_inventory_tasks,
    build_families,
    default_roots,
    fallback_spec,
    family_index,
    load_specs,
    norm_scope,
    read_rows,
    usable,
)

REPO = Path(__file__).resolve().parents[1]
SPLIT_PATH = REPO / "configs/planner-splits.json"
SALT = "tiny-grounder-planner-split-2026-12-25"
FRACTIONS = {"confirmation": 0.20, "validation": 0.15}
MIN_CONFIRMATION = 0.15  # of all families on a platform, held-out families included

# docs/data-licenses.md: sources cleared for training (train or validation rows with permissive terms) and
# sources it marks evaluation only. Anything else on the open web is unclear. WebArena is cleared per site
# (data-licenses.md, "WebArena"): only the admin site (Magento's own sample catalogue) may reach training.
TRAIN_OK_HOSTS = (
    "rust-lang.org", "go.dev", "golang.org", "postgresql.org", "kubernetes.io", "djangoproject.com",
    "sphinx-doc.org", "pandas.pydata.org", "palletsprojects.com", "numpy.org", "scipy.org", "matplotlib.org",
    "duckdb.org", "docs.rs", "getbootstrap.com", "digital.gov", "census.gov", "usgs.gov", "nasa.gov", "gov.uk",
    "codemirror.net", "mermaid.live", "htmx.org", "weather.gov", "docs.astro.build",
)
EVAL_ONLY_HOSTS = ("wikipedia.org", "developer.mozilla.org", "github.com", "data.gov", "openstreetmap.org")
WEBARENA_TRAIN_OK_SITES = frozenset({"shopping_admin"})
WEBARENA_EVAL_ONLY_SITES = frozenset({"shopping", "reddit", "gitlab", "map", "wikipedia"})
OLD_SURFACE_TOOLS = {"click", "type", "go_back", "observe", "query", "surfaces", "wait_for"}
CURRENT_TOOLS = {"act", "context", "done", "find", "ocr", "open", "read_rows", "run", "screenshot", "snapshot"}


# Rights values. Only PROMOTABLE_RIGHTS may reach a promoted or shipped model; ``research_only`` data (a permissive
# licence with a research-purpose statement, or third-party page text) may be used in offline experiments only.
RIGHTS_VALUES = ("ours", "train_ok", "research_only", "eval_only", "unclear")
PROMOTABLE_RIGHTS = frozenset({"ours", "train_ok"})
EXPERIMENT_RIGHTS = PROMOTABLE_RIGHTS | {"research_only"}
# Public datasets converted for planner training (tools/public_grounding_convert.py; docs/data-licenses.md).
PUBLIC_DATASET_RIGHTS = {
    "mind2web": "research_only",  # CC-BY-4.0, but "released solely for research purposes"; page text is the sites'
    "screen2ax": "train_ok",  # Apache-2.0
    "deskforge": "train_ok",  # MIT
}


def promotable(rights: str | None) -> bool:
    """Whether data with these rights may train a promoted or shipped model (missing rights count as unclear)."""
    return (rights or "unclear") in PROMOTABLE_RIGHTS


def promotion_problems(rows: Iterable[dict[str, Any]]) -> dict[str, int]:
    """Rows that bar promotion of a model trained on them, counted by rights value. Native rows without a
    ``rights`` field count by their source: native-v1 holds only ours/train_ok pool rows (the builder's filter)."""
    bad: collections.Counter = collections.Counter()
    for row in rows:
        rights = row.get("rights")
        if rights is None and not str(row.get("source") or "").startswith("public:"):
            continue
        if not promotable(rights):
            bad[rights or "unclear"] += 1
    return dict(bad)


def rights_of(platform: str, scope: str) -> str:
    """``ours`` | ``train_ok`` | ``eval_only`` | ``unclear``, per docs/data-licenses.md."""
    if platform in {"mac", "windows"}:
        return "ours"  # seeded scratch state in our VMs; app UI labels stay their owners' (fixture rule)
    host = (scope or "").casefold()
    if host in {"fixture", ""} or host.startswith("localhost"):
        return "ours" if host else "unclear"
    if host.startswith("webarena:"):
        return webarena_rights(host.removeprefix("webarena:"))
    if any(host == h or host.endswith("." + h) for h in TRAIN_OK_HOSTS):
        return "train_ok"
    if any(host == h or host.endswith("." + h) for h in EVAL_ONLY_HOSTS):
        return "eval_only"
    return "unclear"


def webarena_rights(sites: str) -> str:
    """A multi-site task (``shopping+reddit``) is only as clear as its least-cleared site."""
    names = {s for s in sites.split("+") if s}
    if not names:
        return "unclear"
    if names & WEBARENA_EVAL_ONLY_SITES:
        return "eval_only"
    if names <= WEBARENA_TRAIN_OK_SITES:
        return "train_ok"
    return "unclear"


# ---------------------------------------------------------------- split


def family_rank(family_id: str, salt: str = SALT) -> str:
    return hashlib.sha256(f"{salt}:{family_id}".encode()).hexdigest()


def assign_splits(
    families: list[Family], has_usable: dict[str, bool], salt: str = SALT, fractions: dict[str, float] = FRACTIONS
) -> dict[str, str]:
    out: dict[str, str] = {}
    strata: dict[tuple[str, bool], list[Family]] = collections.defaultdict(list)
    for fam in families:
        if fam.held_out:
            out[fam.family_id] = "held_out"
        else:
            strata[(fam.platform, bool(has_usable.get(fam.family_id)))].append(fam)
    for members in strata.values():
        ranked = sorted(members, key=lambda f: family_rank(f.family_id, salt))
        n = len(ranked)
        n_conf = math.ceil(fractions["confirmation"] * n)
        n_val = math.ceil(fractions["validation"] * n) if n - n_conf > 1 else 0
        for i, fam in enumerate(ranked):
            out[fam.family_id] = "confirmation" if i < n_conf else "validation" if i < n_conf + n_val else "dev"
    # Confirmation must hold at least MIN_CONFIRMATION of *all* families on each platform, held-out ones included;
    # top up from the lowest-ranked dev families of that platform.
    for platform in sorted({f.platform for f in families}):
        mine = [f for f in families if f.platform == platform]
        need = math.ceil(MIN_CONFIRMATION * len(mine)) - sum(out[f.family_id] == "confirmation" for f in mine)
        dev = sorted((f for f in mine if out[f.family_id] == "dev"), key=lambda f: family_rank(f.family_id, salt))
        for fam in dev[: max(need, 0)]:
            out[fam.family_id] = "confirmation"
    return out


def append_split(family_id: str, salt: str = SALT, fractions: dict[str, float] = FRACTIONS) -> str:
    """Split of a family registered after the freeze: its rank hash read as a uniform number in [0, 1). The first
    ``fractions["confirmation"]`` of that range is confirmation, the next ``fractions["validation"]`` validation,
    the rest dev. Frozen families keep their assignment; this only places families the freeze never saw."""
    u = int(family_rank(family_id, salt)[:13], 16) / 16 ** 13
    if u < fractions["confirmation"]:
        return "confirmation"
    if u < fractions["confirmation"] + fractions["validation"]:
        return "validation"
    return "dev"


def append_new_families(families: list[Family], split_doc: dict[str, Any], note: str = "") -> list[dict[str, Any]]:
    """Register families the frozen split does not know (append only; existing entries are never edited).

    A family with any member already listed under a frozen family is not new: its unlisted members would need that
    family's split, so it is reported and skipped rather than edited. Returns the appended entries."""
    known = {h: fid for fid, f in split_doc["families"].items() for h in f["task_hashes"]}
    added = []
    for fam in sorted(families, key=lambda f: f.family_id):
        if fam.family_id in split_doc["families"]:
            continue
        hits = {known[h] for h in fam.task_hashes if h in known}
        if hits:
            added.append({"family_id": fam.family_id, "skipped": f"members already in {sorted(hits)}"})
            continue
        split = "held_out" if fam.held_out else append_split(fam.family_id)
        entry = {"platform": fam.platform, "split": split, **({"benchmark": fam.held_out} if fam.held_out else {}),
                 "task_hashes": fam.task_hashes}
        split_doc["families"][fam.family_id] = entry
        added.append({"family_id": fam.family_id, "split": split})
    registered = [a for a in added if "split" in a]
    if registered:
        split_doc.setdefault("appended", []).append({
            "date": dt.date.today().isoformat(),
            "rule": "sha256(salt:family_id)[:13] as a fraction of 16**13: < 0.20 confirmation, < 0.35 validation, "
                    "else dev; held_out if any task is from a held-out benchmark",
            "source": note,
            "families": [a["family_id"] for a in registered],
        })
    return added


def split_counts(split_doc: dict[str, Any]) -> dict[str, dict[str, int]]:
    counts: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for fam in split_doc["families"].values():
        counts[fam["platform"]][fam["split"]] += 1
    return {p: dict(sorted(c.items())) for p, c in sorted(counts.items())}


def git_commit() -> str:
    try:
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True, check=True)
        dirty = subprocess.run(["git", "status", "--porcelain", "--", "tools"], cwd=REPO, capture_output=True, text=True)
        return sha.stdout.strip() + ("-dirty" if dirty.stdout.strip() else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def file_sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def split_document(
    families: list[Family], splits: dict[str, str], manifest: dict[str, Any], inventory_sha: str
) -> dict[str, Any]:
    counts: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for fam in families:
        counts[fam.platform][splits[fam.family_id]] += 1
    return {
        "schema": 1,
        "frozen": dt.date.today().isoformat(),
        "salt": SALT,
        "rule": "held_out if any task is from a held-out benchmark; else rank by sha256(salt:family_id) within "
        "platform x has-usable-run strata: first ceil(20%) confirmation, next ceil(15%) validation, rest dev; "
        "then lowest-ranked dev families move to confirmation until it holds >= 15% of all families per platform",
        "fractions": FRACTIONS,
        "held_out_benchmarks": ["webarena-test", "waa", "macosworld", "invoice-demo"],
        "inventory_version": manifest.get("inventory_version"),
        "inventory_runs_sha256": inventory_sha,
        "tool_commit": git_commit(),
        "task_hash": "sha256('<platform>:<task_id>')[:16]",
        "counts": {p: dict(sorted(c.items())) for p, c in sorted(counts.items())},
        "families": {
            fam.family_id: {
                "platform": fam.platform,
                "split": splits[fam.family_id],
                **({"benchmark": fam.held_out} if fam.held_out else {}),
                "task_hashes": fam.task_hashes,
            }
            for fam in families
        },
    }


# ---------------------------------------------------------------- transcripts


def _json(text: Any) -> Any:
    if not isinstance(text, str):
        return text
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
    if isinstance(content, dict):
        return _result_text(content.get("content"))
    return ""


def _is_error(text: str) -> bool:
    data = _json(text.strip()) if text.strip().startswith("{") else None
    return isinstance(data, dict) and bool(data.get("error"))


URL_RE = re.compile(r'"url\\?"\s*:\s*\\?"(https?://[^"\\]+)')


def transcript_features(path: str) -> dict[str, Any]:
    """Tool surface and behaviour of one agent transcript (Claude stream-json or Codex exec JSONL)."""
    offered: set[str] = set()
    calls: list[tuple[str, Any]] = []
    errors: list[int] = []
    user_texts = 0
    urls: set[str] = set()
    pending: dict[str, int] = {}
    planner_ends: list[str] = []
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return {"readable": False}
    for line in lines:
        event = _json(line)
        if not isinstance(event, dict):
            continue
        if event.get("type") == "system" and event.get("subtype") == "init":
            offered |= {t.split("__")[-1] for t in event.get("tools") or [] if str(t).startswith("mcp__")}
        elif event.get("type") == "assistant":
            for item in (event.get("message") or {}).get("content") or []:
                if isinstance(item, dict) and item.get("type") == "tool_use" and str(item.get("name", "")).startswith("mcp__"):
                    pending[item.get("id", "")] = len(calls)
                    calls.append((item["name"].split("__")[-1], item.get("input")))
        elif event.get("type") == "user":
            content = (event.get("message") or {}).get("content")
            if isinstance(content, str):
                user_texts += 1
                continue
            for item in content or []:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "tool_result":
                    text = _result_text(item.get("content"))
                    urls |= set(URL_RE.findall(text))
                    if item.get("is_error") or _is_error(text):
                        errors.append(pending.get(item.get("tool_use_id", ""), len(calls)))
                elif item.get("type") == "text":
                    user_texts += 1
        elif event.get("type") == "mcp_ready" and isinstance(event.get("tools"), (dict, list)):
            offered |= {str(t) for t in event["tools"]}  # planner trace (grounder-planner session/compact runs)
        elif event.get("type") == "call" and "name" in event and "turn" in event:
            calls.append((str(event["name"]), event.get("args")))
            if event.get("ok") is False:
                errors.append(len(calls) - 1)
        elif event.get("type") == "turn_end" and event.get("outcome") in ("asked", "blocked"):
            planner_ends.append("ask" if event["outcome"] == "asked" else "blocked")
        elif event.get("type") == "item.completed" and (event.get("item") or {}).get("type") == "mcp_tool_call":
            item = event["item"]
            calls.append((str(item.get("tool", "")), item.get("arguments")))
            text = _result_text(item.get("result") or {})
            urls |= set(URL_RE.findall(text))
            if item.get("error") or _is_error(text):
                errors.append(len(calls) - 1)
    used = {name for name, _ in calls}
    done_kinds = []
    for name, args in calls:
        if name != "done":
            continue
        args = args if isinstance(args, dict) else {}
        if "__unparsedToolInput" in args:
            args = _json((args["__unparsedToolInput"] or {}).get("raw")) or {}
        result = args.get("result")
        if isinstance(result, dict):
            done_kinds += [k for k in ("answered", "completed", "blocked", "not_found") if k in result]
            answered = result.get("answered")
            if isinstance(answered, dict) and str(answered.get("status", "")).endswith("_ERROR"):
                done_kinds.append("not_found")
            if isinstance(result.get("blocked"), str) and "?" in result["blocked"]:
                done_kinds.append("ask")
        elif "answer" in args:
            done_kinds.append("answered")
    done_kinds += planner_ends
    surface = offered or used
    if not surface:
        version = "unknown"
    elif surface & OLD_SURFACE_TOOLS and not surface & {"act", "read_rows"}:
        version = "outdated"
    elif surface & {"act", "read_rows"}:
        version = "current"
    else:
        version = "unknown"
    return {
        "readable": True,
        "surface": version,
        "calls": len(calls),
        "errors": len(errors),
        "recovered": bool(errors) and max(errors) < len(calls) - 1,
        "uses_find": "find" in used,
        "uses_read_rows": "read_rows" in used,
        "snapshots": sum(1 for n, _ in calls if n == "snapshot"),
        "distinct_urls": len(urls),
        "done_kinds": sorted(set(done_kinds)),
        "extra_user_turns": max(0, user_texts - 1),
    }


# ---------------------------------------------------------------- ledger


def ledger_reasons(
    row: dict[str, Any],
    fam: Family | None,
    split: str,
    features: dict[str, Any] | None,
    guard_problems: list[str],
) -> list[str]:
    reasons = []
    if row.get("reason") in {"duplicate_transcript", "no_transcript"}:
        reasons.append("duplicate" if row["reason"] == "duplicate_transcript" else "no_transcript")
    if split == "held_out":
        reasons.append("held_out")
    if not row.get("tiny_grounder", is_tiny_stub(row)):
        reasons.append("not_tiny_grounder")
    if row.get("valid") is False:
        reasons.append("invalid")
    if not row.get("success"):
        reasons.append("failed")
    if row.get("held_out") and split != "held_out":
        reasons.append("held_out_tool_benchmark_run")
    if split in {"validation", "confirmation"}:
        reasons.append(f"split_{split}")
    if features is not None:
        if not features.get("readable"):
            reasons.append("no_transcript")
        elif features["surface"] == "unknown":
            reasons.append("unknown_tool_version")
        elif features["surface"] == "outdated":
            reasons.append("outdated_tool_surface")
    if guard_problems:
        reasons.append("leakage_guard")
    rights = rights_of(fam.platform, fam.scope) if fam else "unclear"
    if rights == "unclear":
        reasons.append("data_rights_unclear")
    elif rights == "eval_only":
        reasons.append("data_rights_eval_only")
    elif rights == "research_only":
        reasons.append("data_rights_research_only")
    return list(dict.fromkeys(reasons))


def is_tiny_stub(row: dict[str, Any]) -> bool:
    from tools.trajectory_inventory import is_tiny

    return is_tiny(str(row.get("tool", "")), str(row.get("suite", "")))


def freeze(
    inventory_dir: Path, out_dir: Path, split_path: Path, write_split: bool, append_new: str = ""
) -> dict[str, Any]:
    roots = default_roots()
    specs, sources = load_specs(roots)
    rows = read_rows(inventory_dir / "runs.jsonl")
    dropped = read_rows(inventory_dir / "dropped.jsonl") if (inventory_dir / "dropped.jsonl").is_file() else []
    manifest = json.loads((inventory_dir / "manifest.json").read_text(encoding="utf-8"))
    families = attach_inventory_tasks(build_families(specs), rows + dropped)
    index = family_index(families)
    has_usable = collections.Counter()
    for row in rows:
        fam = index.get((row["platform"], row["task_id"]))
        if fam and usable(row):
            has_usable[fam.family_id] += 1
    if write_split:
        if split_path.exists():
            raise SystemExit(f"{split_path} exists; the split is frozen. Delete it deliberately to refreeze.")
        doc = split_document(families, assign_splits(families, has_usable), manifest, file_sha(inventory_dir / "runs.jsonl"))
        split_path.parent.mkdir(parents=True, exist_ok=True)
        split_path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    split_doc = json.loads(split_path.read_text(encoding="utf-8"))
    if append_new:
        added = append_new_families(families, split_doc, append_new)
        if any("split" in a for a in added):
            split_path.write_text(json.dumps(split_doc, indent=1) + "\n", encoding="utf-8")
        for item in added:
            print(f"append: {item}")
    hash_split = {h: (fid, f["split"]) for fid, f in split_doc["families"].items() for h in f["task_hashes"]}
    by_id = {f.family_id: f for f in families}
    known = {s.key for s in specs}
    extra = [fallback_spec(r["platform"], r["task_id"]) for r in rows + dropped if (r["platform"], r["task_id"]) not in known]
    guard = Guard(split_doc, list({s.key: s for s in specs + extra}.values()), rows)

    from tools.task_families import task_hash

    out_dir.mkdir(parents=True, exist_ok=True)
    primary = collections.Counter()
    anyreason = collections.Counter()
    primary_by_platform: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    pool: list[dict[str, Any]] = []
    pending_rights: list[dict[str, Any]] = []
    rights_flags: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    with (out_dir / "ledger.jsonl").open("w", encoding="utf-8") as ledger:
        for row in rows + dropped:
            fid, split = hash_split.get(task_hash(row["platform"], row["task_id"]), (None, "unassigned"))
            fam = by_id.get(fid) if fid else None
            features = None
            problems: list[str] = []
            if "sha256" in row and row["tiny_grounder"] and row["success"] and row["valid"]:
                features = transcript_features(row["agent_log"])
            if "sha256" in row and split == "dev":
                # Families already separate dev from the rest; the guard is the backstop for near duplicates and
                # same-site same-answer collisions that family building did not join.
                problems = guard.check({"platform": row["platform"], "task_id": row["task_id"],
                                        "scope": fam.scope if fam else "", "answer": row.get("answer", "")})
            reasons = ledger_reasons(row, fam, split, features, problems)
            if fam:
                rights_flags[rights_of(fam.platform, fam.scope)][fam.scope or "?"] += 1
            head = reasons[0] if reasons else "usable_dev"
            primary[head] += 1
            primary_by_platform[row["platform"]][head] += 1
            anyreason.update(reasons or ["usable_dev"])
            entry = {
                "sha256": row.get("sha256", ""),
                "root": row.get("root"),
                "suite": row.get("suite"),
                "platform": row["platform"],
                "task_id": row["task_id"],
                "family_id": fid,
                "split": split,
                "reason": head,
                "reasons": reasons,
                "guard": problems,
            }
            ledger.write(json.dumps(entry, ensure_ascii=False) + "\n")
            rest = [r for r in reasons if not r.startswith("data_rights")]
            if not rest and features is not None:
                item = {**entry, "agent": row.get("agent"), "features": features,
                        "rights": rights_of(fam.platform, fam.scope) if fam else "unclear"}
                (pool if not reasons else pending_rights).append(item)
    with (out_dir / "pool.jsonl").open("w", encoding="utf-8") as fh:
        for item in pool + pending_rights:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    summary = {
        "inventory_version": manifest.get("inventory_version"),
        "records": len(rows) + len(dropped),
        "distinct_runs": len(rows),
        "spec_sources": sources,
        "split_counts": split_counts(split_doc),
        "ledger_primary": dict(primary.most_common()),
        "ledger_primary_by_platform": {p: dict(c.most_common()) for p, c in sorted(primary_by_platform.items())},
        "ledger_any": dict(anyreason.most_common()),
        "rights_by_scope": {k: dict(v.most_common()) for k, v in rights_flags.items()},
        "pool_clear": pool_summary(pool, by_id),
        "pool_pending_rights": pool_summary(pending_rights, by_id),
        "dev_family_gaps": family_gaps(families, split_doc, pool + pending_rights),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return summary


def pool_summary(items: list[dict[str, Any]], by_id: dict[str, Family]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for platform in sorted({i["platform"] for i in items}):
        mine = [i for i in items if i["platform"] == platform]
        fams = collections.Counter(i["family_id"] for i in mine)
        f = [i["features"] for i in mine]
        out[platform] = {
            "runs": len(mine),
            "families": len(fams),
            "tasks": len({i["task_id"] for i in mine}),
            "largest_family_share": round(max(fams.values()) / len(mine), 3) if mine else 0,
            "with_tool_error_recovery": sum(x["recovered"] for x in f),
            "with_tool_error": sum(x["errors"] > 0 for x in f),
            "ask": sum("ask" in x["done_kinds"] for x in f),
            "abstain": sum(bool({"blocked", "not_found"} & set(x["done_kinds"])) for x in f),
            "changed_goal": sum(x["extra_user_turns"] > 0 for x in f),
            "uses_find": sum(x["uses_find"] for x in f),
            "uses_read_rows": sum(x["uses_read_rows"] for x in f),
            "multi_page_3plus_urls": sum(x["distinct_urls"] >= 3 for x in f),
            "by_agent": dict(collections.Counter(i["agent"] for i in mine).most_common()),
            "by_rights": dict(collections.Counter(i["rights"] for i in mine).most_common()),
        }
    return out


def family_gaps(families: list[Family], split_doc: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
    dev = {fid for fid, f in split_doc["families"].items() if f["split"] == "dev"}
    with_data = collections.Counter(i["family_id"] for i in items)
    out = {}
    for platform in ("web", "mac", "windows"):
        fams = [f for f in families if f.platform == platform and f.family_id in dev]
        covered = [f for f in fams if with_data[f.family_id]]
        out[platform] = {
            "dev_families": len(fams),
            "dev_families_with_pool_runs": len(covered),
            "dev_scopes_with_pool_runs": len({norm_scope(f.scope) for f in covered}),
        }
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--inventory", type=Path, default=REPO / "runs/planner-data/inventory")
    parser.add_argument("--out", type=Path, default=REPO / "runs/planner-data/freeze")
    parser.add_argument("--split", type=Path, default=SPLIT_PATH)
    parser.add_argument("--write-split", action="store_true", help="create the frozen split file (refuses to overwrite)")
    parser.add_argument("--append-new", default="", metavar="SOURCE",
                        help="register families the frozen split does not list (append only), noting SOURCE")
    parser.add_argument("--check-promotable", type=Path, default=None, metavar="TRAIN_JSONL",
                        help="exit 1 if any row of this training file has rights that bar promotion (research_only, ...)")
    args = parser.parse_args(argv)
    if args.check_promotable is not None:
        with args.check_promotable.open(encoding="utf-8") as fh:
            bad = promotion_problems(json.loads(line) for line in fh if line.strip())
        print(json.dumps({"promotable": not bad, "blocking_rows": bad}))
        return 1 if bad else 0
    summary = freeze(args.inventory, args.out, args.split, args.write_split, args.append_new)
    print(json.dumps({k: summary[k] for k in ("split_counts", "ledger_primary", "pool_clear", "pool_pending_rights")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
