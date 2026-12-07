"""Dev-task and offline-capture loading for the binding experiment."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from grounder.records import Page
from tools.binding.model import TaskSpec
from tools.binding.records_util import tuple_texts

REPO = Path(__file__).resolve().parents[2]
BINDING_DIR = REPO / "runs/binding"
CAPTURE_DIR = BINDING_DIR / "captures"
LEDGER_PATH = REPO / "runs/gaps/ledger.json"
DATASET_PATH = REPO / "runs/webarena/webarena-verified/assets/dataset/webarena-verified.json"
PILOT_LOGS = REPO / "runs/webarena/pilot/logs"
BLANK_HAR = BINDING_DIR / "blank.har"
REFERENCE_HAR = PILOT_LOGS / "claude-claude-haiku-5-5__find-observe-exact-__wa-0__0.har"

TARGET_LABELS = {"aggregate over population (multi-page)", "derived/computed", "row tuple"}
EXCLUDED_NEGATIVE_ACTION_TASKS = {792, 793}

# These columns were materialized by earlier capture-time glue. They are removed at the loading boundary so
# every join or derivation used by an experiment is explicit in the typed plan being evaluated.
INFERRED_COLUMNS = {"phone-normalized", "brand", "product-type"}
JOINED_CUSTOMER_COLUMNS = {"customer-email", "customer-phone", "customer-name"}


def load_dev_tasks() -> list[TaskSpec]:
    ledger = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))["dev_retrieval_classification"]
    by_id = {int(row["wa"][3:]): row for row in ledger}
    target_ids = {
        task_id for task_id, row in by_id.items()
        if set(row.get("labels", [])) & TARGET_LABELS and task_id not in EXCLUDED_NEGATIVE_ACTION_TASKS
    }
    dataset = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    tasks: list[TaskSpec] = []
    for raw in dataset:
        task_id = raw.get("task_id")
        if task_id not in target_ids:
            continue
        eval_cfg = raw["eval"][0]
        expected = eval_cfg.get("expected", {})
        ledger_row = by_id[task_id]
        tasks.append(TaskSpec(
            task_id=task_id,
            wa=f"wa-{task_id}",
            site=raw["sites"][0],
            intent=raw["intent"],
            template_id=raw["intent_template_id"],
            template=raw.get("intent_template", ""),
            instantiation=dict(raw.get("instantiation_dict", {})),
            start_urls=tuple(raw.get("start_urls", [])),
            expected_status=expected.get("status", ""),
            expected_data=expected.get("retrieved_data"),
            labels=tuple(ledger_row.get("labels", [])),
        ))
    missing = sorted(target_ids - {task.task_id for task in tasks})
    if missing:
        raise RuntimeError(f"ledger dev tasks missing from dataset: {missing}")
    return sorted(tasks, key=lambda task: task.task_id)


def normalize_capture_page(page: Page) -> Page:
    """Remove capture artifacts and numeric-cell overreach without performing plan logic.

    This normalizer only cleans extractor noise. It deliberately does not normalize phones, derive product
    families/types, or join customers: those operations must be visible as typed plan steps.
    """
    text_columns = {"product", "title", "author", "date", "content", "review", "nickname"}
    collections = []
    for collection in page.collections:
        strip_columns = set(INFERRED_COLUMNS)
        if collection.id != "customers":
            strip_columns |= JOINED_CUSTOMER_COLUMNS
        rows = []
        for row in collection.rows:
            fields = tuple_texts(row)
            if collection.id == "ordered_products" and fields.get("interval") == "Total":
                continue
            cells = [
                replace(cell, value=None) if cell.column in text_columns and cell.value is not None else cell
                for cell in row.cells
                if cell.column not in strip_columns
            ]
            rows.append(replace(row, cells=cells))
        columns = [spec for spec in collection.columns if spec.get("id") not in strip_columns]
        collections.append(replace(collection, rows=rows, columns=columns))
    return replace(page, collections=collections)


def load_captures(capture_dir: Path = CAPTURE_DIR) -> dict[str, Page]:
    pages: dict[str, Page] = {}
    for path in sorted(capture_dir.glob("*.json")):
        pages[path.stem] = normalize_capture_page(Page.from_dict(json.loads(path.read_text(encoding="utf-8"))))
    return pages


def save_page(page: Page, name: str, capture_dir: Path = CAPTURE_DIR) -> Path:
    capture_dir.mkdir(parents=True, exist_ok=True)
    path = capture_dir / f"{name}.json"
    path.write_text(json.dumps(page.to_dict(), ensure_ascii=False), encoding="utf-8")
    return path
