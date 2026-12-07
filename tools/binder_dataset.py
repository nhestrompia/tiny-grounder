"""Dataset construction and leakage fencing for the row/evidence binder.

The builder consumes only dev/pilot WebArena metadata and local run artifacts. It never decodes the
locked test split member; train eligibility is family-disjoint from every frozen evaluation task.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

from grounder_tool.server.binder_render import (
    MAX_COVERAGE_CHARS, MAX_FIELD_CHARS, MAX_FIELDS, MAX_RENDER_CHARS,
    display_value, number_value, render_input,
)
from tools.webarena import DATASET
from tools.webarena_explore128 import iter_allowed_tasks, load_dev_split

REPO = Path(__file__).resolve().parents[1]
BINDER_DIR = REPO / "runs" / "binder"
SPLIT_PATH = BINDER_DIR / "split.json"
DATASET_PATH = BINDER_DIR / "dataset.jsonl"
STATS_PATH = BINDER_DIR / "stats.json"
AUDIT_PATH = BINDER_DIR / "teacher-harvest-audit.json"
GATE_EVAL_TASKS = {
    "wa-21", "wa-22", "wa-23", "wa-24", "wa-25", "wa-26",
    "wa-146", "wa-147", "wa-148", "wa-149", "wa-150",
    "wa-279", "wa-280", "wa-281", "wa-282", "wa-386", "wa-387", "wa-388",
}
GROUP_NEGATIVE_CAP = 64

PROVENANCE_RISK_RE = re.compile(
    r"\b(?:how much|how many|total|sum|average|mean|count|most|least|latest|recent|top|bottom|highest|lowest)\b",
    re.IGNORECASE,
)


def norm_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def loose_text(value: Any) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", norm_text(value))).strip()


def stable_id(*parts: Any) -> str:
    text = json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")
            count += 1
    return count


def local_eval_task_ids(repo: Path = REPO) -> set[str]:
    script = repo / "runs" / "local-agent" / "run_webarena_dev.sh"
    text = script.read_text(encoding="utf-8")
    match = re.search(r'TASKS="\$\{TASKS:-([^}]+)\}"', text)
    if not match:
        raise ValueError(f"{script}: default TASKS value not found")
    return set(match.group(1).split())


def load_task_metadata() -> dict[str, dict[str, Any]]:
    dev, pilot = load_dev_split()
    return {f"wa-{task['task_id']}": task for task in iter_allowed_tasks(DATASET, dev | pilot)}


def response_results_schema(task: dict[str, Any]) -> dict[str, Any] | None:
    for item in task.get("eval") or []:
        if item.get("evaluator") == "AgentResponseEvaluator":
            return item.get("results_schema")
    return None


def build_split(repo: Path = REPO) -> dict[str, Any]:
    metadata = load_task_metadata()
    eval_tasks = sorted(GATE_EVAL_TASKS | local_eval_task_ids(repo))
    missing = [task_id for task_id in eval_tasks if task_id not in metadata]
    if missing:
        raise ValueError(f"evaluation tasks missing from dev/pilot metadata: {missing}")
    eval_families = sorted({str(metadata[task_id]["intent_template_id"]) for task_id in eval_tasks})
    train, heldout = {}, {}
    for task_id, task in sorted(metadata.items(), key=lambda item: int(item[0][3:])):
        family = str(task["intent_template_id"])
        row = {"family": family, "site": (task.get("sites") or [""])[0], "intent_template_id": family}
        (heldout if family in eval_families else train)[task_id] = row
    return {
        "version": 1,
        "basis": "WebArena dev+pilot metadata only; locked test split never decoded",
        "evaluation_tasks": eval_tasks,
        "evaluation_families": eval_families,
        "train_eligible_tasks": train,
        "heldout_eval_tasks": heldout,
    }


def write_split(path: Path = SPLIT_PATH) -> dict[str, Any]:
    split = build_split()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(split, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return split


def load_split(path: Path = SPLIT_PATH) -> dict[str, Any]:
    try:
        split = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"split is unreadable; fail closed: {exc}") from exc
    for key in ("evaluation_families", "train_eligible_tasks", "heldout_eval_tasks"):
        if key not in split:
            raise ValueError(f"split missing {key}; fail closed")
    return split


def check_record_leakage(record: dict[str, Any], split: dict[str, Any]) -> None:
    family = str(record.get("family") or "")
    task = str(record.get("task") or "")
    held_families = set(split["evaluation_families"])
    if record.get("source") == "synthetic":
        if family in held_families or task.startswith("wa-"):
            raise ValueError("fail closed: synthetic record uses a benchmark task/family identifier")
        fence_path = BINDER_DIR / "eval-url-fence.json"
        if fence_path.exists():
            from tools.binder_url_fence import load_fence, synthetic_row_fence_hit
            hit = synthetic_row_fence_hit(record.get("row") or {}, load_fence(fence_path))
            if hit:
                raise ValueError(f"leakage: synthetic row matches evaluation {hit}")
        return
    if record.get("source") in {"llm", "silver"} and family == "crawl":
        if task not in {"crawl-shopping", "crawl-shopping_admin"}:
            raise ValueError("fail closed: crawl record has an unknown crawl task namespace")
        if record.get("url"):
            from tools.binder_url_fence import fence_url_reason, load_fence, row_fence_hit
            fence = load_fence()
            reason = fence_url_reason(str(record["url"]), fence)
            if reason:
                raise ValueError(f"leakage: crawl URL refused by {reason}")
            area = str(record.get("area") or "").casefold()
            default_type = "order" if "order" in area else ("product" if "shop" in area or "product" in area or "search" in area or "category" in area else None)
            if row_fence_hit(record.get("row") or {}, fence, default_type):
                raise ValueError("leakage: crawl row entity id is present in evaluation tool results")
        return
    if not task.startswith("wa-"):
        raise ValueError(f"fail closed: {record.get('source')} record has no WebArena dev/pilot task id")
    if family in held_families or task in split["heldout_eval_tasks"]:
        raise ValueError(f"leakage: {task or 'unknown-task'} belongs to held-out family {family}")
    train = split["train_eligible_tasks"]
    if task and task.startswith("wa-"):
        if task not in train:
            raise ValueError(f"fail closed: {task} is not a train-eligible dev/pilot task")
        if str(train[task]["family"]) != family:
            raise ValueError(f"fail closed: {task} family {family} does not match split {train[task]['family']}")


def check_dataset_leakage(records: Iterable[dict[str, Any]], split_path: Path = SPLIT_PATH) -> None:
    split = load_split(split_path)
    for record in records:
        check_record_leakage(record, split)


def flatten_scalars(value: Any, path: str = "") -> list[dict[str, Any]]:
    if isinstance(value, dict):
        return [item for key, child in value.items() for item in flatten_scalars(child, f"{path}.{key}" if path else str(key))]
    if isinstance(value, list):
        return [item for index, child in enumerate(value) for item in flatten_scalars(child, f"{path}[{index}]")]
    if isinstance(value, (str, int, float)) and value not in ("", None):
        return [{"path": path, "value": value, "norm": loose_text(value)}]
    return []


def value_parts(value: Any) -> list[Any]:
    if isinstance(value, dict):
        parts = [value.get(key) for key in ("text", "raw", "value", "percent") if value.get(key) not in (None, "")]
        return parts or flatten_scalars(value) and [item["value"] for item in flatten_scalars(value)] or []
    return [value]


def scalar_match(answer: Any, cell: Any) -> tuple[str, float] | None:
    answer_number, cell_number = number_value(answer), number_value(cell)
    if answer_number is not None and cell_number is not None:
        return ("numeric", 0.9) if answer_number == cell_number else None
    a_exact, c_exact = norm_text(answer), norm_text(cell)
    a_loose, c_loose = loose_text(answer), loose_text(cell)
    if not a_loose or not c_loose:
        return None
    if a_exact == c_exact or a_loose == c_loose:
        return ("exact_normalized", 1.0)
    if min(len(a_loose), len(c_loose)) >= 8 and (a_loose in c_loose or c_loose in a_loose):
        return ("substring_normalized", 0.7)
    return None


def row_matches(row: dict[str, Any], answers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    matches = []
    for column, field in (row.get("fields") or {}).items():
        candidates = value_parts(field.get("text")) + value_parts(field.get("value"))
        for cell in candidates:
            for answer in answers:
                match = scalar_match(answer["value"], cell)
                if match:
                    kind, confidence = match
                    matches.append({"column": column, "answer_path": answer["path"], "kind": kind,
                                    "confidence": confidence, "key": loose_text(cell),
                                    "answer_key": loose_text(answer["value"])})
    return matches


def disambiguate_matches(rows: list[dict[str, Any]], answers: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
    by_row = {str(row.get("key")): row_matches(row, answers) for row in rows}
    key_counts = Counter(key for matches in by_row.values() for key in {match["answer_key"] for match in matches})
    positive, ambiguous = set(), set()
    for key, matches in by_row.items():
        if not matches:
            continue
        strong = [m for m in matches if key_counts[m["answer_key"]] == 1
                  and (m["kind"] == "numeric" or (len(m["answer_key"]) >= 4
                   and (m["kind"] == "exact_normalized" or len(m["key"]) >= 8)))]
        if strong:
            positive.add(key)
        else:
            ambiguous.add(key)
    return positive, ambiguous


def reconstruct_rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    headers = [str(item) for item in data.get("headers") or []]
    keys = [str(item) for item in data.get("row_keys") or []]
    rows = []
    for index, values in enumerate(data.get("rows") or []):
        if not isinstance(values, list) or len(values) != len(headers):
            continue
        fields = {header: {"text": display_value(value), "value": value, "unit": None, "state": {}}
                  for header, value in zip(headers, values)}
        rows.append({"key": keys[index] if index < len(keys) else f"row_{index}", "key_quality": "trace_row_key", "fields": fields})
    return rows


def cap_group_rows(rows: list[dict[str, Any]], positive: set[str]) -> list[dict[str, Any]]:
    positives = [row for row in rows if str(row.get("key")) in positive]
    negatives = [row for row in rows if str(row.get("key")) not in positive]
    return positives + negatives[:GROUP_NEGATIVE_CAP]


def record_for_row(base: dict[str, Any], row: dict[str, Any], include: bool, reason: str) -> dict[str, Any]:
    record = dict(base)
    record["row"] = row
    record["label"] = {"include": include, "abstain": False, "reason_code": reason}
    record["id"] = stable_id(record["source"], record["task"], record["group_id"], row.get("key"), include)
    return record


def parse_final_answer(text: str) -> list[dict[str, Any]]:
    try:
        answer = json.loads(text or "{}")
    except json.JSONDecodeError:
        return []
    return flatten_scalars(answer.get("retrieved_data"))


def load_runs(root: Path) -> dict[str, dict[str, Any]]:
    rows = read_jsonl(root / "runs.jsonl")
    return {str(row.get("run_id")): row for row in rows}


def teacher_events(log_path: Path) -> Iterable[dict[str, Any]]:
    if not log_path.exists():
        return
    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "call" and event.get("name") == "read_rows" and not event.get("is_error"):
            yield event



def payload_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    return ""


def unwrap_tool_payload(text: str) -> dict[str, Any] | None:
    for _ in range(4):
        try:
            payload = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return None
        if isinstance(payload, dict) and isinstance(payload.get("result"), str):
            text = payload["result"]
            continue
        return payload if isinstance(payload, dict) else None
    return None


def agent_read_rows_events(log_path: Path) -> Iterable[dict[str, Any]]:
    if not log_path.exists():
        return
    uses: dict[str, dict[str, Any]] = {}
    n = 0
    for event in read_jsonl(log_path):
        message = event.get("message") or {}
        for part in message.get("content") or []:
            if part.get("type") == "tool_use" and str(part.get("name") or "").endswith("read_rows"):
                uses[str(part.get("id"))] = dict(part.get("input") or {})
            elif part.get("type") == "tool_result" and str(part.get("tool_use_id")) in uses:
                payload = unwrap_tool_payload(payload_text(part.get("content")))
                if payload and payload.get("kind") == "read_rows":
                    n += 1
                    yield {"n": n, "args": uses[str(part.get("tool_use_id"))], "result": json.dumps(payload)}
        item = event.get("item") or {}
        result = item.get("result") or {}
        if (event.get("type") == "item.completed" and item.get("type") == "mcp_tool_call"
                and item.get("tool") == "read_rows" and not item.get("error")):
            payload = unwrap_tool_payload(payload_text(result.get("content")))
            if payload and payload.get("kind") == "read_rows":
                n += 1
                yield {"n": n, "args": dict(item.get("arguments") or {}), "result": json.dumps(payload)}

def collection_from_data(data: dict[str, Any]) -> dict[str, Any]:
    scope = data.get("scope") or {}
    columns = scope.get("columns") or data.get("headers") or []
    return {"label": str(scope.get("label") or scope.get("collection") or "collection"),
            "kind": str(scope.get("kind") or "table"), "columns": list(columns)}


def harvest_group(base: dict[str, Any], rows: list[dict[str, Any]], answers: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    positive, ambiguous = disambiguate_matches(rows, answers)
    selected = cap_group_rows(rows, positive)
    stats = {"positive": 0, "negative": 0, "ambiguous_dropped": len(ambiguous),
             "no_answer_rows_dropped": 0, "provenance_risk_rows_dropped": 0}
    if not answers:
        stats["no_answer_rows_dropped"] = len(rows)
        return [], stats
    if PROVENANCE_RISK_RE.search(str(base.get("goal") or "")):
        uncertain = [row for row in selected if str(row.get("key")) not in positive]
        stats["provenance_risk_rows_dropped"] = len(uncertain)
        selected = [row for row in selected if str(row.get("key")) in positive]
        if not selected:
            return [], stats
    out = []
    for row in selected:
        key = str(row.get("key"))
        if key in ambiguous:
            continue
        include = key in positive
        reason = "answer_value_overlap" if include else "read_but_not_used_in_final_answer"
        record = record_for_row(base, row, include, reason)
        if include:
            matches = row_matches(row, answers)
            record["teacher_match"] = {"columns": sorted({m["column"] for m in matches}),
                                       "kinds": sorted({m["kind"] for m in matches}),
                                       "answer_paths": sorted({m["answer_path"] for m in matches})}
        out.append(record)
        stats["positive" if include else "negative"] += 1
    return out, stats



def run_read_events(root: Path, run: dict[str, Any]) -> list[dict[str, Any]] | None:
    log = root / "logs" / str(run.get("server_log"))
    agent_log = root / "logs" / str(run.get("agent_log") or "")
    if not log.exists() and not agent_log.exists():
        return None
    agent_events = list(agent_read_rows_events(agent_log) or [])
    return agent_events or list(teacher_events(log) or [])


def harvest_read_event(event: dict[str, Any], line: dict[str, Any], task: dict[str, Any],
                       root_name: str, task_id: str, answers: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]] | None:
    try:
        data = json.loads(str(event.get("result") or "{}"))["data"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return None
    rows = reconstruct_rows(data)
    if not rows:
        return None
    base = {"source": "teacher", "family": str(line["family"]), "task": task_id,
            "goal": str(task.get("intent") or ""), "subgoal": str((event.get("args") or {}).get("subgoal") or ""),
            "output_schema": response_results_schema(task), "collection": collection_from_data(data),
            "coverage": dict(data.get("coverage") or {}),
            "group_id": f"teacher:{root_name}:{line['run']}:{event.get('n')}"}
    return harvest_group(base, rows, answers)

def harvest_teacher_roots(roots: list[Path], split: dict[str, Any], metadata: dict[str, dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    records, audit = [], {"groups": 0, "missing_logs": 0, "ambiguous_dropped": 0, "no_answer_rows_dropped": 0,
                          "provenance_risk_rows_dropped": 0, "wins": 0, "roots": {}}
    for root in roots:
        runs = load_runs(root)
        root_stats = {"wins": 0, "groups": 0, "records": 0}
        for line in read_jsonl(root / "scores.jsonl"):
            if float(line.get("score") or 0) != 1.0 or str(line.get("family")) in split["evaluation_families"]:
                continue
            run = runs.get(str(line.get("run")))
            task_id = str(line.get("task"))
            if not run or task_id not in split["train_eligible_tasks"]:
                continue
            events = run_read_events(root, run)
            if events is None:
                audit["missing_logs"] += 1
                continue
            audit["wins"] += 1
            root_stats["wins"] += 1
            task = metadata.get(task_id, {})
            answers = parse_final_answer(str(run.get("answer") or ""))
            for event in events:
                harvested = harvest_read_event(event, line, task, root.name, task_id, answers)
                if harvested is None:
                    continue
                group_records, stats = harvested
                records.extend(group_records)
                audit["groups"] += 1
                for key in ("ambiguous_dropped", "no_answer_rows_dropped", "provenance_risk_rows_dropped"):
                    audit[key] += stats[key]
                root_stats["groups"] += 1
                root_stats["records"] += len(group_records)
        audit["roots"][root.name] = root_stats
    return dedupe_teacher_records(records, audit)


def fingerprint_record(record: dict[str, Any]) -> str:
    row = record.get("row") or {}
    return stable_id(record.get("task"), record.get("family"), record.get("goal"),
                     record.get("collection", {}).get("label"), row.get("key"),
                     {key: loose_text((value or {}).get("text")) for key, value in (row.get("fields") or {}).items()})


def dedupe_teacher_records(records: list[dict[str, Any]], audit: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    by_key: dict[str, dict[str, Any]] = {}
    conflicts = set()
    for record in records:
        key = fingerprint_record(record)
        include = bool(record["label"]["include"])
        if key in by_key and bool(by_key[key]["label"]["include"]) != include:
            conflicts.add(key)
            continue
        by_key.setdefault(key, record)
    kept = [record for key, record in by_key.items() if key not in conflicts]
    audit["duplicate_records_dropped"] = len(records) - len(by_key)
    audit["conflicting_duplicate_rows_dropped"] = len(conflicts)
    return kept, audit



def validate_record(record: dict[str, Any]) -> None:
    required = {"id", "source", "family", "task", "goal", "subgoal", "collection", "row", "label", "group_id"}
    missing = sorted(required - set(record))
    if missing:
        raise ValueError(f"record missing fields {missing}")
    if record["source"] not in {"teacher", "synthetic", "llm", "silver"}:
        raise ValueError(f"bad source {record['source']!r}")
    label = record["label"]
    include = label.get("include")
    if not isinstance(label.get("abstain"), bool) or (include is not None and not isinstance(include, bool)):
        raise ValueError("label must contain include bool|null and abstain bool")
    if label["abstain"] and label["include"] is not None:
        raise ValueError("abstaining rows must have include null")
    if not label["abstain"] and label["include"] is None:
        raise ValueError("non-abstaining rows must have include true or false")
    if not isinstance(label.get("reason_code"), str) or not label["reason_code"]:
        raise ValueError("label must contain a non-empty reason_code")
    if not str(record.get("group_id") or "") or not str(record["row"].get("key") or ""):
        raise ValueError("record must contain non-empty group_id and row key")
    if not isinstance(record["collection"].get("columns"), list) or not isinstance(record["row"].get("fields"), dict):
        raise ValueError("collection columns and row fields have wrong shapes")


POSITIVE_REASON_CODES = {
    "constraint_satisfied", "aspect_affirmed", "synthetic_constraint_satisfied", "purchased_variant",
    "answer_value_overlap", "requested_product_type",
}
NEGATIVE_REASON_CODES = {
    "constraint_not_met", "product_type_mismatch", "brand_mismatch", "compatible_not_genuine",
    "accessory_not_product", "replacement_part_not_product", "bundle_not_single", "numeric_threshold_failed",
    "date_threshold_failed", "status_mismatch", "aspect_negated", "aspect_not_relevant", "duplicate_row",
    "unrelated_row", "read_but_not_used_in_final_answer", "wrong_order_item", "rating_below_threshold",
    "price_above_threshold", "product_vs_accessory", "type_extension_near_miss", "date_before_threshold",
    "size_above_threshold", "setting_name_near_miss", "wrong_settings_scope", "setting_disabled",
}
ABSTAIN_REASON_CODES = {"insufficient_evidence", "ambiguous_row", "missing_required_column", "low_confidence"}


def reason_state(record: dict[str, Any]) -> str:
    label = record["label"]
    if label.get("abstain"):
        return "abstain"
    return "include" if label.get("include") else "exclude"


def reason_consistency_error(record: dict[str, Any]) -> str | None:
    state, reason = reason_state(record), str(record["label"].get("reason_code") or "")
    if state == "include" and reason in NEGATIVE_REASON_CODES:
        return "include_with_negative_reason"
    if state == "exclude" and reason in POSITIVE_REASON_CODES | ABSTAIN_REASON_CODES:
        return "exclude_with_positive_or_abstain_reason"
    if state == "abstain" and reason in POSITIVE_REASON_CODES | NEGATIVE_REASON_CODES:
        return "abstain_with_decisive_reason"
    return None


def drop_inconsistent_labels(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    counts = Counter()
    kept = []
    for record in records:
        error = reason_consistency_error(record)
        if error:
            counts[error] += 1
            counts[record.get("source") or "unknown"] += 1
        else:
            kept.append(record)
    counts["dropped"] = len(records) - len(kept)
    return kept, dict(counts)



def crawl_fence_rejection(record: dict[str, Any], fence: dict[str, Any]) -> str | None:
    if record.get("source") not in {"llm", "silver"} or record.get("family") != "crawl" or not record.get("url"):
        return None
    from tools.binder_url_fence import fence_url_reason, row_fence_hit
    reason = fence_url_reason(str(record["url"]), fence)
    if reason:
        return f"url_{reason}"
    area = str(record.get("area") or "").casefold()
    default = "order" if "order" in area else "product" if any(x in area for x in ("shop", "product", "search", "category")) else None
    return "row_entity" if row_fence_hit(record.get("row") or {}, fence, default) else None


def drop_fenced_crawl_records(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    fence_path = BINDER_DIR / "eval-url-fence.json"
    if not fence_path.exists():
        return records, {"dropped": 0}
    from tools.binder_url_fence import load_fence
    fence = load_fence(fence_path)
    counts = Counter()
    kept = []
    for record in records:
        reason = crawl_fence_rejection(record, fence)
        if reason:
            counts[reason] += 1
            counts["dropped"] += 1
        else:
            kept.append(record)
    return kept, dict(counts)

def validate_records(records: Iterable[dict[str, Any]]) -> None:
    ids = set()
    for record in records:
        validate_record(record)
        if record["id"] in ids:
            raise ValueError(f"duplicate record id {record['id']}")
        ids.add(record["id"])
        rendered = render_input(record)
        if not rendered or len(rendered) > MAX_RENDER_CHARS:
            raise ValueError(f"bad rendered input length for {record['id']}")


def approx_token_count(text: str) -> int:
    return len(re.findall(r"\w+|[^\w\s]", text, flags=re.UNICODE))


def dataset_stats(records: list[dict[str, Any]]) -> dict[str, Any]:
    lengths = [approx_token_count(render_input(record)) for record in records]
    by_source = defaultdict(Counter)
    by_family = defaultdict(Counter)
    near = Counter()
    for record in records:
        include = record["label"]["include"]
        label = "abstain" if record["label"]["abstain"] else ("include" if include else "exclude")
        by_source[record["source"]][label] += 1
        by_family[str(record.get("family") or "none")][label] += 1
        if record.get("near_miss_type"):
            near[str(record["near_miss_type"])] += 1
    ordered = sorted(lengths)
    percentile = lambda q: ordered[min(len(ordered) - 1, int(q * (len(ordered) - 1)))] if ordered else 0
    return {
        "records": len(records), "groups": len({r["group_id"] for r in records}),
        "by_source": {k: dict(v) for k, v in sorted(by_source.items())},
        "by_family": {k: dict(v) for k, v in sorted(by_family.items())},
        "near_miss_types": dict(near),
        "approx_tokens": {"min": ordered[0] if ordered else 0, "p50": percentile(0.5), "p90": percentile(0.9),
                           "p99": percentile(0.99), "max": ordered[-1] if ordered else 0},
    }


def combine_dataset(split_path: Path = SPLIT_PATH, *, synth_count: int = 1200, seed: int = 20261207,
                    synth_v2_groups: int = 0, include_silver: bool = False) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    split = load_split(split_path)
    metadata = load_task_metadata()
    roots = [REPO / "runs" / "webarena" / name for name in ("teacher", "teacher-r6", "compare", "compare-r7")]
    teacher, audit = harvest_teacher_roots(roots, split, metadata)
    from tools.binder_synth import generate_synthetic_records
    synthetic = generate_synthetic_records(count=synth_count, seed=seed)
    if synth_v2_groups:
        from tools.binder_synth import generate_catalog_v2_records
        synthetic.extend(generate_catalog_v2_records(groups=synth_v2_groups, seed=seed))
    llm_path = BINDER_DIR / "llm-records.jsonl"
    llm_records = read_jsonl(llm_path) if llm_path.exists() else []
    llm_v2_path = BINDER_DIR / "llm-records-v2.jsonl"
    if llm_v2_path.exists():
        llm_records.extend(read_jsonl(llm_v2_path))
    silver_path = BINDER_DIR / "silver-records.jsonl"
    silver_records = read_jsonl(silver_path) if include_silver and silver_path.exists() else []
    records, fence_drops = drop_fenced_crawl_records(teacher + synthetic + llm_records + silver_records)
    records, consistency = drop_inconsistent_labels(records)
    validate_records(records)
    check_dataset_leakage(records, split_path)
    stats = dataset_stats(records)
    stats["teacher_audit"] = audit
    stats["label_consistency"] = consistency
    stats["crawl_fence_drops"] = fence_drops
    return records, stats


def command_split(_args: argparse.Namespace) -> int:
    split = write_split()
    print(json.dumps({"out": str(SPLIT_PATH), "train_tasks": len(split["train_eligible_tasks"]),
                      "heldout_tasks": len(split["heldout_eval_tasks"]), "heldout_families": split["evaluation_families"]}, indent=2))
    return 0


def command_build(args: argparse.Namespace) -> int:
    if not SPLIT_PATH.exists():
        write_split()
    records, stats = combine_dataset(SPLIT_PATH, synth_count=args.synth_count, seed=args.seed,
                                     synth_v2_groups=args.synth_v2_groups, include_silver=bool(args.silver))
    out_path = Path(args.out)
    write_jsonl(out_path, records)
    audit = stats.pop("teacher_audit")
    stats_path = Path(args.stats)
    stats_path.write_text(json.dumps(stats, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    AUDIT_PATH.write_text(json.dumps(audit, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"dataset": str(out_path), "records": len(records), "stats": str(stats_path)}, indent=2))
    return 0


def command_check(args: argparse.Namespace) -> int:
    records = read_jsonl(Path(args.dataset))
    validate_records(records)
    check_dataset_leakage(records, Path(args.split))
    print(json.dumps({"ok": True, "records": len(records)}))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    split_parser = sub.add_parser("split")
    split_parser.set_defaults(func=command_split)
    build_parser = sub.add_parser("build")
    build_parser.add_argument("--synth-count", type=int, default=1200, help="minimum synthetic rows; groups are never truncated")
    build_parser.add_argument("--seed", type=int, default=20261207)
    build_parser.add_argument("--synth-v2-groups", type=int, default=0)
    build_parser.add_argument("--silver", action="store_true", help="include experimental weak real-row labels")
    build_parser.add_argument("--out", default=str(DATASET_PATH))
    build_parser.add_argument("--stats", default=str(STATS_PATH))
    build_parser.set_defaults(func=command_build)
    check_parser = sub.add_parser("check")
    check_parser.add_argument("--dataset", default=str(DATASET_PATH))
    check_parser.add_argument("--split", default=str(SPLIT_PATH))
    check_parser.set_defaults(func=command_check)
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
