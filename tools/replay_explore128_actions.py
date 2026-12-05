"""Zero-quota replay of explore128 act errors against the current action contract.

The original browser instances are gone, so target replay uses a controlled synthetic replacement: the logged
ref is seeded as historical identity, the DOM node is replaced by a same-identity node, and the current server
must re-resolve exactly that replacement once. This proves dispatch count and target rebinding mechanics for
every logged payload without guessing a different entity. Gone/ambiguity/replaced-control negative cases are
covered by fixture tests; the historical DOMs needed to classify those rows individually were not persisted.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from grounder.records import Collection, Element, Page, Row, Cell
from grounder_tool.server.actions import normalise_action
from grounder_tool.server.core import GrounderCore
from grounder_tool.server.errors import ServerError
from grounder_tool.server.refs import parse_ref

REPO = Path(__file__).resolve().parents[1]
DEFAULT_LOGS = REPO / "runs" / "webarena" / "explore128" / "logs"
DEFAULT_OUT = REPO / "runs" / "tool-v2" / "explore128-error-replay.md"
ERROR_CODES = {"stale_revision", "invalid_argument"}
REF_RE = re.compile(r":r\d+:[^:\s]+$")


@dataclass(frozen=True)
class ActError:
    file: str
    n: int
    code: str
    detail: str
    action: dict[str, Any]

    @property
    def location(self) -> str:
        task = re.search(r"__(wa-\d+)__", self.file)
        agent = "haiku" if self.file.startswith("claude") else "luna"
        return f"{agent} {task.group(1) if task else '?'} call {self.n}"


def read_act_errors(logs: Path) -> list[ActError]:
    rows: list[ActError] = []
    for path in sorted(logs.glob("*__grounder__*.server.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            raw = json.loads(line)
            if raw.get("name") != "act" or not raw.get("is_error"):
                continue
            try:
                result = json.loads(raw.get("result") or "{}")
            except json.JSONDecodeError:
                continue
            error = result.get("error") or {}
            if error.get("code") in ERROR_CODES:
                rows.append(ActError(path.name, int(raw.get("n", 0)), str(error["code"]), str(error.get("detail", "")), raw.get("args", {}).get("action") or {}))
    return rows


class ReplayAdapter:
    """One-surface adapter that counts server dispatches and resolves every synthetic node as enabled."""

    name = "replay"
    capabilities: ClassVar[dict[str, bool]] = {
        "extract": True, "click": True, "type": True, "select_option": True, "set_checked": True,
        "select": True, "expand": True, "menu": True, "focus": True, "key": True, "back": True,
        "scroll": True, "click_at": True, "hover": True, "fill": True,
    }
    capability_notes: ClassVar[dict[str, str]] = {}

    def __init__(self, surface: str, node: str) -> None:
        self.surface = surface
        self.original_node = node
        self.replacement_node = f"{node}-replacement"
        self.original = Element(0, "button", "Replay target", "Replay context", "button", node_id=node, source="dom")
        self.replacement = Element(0, "button", "Replay target", "Replay context", "button", node_id=self.replacement_node, source="dom")
        self.page = self._page(self.original)
        self.dispatch_count = 0
        self.dispatched_nodes: list[str | None] = []

    def _page(self, element: Element) -> Page:
        collection = Collection(
            "table-1", "grid", "Replay", [{"id": "status", "label": "Status"}],
            [Row("r1", cells=[Cell("status", "ok")])], {"seen": 1, "total": 1, "complete": True},
        )
        return Page("p", "http://replay.test", "test", f"Replay {element.node_id}", [800, 600], [800, 600], [element], collections=[collection])

    def replace_same_identity(self) -> None:
        self.page = self._page(self.replacement)

    def list_surfaces(self):
        return [{"id": self.surface, "kind": "test", "title": "Replay", "active": True}]

    def open(self, target, disposition="current"):
        return self.surface

    def extract(self, surface):
        return self.page

    def body_text(self, surface):
        return ""

    def screenshot(self, surface):
        return b"png", {"viewport": [800, 600]}

    def resolve(self, surface, node_id):
        if node_id not in {self.original_node, self.replacement_node}:
            return None
        return {"enabled": True, "modal_owner": True, "visible": True}

    def dispatch(self, surface, action, node_id=None):
        self.dispatch_count += 1
        self.dispatched_nodes.append(node_id)
        return {"before": {}, "after": {}}

    def close(self):
        pass


def _payload_ref(payload: dict[str, Any]) -> str:
    ref = payload.get("ref")
    if isinstance(ref, str) and REF_RE.search(ref):
        return ref
    for value in payload.values():
        if isinstance(value, str) and REF_RE.search(value):
            return value
    return ""


def replay_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Replay one historical payload in the controlled same-identity replacement scenario."""
    try:
        canonical = normalise_action(copy.deepcopy(payload))
    except ServerError as exc:
        return {
            "accepted": False, "dispatches": 0, "code": exc.code, "detail": exc.detail,
            "canonical": None, "target_identity": "not_validated", "re_resolved": False, "error_object": {"code": exc.code, "detail": exc.detail, **({"recovery": exc.recovery} if exc.recovery else {})},
        }

    logged_ref = _payload_ref(canonical)
    if logged_ref:
        try:
            surface, logged_revision, node = parse_ref(logged_ref)
        except ServerError:
            surface, logged_revision, node = "web-1", 1, "n1"
    else:
        surface, logged_revision, node = "web-1", 1, "n1"
    adapter = ReplayAdapter(surface, node)
    core = GrounderCore(adapter)
    try:
        observed = core.observe(surface)
        state = core.states[surface]
        if logged_ref:
            # Seed the exact historical ref as a server-observed identity at its logged revision, then replace
            # only its backing node. The synthetic surface must not mistake old high-numbered revisions for future ones.
            state.revision = logged_revision
            state.ref_history[logged_ref] = adapter.original
            adapter.replace_same_identity()
        before = adapter.dispatch_count
        result = core.act(copy.deepcopy(canonical))
        dispatches = adapter.dispatch_count - before
        target = (result.get("data") or {}).get("target") or {}
        target_identity = "none"
        if logged_ref:
            target_identity = "exact_replacement" if target.get("node_id") == adapter.replacement_node else "wrong_or_missing"
        return {
            "accepted": "error" not in result,
            "dispatches": dispatches,
            "code": (result.get("error") or {}).get("code", ""),
            "detail": (result.get("error") or {}).get("detail", ""),
            "canonical": canonical,
            "target_identity": target_identity,
            "re_resolved": bool((result.get("data") or {}).get("re_resolved")),
            "error_object": result.get("error") or {},
        }
    finally:
        core.close()


def replay_all(logs: Path = DEFAULT_LOGS) -> list[dict[str, Any]]:
    rows = []
    for item in read_act_errors(logs):
        outcome = replay_payload(item.action)
        rows.append({**item.__dict__, "original_code": item.code, "location": item.location, **outcome})
    return rows



@dataclass(frozen=True)
class LoggedError:
    file: str
    n: int
    tool: str
    code: str
    detail: str
    args: dict[str, Any]
    original_error: dict[str, Any]

    @property
    def location(self) -> str:
        task = re.search(r"__(wa-\d+)__", self.file)
        agent = "haiku" if self.file.startswith("claude") else "luna"
        return f"{agent} {task.group(1) if task else '?'} call {self.n}"


def read_logged_errors(logs: Path) -> list[LoggedError]:
    rows: list[LoggedError] = []
    for path in sorted(logs.glob("*__grounder__*.server.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            raw = json.loads(line)
            if not raw.get("is_error"):
                continue
            try:
                result = json.loads(raw.get("result") or "{}")
            except json.JSONDecodeError:
                continue
            error = result.get("error") or {}
            if not error.get("code"):
                continue
            rows.append(LoggedError(
                path.name,
                int(raw.get("n", 0)),
                str(raw.get("name") or ""),
                str(error.get("code")),
                str(error.get("detail", "")),
                copy.deepcopy(raw.get("args") or {}),
                copy.deepcopy(error),
            ))
    return rows


def _column_specs() -> tuple[list[dict[str, str]], dict[str, str]]:
    labels = [
        "ID", "Title", "Product", "Name", "Price", "Rating", "Author", "Date", "Content",
        "Text", "Item", "Summary", "Review", "Category", "Purchase Date", "Status", "Bill-to Name",
        "Interval", "Orders", "Sales Items", "Sales Total", "Invoiced", "Refunded", "Sales Tax",
        "Sales Shipping", "Sales Discount", "Canceled", "Order Quantity", "Total",
    ]
    specs = [{"id": label.casefold().replace(" ", "_").replace("-", "_"), "label": label} for label in labels]
    values = {
        "id": "1", "title": "Replay product", "product": "Replay product", "name": "Replay product",
        "price": "29.00", "rating": "3", "author": "Emma", "date": "2023-02-01",
        "content": "Useful", "text": "Replay text", "item": "Replay item", "summary": "Useful",
        "review": "Useful", "category": "Replay category", "purchase_date": "2023-02-01", "status": "Complete",
        "bill_to_name": "Emma Lopez", "interval": "2023-02", "orders": "1", "sales_total": "29.00",
        "order_quantity": "1", "total": "29.00",
    }
    return specs, values


def _fixture_collection(requested: str) -> Collection:
    text = str(requested or "Replay")
    lower = canonical_text = re.sub(r"\s+", " ", text).strip().casefold()
    is_cards = "product" in lower or "search results" in lower or "men" in lower or "video games" in lower or text == "cards-1"
    kind = "cards" if is_cards else "table"
    collection_id = "cards-1" if is_cards else ("table-reviews" if "review" in lower else "table-orders" if "order" in lower and "report" not in lower else "table-report")
    label = re.sub(r"\s+/\s+products\s*$", "", text, flags=re.IGNORECASE) if is_cards else text
    if text == "cards-1":
        label = "Products"
    specs, values = _column_specs()
    rows = []
    for index in range(1, 4):
        cells = []
        for spec in specs:
            text = values.get(spec["id"], spec["label"])
            value = float(values[spec["id"]]) if spec["id"] in {"price", "sales_total", "total"} and spec["id"] in values else None
            if spec["id"] == "rating":
                text, value = "3/5", None
            cells.append(Cell(spec["id"], text, value))
        rows.append(Row(f"r{index}", cells=cells))
    return Collection(collection_id, kind, label, specs, rows, {"seen": len(rows), "total": len(rows), "complete": True, "state": "loaded"})


class GeneralReplayAdapter(ReplayAdapter):
    """Static broad-column fixture for errors whose original WebArena DOM was not persisted."""

    def __init__(self, requested_collection: str = "Replay") -> None:
        super().__init__("web-1", "n43")
        collection = _fixture_collection(requested_collection)
        reviews = _fixture_collection("Customer Reviews")
        reviews.id = "table-reviews"
        pager = Element(43, "link", "Next", "pagination", "a", node_id="n43", source="dom", href="/next")
        reviews_link = Element(44, "link", "Reviews", "Customer Reviews", "a", node_id="n44", source="dom", href="/reviews")
        title = collection.label if collection.label else "Replay"
        self.page = Page(
            "p", "http://replay.test", "test", title, [800, 600], [800, 600],
            [self.original, pager, reviews_link], collections=[collection] if collection.id == reviews.id else [collection, reviews],
        )

    def dispatch(self, surface, action, node_id=None):
        self.dispatch_count += 1
        self.dispatched_nodes.append(node_id)
        return {"before": {}, "after": {}}


def _fixture_core(item: LoggedError) -> GrounderCore:
    requested = str(item.args.get("collection") or item.args.get("root") or "Replay")
    return GrounderCore(GeneralReplayAdapter(requested))


def _schema_from_original_error(error: dict[str, Any]) -> dict[str, Any] | None:
    """Reconstruct only the constraints visible in historical field errors; the original schemas were startup flags."""
    recovery = error.get("recovery") or {}
    field_errors = recovery.get("field_errors") or []
    if not field_errors:
        return None
    properties: dict[str, Any] = {}
    item_properties: dict[str, Any] = {}
    for item in field_errors:
        path = str(item.get("path") or "")
        expected = item.get("expected")
        if path == "$.task_type" and isinstance(expected, list):
            properties["task_type"] = {"type": "string", "enum": expected}
        elif path == "$.retrieved_data" and expected == "null":
            properties["retrieved_data"] = {"type": "null"}
        elif path.startswith("$.retrieved_data[") and isinstance(expected, str):
            key = path.rsplit(".", 1)[-1]
            item_properties[key] = {"type": expected}
    if item_properties:
        properties["retrieved_data"] = {"type": "array", "items": {"type": "object", "properties": item_properties}}
    return {"type": "object", "properties": properties} if properties else None


def replay_non_act_error(item: LoggedError) -> dict[str, Any]:
    """Replay one non-act logged call against the broad static fixture and classify the envelope."""
    core = _fixture_core(item)
    try:
        args = copy.deepcopy(item.args)
        if item.tool == "read_rows":
            result = core.read_rows(
                args.get("collection"), surface=args.get("surface"), columns=args.get("columns"), where=args.get("where"),
                group_by=args.get("group_by"), measures=args.get("measures"), sort=args.get("sort"), limit=args.get("limit"),
                scope=args.get("scope"), cursor=args.get("cursor"), max_pages=args.get("max_pages", 20),
            )
        elif item.tool == "snapshot":
            result = core.snapshot(surface=args.get("surface"), text=args.get("text"), root=args.get("root"), budget=args.get("budget") or 500)
        elif item.tool == "open":
            result = core.open(args.get("destination"), view=args.get("view"), disposition=args.get("disposition", "current"))
        elif item.tool == "done":
            terminal = args.get("result") if args.get("result") is not None else {"answered": args.get("answer")}
            schema = args.get("schema") or _schema_from_original_error(item.original_error)
            result = core.done(terminal, schema)
        else:
            return {"classification": "not-replayable", "current_code": "unsupported_replay", "corrected": False, "interpreted": False}
    finally:
        core.close()

    error = result.get("error")
    normalized = result.get("normalized_plan") or {}
    interpreted = bool((result.get("data") or {}).get("interpreted_as") or normalized.get("interpreted_as"))
    if not error:
        if item.tool == "open" and (result.get("data") or {}).get("status") not in {"arrived", "already_there"}:
            classification = "now-interpreted"  # validation passed; fixture navigation intentionally has no real destination
        else:
            classification = "now-interpreted" if interpreted else "now-succeeds"
        return {
            "classification": classification,
            "current_code": "",
            "corrected": False,
            "interpreted": interpreted,
            "detail": "",
        }
    if item.tool == "open" and item.code == "invalid_argument" and error.get("code") != "invalid_argument":
        return {"classification": "now-interpreted", "current_code": error.get("code", ""), "corrected": False, "interpreted": True, "detail": error.get("detail", "")}
    copyable = bool(error.get("corrected_call") or (error.get("recovery") or {}).get("corrected_call"))
    helpful_options = bool(error.get("valid_options") or error.get("candidates") or error.get("alternatives") or error.get("field_errors"))
    return {
        "classification": "helpful-error-with-copyable-fix" if copyable else ("helpful-error-with-options" if helpful_options else "still-dead-end"),
        "current_code": error.get("code", ""),
        "corrected": copyable,
        "interpreted": False,
        "detail": error.get("detail", ""),
    }


def replay_all_errors(logs: Path = DEFAULT_LOGS) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in read_logged_errors(logs):
        if item.tool == "act":
            outcome = replay_payload(copy.deepcopy(item.args.get("action") or {}))
            if outcome["accepted"]:
                changed = outcome.get("canonical") != (item.args.get("action") or {})
                classification = "now-interpreted" if changed or outcome.get("re_resolved") else "now-succeeds"
                current = {"classification": classification, "current_code": "", "corrected": False, "interpreted": classification == "now-interpreted", "detail": ""}
            else:
                # A controlled rejection is not a dead end when the current envelope carries correction or alternatives.
                error_object = outcome.get("error_object") or {}
                canonical = error_object.get("recovery") or {}
                copyable = bool(error_object.get("corrected_call") or canonical.get("corrected_call"))
                helpful = bool(
                    copyable or error_object.get("valid_options") or error_object.get("candidates") or error_object.get("alternatives")
                    or canonical.get("valid_options") or canonical.get("examples") or canonical.get("alternative_actions")
                )
                current = {
                    "classification": "helpful-error-with-copyable-fix" if copyable else ("helpful-error-with-options" if helpful else "still-dead-end"),
                    "current_code": outcome.get("code", ""),
                    "corrected": copyable,
                    "interpreted": False,
                    "detail": outcome.get("detail", ""),
                }
            rows.append({**item.__dict__, "original_code": item.code, "location": item.location, **outcome, **current})
        else:
            rows.append({**item.__dict__, "original_code": item.code, "location": item.location, **replay_non_act_error(item)})
    return rows


def write_all_error_report(rows: list[dict[str, Any]], out: Path) -> dict[str, Any]:
    from collections import Counter

    by_code: dict[str, Counter] = {}
    for row in rows:
        key = f"{row['tool']} {row.get('original_code') or row['code']}"
        by_code.setdefault(key, Counter())[row["classification"]] += 1
    classifications = Counter(row["classification"] for row in rows)
    lines = [
        "# explore128 complete error replay",
        "",
        "Every logged grounder error call is replayed through the current server with zero agent quota. `act` rows use the round-4 controlled same-identity target adapter. Other rows use a static broad-column fixture because the historical WebArena DOM was not persisted; those rows prove input normalization and envelope shape, not historical page-data correctness. `open` rows are classified as interpreted once view parsing succeeds, even though fixture navigation has no real destination.",
        "",
        f"- Rows replayed: **{len(rows)}**",
        f"- Classification totals: **{dict(classifications)}**",
        "",
        "| original error | now-succeeds | now-interpreted | helpful-copyable | helpful-options | still-dead-end |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for key in sorted(by_code):
        counts = by_code[key]
        lines.append(
            f"| {key} | {counts.get('now-succeeds', 0)} | {counts.get('now-interpreted', 0)} | "
            f"{counts.get('helpful-error-with-copyable-fix', 0)} | {counts.get('helpful-error-with-options', 0)} | {counts.get('still-dead-end', 0)} |"
        )
    lines.extend(["", "| location | original | current classification | current code | detail |", "|---|---|---|---|---|"])
    for row in rows:
        detail = str(row.get("detail") or "").replace("|", "\\|")[:130]
        lines.append(f"| {row['location']} | {row['tool']} {row.get('original_code') or row['code']} | {row['classification']} | {row.get('current_code','')} | {detail} |")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"rows": len(rows), "classifications": dict(classifications), "by_code": {key: dict(value) for key, value in by_code.items()}}

def write_report(rows: list[dict[str, Any]], out: Path) -> None:
    total = len(rows)
    stale = [row for row in rows if row["original_code"] == "stale_revision"]
    invalid = [row for row in rows if row["original_code"] == "invalid_argument"]
    accepted = sum(bool(row["accepted"]) for row in rows)
    exact = sum(row["target_identity"] in {"exact_replacement", "none"} and row["dispatches"] == 1 for row in rows if row["accepted"])
    lines = [
        "# explore128 act error replay",
        "",
        "Controlled zero-quota replay of every logged `stale_revision` and `invalid_argument` act error.",
        "For refs, the logged ref is seeded as observed identity and its backing node is replaced by one same-identity node; success requires exactly one dispatch to that replacement. Historical DOMs were not persisted, so this proves the rebinding contract but cannot classify whether each original target was genuinely gone or ambiguous.",
        "",
        f"- Rows replayed: **{total}** ({len(stale)} stale_revision, {len(invalid)} invalid_argument)",
        f"- Accepted by the current normaliser/server path: **{accepted}/{total}**",
        f"- Accepted rows with exactly one dispatch and correct/no synthetic target identity: **{exact}/{accepted}**",
        "",
        "| location | original error | payload op | result | dispatches | target identity | detail |",
        "|---|---|---|---|---:|---|---|",
    ]
    for row in rows:
        action = row["action"]
        op = action.get("op") or action.get("type") or next(iter(action), "?")
        result = "accepted" if row["accepted"] else f"rejected `{row['code']}`"
        detail = str(row.get("detail") or "").replace("|", "\\|")[:110]
        lines.append(f"| {row['location']} | {row['original_code']} | {op} | {result} | {row['dispatches']} | {row['target_identity']} | {detail} |")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--logs", type=Path, default=DEFAULT_LOGS)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    rows = replay_all_errors(args.logs)
    summary = write_all_error_report(rows, args.out)
    summary["out"] = str(args.out)
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
