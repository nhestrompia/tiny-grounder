from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

NECESSARY = "NECESSARY"
TOOL_FIXED = "TOOL_FIXED"
MODEL_SAVABLE = "MODEL_SAVABLE"
OTHER_WASTE = "OTHER_WASTE"

JOB_DESTINATION = "destination_resolution"
JOB_COLLECTION = "collection_column_binding"
JOB_OPTION = "option_widget_binding"
JOB_VISUAL = "visual_value_reading"
JOB_NAVIGATOR = "next_step_navigator"
JOB_ANSWER = "answer_extraction"

FIXED_ACT_CODES = {"invalid_argument", "stale_revision", "unsupported", "browser_error", "wrong_role"}
FIXED_READ_CODES = {"unknown_collection"}
FIXED_OPEN_CODES = {"invalid_argument"}


@dataclass(frozen=True)
class Call:
    rid: str
    n: int
    name: str
    args: dict[str, Any]
    is_error: bool
    chars: int
    result: str
    error_code: str
    input_tokens: int = 0


@dataclass(frozen=True)
class LabelSpec:
    cls: str
    job: str
    rationale: str


def read_jsonl(path: Path) -> Iterable[dict[str, Any]]:
    with path.open() as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def nested_find(value: Any, key: str) -> Any:
    if isinstance(value, dict):
        if key in value:
            return value[key]
        for child in value.values():
            found = nested_find(child, key)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = nested_find(child, key)
            if found is not None:
                return found
    return None


def parse_result(raw: str) -> dict[str, Any]:
    try:
        return json.loads(raw)
    except Exception:
        return {}


def error_code(raw: str) -> str:
    parsed = parse_result(raw)
    return str(nested_find(parsed, "code") or "")


def compact_json(value: Any, limit: int = 180) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def result_url(raw: str) -> str:
    match = re.search(r'"url":"([^"]+)"', raw)
    if match:
        return match.group(1)
    revision = re.search(r'"revision":(\d+)', raw)
    return "revision:" + revision.group(1) if revision else ""


def load_server_calls(path: Path) -> list[Call]:
    out: list[Call] = []
    for event in read_jsonl(path):
        if event.get("type") != "call":
            continue
        result = str(event.get("result") or "")
        code = error_code(result) if event.get("is_error") else ""
        if code == "call_budget_exceeded" and any(existing.n == int(event["n"]) for existing in out):
            continue
        out.append(
            Call(
                rid=path.name.removesuffix(".server.jsonl"),
                n=int(event["n"]),
                name=str(event["name"]),
                args=event.get("args") or {},
                is_error=bool(event.get("is_error")),
                chars=int(event.get("chars") or 0),
                result=result,
                error_code=code,
            )
        )
    return out


def load_scores(path: Path) -> dict[str, dict[str, Any]]:
    return {str(row["run"]): row for row in read_jsonl(path)}


def claude_call_token_usage(agent_path: Path) -> list[int]:
    usages: dict[str, int] = {}
    tool_ids: dict[str, list[str]] = {}
    order: list[tuple[str, str]] = []
    for event in read_jsonl(agent_path):
        if event.get("type") != "assistant":
            continue
        message = event.get("message") or {}
        usage = message.get("usage") or {}
        total = int(usage.get("input_tokens") or 0) + int(usage.get("cache_creation_input_tokens") or 0) + int(
            usage.get("cache_read_input_tokens") or 0
        )
        uses = [
            item
            for item in message.get("content") or []
            if isinstance(item, dict) and item.get("type") == "tool_use"
        ]
        if not uses:
            continue
        message_id = str(message.get("id") or event.get("request_id") or len(usages))
        usages[message_id] = total
        tool_ids.setdefault(message_id, [])
        for item in uses:
            tool_id = str(item.get("id") or len(tool_ids[message_id]))
            if tool_id not in tool_ids[message_id]:
                tool_ids[message_id].append(tool_id)
                order.append((message_id, tool_id))
    values: list[int] = []
    for message_id, _tool_id in order:
        count = max(len(tool_ids[message_id]), 1)
        values.append(round(usages[message_id] / count))
    return values


def _transcript_call_sizes_codex(agent_path: Path) -> list[int]:
    sizes: list[int] = []
    for event in read_jsonl(agent_path):
        if event.get("type") != "item.completed":
            continue
        item = event.get("item") or {}
        if item.get("type") != "mcp_tool_call":
            continue
        sizes.append(len(json.dumps(item.get("arguments") or {})) + len(json.dumps(item.get("result") or {})) // 4)
    return sizes


def codex_call_token_usage(agent_path: Path, total_input_tokens: int, call_count: int) -> list[int]:
    sizes = _transcript_call_sizes_codex(agent_path)
    if len(sizes) != call_count:
        sizes = [500] * call_count
    cumulative: list[int] = []
    running = 0
    for size in sizes:
        cumulative.append(running)
        running += max(size, 100)
    chars_per_token = 4.0
    variable = [x / chars_per_token for x in cumulative]
    base = max(total_input_tokens - sum(variable), 1000 * call_count) / max(call_count, 1)
    weights = [base + x for x in variable]
    scale = total_input_tokens / max(sum(weights), 1)
    return [max(1, round(x * scale)) for x in weights]


def estimate_call_input_tokens(log_dir: Path, scores: dict[str, dict[str, Any]], rid: str, calls: list[Call]) -> list[int]:
    agent_path = log_dir / f"{rid}.agent.jsonl"
    if not agent_path.exists():
        return [0 for _ in calls]
    score = scores.get(rid, {})
    total = int(score.get("input_tokens") or 0)
    if "claude" in rid:
        values = claude_call_token_usage(agent_path)
    else:
        values = codex_call_token_usage(agent_path, total, len(calls))
    if len(values) < len(calls):
        values = values + [values[-1] if values else 0] * (len(calls) - len(values))
    return values[: len(calls)]


def parse_selector(selector: str) -> set[int]:
    out: set[int] = set()
    for piece in selector.split(","):
        piece = piece.strip()
        if not piece:
            continue
        if "-" in piece:
            lo, hi = piece.split("-", 1)
            out.update(range(int(lo), int(hi) + 1))
        else:
            out.add(int(piece))
    return out


def spec(selector: str, cls: str, job: str, rationale: str) -> tuple[set[int], LabelSpec]:
    return parse_selector(selector), LabelSpec(cls, job, rationale)


def automatic_label(call: Call, calls: list[Call], arm: str) -> LabelSpec:
    if call.n == 1 and call.name in {"snapshot", "browser_snapshot"}:
        return LabelSpec(NECESSARY, "", "initial page observation; later decisions require observable records")
    if call.name == "done":
        note = "terminal answer call remains required; malformed content may affect success but does not remove the call"
        return LabelSpec(NECESSARY, "", note)

    if arm == "grounder":
        if call.is_error and call.error_code in FIXED_ACT_CODES | FIXED_READ_CODES | FIXED_OPEN_CODES:
            return LabelSpec(
                NECESSARY,
                "",
                f"logical {call.name} operation is retained; round-4 makes it succeed rather than removing the need for it",
            )
        if call.name == "snapshot" and any(
            prior.is_error and prior.error_code in FIXED_ACT_CODES | FIXED_READ_CODES | FIXED_OPEN_CODES
            for prior in calls[max(0, call.n - 3) : call.n - 1]
        ):
            return LabelSpec(TOOL_FIXED, "", "re-observation immediately after a round-4-repaired failure")
        if call.is_error and call.name == "read_rows" and call.error_code == "invalid_query":
            return LabelSpec(MODEL_SAVABLE, JOB_COLLECTION, "valid query operators/filter shape were exposed in the tool error/schema")
        if call.is_error and call.name == "read_rows" and call.error_code == "unknown_column":
            return LabelSpec(MODEL_SAVABLE, JOB_COLLECTION, "available collection columns were observable before the invented-column query")
        if call.is_error and call.name == "snapshot" and call.error_code == "unknown_root":
            return LabelSpec(OTHER_WASTE, "", "agent supplied a nonexistent snapshot root despite explicit root kinds")
    else:
        if call.is_error:
            return LabelSpec(OTHER_WASTE, "", "pw-mcp error retry/foreign-tool failure; no grounder round-4 fix applies")

    repeatable = {"open", "snapshot", "read_rows"} if arm == "grounder" else {"browser_navigate"}
    if call.name not in repeatable:
        return LabelSpec(NECESSARY, "", "kept on the conservative minimal path: obtains new data or performs a required operation")
    key = (call.name, compact_json(call.args, 500))
    for prior in calls:
        if prior.n >= call.n:
            break
        prior_key = (prior.name, compact_json(prior.args, 500))
        if key != prior_key or call.is_error:
            continue
        if call.name in {"snapshot", "read_rows"} and result_url(call.result) != result_url(prior.result):
            continue
        return LabelSpec(
            MODEL_SAVABLE,
            JOB_NAVIGATOR,
            "exact repeat on the same page state; a perfect next-step oracle would reuse the already observed result",
        )
    return LabelSpec(NECESSARY, "", "kept on the conservative minimal path: obtains new data or performs a required operation")


MANUAL_GROUNDER: dict[str, list[tuple[set[int], LabelSpec]]] = {
    "codex-gpt-5.6-luna__grounder__wa-109__0": [
        spec("3-5", MODEL_SAVABLE, JOB_DESTINATION, "visible admin menu semantics were enough to choose SALES > Orders directly; menu walk is removable"),
        spec("7-31", MODEL_SAVABLE, JOB_ANSWER, "the complete dated/status order capture was already observed at call 6; a perfect extraction oracle could aggregate months without any piecewise query sequence"),
    ],
    "claude-claude-haiku-5-5__grounder__wa-120__0": [
        spec("7-12", MODEL_SAVABLE, JOB_ANSWER, "all three detail open receipts already exposed Rating values in structured sample rows"),
    ],
    "codex-gpt-5.6-luna__grounder__wa-120__0": [
        spec("2-5", MODEL_SAVABLE, JOB_DESTINATION, "wrong Catalog>Reviews guess and recovery; review destination could be chosen from admin menu semantics"),
        spec("7-13", TOOL_FIXED, "", "correct nested Marketing>User Content>Reviews open was partial pre-fix; round-4 nested navigation reaches it"),
        spec("17-19", MODEL_SAVABLE, JOB_ANSWER, "rating values were already present in detail-page records; extra snapshots/no-op click are removable"),
    ],
    "codex-gpt-5.6-luna__grounder__wa-213__0": [
        spec("2-7", MODEL_SAVABLE, JOB_DESTINATION, "catalog detour was a wrong semantic destination for a review-grid task"),
        spec("9-11", MODEL_SAVABLE, JOB_DESTINATION, "direct review destination removes menu expansion/re-observation calls"),
        spec("12", MODEL_SAVABLE, JOB_COLLECTION, "Rating was not an exposed grid column; correct available columns were observable"),
        spec("15-16,21-22", TOOL_FIXED, "", "stale click failures and their re-observation slots are covered by round-4 exact-ref handling"),
        spec("18-20", OTHER_WASTE, "", "redundant detail reorientation/back navigation after the rating page was already open"),
    ],
    "claude-claude-haiku-5-5__grounder__wa-210__0": [
        spec("2", MODEL_SAVABLE, JOB_DESTINATION, "ambiguous Customers>All Customers open could have been the exact customer-grid destination first try"),
    ],
    "codex-gpt-5.6-luna__grounder__wa-210__0": [
        spec("3-5", MODEL_SAVABLE, JOB_DESTINATION, "direct Customers>All Customers destination removes menu search/click/re-observation"),
    ],
    "claude-claude-haiku-5-5__grounder__wa-238__0": [
        spec("3-23", TOOL_FIXED, "", "search/action aliases, stale keys, nested PS4 category traversal and collection identity loop repaired in round 4"),
        spec("3-15", MODEL_SAVABLE, JOB_DESTINATION, "after the executor repair, semantic PS4→PlayStation 4 category resolution would avoid the search detour rather than merely repair it"),
        spec("25-35", TOOL_FIXED, "", "pager identity loss, partial global sort and repeated collection rediscovery are round-4 collection fixes"),
        spec("36", NECESSARY, "", "product-page observation before the final product click"),
    ],
    "codex-gpt-5.6-luna__grounder__wa-238__0": [
        spec("2,4-6", TOOL_FIXED, "", "fill/key aliases and stale Enter loop are round-4 action-contract repairs"),
        spec("10-14", TOOL_FIXED, "", "nested Video Games/PS4/Accessories traversal and category scope are round-4 navigation fixes"),
        spec("2-10", MODEL_SAVABLE, JOB_DESTINATION, "the search-first detour was the wrong destination decision; the oracle binds PS4 accessories to the games category path"),
        spec("14", NECESSARY, "", "the exact category-plus-sort open is the retained post-fix navigation operation"),
    ],
    "claude-claude-haiku-5-5__grounder__wa-273__0": [
        spec("2-16", TOOL_FIXED, "", "round-4 verified exact Accent Furniture leaf plus numeric price range in one open"),
    ],
    "codex-gpt-5.6-luna__grounder__wa-273__0": [
        spec("3-16", TOOL_FIXED, "", "round-4 nested category/range open removes manual category and advanced-search recovery"),
    ],
    "claude-claude-haiku-5-5__grounder__wa-275__0": [
        spec("3-8", TOOL_FIXED, "", "type-after-click stale chain and Enter aliases are round-4 action repairs"),
    ],
    "codex-gpt-5.6-luna__grounder__wa-275__0": [
        spec("6-7", TOOL_FIXED, "", "uppercase/ref key aliases and stale handling are round-4 action repairs"),
    ],
    "claude-claude-haiku-5-5__grounder__wa-282__0": [
        spec("2-3", TOOL_FIXED, "", "search-field click/type stale chain is covered by round-4 exact-ref handling"),
    ],
    "codex-gpt-5.6-luna__grounder__wa-282__0": [
        spec("5-8", TOOL_FIXED, "", "uppercase Enter/stale recovery loop is covered by round-4 key canonicalisation"),
    ],
    "claude-claude-haiku-5-5__grounder__wa-284__0": [
        spec("4-11,15-16", TOOL_FIXED, "", "search typing, click staleness and search-result collection identity/sort errors are round-4 repairs"),
    ],
    "codex-gpt-5.6-luna__grounder__wa-284__0": [
        spec("4-8,11,16", TOOL_FIXED, "", "fill/key aliases, stale Enter and select-option friction are round-4 action repairs"),
        spec("12-15", TOOL_FIXED, "", "these observations/reopens are the recovery tail of the page-9 unknown_collection failure repaired by round-4 collection identity"),
        spec("19", NECESSARY, "", "after choosing price sorting, selecting ascending direction is a required UI operation"),
        spec("21-22", MODEL_SAVABLE, JOB_DESTINATION, "the shoe-rack query/backtracking detour was a wrong destination formulation; the goal and visible search state favored the original shoe-storage result set"),
    ],
    "claude-claude-haiku-5-5__grounder__wa-290__0": [
        spec("4", MODEL_SAVABLE, JOB_COLLECTION, "valid order-status/date filter operator was bindable without the invalid query"),
    ],
    "claude-claude-haiku-5-5__grounder__wa-335__0": [],
    "codex-gpt-5.6-luna__grounder__wa-335__0": [],
    "claude-claude-haiku-5-5__grounder__wa-345__0": [
        spec("4", MODEL_SAVABLE, JOB_ANSWER, "complete three-row review capture already made the April count observable"),
    ],
    "codex-gpt-5.6-luna__grounder__wa-345__0": [
        spec("3-6", MODEL_SAVABLE, JOB_DESTINATION, "direct Marketing>All Reviews binding removes menu expansion and orientation snapshots"),
    ],
    "claude-claude-haiku-5-5__grounder__wa-387__0": [
        spec("3-8", TOOL_FIXED, "", "stale type plus press/Enter alias loop is a round-4 action repair"),
        spec("11-12,17-18", MODEL_SAVABLE, JOB_NAVIGATOR, "the needed product/review collection was not exposed at those points; the correct next step was to use the visible product/review controls rather than invent reads"),
        spec("21-23", MODEL_SAVABLE, JOB_ANSWER, "complete customer-review rows already contained authors and ratings; returning to search added no information"),
    ],
    "codex-gpt-5.6-luna__grounder__wa-387__0": [
        spec("2", MODEL_SAVABLE, JOB_COLLECTION, "the goal names EYZUTAK phone cases; reading unrelated home-page showcases was a wrong collection choice"),
        spec("4,6-8", TOOL_FIXED, "", "fill/key aliases and stale Enter recovery are round-4 action repairs"),
    ],
    "codex-gpt-5.6-luna__grounder__wa-24__0": [
        spec("7-8", TOOL_FIXED, "", "exact stale-ref re-resolution removes the recovery click/observation"),
        spec("10", MODEL_SAVABLE, JOB_ANSWER, "the prior Customer Reviews read already exposed the two visible reviews; repeating a narrower projection added no evidence"),
    ],
    "codex-gpt-5.6-luna__grounder__wa-243__0": [
        spec("2-3", MODEL_SAVABLE, JOB_DESTINATION, "correct review destination was chosen only after menu probing; semantic destination binding removes the probe"),
        spec("5-8", TOOL_FIXED, "", "correct nested MARKETING>User Content>Reviews open was partial pre-fix; round-4 nested navigation reaches it"),
        spec("9", MODEL_SAVABLE, JOB_NAVIGATOR, "arrived review grid already exposed the collection used by the next read_rows call"),
    ],
    "codex-gpt-5.6-luna__grounder__wa-290__0": [
        spec("3-5", MODEL_SAVABLE, JOB_DESTINATION, "direct SALES>Orders binding removes menu clicks and orientation snapshot"),
        spec("6", MODEL_SAVABLE, JOB_COLLECTION, "the required cancellation aggregate was bindable directly; the unfiltered 200-row scan was not needed"),
    ],
    "codex-gpt-5.6-luna__grounder__wa-43__0": [
        spec("3-13", TOOL_FIXED, "", "incorrect guessed report URLs plus stale menu recovery are superseded by round-4 nested navigation evidence"),
    ],
    "claude-claude-haiku-5-5__grounder__wa-6__0": [
        spec("3-16,18-22", TOOL_FIXED, "", "batch fill, select alias/support, stale cascade, keyboard workarounds and corrected report headers are round-4 repairs"),
        spec("3,5", NECESSARY, "", "one form observation and one batch-fill slot remain necessary in the post-fix path"),
    ],
    "codex-gpt-5.6-luna__grounder__wa-6__0": [
        spec("3-5,9-16,23,26-27", TOOL_FIXED, "", "batch fill, select/key aliases, stale cascade and corrected Bestsellers headers are round-4 repairs"),
        spec("2-3,5", MODEL_SAVABLE, JOB_DESTINATION, "Bestsellers is named by the goal; probing REPORTS and re-orienting before the correct open is destination-binding waste"),
        spec("4", MODEL_SAVABLE, JOB_COLLECTION, "the goal names best-selling products; the dashboard table was the wrong collection"),
        spec("7,17", NECESSARY, "", "one form observation and one batch-fill slot remain necessary in the post-fix path"),
        spec("8-16,18-24,26-27", TOOL_FIXED, "", "select/key/fill aliases, keyboard workarounds, batch-fill collapse and corrected report headers remove these retry slots"),
    ],
    "claude-claude-haiku-5-5__grounder__wa-705__0": [
        spec("7-8", TOOL_FIXED, "", "stale Show Report click and re-observation are round-4 exact-ref repairs"),
        spec("10", TOOL_FIXED, "", "broken report header extraction invented data-valued columns; round-4 returns real headers"),
    ],
    "codex-gpt-5.6-luna__grounder__wa-705__0": [
        spec("6", TOOL_FIXED, "", "fill alias is accepted by the round-4 action normaliser"),
        spec("14-15", TOOL_FIXED, "", "broken report header extraction and re-observation are repaired in round 4"),
    ],
    "claude-claude-haiku-5-5__grounder__wa-793__0": [
        spec("5-18,22-40,43-49", TOOL_FIXED, "", "cart stale refs, nested men-clothing/range navigation and collection identity loops are round-4 repairs"),
        spec("53-71", TOOL_FIXED, "", "opaque size-widget typing/select/keyboard loop is replaced by round-4 individual option exposure"),
        spec("43,45,48", NECESSARY, "", "one corrective cart click, one category open and one collection-read slot remain in the post-fix path"),
        spec("44,46-47,49-71", TOOL_FIXED, "", "exact cart retry plus collection identity and traversal failures collapse the manual page/limit loop"),
    ],
    "codex-gpt-5.6-luna__grounder__wa-793__0": [
        spec("15-19,45-48", TOOL_FIXED, "", "cart remove/control stale loop is covered by round-4 exact-identity rebinding"),
        spec("26-40", TOOL_FIXED, "", "men clothing collection identity, range traversal and limit-select friction are round-4 repairs"),
        spec("61-80", TOOL_FIXED, "", "size radio options are now individually exposed with set_checked; keyboard/type/click_at loop is removed"),
    ],
}


def manual_specs_for(rid: str, arm: str) -> list[tuple[set[int], LabelSpec]]:
    return MANUAL_GROUNDER.get(rid, []) if arm == "grounder" else []


def label_calls(calls: list[Call], arm: str) -> list[dict[str, Any]]:
    by_n = {call.n: call for call in calls}
    assigned: dict[int, LabelSpec] = {}
    for call in calls:
        assigned[call.n] = automatic_label(call, calls, arm)
    rid = calls[0].rid if calls else ""
    for numbers, label in manual_specs_for(rid, arm):
        for n in numbers:
            if n in by_n:
                assigned[n] = label
    rows: list[dict[str, Any]] = []
    for call in calls:
        label = assigned[call.n]
        evidence = compact_json(call.args, 180)
        if call.is_error:
            parsed = parse_result(call.result)
            detail = nested_find(parsed, "detail")
            if detail:
                evidence += " | error: " + str(detail)[:160]
        else:
            parsed = parse_result(call.result)
            data = parsed.get("data") if isinstance(parsed, dict) else None
            if isinstance(data, dict):
                bits = []
                if data.get("status"):
                    bits.append("status=" + str(data.get("status")))
                if isinstance(data.get("coverage"), dict):
                    cov = data["coverage"]
                    bits.append(f"coverage={cov.get('seen')}/{cov.get('total')}")
                if isinstance(data.get("sample_row"), dict):
                    bits.append("sample_row=" + compact_json(data["sample_row"], 120))
                if bits:
                    evidence += " | result: " + "; ".join(bits)
        rows.append(
            {
                "rid": rid,
                "arm": arm,
                "call_n": call.n,
                "tool": call.name,
                "class": label.cls if label.cls != MODEL_SAVABLE else f"{MODEL_SAVABLE}:{label.job}",
                "job": label.job,
                "rationale": label.rationale,
                "evidence": evidence,
                "error_code": call.error_code,
                "input_tokens_at_turn": call.input_tokens,
                "chars": call.chars,
            }
        )
    return rows


def load_attempts(log_dir: Path, scores_path: Path) -> dict[str, list[dict[str, Any]]]:
    scores = load_scores(scores_path)
    out: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(log_dir.glob("*.server.jsonl")):
        rid = path.name.removesuffix(".server.jsonl")
        if rid not in scores:
            continue
        calls = load_server_calls(path)
        token_values = estimate_call_input_tokens(log_dir, scores, rid, calls)
        calls = [
            Call(c.rid, c.n, c.name, c.args, c.is_error, c.chars, c.result, c.error_code, token_values[i])
            for i, c in enumerate(calls)
        ]
        arm = str(scores[rid]["arm"])
        rows = label_calls(calls, arm)
        for row in rows:
            row["task"] = str(scores[rid].get("task") or "")
            row["family"] = str(scores[rid].get("family") or "")
            row["site"] = str(scores[rid].get("site") or "")
        out[rid] = rows
    return out


def projection_for(rows: list[dict[str, Any]], official_calls: int, official_input_tokens: int) -> dict[str, int]:
    by_class: dict[str, dict[str, int]] = defaultdict(lambda: {"calls": 0, "tokens": 0})
    for row in rows:
        base = row["class"].split(":", 1)[0]
        by_class[base]["calls"] += 1
        by_class[base]["tokens"] += int(row["input_tokens_at_turn"])
    tool = by_class[TOOL_FIXED]
    model = by_class[MODEL_SAVABLE]
    return {
        "official_calls": official_calls,
        "official_input_tokens": official_input_tokens,
        "after_tool_fixed_calls": official_calls - tool["calls"],
        "after_tool_fixed_input_tokens": official_input_tokens - tool["tokens"],
        "after_tool_and_model_calls": official_calls - tool["calls"] - model["calls"],
        "after_tool_and_model_input_tokens": official_input_tokens - tool["tokens"] - model["tokens"],
    }


def summarize(rows_by_rid: dict[str, list[dict[str, Any]]], scores: dict[str, dict[str, Any]]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for arm in ["grounder", "pw-mcp"]:
        rows = [row for rid_rows in rows_by_rid.values() for row in rid_rows if row["arm"] == arm]
        total_calls = len(rows)
        total_tokens = sum(int(scores.get(rid, {}).get("input_tokens") or 0) for rid in rows_by_rid if scores.get(rid, {}).get("arm") == arm)
        attributed = sum(int(row["input_tokens_at_turn"]) for row in rows)
        classes: dict[str, dict[str, int]] = defaultdict(lambda: {"calls": 0, "tokens": 0})
        for row in rows:
            base = row["class"].split(":", 1)[0]
            classes[base]["calls"] += 1
            classes[base]["tokens"] += int(row["input_tokens_at_turn"])
            if row["job"]:
                key = "MODEL_SAVABLE:" + row["job"]
                classes[key]["calls"] += 1
                classes[key]["tokens"] += int(row["input_tokens_at_turn"])
        arm_rids = [rid for rid in rows_by_rid if scores.get(rid, {}).get("arm") == arm]
        projections: dict[str, Any] = {}
        for scenario, exclude_wa793 in [("all", False), ("without_wa793", True)]:
            scenario_rids = [rid for rid in arm_rids if not (exclude_wa793 and "__wa-793__" in rid)]
            scenario_rows = [row for rid in scenario_rids for row in rows_by_rid[rid]]
            official_calls = sum(int(scores.get(rid, {}).get("tool_calls") or 0) for rid in scenario_rids)
            official_tokens = sum(int(scores.get(rid, {}).get("input_tokens") or 0) for rid in scenario_rids)
            projections[scenario] = projection_for(scenario_rows, official_calls, official_tokens)
        summary[arm] = {
            "calls": total_calls,
            "input_tokens": total_tokens,
            "attributed_call_input_tokens": attributed,
            "by_class": dict(classes),
            "projections": projections,
        }
    return summary


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    with path.open("w") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def main() -> None:
    root = Path("runs/webarena/explore128")
    out_dir = Path("runs/model-oracle")
    out_dir.mkdir(parents=True, exist_ok=True)
    rows_by_rid = load_attempts(root / "logs", root / "scores.jsonl")
    all_rows = [row for rid in sorted(rows_by_rid) for row in rows_by_rid[rid]]
    write_jsonl(out_dir / "labels.jsonl", all_rows)
    scores = load_scores(root / "scores.jsonl")
    summary = summarize(rows_by_rid, scores)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
