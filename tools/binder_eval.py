"""Scripted held-out extraction, offline evaluation, and live checks for binder v1."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urljoin

from grounder_tool.server.binder import BINDER_ROW_BATCH, BindingRequest, BindingResult, GoalContext
from grounder_tool.server.binder_render import render_input, render_value
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.model_binder import ModelBinder
from grounder_tool.server.safety import SafetyPolicy
from grounder_tool.server.web import WebAdapter
from tools.binder_dataset import load_split, read_jsonl, response_results_schema, stable_id
from tools.build_gate2_labels import CATALOG_QUERIES, DERIVATION as DERIVATION_PATH, ORDER_TARGETS, OUT as LABELS_PATH, first_product_url, load_tasks
from tools.check_gate2_live import activate_reviews
from tools.webarena import resolve

REPO = Path(__file__).resolve().parents[1]
BINDER_DIR = REPO / "runs" / "binder"
CAPTURES_PATH = BINDER_DIR / "eval-captures.json"
EVAL_RECORDS_PATH = BINDER_DIR / "eval-records.jsonl"
RESULTS_PATH = BINDER_DIR / "eval-results.json"
LIVE_PATH = BINDER_DIR / "model-live-check.json"
STATE = REPO / "data" / "webarena" / "state-shopping.json"
SHOP = "http://localhost:7770/"
REVIEW_TASKS = {"wa-21", "wa-22", "wa-23", "wa-24", "wa-25", "wa-26", "wa-387", "wa-388"}
CATALOG_TASKS = set(CATALOG_QUERIES)
ORDER_TASKS = set(ORDER_TARGETS)
RATING_TASKS = {"wa-386"}
FAMILY_NAMES = {"catalog": CATALOG_TASKS, "reviews": REVIEW_TASKS, "order variants": ORDER_TASKS, "rating": RATING_TASKS}


def topic(task_id: str) -> str:
    for name, tasks in FAMILY_NAMES.items():
        if task_id in tasks:
            return name
    return "other"


def subgoal_for(task_id: str) -> str:
    if task_id in REVIEW_TASKS:
        return "select reviewer rows matching the requested aspect or rating constraint"
    if task_id in ORDER_TASKS:
        return "select the purchased item row requested by the task"
    if task_id in RATING_TASKS:
        return "select the product row requested by the rating task"
    return "select rows matching the requested product constraints"


class CaptureBinder:
    def __init__(self) -> None:
        self.requests: list[BindingRequest] = []
        self.enabled = False

    def bind(self, request: BindingRequest) -> BindingResult:
        if self.enabled:
            self.requests.append(request)
        return BindingResult(True, reason_code="capture_only")


def capture_plan(task_id: str, tasks: dict[str, dict[str, Any]], derivation: dict[str, Any]) -> dict[str, Any]:
    if task_id in CATALOG_TASKS:
        query = str(derivation[task_id]["query"])
        url = urljoin(SHOP, "catalogsearch/result/?q=" + quote_plus(query) + "&product_list_limit=36")
        return {"url": url, "collection": "Products", "columns": ["title", "price"], "scope": "traverse", "reviews": False}
    if task_id in RATING_TASKS:
        query = "Ugreen lightning to 3.5mm cable"
        url = urljoin(SHOP, "catalogsearch/result/?q=" + quote_plus(query) + "&product_list_limit=36")
        return {"url": url, "collection": "Products", "columns": ["title", "rating"], "scope": "visible", "reviews": False}
    if task_id in ORDER_TASKS:
        path = str(derivation[task_id]["order_path"])
        return {"url": urljoin(SHOP, path), "collection": "Items Ordered", "columns": None, "scope": "visible", "reviews": False}
    if task_id in {"wa-387", "wa-388"}:
        url = str(derivation[task_id].get("review_source") or first_product_url("eyzutak phone case", "eyzutak"))
    else:
        url = resolve(str(tasks[task_id]["start_urls"][0]))
    return {"url": url, "collection": "Customer Reviews", "columns": None, "scope": "traverse", "reviews": True}


def make_core(task: dict[str, Any], binder: Any, subgoal: str) -> GrounderCore:
    schema = response_results_schema(task)
    context = GoalContext(goal=str(task.get("intent") or ""), output_schema=schema)
    adapter = WebAdapter(headless=True, storage_state=str(STATE), settle_ms=75, safety_policy=SafetyPolicy(rules=()))
    return GrounderCore(adapter, binder=binder, session_context=context)


def merge_capture(task_id: str, task: dict[str, Any], plan: dict[str, Any], capture: CaptureBinder) -> dict[str, Any]:
    if not capture.requests:
        raise RuntimeError(f"{task_id}: binder capture was empty")
    first = capture.requests[0]
    rows = [row for request in capture.requests for row in request.rows]
    return {
        "task": task_id, "goal": first.goal, "subgoal": first.subgoal, "output_schema": first.output_schema,
        "collection": first.collection, "coverage": first.coverage, "rows": rows,
        "plan": {key: value for key, value in plan.items() if key != "reviews"},
        "topic": topic(task_id), "batch_count": len(capture.requests),
    }


def extract_task(task_id: str, tasks: dict[str, dict[str, Any]], derivation: dict[str, Any]) -> dict[str, Any]:
    task, plan = tasks[task_id], capture_plan(task_id, tasks, derivation)
    capture = CaptureBinder()
    core = make_core(task, capture, subgoal_for(task_id))
    try:
        opened = core.open(plan["url"])
        if "error" in opened:
            raise RuntimeError(f"{task_id} open failed: {opened['error']}")
        if plan["reviews"]:
            activate_reviews(core)
        out = core.read_rows(plan["collection"], columns=plan["columns"], scope=plan["scope"],
                             subgoal=subgoal_for(task_id), population_time_budget_seconds=2.0, detail="full")
        if "error" in out:
            raise RuntimeError(f"{task_id} read_rows failed: {out['error']}")
        return merge_capture(task_id, task, plan, capture)
    finally:
        core.close()


def extract_captures(out: Path = CAPTURES_PATH) -> dict[str, Any]:
    tasks, labels = load_tasks(), json.loads(LABELS_PATH.read_text(encoding="utf-8"))
    derivation = json.loads(DERIVATION_PATH.read_text(encoding="utf-8"))
    task_ids = [tid for tid in labels["tasks"] if tid != "wa-147"]
    captures = {}
    for task_id in task_ids:
        captures[task_id] = extract_task(task_id, tasks, derivation)
        print(json.dumps({"captured": task_id, "rows": len(captures[task_id]["rows"])}), flush=True)
    payload = {"version": 1, "captures": captures}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return payload


def oracle_collection_spec(task_spec: dict[str, Any]) -> dict[str, Any] | None:
    return next((item for item in task_spec.get("collections") or [] if item.get("rows") is not None), None)


def eval_label(row_key: str, spec: dict[str, Any]) -> dict[str, Any]:
    positive = spec.get("rows") or {}
    if row_key in positive:
        return {"include": True, "abstain": False, "reason_code": str(positive[row_key].get("reason_code") or "oracle_include")}
    default = spec.get("default_exclude") or {}
    return {"include": False, "abstain": False, "reason_code": str(default.get("reason_code") or "oracle_exclude")}


def records_from_capture(capture: dict[str, Any], task_spec: dict[str, Any], family: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    spec = oracle_collection_spec(task_spec)
    if spec is None:
        return [], {"missing_oracle_collection": True}
    rows, positive_keys = capture["rows"], set((spec.get("rows") or {}).keys())
    records = []
    for row in rows:
        record = {key: capture[key] for key in ("task", "goal", "subgoal", "output_schema", "collection", "coverage")}
        record.update({
            "id": stable_id("oracle-eval", capture["task"], row.get("key")), "source": "oracle_eval",
            "family": family, "row": row, "label": eval_label(str(row.get("key")), spec),
            "group_id": f"eval:{capture['task']}", "topic": capture["topic"],
        })
        records.append(record)
    extracted_keys = {str(row.get("key")) for row in rows}
    audit = {"rows": len(rows), "oracle_positive_rows": len(positive_keys),
             "oracle_positives_present": len(positive_keys & extracted_keys),
             "oracle_positives_missing_from_extraction": sorted(positive_keys - extracted_keys)}
    return records, audit


def build_eval_records(captures: dict[str, Any], labels: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    tasks = load_tasks()
    records, audit = [], {}
    for task_id, capture in captures.items():
        family = str(tasks[task_id].get("intent_template_id") or "unknown")
        rows, task_audit = records_from_capture(capture, labels["tasks"][task_id], family)
        records.extend(rows)
        audit[task_id] = {**task_audit, "topic": capture["topic"], "family": family}
    return records, audit


def verify_eval_fence(records: list[dict[str, Any]], train_path: Path) -> dict[str, Any]:
    split = load_split()
    eval_tasks = {str(row["task"]) for row in records}
    eval_families = {str(row["family"]) for row in records}
    if not eval_tasks <= set(split["heldout_eval_tasks"]):
        raise ValueError("evaluation records contain a task outside the frozen held-out set")
    if not eval_families <= set(split["evaluation_families"]):
        raise ValueError("evaluation records contain a family outside the frozen evaluation families")
    train = read_jsonl(train_path)
    train_tasks = {str(row.get("task")) for row in train}
    overlap_tasks = eval_tasks & train_tasks
    train_keys = {str((row.get("row") or {}).get("key")) for row in train}
    eval_keys = {str((row.get("row") or {}).get("key")) for row in records}
    overlap_keys = train_keys & eval_keys
    if overlap_tasks or overlap_keys:
        raise ValueError(f"evaluation leakage overlap: tasks={sorted(overlap_tasks)} row_keys={len(overlap_keys)}")
    return {"zero_task_overlap": True, "zero_row_key_overlap": True, "evaluation_tasks": sorted(eval_tasks)}


def write_eval_records(records: list[dict[str, Any]], path: Path) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n")


def chunked(values: list[Any], size: int) -> list[list[Any]]:
    return [values[index:index + size] for index in range(0, len(values), size)] or [[]]


def request_from_capture(capture: dict[str, Any], rows: list[dict[str, Any]]) -> BindingRequest:
    return BindingRequest(
        goal=capture["goal"], subgoal=capture["subgoal"], output_schema=capture.get("output_schema"),
        current_date="", collection=capture["collection"], rows=rows, coverage=capture["coverage"],
    )


def model_predictions(model: ModelBinder, capture: dict[str, Any]) -> dict[str, dict[str, Any]]:
    predictions = {}
    for rows in chunked(capture["rows"], BINDER_ROW_BATCH):
        request = request_from_capture(capture, rows)
        threshold = model.threshold_for_request(request)
        for item in model.predict_rows(request):
            verdict = model._verdict(item, threshold)
            state = "include" if verdict.include else "abstain" if verdict.abstain else "exclude"
            predictions[item["row_key"]] = {**item, "state": state, "reason_code": verdict.reason_code}
    return predictions


def row_text(row: dict[str, Any]) -> str:
    return " ".join(render_value(value) for value in (row.get("fields") or {}).values())


def tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.casefold())


def bm25_predictions(capture: dict[str, Any]) -> dict[str, dict[str, Any]]:
    from rank_bm25 import BM25Okapi
    rows = capture["rows"]
    corpus = [tokens(row_text(row)) or ["empty"] for row in rows]
    scores = BM25Okapi(corpus).get_scores(tokens(capture["goal"] + " " + capture["subgoal"]))
    return {
        str(row.get("key")): {"state": "include" if float(score) > 0 else "exclude", "confidence": 1.0 if float(score) > 0 else 0.5,
                              "reason_code": "bm25_positive_score" if float(score) > 0 else "bm25_zero_score"}
        for row, score in zip(rows, scores)
    }


def all_rows_predictions(capture: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(row.get("key")): {"state": "include", "confidence": 1.0, "reason_code": "no_row_selection"} for row in capture["rows"]}


def prediction_for(predictions_by_task: dict[str, dict[str, Any]], row: dict[str, Any]) -> dict[str, Any]:
    key = str((row.get("row") or {}).get("key"))
    return (predictions_by_task.get(row["task"]) or {}).get(key) or {}


def binary_counts(rows: list[dict[str, Any]], predictions: dict[str, dict[str, Any]]) -> Counter:
    counts = Counter()
    for row in rows:
        prediction = prediction_for(predictions, row)
        predicted = prediction.get("state") == "include"
        positive = bool(row["label"]["include"])
        counts["tp" if predicted and positive else "fp" if predicted else "fn" if positive else "tn"] += 1
        counts["abstain"] += prediction.get("state") == "abstain"
    return counts


def prf(counts: Counter) -> dict[str, Any]:
    precision = counts["tp"] / max(counts["tp"] + counts["fp"], 1)
    recall = counts["tp"] / max(counts["tp"] + counts["fn"], 1)
    total = sum(counts[key] for key in ("tp", "fp", "fn", "tn"))
    return {"precision": precision, "recall": recall, "f1": 2 * precision * recall / max(precision + recall, 1e-12),
            "accuracy": (counts["tp"] + counts["tn"]) / max(total, 1), "rows": total, **{key: counts[key] for key in ("tp", "fp", "fn", "tn")}}


def calibration(rows: list[dict[str, Any]], predictions: dict[str, dict[str, Any]], bins: int = 10) -> float:
    pairs = []
    for row in rows:
        prediction = prediction_for(predictions, row)
        if prediction.get("state") == "abstain":
            continue
        correct = (prediction.get("state") == "include") == bool(row["label"]["include"])
        pairs.append((float(prediction.get("confidence", 0.0)), float(correct)))
    if not pairs:
        return 0.0
    error = 0.0
    for index in range(bins):
        selected = [(conf, correct) for conf, correct in pairs if index / bins <= conf < (index + 1) / bins or (index == bins - 1 and conf == 1.0)]
        if selected:
            error += len(selected) / len(pairs) * abs(sum(x for x, _ in selected) / len(selected) - sum(x for _, x in selected) / len(selected))
    return error


def metric_block(rows: list[dict[str, Any]], predictions: dict[str, dict[str, Any]]) -> dict[str, Any]:
    counts = binary_counts(rows, predictions)
    total = sum(counts[key] for key in ("tp", "fp", "fn", "tn"))
    return {**prf(counts), "abstain_rate": counts["abstain"] / max(total, 1), "ece": calibration(rows, predictions)}


def grouped_metrics(records: list[dict[str, Any]], predictions_by_task: dict[str, dict[str, dict[str, Any]]]) -> dict[str, Any]:
    overall = metric_block(records, predictions_by_task)
    families = {}
    for family in sorted({str(row["topic"]) for row in records}):
        subset = [row for row in records if row["topic"] == family]
        families[family] = metric_block(subset, predictions_by_task)
    return {"overall": overall, "families": families}


def decision_quality(records: list[dict[str, Any]], model: dict[str, Any], bm25: dict[str, Any], all_rows: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for task in sorted({str(row["task"]) for row in records}):
        subset = [row for row in records if row["task"] == task]
        oracle = {str((row.get("row") or {}).get("key")) for row in subset if row["label"]["include"]}
        row = {"task": task, "topic": subset[0]["topic"], "rows": len(subset), "oracle_included_rows": len(oracle)}
        for name, predictions in (("model", model), ("bm25", bm25), ("no_selection", all_rows)):
            included = {key for key, pred in (predictions.get(task) or {}).items() if pred.get("state") == "include"}
            row[name] = {"exact_set": included == oracle, "missing": len(oracle - included), "extra": len(included - oracle),
                         "included": len(included)}
        out.append(row)
    return out


def predictor_results(captures: dict[str, Any], model_dir: Path | None) -> dict[str, dict[str, Any]]:
    model = ModelBinder(model_dir) if model_dir else None
    results = {}
    for task, capture in captures.items():
        results[task] = {
            "model": model_predictions(model, capture) if model else {},
            "bm25": bm25_predictions(capture),
            "no_selection": all_rows_predictions(capture),
        }
    return results


def evaluate(captures_path: Path, model_dir: Path, out_path: Path, train_path: Path) -> dict[str, Any]:
    captures_payload = json.loads(captures_path.read_text(encoding="utf-8"))
    labels = json.loads(LABELS_PATH.read_text(encoding="utf-8"))
    captures = captures_payload["captures"]
    records, audit = build_eval_records(captures, labels)
    write_eval_records(records, EVAL_RECORDS_PATH)
    fence = verify_eval_fence(records, train_path)
    predictions = predictor_results(captures, model_dir)
    inverted = {name: {task: predictions[task][name] for task in predictions} for name in ("model", "bm25", "no_selection")}
    metrics = {name: grouped_metrics(records, inverted[name]) for name in inverted}
    decisions = decision_quality(records, inverted["model"], inverted["bm25"], inverted["no_selection"])
    failures = failure_examples(records, inverted["model"])
    payload = {
        "version": 1, "model_dir": str(model_dir), "captures": str(captures_path), "fence": fence,
        "extraction_audit": audit, "metrics": metrics, "decision_quality": decisions, "failure_examples": failures,
    }
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return payload


def failure_examples(records: list[dict[str, Any]], predictions: dict[str, dict[str, dict[str, Any]]], limit: int = 24) -> list[dict[str, Any]]:
    failures = []
    for row in records:
        key = str((row.get("row") or {}).get("key"))
        pred = predictions[row["task"]].get(key) or {}
        predicted = pred.get("state") == "include"
        if predicted == bool(row["label"]["include"]):
            continue
        failures.append({
            "task": row["task"], "topic": row["topic"], "row_key": key,
            "oracle": "include" if row["label"]["include"] else "exclude", "model": pred.get("state"),
            "confidence": pred.get("confidence"), "oracle_reason": row["label"]["reason_code"],
            "model_reason": pred.get("reason_code"), "input_chars": len(render_input(row)),
        })
    failures.sort(key=lambda item: (item["topic"], item["task"], item["row_key"]))
    return failures[:limit]


def compact_live_read(out: dict[str, Any]) -> dict[str, Any]:
    data = out.get("data") or {}
    return {
        "error": out.get("error"), "row_count": len(data.get("rows") or []), "coverage": data.get("coverage"),
        "binding": data.get("binding"), "first_row_keys": (data.get("row_keys") or [])[:8],
    }


def live_task(task_id: str, model_dir: Path, tasks: dict[str, dict[str, Any]], derivation: dict[str, Any]) -> dict[str, Any]:
    task, plan = tasks[task_id], capture_plan(task_id, tasks, derivation)
    binder = ModelBinder(model_dir)
    core = make_core(task, binder, subgoal_for(task_id))
    try:
        core.open(plan["url"])
        if plan["reviews"]:
            activate_reviews(core)
        out = core.read_rows(plan["collection"], columns=plan["columns"], scope=plan["scope"],
                             subgoal=subgoal_for(task_id), population_time_budget_seconds=2.0, detail="full")
        result = compact_live_read(out)
        result["raw_row_count_preserved"] = len((out.get("data") or {}).get("rows") or [])
        return result
    finally:
        core.close()


def live_check(model_dir: Path, out_path: Path) -> dict[str, Any]:
    tasks, labels = load_tasks(), json.loads(LABELS_PATH.read_text(encoding="utf-8"))
    derivation = json.loads(DERIVATION_PATH.read_text(encoding="utf-8"))
    selected = ("wa-281", "wa-21", "wa-146")
    checks = {task_id: live_task(task_id, model_dir, tasks, derivation) for task_id in selected}
    payload = {"version": 1, "model_dir": str(model_dir), "checks": checks}
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return payload


def command_extract(args: argparse.Namespace) -> int:
    payload = extract_captures(Path(args.out))
    print(json.dumps({"out": args.out, "tasks": len(payload["captures"])}))
    return 0


def command_evaluate(args: argparse.Namespace) -> int:
    payload = evaluate(Path(args.captures), Path(args.model), Path(args.out), Path(args.train_dataset))
    print(json.dumps({"out": args.out, "model": payload["metrics"]["model"]["overall"],
                      "bm25": payload["metrics"]["bm25"]["overall"]}, indent=2))
    return 0


def command_live(args: argparse.Namespace) -> int:
    payload = live_check(Path(args.model), Path(args.out))
    summary = {task: {"error": item.get("error"), "matches": (item.get("binding") or {}).get("match_count"),
                      "abstained": (item.get("binding") or {}).get("abstained_count")} for task, item in payload["checks"].items()}
    print(json.dumps({"out": args.out, "checks": summary}, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    extract = sub.add_parser("extract")
    extract.add_argument("--out", default=str(CAPTURES_PATH))
    extract.set_defaults(func=command_extract)
    evaluate_parser = sub.add_parser("evaluate")
    evaluate_parser.add_argument("--captures", default=str(CAPTURES_PATH))
    evaluate_parser.add_argument("--model", default=str(BINDER_DIR / "models" / "binder-v1"))
    evaluate_parser.add_argument("--train-dataset", default=str(BINDER_DIR / "dataset.jsonl"))
    evaluate_parser.add_argument("--out", default=str(RESULTS_PATH))
    evaluate_parser.set_defaults(func=command_evaluate)
    live = sub.add_parser("live-check")
    live.add_argument("--model", default=str(BINDER_DIR / "models" / "binder-v1"))
    live.add_argument("--out", default=str(LIVE_PATH))
    live.set_defaults(func=command_live)
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
