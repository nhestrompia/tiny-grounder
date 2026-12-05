"""Offline gap ledger for the WebArena pilot.

The module is deliberately stdlib-only.  It reads frozen pilot logs and dev-split
metadata; it does not touch the WebArena services or any test-split task body.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable

REPO = Path(__file__).resolve().parent.parent

INSPECT = {
    "read", "find", "observe", "inspect", "browser_snapshot", "browser_find",
    "browser_take_screenshot", "browser_network_requests",
}
INTERACT = {
    "click", "fill", "type", "select", "browser_click", "browser_type",
    "browser_fill_form", "browser_select_option", "browser_press_key",
}
NAVIGATE = {"go_back", "open", "navigate", "browser_navigate"}
EVALUATE = {"browser_evaluate", "evaluate"}
FINISH = {"done"}
ACTIONS = INTERACT | NAVIGATE | EVALUATE

MONTHS = "january|february|march|april|may|june|july|august|september|october|november|december"
DETAIL_RE = re.compile(
    r"\b(author|reviewer|nickname|posted by|rating|stars?|selected|checked|state|email|phone|price|date|status|sku|column)\b",
    re.I,
)
PAGE_RE = re.compile(r"\b(next page|page\s*(2|two|next)|pagination|per page|pager)\b", re.I)
GENERIC_CHECK_RE = re.compile(
    r"\b(confirm|current|what changed|after (the )?(click|action|filter)|active filter|show current|records count)\b",
    re.I,
)
EXHAUSTIVE_RE = re.compile(r"\b(every|all)\b", re.I)
POPULATION_NOUN_RE = re.compile(r"\b(rows?|orders?|reviews?|customers?|items?)\b", re.I)
CONTINUATION_RE = re.compile(r"\b(not yet listed|starting|remaining|rest of the list|through [a-z])\b", re.I)
POPULATION_LIST_RE = re.compile(r"\b(rows|orders|reviews|customers|items|grid)\b", re.I)


@dataclass
class Call:
    n: int
    raw_n: int
    name: str
    args: dict[str, Any]
    result: str
    is_error: bool
    chars: int

    @property
    def url(self) -> str:
        m = re.search(r"(?:^|\n)(?:url:|- Page URL:)\s*(\S+)", self.result)
        return m.group(1) if m else ""


@dataclass
class RepeatLoop:
    tool: str
    calls: list[int]
    canonical_args: str

    @property
    def total_calls(self) -> int:
        return len(self.calls)

    @property
    def excess_calls(self) -> int:
        return max(0, len(self.calls) - 1)


def load_calls(path: Path) -> list[Call]:
    out: list[Call] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            if row.get("type") != "call":
                continue
            raw_n = int(row.get("n", len(out) + 1))
            out.append(Call(
                n=len(out) + 1,
                raw_n=raw_n,
                name=row.get("name", ""),
                args=row.get("args") or {},
                result=str(row.get("result") or ""),
                is_error=bool(row.get("is_error")),
                chars=int(row.get("chars") or len(str(row.get("result") or ""))),
            ))
    return out


def purpose(name: str) -> str:
    if name in INSPECT:
        return "inspect"
    if name in INTERACT:
        return "interact"
    if name in NAVIGATE:
        return "navigate"
    if name in EVALUATE:
        return "evaluate"
    if name in FINISH:
        return "finish"
    return "other"


def _replace_entities(text: str) -> str:
    text = re.sub(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b", " <date> ", text)
    text = re.sub(rf"\b(?:{MONTHS})(?:\s+\d{{1,2}}(?:,\s*|\s+)\d{{2,4}}|\s+\d{{4}})?\b", " <month> ", text, flags=re.I)
    text = re.sub(r"\b0{3,}\d+\b", " <orderid> ", text)
    text = re.sub(r"\b\d+(?:\.\d+)?\b", " <num> ", text)
    text = re.sub(r'"([^"\\]|\\.)*"' , ' " <quoted> " ', text)
    text = re.sub(r"\b(?:[A-Z][a-z]+(?:\s+|$)){2,5}", " <entity> ", text)
    text = re.sub(r"\b[A-Z][a-z]+\b", " <entity> ", text)
    return text


def canonical_text(text: str) -> str:
    text = _replace_entities(str(text))
    text = text.lower()
    text = re.sub(r"[^a-z0-9<>]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def canonical_args(args: Any) -> str:
    if isinstance(args, dict):
        parts = []
        for key in sorted(args):
            if key in {"budget"}:
                continue
            parts.append(f"{key}:{canonical_args(args[key])}")
        return " ".join(parts)
    if isinstance(args, list):
        return " ".join(canonical_args(x) for x in args)
    if args is None:
        return ""
    return canonical_text(str(args))


def similar_args(a: dict[str, Any], b: dict[str, Any], threshold: float = 0.82) -> bool:
    ca, cb = canonical_args(a), canonical_args(b)
    if not ca and not cb:
        return True
    if ca == cb:
        return True
    return SequenceMatcher(None, ca, cb).ratio() >= threshold


def changes_state(call: Call) -> bool:
    if call.name not in ACTIONS:
        return False
    if not call.is_error:
        return True
    return call.name in {"click", "browser_click"} and "Execution context was destroyed" in call.result


def detect_repeat_loops(calls: Iterable[Call], min_len: int = 3, threshold: float = 0.82) -> list[RepeatLoop]:
    """Find same-tool near-identical call subsequences with no state change.

    Non-state-changing calls of other tools may occur between members.  A loop is
    counted only at length >= min_len.  Both total and excess calls are reported;
    removal estimates use the conservative excess count because one covered query
    or one correctly expanded row reply would still be needed.
    """
    ordered = sorted(calls, key=lambda c: c.n)
    segments: list[list[Call]] = []
    current: list[Call] = []
    for call in ordered:
        if changes_state(call):
            if current:
                segments.append(current)
            current = []
        else:
            current.append(call)
    if current:
        segments.append(current)

    loops: list[RepeatLoop] = []
    for segment in segments:
        by_tool: dict[str, list[Call]] = defaultdict(list)
        for call in segment:
            if purpose(call.name) in {"inspect", "interact"}:
                by_tool[call.name].append(call)
        for tool, seq in by_tool.items():
            active: list[Call] = []
            for call in seq:
                if active and similar_args(active[-1].args, call.args, threshold):
                    active.append(call)
                else:
                    if len(active) >= min_len:
                        loops.append(RepeatLoop(tool, [x.n for x in active], canonical_args(active[0].args)))
                    active = [call]
            if len(active) >= min_len:
                loops.append(RepeatLoop(tool, [x.n for x in active], canonical_args(active[0].args)))
    return loops


def arg_text(call: Call) -> str:
    parts: list[str] = []
    def walk(x: Any) -> None:
        if isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
        elif x is not None:
            parts.append(str(x))
    walk(call.args)
    return " ".join(parts)


def parse_inspected_links(result: str) -> dict[int, dict[str, str]]:
    links: dict[int, dict[str, str]] = {}
    lines = result.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"\s*(\d+)\|link\|([^|\n]+)\|", line)
        if not m:
            continue
        block = [line]
        for follow in lines[i + 1:i + 12]:
            if re.match(r"\s*\d+\|", follow):
                break
            block.append(follow)
        text = "\n".join(block)
        href_m = re.search(r"href:\s*(\S+)", text)
        links[int(m.group(1))] = {"text": m.group(2).strip(), "href": href_m.group(1) if href_m else ""}
    return links


def raw_tokens(text: str) -> set[str]:
    stop = {
        "the", "and", "for", "with", "all", "any", "this", "that", "list", "listing", "every",
        "show", "find", "what", "current", "page", "grid", "records", "record", "count", "number",
    }
    return {x for x in re.findall(r"[a-z0-9]+", text.lower()) if len(x) >= 4 and x not in stop}


def find_inspected_id(result: str) -> tuple[int, str] | None:
    m = re.match(r"\s*(\d+)\|([^|\n]+)\|([^\n]+)", result)
    if not m:
        return None
    return int(m.group(1)), " ".join(m.group(0).split())[:240]


def significant_tokens(text: str) -> set[str]:
    stop = {
        "the", "and", "for", "with", "all", "any", "this", "that", "review", "reviews",
        "row", "rows", "list", "show", "find", "what", "current", "page", "product",
        "author", "reviewer", "nickname", "posted", "rating", "star", "stars", "selected", "checked",
        "state", "email", "phone", "price", "date", "status", "sku", "column",
    }
    return {x for x in re.findall(r"[a-z0-9]+", canonical_text(text)) if len(x) >= 4 and x not in stop}


def query_overlap(a: str, b: str) -> bool:
    ta, tb = significant_tokens(a), significant_tokens(b)
    if not ta or not tb:
        return False
    return len(ta & tb) / max(1, min(len(ta), len(tb))) >= 0.34


def date_like_call(call: Call) -> bool:
    text = arg_text(call)
    return bool(re.search(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b", text) or re.search(rf"\b(?:{MONTHS})\b", text, re.I))


def estimate_removals(calls: list[Call], action_delta_include_navigation: bool = True) -> dict[str, Any]:
    """Conservative static replay estimates for five agreed interface fixes.

    Rules:
    a_row_group: (1) inspect within three calls after a find with no state change;
       (2) detail-seeking read/observe whose non-detail terms overlap an earlier
       inspection in the same no-action span, or whose quoted/exact phrase occurs
       in that earlier reply.  These are direct re-reads for fields a full row or
       group reply would already contain.
    b_query_coverage: excess calls in repeat loops; explicit page/pager/per-page
       calls; repeated date/month filter submissions after the first; contiguous
       extraction reads after those excess filters; and continuations of an
       explicitly exhaustive row scan.  One covered population query is still
       charged, so scan seeds and loop bases are not removed.
    c_open_url: repeat click attempts to an href after inspect has exposed that
       href and the first post-exposure click failed without changing state.  The
       first attempt is retained because direct navigation is still one call.
    d_action_delta: the first generic/empty inspection immediately after a
       successful action, or an explicit confirmation/count read after an action.
       This follows the design hypothesis that a change summary removes the
       follow-up orientation/confirmation observe.  Domain-specific extraction
       reads and later inspections are retained.
    e_done_validate: zero removed calls in these traces.  Validation changes the
       terminal outcome; because done ends the run there are no later retry calls
       to delete.  Malformed submissions are counted separately.
    Combined is the union of per-fix call indexes, not a sum.
    """
    ordered = sorted(calls, key=lambda c: c.n)
    loops = detect_repeat_loops(ordered)
    loop_excess: set[int] = set()
    loop_members: set[int] = set()
    for loop in loops:
        loop_members.update(loop.calls)
        loop_excess.update(loop.calls[1:])

    removals: dict[str, set[int]] = {k: set() for k in ["a_row_group", "b_query_coverage", "c_open_url", "d_action_delta", "e_done_validate"]}
    evidence: dict[str, dict[int, str]] = defaultdict(dict)
    links: dict[int, dict[str, str]] = {}
    inspected_at: dict[int, int] = {}
    last_action_pos = -1
    last_action_n = 0
    action_before_url = ""
    last_seen_url = ""
    prior_inspections: list[tuple[int, Call]] = []
    date_filter_positions: list[int] = []
    href_state: dict[str, str] = {}
    scan_seed: dict[str, Any] | None = None

    for pos, call in enumerate(ordered):
        text = arg_text(call)
        before_this_call_url = last_seen_url
        if purpose(call.name) == "inspect":
            prior_inspections.append((pos, call))

        if call.name == "inspect":
            link_info = parse_inspected_links(call.result)
            if link_info:
                links.update(link_info)
                for element_id in link_info:
                    inspected_at[element_id] = pos
                    href = link_info[element_id].get("href")
                    if href:
                        href_state.setdefault(href, "exposed")
            elif call.args.get("id") is not None:
                try:
                    eid = int(call.args["id"])
                    inspected_at[eid] = pos
                except (TypeError, ValueError):
                    pass

        if call.name == "inspect":
            recent_find = any(
                x.name == "find" and 0 < pos - xpos <= 3
                for xpos, x in prior_inspections[:-1]
            )
            if recent_find and pos - 1 > last_action_pos:
                removals["a_row_group"].add(call.n)
                evidence["a_row_group"][call.n] = "inspect follows find in same no-action span"

        if call.name in {"read", "observe"} and DETAIL_RE.search(text):
            matched = False
            for xpos, prior in prior_inspections[-6:-1]:
                if xpos <= last_action_pos:
                    continue
                prior_text = arg_text(prior) + "\n" + prior.result[:900]
                if query_overlap(text, prior_text):
                    matched = True
                    break
                quoted = re.findall(r"['\"]([^'\"]{8,120})['\"]", text)
                if any(q.lower() in prior.result.lower() for q in quoted):
                    matched = True
                    break
            if matched:
                removals["a_row_group"].add(call.n)
                evidence["a_row_group"][call.n] = "detail re-read overlaps earlier row evidence"

        if call.name in {"read", "observe"}:
            has_population_noun = bool(POPULATION_NOUN_RE.search(text))
            if EXHAUSTIVE_RE.search(text) and has_population_noun:
                scan_seed = {"pos": pos, "tokens": raw_tokens(text)}
            elif scan_seed is not None and pos > int(scan_seed["pos"]):
                overlap = raw_tokens(text) & set(scan_seed["tokens"])
                population_scan_shape = bool(POPULATION_LIST_RE.search(text) or EXHAUSTIVE_RE.search(text) or CONTINUATION_RE.search(text))
                if population_scan_shape and (len(overlap) >= 2 or CONTINUATION_RE.search(text)):
                    removals["b_query_coverage"].add(call.n)
                    evidence["b_query_coverage"][call.n] = "continuation of explicit exhaustive row scan"

        if call.n in loop_excess and purpose(call.name) == "inspect":
            removals["b_query_coverage"].add(call.n)
            evidence["b_query_coverage"][call.n] = "excess repeat-loop member"

        if PAGE_RE.search(text):
            removals["b_query_coverage"].add(call.n)
            evidence["b_query_coverage"][call.n] = "explicit pagination/per-page request"

        if call.name in {"click", "browser_click"} and call.args.get("id") is not None:
            try:
                eid = int(call.args["id"])
            except (TypeError, ValueError):
                eid = -1
            label = links.get(eid, {}).get("text", "")
            if PAGE_RE.search(label):
                removals["b_query_coverage"].add(call.n)
                evidence["b_query_coverage"][call.n] = f"click on pager control {label!r}"
            href = links.get(eid, {}).get("href", "")
            if href:
                state = href_state.get(href, "")
                if state == "failed-open":
                    removals["c_open_url"].add(call.n)
                    evidence["c_open_url"][call.n] = f"repeat click after exposed href failed: {href}"
                elif state == "exposed":
                    href_state[href] = "closed" if changes_state(call) else "failed-open"

        if call.name in {"fill", "type"} and date_like_call(call):
            date_filter_positions.append(pos)

        if purpose(call.name) == "inspect" and last_action_pos >= 0 and pos == last_action_pos + 1:
            semantic = " ".join(str(call.args.get(k) or "") for k in ("query", "goal", "text"))
            empty = not canonical_text(semantic)
            explicit_check = bool(semantic.strip()) and (bool(GENERIC_CHECK_RE.search(semantic)) or len(canonical_text(semantic)) < 5)
            same_url = bool(action_before_url and call.url and call.url == action_before_url)
            if (empty and (action_delta_include_navigation or same_url)) or explicit_check:
                removals["d_action_delta"].add(call.n)
                evidence["d_action_delta"][call.n] = "generic empty post-action follow-up read" if empty else "explicit post-action confirmation/count read"

        if changes_state(call):
            last_action_pos = pos
            last_action_n = call.n
            action_before_url = before_this_call_url
            prior_inspections = []

        if call.url:
            last_seen_url = call.url

    if len(date_filter_positions) >= 3:
        for fill_pos in date_filter_positions[1:]:
            fill_n = ordered[fill_pos].n
            removals["b_query_coverage"].add(fill_n)
            evidence["b_query_coverage"][fill_n] = "excess date/month population filter"
            follow_pos = fill_pos + 1
            while follow_pos < len(ordered) and purpose(ordered[follow_pos].name) == "inspect":
                follow_n = ordered[follow_pos].n
                removals["b_query_coverage"].add(follow_n)
                evidence["b_query_coverage"][follow_n] = "extraction read after excess date/month filter"
                follow_pos += 1

    malformed_done = []
    valid_done = []
    for call in ordered:
        if call.name != "done":
            continue
        answer = call.args.get("answer")
        try:
            json.loads(answer if isinstance(answer, str) else json.dumps(answer))
            valid_done.append(call.n)
        except Exception as exc:
            malformed_done.append({"call": call.n, "error": str(exc)})

    combined: set[int] = set().union(*removals.values()) if removals else set()
    return {
        "fixes": {k: sorted(v) for k, v in removals.items()},
        "combined": sorted(combined),
        "counts": {k: len(v) for k, v in removals.items()} | {"combined": len(combined)},
        "evidence": {k: {str(n): msg for n, msg in sorted(v.items())} for k, v in evidence.items()},
        "loops": [asdict(x) | {"total_calls": x.total_calls, "excess_calls": x.excess_calls} for x in loops],
        "loop_calls_total": sum(x.total_calls for x in loops),
        "loop_excess_calls": sum(x.excess_calls for x in loops),
        "malformed_done": malformed_done,
        "valid_done": valid_done,
        "last_action_n": last_action_n,
    }


def claude_prompt_tokens(agent_log: Path, calls: list[Call]) -> list[float] | None:
    if not agent_log.exists():
        return None
    seen: set[tuple[str, str]] = set()
    events: list[tuple[str, str, float]] = []
    with agent_log.open(encoding="utf-8") as f:
        for line in f:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("type") != "assistant":
                continue
            msg = row.get("message") or {}
            usage = msg.get("usage") or {}
            value = float(
                usage.get("input_tokens", 0)
                + usage.get("cache_creation_input_tokens", 0)
                + usage.get("cache_read_input_tokens", 0)
            )
            for item in msg.get("content") or []:
                if item.get("type") != "tool_use":
                    continue
                key = (str(msg.get("id")), str(item.get("id")))
                if key in seen:
                    continue
                seen.add(key)
                name = str(item.get("name") or "").split("__")[-1]
                events.append((name, key[0], value))

    assigned: list[tuple[str, str, float]] = []
    cursor = 0
    for call in calls:
        found = None
        for pos in range(cursor, len(events)):
            if events[pos][0] == call.name:
                found = pos
                break
        if found is None:
            return None
        assigned.append(events[found])
        cursor = found + 1
    if len(assigned) != len(calls) or not assigned or min(x[2] for x in assigned) <= 0:
        return None

    multiplicity = Counter(msg_id for _, msg_id, _ in assigned)
    return [value / max(1, multiplicity[msg_id]) for _, msg_id, value in assigned]


def cumulative_prefix_tokens(calls: list[Call], total_input: float) -> list[float]:
    n = len(calls)
    if n == 0:
        return []
    increments = [max(8.0, c.chars / 4.0 + 24.0) for c in calls]
    suffix_cost = sum((n - i - 1) * inc for i, inc in enumerate(increments))
    base = max(900.0, (float(total_input) - suffix_cost) / n)
    out = []
    prefix = base
    for i in range(n):
        out.append(prefix)
        prefix += increments[i]
    return out


def prompt_tokens_for_run(run_id: str, agent: str, calls: list[Call], summary: dict[str, Any], logs_dir: Path) -> tuple[list[float], str]:
    total = float(summary.get("input_tokens") or 0)
    if agent.startswith("claude"):
        raw = claude_prompt_tokens(logs_dir / f"{run_id}.agent.jsonl", calls)
        if raw:
            scale = total / sum(raw) if sum(raw) > 0 else 1.0
            return [x * scale for x in raw], "claude-per-call-usage-normalized"
    return cumulative_prefix_tokens(calls, total), "cumulative-prefix-approximation"


H = "claude-haiku-5-5"
L = "gpt-5.6-luna"
CURATED_RECODE = [
    dict(agent=H, task="wa-22", direction="pw-success-exact-fail", classification="answer-format", first_call=41, needle="error_details", pw_support=["evaluate 4-6,9,11,13 for full-review coverage", "navigate-by-url 8,10,12"], note="done JSON is an unterminated string; the retrieved status itself matches the winner"),
    dict(agent=H, task="wa-23", direction="pw-success-exact-fail", classification="missing-row-association", first_call=6, needle="Best screen protectors", pw_support=["snapshot subtree 6", "navigate-by-url 7", "snapshot 8"], note="matching review text and rating appear without Rachel/T. Gannon"),
    dict(agent=H, task="wa-111", direction="pw-success-exact-fail", classification="pagination/population", first_call=13, needle="Purchase Date: 2/01/2022 - 11/30/2022", pw_support=["evaluate 7,9,13 for grouped population"], note="manual month-by-month row reading truncates the population and exhausts the budget"),
    dict(agent=H, task="wa-119", direction="pw-success-exact-fail", classification="missing-state", first_call=25, needle="23|other|★|Rating", pw_support=["find 8", "snapshot subtree 9", "screenshot 10,13,16"], note="edit form exposes star glyphs but no checked value"),
    dict(agent=H, task="wa-214", direction="pw-success-exact-fail", classification="missing-state", first_call=38, needle="23|other|★|Rating", pw_support=["evaluate 13,16 for checked rating inputs"], note="same unchecked star-only control group"),
    dict(agent=H, task="wa-240", direction="pw-success-exact-fail", classification="navigation", first_call=8, needle="refused: the element", pw_support=["navigate-by-url 9,11,13"], note="correct category link is visible but stale after client-side page changes"),
    dict(agent=H, task="wa-272", direction="pw-success-exact-fail", classification="navigation", first_call=22, needle="$0.00 - $99.99", pw_support=["navigate-by-url 3,5", "evaluate 2,6"], note="only fixed price buckets are exposed; winner constructed price=0-78"),
    dict(agent=H, task="wa-368", direction="pw-success-exact-fail", classification="answer-format", first_call=19, needle="error_details", pw_support=["navigate-by-url 2,3,5,8", "find/snapshot coverage"], note="same NOT_FOUND outcome but malformed done JSON"),
    dict(agent=H, task="wa-388", direction="pw-success-exact-fail", classification="missing-row-association", first_call=10, needle="Cute but only for a short time", pw_support=["evaluate 12,14-16"], note="second 40% review body appears without N Randall"),
    dict(agent=L, task="wa-1", direction="pw-success-exact-fail", classification="wrong-column/field", first_call=10, needle="Quest Lumaflex", pw_support=["snapshot 8,17,19"], note="report rows are product rows, while the asked brand requires a different grouping/field"),
    dict(agent=L, task="wa-23", direction="pw-success-exact-fail", classification="missing-row-association", first_call=3, needle="Great screen protector Rating 100%", pw_support=["snapshot subtree 5"], note="review text/rating visible without reviewer identity"),
    dict(agent=L, task="wa-41", direction="pw-success-exact-fail", classification="wrong-column/field", first_call=1, needle="tanks 23 1 > hollister 1 19", pw_support=["snapshot 1"], note="agent chose Results leader tanks rather than Uses leader hollister"),
    dict(agent=L, task="wa-111", direction="pw-success-exact-fail", classification="pagination/population", first_call=14, needle="07/2022 Jane Smith 2", pw_support=["evaluate 11-14"], note="customer-month rows and repeated date filters do not yield covered monthly totals"),
    dict(agent=L, task="wa-119", direction="pw-success-exact-fail", classification="missing-state", first_call=9, needle="23|other|★|Rating", pw_support=["evaluate 11,13,15"], note="correct review edit form reached, checked rating unavailable; final answer misread 4 as 5"),
    dict(agent=L, task="wa-199", direction="pw-success-exact-fail", classification="wrong-column/field", first_call=11, needle="showing 2 of 203 passages", pw_support=["snapshot 5,7"], note="sort/scope ambiguity over an incomplete order population led to 065 rather than 299"),
    dict(agent=L, task="wa-240", direction="pw-success-exact-fail", classification="navigation", first_call=8, needle="refused: the element", pw_support=["click/snapshot chain 4-15"], note="correct href visible but repeated stale clicks; this control does not attribute the win to URL navigation"),
    dict(agent=L, task="wa-292", direction="pw-success-exact-fail", classification="pagination/population", first_call=10, needle="showing 10 of 202 passages", pw_support=["evaluate 8,13,15,16,18", "pager clicks 9-11"], note="first canceled-order read exposes 10 of 202 passages and starts per-name probing"),
    dict(agent=L, task="wa-330", direction="pw-success-exact-fail", classification="pagination/population", first_call=3, needle="000000180 3/11/23", pw_support=["navigate-by-url 8", "snapshot 9"], note="account summary exposes one March order, not the March population"),
    dict(agent=L, task="wa-338", direction="pw-success-exact-fail", classification="no-done", first_call=42, needle="Unknown element 49", pw_support=["navigate-by-url/evaluate order loop 11-52", "done 53"], note="run ends by signal without done; underlying order-population search was also unresolved"),
    dict(agent=L, task="wa-388", direction="pw-success-exact-fail", classification="missing-row-association", first_call=7, needle="Cute but only for a short time", pw_support=["snapshot subtree 7,9"], note="N Randall is absent from the exposed review row"),
    dict(agent=H, task="wa-292", direction="exact-success-pw-fail", classification="negative-control-no-gap", first_call=None, needle="retrieved_data", pw_support=[], note="exact succeeds despite manual population scan; pw run itself never calls done"),
    dict(agent=H, task="wa-324", direction="exact-success-pw-fail", classification="negative-control-no-gap", first_call=17, needle="product_list_dir=asc", pw_support=[], note="exact confirms ascending URL; pw declared success on a state the scorer rejected"),
]

TEMPLATE_CLASSES: dict[int, dict[str, Any]] = {
    1355: {"primary": "state value", "labels": ["single-page lookup", "state value"], "rationale": "product rating is a control/visual state on one product page"},
    1356: {"primary": "row tuple", "labels": ["row tuple", "state value", "multi-page navigation"], "rationale": "reviewer names must stay bound to star-constrained review rows"},
    147: {"primary": "aggregate over population (multi-page)", "labels": ["aggregate over population (multi-page)", "derived/computed", "multi-page navigation"], "rationale": "sum order subtotals over a date-filtered order population"},
    155: {"primary": "row tuple", "labels": ["row tuple", "multi-page navigation"], "rationale": "locate a purchased order and read product attributes as one tuple"},
    160: {"primary": "aggregate over population (multi-page)", "labels": ["aggregate over population (multi-page)", "derived/computed", "multi-page navigation"], "rationale": "compute refund amounts over canceled orders"},
    169: {"primary": "derived/computed", "labels": ["row tuple", "derived/computed", "multi-page navigation"], "rationale": "find the latest matching product order across order history"},
    172: {"primary": "derived/computed", "labels": ["aggregate over population (multi-page)", "derived/computed", "multi-page navigation"], "rationale": "filter catalog by rating and budget before the purchase action"},
    188: {"primary": "aggregate over population (multi-page)", "labels": ["aggregate over population (multi-page)", "multi-page navigation"], "rationale": "enumerate sale items across the catalog or prove absence exhaustively"},
    204: {"primary": "aggregate over population (multi-page)", "labels": ["aggregate over population (multi-page)", "derived/computed"], "rationale": "collect matching products and derive min/max prices"},
    213: {"primary": "row tuple", "labels": ["row tuple", "derived/computed", "multi-page navigation"], "rationale": "select the newest order in a status class"},
    222: {"primary": "row tuple", "labels": ["row tuple", "multi-page navigation", "aggregate over population (multi-page)"], "rationale": "bind reviewer names to matching review bodies; negative instances require exhaustive review coverage"},
    234: {"primary": "aggregate over population (multi-page)", "labels": ["aggregate over population (multi-page)", "derived/computed", "row tuple"], "rationale": "rank customers by cancellation count, then read fields or derive totals"},
    244: {"primary": "aggregate over population (multi-page)", "labels": ["aggregate over population (multi-page)", "derived/computed", "row tuple", "state value"], "rationale": "identify minimum-sentiment reviewer and read customer identity"},
    248: {"primary": "aggregate over population (multi-page)", "labels": ["aggregate over population (multi-page)", "derived/computed"], "rationale": "count reviews over a date population"},
    249: {"primary": "row tuple", "labels": ["row tuple", "state value", "aggregate over population (multi-page)"], "rationale": "filter all matching reviews and keep title bound to checked rating"},
    250: {"primary": "row tuple", "labels": ["row tuple", "state value", "aggregate over population (multi-page)"], "rationale": "filter all matching reviews and keep title bound to checked rating"},
    270: {"primary": "aggregate over population (multi-page)", "labels": ["aggregate over population (multi-page)", "derived/computed", "multi-page navigation"], "rationale": "group all completed orders by month over a wide date range"},
    279: {"primary": "single-page lookup", "labels": ["single-page lookup", "derived/computed"], "rationale": "a date-scoped bestsellers report already ranks the answer rows"},
    285: {"primary": "single-page lookup", "labels": ["single-page lookup"], "rationale": "dashboard search-term table; the required column is explicit"},
    364: {"primary": "row tuple", "labels": ["row tuple", "single-page lookup"], "rationale": "one customer row supplies name and email for a phone key"},
    366: {"primary": "row tuple", "labels": ["row tuple", "derived/computed", "multi-page navigation"], "rationale": "select an order by temporal extreme/status and read one or more fields"},
}


def flatten_strings(x: Any) -> list[str]:
    out: list[str] = []
    def walk(v: Any) -> None:
        if isinstance(v, str):
            out.append(v)
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            out.append(str(v))
        elif isinstance(v, list):
            for y in v:
                walk(y)
        elif isinstance(v, dict):
            for y in v.values():
                walk(y)
    walk(x)
    return out


def compact_quote(text: str, needle: str = "", width: int = 210) -> str:
    clean = " ".join(str(text).split())
    if needle:
        pos = clean.lower().find(needle.lower())
        if pos >= 0:
            start = max(0, pos - 35)
            return clean[start:start + width]
    return clean[:width]


def load_rows_scores(pilot: Path) -> tuple[list[dict[str, Any]], dict[tuple[str, str, str], dict[str, Any]]]:
    rows = json.loads((pilot / "rows.json").read_text())
    scores = {}
    with (pilot / "scores.jsonl").open(encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            agent = row["agent"].split(":", 1)[-1]
            scores[(agent, row["arm"], row["task"])] = row
    return rows, scores


def summarize_purpose(rows: list[dict[str, Any]], scores: dict[tuple[str, str, str], dict[str, Any]], logs_dir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[(row["agent"], row["arm"])].append(row)
    for (agent, arm), items in sorted(grouped.items()):
        counts = Counter()
        loop_total = 0
        loop_excess = 0
        runs = 0
        missing = 0
        per_run = []
        for row in sorted(items, key=lambda r: int(r["task"][3:])):
            score = scores.get((agent, arm, row["task"]))
            if not score:
                continue
            path = logs_dir / f"{score['run']}.server.jsonl"
            if not path.exists():
                missing += 1
                continue
            calls = load_calls(path)
            runs += 1
            for call in calls:
                counts[purpose(call.name)] += 1
            est = estimate_removals(calls)
            loop_total += est["loop_calls_total"]
            loop_excess += est["loop_excess_calls"]
            per_run.append({"task": row["task"], "calls": len(calls), "loop_calls": est["loop_calls_total"], "loop_excess_calls": est["loop_excess_calls"]})
        total = sum(counts.values())
        out[f"{agent}|{arm}"] = {
            "runs": runs,
            "missing_logs": missing,
            "purpose_counts": dict(counts),
            "purpose_per_run": {k: round(v / max(1, runs), 2) for k, v in counts.items()},
            "calls_per_run": round(total / max(1, runs), 2),
            "repeat_loop_calls_total": loop_total,
            "repeat_loop_excess_calls": loop_excess,
            "repeat_loop_calls_per_run": round(loop_total / max(1, runs), 2),
            "repeat_loop_excess_per_run": round(loop_excess / max(1, runs), 2),
            "per_run": per_run,
        }
    return out


def discordant_entries(rows: list[dict[str, Any]], scores: dict[tuple[str, str, str], dict[str, Any]], logs_dir: Path) -> list[dict[str, Any]]:
    entries = []
    for spec in CURATED_RECODE:
        key = (spec["agent"], "find+observe[exact]", spec["task"])
        score = scores.get(key)
        if not score:
            continue
        exact_run = score["run"]
        exact_calls = load_calls(logs_dir / f"{exact_run}.server.jsonl")
        pw_score = scores.get((spec["agent"], "pw-mcp", spec["task"]))
        pw_run = pw_score["run"] if pw_score else ""
        call = next((c for c in exact_calls if c.n == spec["first_call"]), None) if spec["first_call"] else None
        if spec["classification"] == "answer-format" and call and call.name == "done":
            raw = str(call.args.get("answer"))
            try:
                json.loads(raw)
                parse_error = ""
            except Exception as exc:
                parse_error = str(exc)
            evidence = compact_quote(raw, spec["needle"], 240)
            if parse_error:
                evidence += f" … parse error: {parse_error}"
        elif call:
            evidence = compact_quote(call.result or str(call.args), spec["needle"])
        elif spec["first_call"] is None:
            done = next((c for c in reversed(exact_calls) if c.name == "done"), None)
            evidence = compact_quote(str(done.args.get("answer")) if done else "no done call", spec["needle"])
        else:
            evidence = "specified call not present"
        entries.append({
            **spec,
            "exact_run": exact_run,
            "pw_run": pw_run,
            "exact_official_score": scores[key]["score"],
            "pw_official_score": pw_score["score"] if pw_score else None,
            "evidence_quote": evidence,
        })
    return entries


def removal_estimates(rows: list[dict[str, Any]], scores: dict[tuple[str, str, str], dict[str, Any]], logs_dir: Path) -> dict[str, Any]:
    per_run = []
    for row in sorted((r for r in rows if r["arm"] == "find+observe[exact]"), key=lambda r: (r["agent"], int(r["task"][3:]))):
        score = scores.get((row["agent"], row["arm"], row["task"]))
        if not score:
            continue
        run_id = score["run"]
        calls = load_calls(logs_dir / f"{run_id}.server.jsonl")
        summary_path = logs_dir / f"{run_id}.json"
        summary = json.loads(summary_path.read_text()) if summary_path.exists() else {"input_tokens": row.get("tok", 0)}
        tokens, token_model = prompt_tokens_for_run(run_id, row["agent"], calls, summary, logs_dir)
        est = estimate_removals(calls)
        est_strict_d = estimate_removals(calls, action_delta_include_navigation=False)
        fix_data = {}
        for fix, ns in est["fixes"].items():
            saved = sum(tokens[c.n - 1] for c in calls if c.n in ns and 0 < c.n <= len(tokens))
            fix_data[fix] = {"calls_removed": len(ns), "percent_of_calls": round(100 * len(ns) / max(1, len(calls)), 1), "input_tokens_saved_est": round(saved)}
        combined_saved = sum(tokens[c.n - 1] for c in calls if c.n in set(est["combined"]) and 0 < c.n <= len(tokens))
        per_run.append({
            "agent": row["agent"],
            "task": row["task"],
            "run": run_id,
            "official_success": row["s"] == 1.0,
            "calls": len(calls),
            "input_tokens": int(summary.get("input_tokens") or row.get("tok") or 0),
            "token_model": token_model,
            "fixes": fix_data,
            "combined": {"calls_removed": len(est["combined"]), "percent_of_calls": round(100 * len(est["combined"]) / max(1, len(calls)), 1), "input_tokens_saved_est": round(combined_saved)},
            "strict_action_delta_sensitivity": {"calls_removed": len(est_strict_d["combined"]), "percent_of_calls": round(100 * len(est_strict_d["combined"]) / max(1, len(calls)), 1)},
            "removal_evidence": est["evidence"],
            "repeat_loops": est["loops"],
            "loop_calls_total": est["loop_calls_total"],
            "loop_excess_calls": est["loop_excess_calls"],
            "malformed_done": est["malformed_done"],
        })
    aggregate: dict[str, Any] = {}
    for agent in sorted({x["agent"] for x in per_run}):
        subset = [x for x in per_run if x["agent"] == agent]
        total_calls = sum(x["calls"] for x in subset)
        total_tokens = sum(x["input_tokens"] for x in subset)
        ag: dict[str, Any] = {"runs": len(subset), "calls": total_calls, "input_tokens": total_tokens, "fixes": {}}
        for fix in ["a_row_group", "b_query_coverage", "c_open_url", "d_action_delta", "e_done_validate"]:
            removed = sum(x["fixes"][fix]["calls_removed"] for x in subset)
            saved = sum(x["fixes"][fix]["input_tokens_saved_est"] for x in subset)
            ag["fixes"][fix] = {"calls_removed": removed, "percent_of_calls": round(100 * removed / max(1, total_calls), 1), "input_tokens_saved_est": saved, "percent_input_tokens": round(100 * saved / max(1, total_tokens), 1)}
        removed = sum(x["combined"]["calls_removed"] for x in subset)
        saved = sum(x["combined"]["input_tokens_saved_est"] for x in subset)
        ag["combined"] = {"calls_removed": removed, "percent_of_calls": round(100 * removed / max(1, total_calls), 1), "input_tokens_saved_est": saved, "percent_input_tokens": round(100 * saved / max(1, total_tokens), 1)}
        strict_removed = sum(x["strict_action_delta_sensitivity"]["calls_removed"] for x in subset)
        ag["strict_action_delta_sensitivity"] = {"calls_removed": strict_removed, "percent_of_calls": round(100 * strict_removed / max(1, total_calls), 1)}
        aggregate[agent] = ag
    total_calls = sum(x["calls"] for x in per_run)
    total_tokens = sum(x["input_tokens"] for x in per_run)
    overall: dict[str, Any] = {"runs": len(per_run), "calls": total_calls, "input_tokens": total_tokens, "fixes": {}}
    for fix in ["a_row_group", "b_query_coverage", "c_open_url", "d_action_delta", "e_done_validate"]:
        removed = sum(x["fixes"][fix]["calls_removed"] for x in subset) * 0  # overwritten below
        removed = sum(x["fixes"][fix]["calls_removed"] for x in per_run)
        saved = sum(x["fixes"][fix]["input_tokens_saved_est"] for x in per_run)
        overall["fixes"][fix] = {"calls_removed": removed, "percent_of_calls": round(100 * removed / max(1, total_calls), 1), "input_tokens_saved_est": saved, "percent_input_tokens": round(100 * saved / max(1, total_tokens), 1)}
    removed = sum(x["combined"]["calls_removed"] for x in per_run)
    saved = sum(x["combined"]["input_tokens_saved_est"] for x in per_run)
    overall["combined"] = {"calls_removed": removed, "percent_of_calls": round(100 * removed / max(1, total_calls), 1), "input_tokens_saved_est": saved, "percent_input_tokens": round(100 * saved / max(1, total_tokens), 1)}
    strict_removed = sum(x["strict_action_delta_sensitivity"]["calls_removed"] for x in per_run)
    overall["strict_action_delta_sensitivity"] = {"calls_removed": strict_removed, "percent_of_calls": round(100 * strict_removed / max(1, total_calls), 1)}
    return {"per_run": per_run, "by_agent": aggregate, "overall": overall}




def load_selected_dataset_objects(path: Path, wanted_ids: set[int]) -> list[dict[str, Any]]:
    """Parse only wanted top-level task objects from the pretty-printed dataset.

    Non-dev objects are discarded before JSON parsing so locked-test task
    definitions are never materialized or used.
    """
    selected: list[dict[str, Any]] = []
    buf: list[str] | None = None
    with path.open(encoding="utf-8") as f:
        for line in f:
            if buf is None:
                if line.startswith("  {"):
                    buf = [line]
                continue
            buf.append(line)
            if line.startswith("  }"):
                text = "".join(buf).rstrip().rstrip(",")
                buf = None
                m = re.search(r'"task_id"\s*:\s*(\d+)', text)
                if m and int(m.group(1)) in wanted_ids:
                    selected.append(json.loads(text))
    return selected


def evidence_capture_index(repo: Path) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = defaultdict(dict)
    for dirname in ["pages", "pages-all"]:
        root = repo / "runs/evidence" / dirname
        if not root.exists():
            continue
        for child in root.iterdir():
            if child.is_dir() and child.name.isdigit():
                out[int(child.name)][dirname] = len(list(child.glob("*.json")))
    results_path = repo / "runs/evidence/results.json"
    if results_path.exists():
        try:
            results = json.loads(results_path.read_text())
            for section in [results, *(results.get("sets", {}) or {}).values()]:
                if not isinstance(section, dict):
                    continue
                for row in section.get("unobservable", []) or []:
                    out[int(row["task"])]["evidence_note"] = row.get("reason", "unobservable")
                for row in section.get("no_pages", []) or []:
                    out[int(row["task"])].setdefault("evidence_note", row.get("reason", "no pages"))
        except Exception:
            pass
    return dict(out)


def classify_dev_tasks(repo: Path) -> list[dict[str, Any]]:
    split_path = repo / "runs/webarena/split/split.json"
    dataset_path = repo / "runs/webarena/webarena-verified/assets/dataset/webarena-verified.json"
    split = json.loads(split_path.read_text())
    dev = set(split["dev"])
    data = load_selected_dataset_objects(dataset_path, dev)
    captures = evidence_capture_index(repo)
    pilot_ids = set(split.get("pilot_exposed", []))
    def typ(task: dict[str, Any]) -> str | None:
        return next((e.get("expected", {}).get("task_type") for e in task.get("eval", []) if e.get("evaluator") == "AgentResponseEvaluator"), None)
    rows = []
    for task in data:
        if task["task_id"] not in dev or len(task.get("sites", [])) != 1 or task["sites"][0] not in {"shopping", "shopping_admin"} or typ(task) != "retrieve":
            continue
        template = int(task.get("intent_template_id"))
        spec = TEMPLATE_CLASSES.get(template, {"primary": "other", "labels": ["other"], "rationale": "unmapped template"})
        expected = task["eval"][0].get("expected", {})
        tid = int(task["task_id"])
        cap = captures.get(tid, {})
        evidence = []
        if cap.get("pages"):
            evidence.append(f"pages:{cap['pages']}")
        if cap.get("pages-all"):
            evidence.append(f"pages-all:{cap['pages-all']}")
        if cap.get("evidence_note"):
            evidence.append(str(cap["evidence_note"]))
        if tid in pilot_ids:
            evidence.append("pilot-log")
        rows.append({
            "task_id": tid,
            "wa": f"wa-{tid}",
            "site": task["sites"][0],
            "intent_template_id": template,
            "expected_status": expected.get("status"),
            "primary_need": spec["primary"],
            "labels": spec["labels"],
            "rationale": spec["rationale"],
            "negative_lookup": expected.get("status") != "SUCCESS",
            "evidence_basis": evidence or ["template inference only"],
            "intent": task["intent"],
        })
    return sorted(rows, key=lambda x: x["task_id"])


def md_table(headers: list[str], rows: Iterable[Iterable[Any]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(str(x).replace("|", "\\|") for x in row) + " |")
    return "\n".join(lines)


def build_report(ledger: dict[str, Any]) -> str:
    lines = [
        "# WebArena pilot gap ledger",
        "",
        "Offline analysis of frozen pilot logs. No WebArena containers were started and no test-split task definitions were read. Discordant pilot logs themselves are evaluation artifacts and were used as permitted.",
        "",
        "## Verdicts",
        "",
    ]
    overall = ledger["removals"]["overall"]
    combined = overall["combined"]
    gate_pass = combined["percent_of_calls"] >= 30
    lines.append(f"- Combined conservative fixes remove **{combined['calls_removed']} / {overall['calls']} exact-arm calls ({combined['percent_of_calls']}%)**. " + ("The 30% call-count gate is met under these static replay rules." if gate_pass else "**Because this is below 30%, the call-count theory is weakened.**"))
    lines.append(f"- Token savings are input-prefix estimates, not a new run: **{combined['input_tokens_saved_est']:,} input tokens ({combined['percent_input_tokens']}%)** across exact-arm runs. Claude rows use normalized per-call API usage; Luna rows use the documented cumulative-prefix approximation.")
    strict = overall["strict_action_delta_sensitivity"]
    lines.append(f"- **Sensitivity:** if an empty observe after a URL-changing navigation is not credited to fix (d), the union falls to **{strict['calls_removed']} calls ({strict['percent_of_calls']}%)**, below the gate. The pass is therefore narrow and depends on the agreed change-summary hypothesis actually replacing follow-up orientation observes, not merely error confirmations.")
    class_counts = Counter(x["classification"] for x in ledger["discordant_recode"] if x["direction"] == "pw-success-exact-fail")
    lines.append(f"- Discordant exact failures recoded: **{sum(class_counts.values())}**; dominant classes: " + ", ".join(f"{k} {v}" for k, v in class_counts.most_common()) + ".")
    lines.append("- The two reverse pairs are negative controls, not evidence for the same gaps: wa-292 succeeds in exact despite a manual population scan, and wa-324 succeeds after exact confirms `product_list_dir=asc`.")
    lines += ["", "## First missing/mis-associated fact in discordant exact traces", ""]
    lines.append(md_table(
        ["agent", "task", "class", "first call", "evidence", "pw support"],
        ([x["agent"], x["task"], x["classification"], x["first_call"] or "—", x["evidence_quote"], "; ".join(x["pw_support"]) or "—"] for x in ledger["discordant_recode"]),
    ))
    lines += ["", "## Classification counts", "", md_table(["class", "pairs"], class_counts.most_common())]

    lines += ["", "## Call-purpose accounting", "", md_table(
        ["agent/arm", "runs", "inspect", "interact", "navigate", "evaluate", "finish", "other", "calls/run", "repeat-loop calls/run"],
        ([key, v["runs"], v["purpose_per_run"].get("inspect", 0), v["purpose_per_run"].get("interact", 0), v["purpose_per_run"].get("navigate", 0), v["purpose_per_run"].get("evaluate", 0), v["purpose_per_run"].get("finish", 0), v["purpose_per_run"].get("other", 0), v["calls_per_run"], v["repeat_loop_calls_per_run"]] for key, v in sorted(ledger["call_purpose"].items())),
    )]
    lines += [
        "",
        "Repeat-loop definition: at least three same-tool calls with canonical near-identical arguments and no actual state-changing action between members. A click error caused by a completed navigation counts as a state change; a stale/refused click does not. Entity, date, order-id and numeric substitutions are canonicalized. `repeat-loop calls/run` counts every member; removal estimates use only excess members after the first.",
        "",
        "## Conservative removable-call replay estimate (exact arm)",
        "",
    ]
    lines.append(md_table(
        ["fix", "calls removed", "% calls", "input tokens saved", "% input"],
        list([
            {
                "a_row_group": "(a) find returns enclosing row/group + state",
                "b_query_coverage": "(b) query walks all pages with coverage",
                "c_open_url": "(c) open-by-URL/direct navigation",
                "d_action_delta": "(d) action replies say what changed",
                "e_done_validate": "(e) done validates answer format",
            }[fix], overall["fixes"][fix]["calls_removed"], overall["fixes"][fix]["percent_of_calls"], f"{overall['fixes'][fix]['input_tokens_saved_est']:,}", overall["fixes"][fix]["percent_input_tokens"]]
            for fix in ["a_row_group", "b_query_coverage", "c_open_url", "d_action_delta", "e_done_validate"]
        ) + [["combined union", combined["calls_removed"], combined["percent_of_calls"], f"{combined['input_tokens_saved_est']:,}", combined["percent_input_tokens"]]],
    ))
    lines += [
        "",
        "Rules are stated exactly in `tools/gap_ledger.py::estimate_removals`: (a) inspect within three calls after find, plus overlapping detail re-reads in the same no-action span; (b) excess repeat-loop members, explicit pagination/per-page calls, excess date/month filters, their contiguous extraction reads, and continuations of explicitly exhaustive row scans; (c) only repeat clicks after inspect exposed an href and the first post-exposure click failed without changing state—the first attempt is retained because `goto` is still one call; (d) the first empty/generic observe immediately after a successful action, matching the design hypothesis that change summaries remove follow-up observes; (e) zero, because terminal validation changes outcome but there are no post-done retries to remove. Combined means union, so overlaps are not double-counted. Per-run call indexes and rule evidence are in `ledger.json`.",
        "",
        md_table(["agent", "combined calls removed", "% calls", "input tokens saved", "% input"], ([a, v["combined"]["calls_removed"], v["combined"]["percent_of_calls"], f"{v['combined']['input_tokens_saved_est']:,}", v["combined"]["percent_input_tokens"]] for a, v in sorted(ledger["removals"]["by_agent"].items()))),
        "",
        "## Dev retrieval-task needs",
        "",
    ]
    dev = ledger["dev_retrieval_classification"]
    primary_counts = Counter(x["primary_need"] for x in dev)
    label_counts = Counter(label for x in dev for label in x["labels"])
    lines.append(f"split.json dev contains **{len(dev)} shopping/shopping-admin retrieve tasks**: {sum(not x['negative_lookup'] for x in dev)} SUCCESS-expected and {sum(x['negative_lookup'] for x in dev)} NOT_FOUND/negative lookups. The often-quoted 83 is the SUCCESS subset; all 93 are classified here.")
    lines.append("")
    lines.append(md_table(["need", "tasks"], primary_counts.most_common()))
    lines.append("")
    lines.append(md_table(["capability label", "tasks mentioning"], label_counts.most_common()))
    lines.append("")
    family_rows = []
    families: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for row in dev:
        families[(row["site"], row["intent_template_id"])].append(row)
    for (site, template), items in sorted(families.items()):
        first = items[0]
        family_rows.append([site, template, len(items), first["primary_need"], ", ".join(first["labels"]), f"{items[0]['wa']}–{items[-1]['wa']}"])
    lines.append(md_table(["site", "template", "n", "primary need", "labels", "task range"], family_rows))
    lines += [
        "",
        "`single-page lookup` means the answer is read from one report/page after reaching it; it does not mean zero menu navigation. `row tuple` means two or more fields must remain bound to the same record. `state value` means selected/checked/rating state must be exposed. `aggregate` and `derived` require population coverage before computation. `multi-page navigation` means the evidence can cross pagination or multiple order/review detail pages.",
        "",
        "## Caveats",
        "",
        "- The recode is retrospective: a missing-fact class identifies the first observed evidence gap, not proof that the matching tool fix alone would have won the run.",
        "- The replay is static. It cannot model planner adaptation, so removals are conservative lower/upper hybrid estimates: narrow inclusion rules undercount some recoverable calls, while assuming the agent uses each repaired affordance optimally overcounting others. The combined gate is therefore reported with rules rather than as a precise causal effect.",
        "- Luna token savings use the cumulative-prefix approximation because Codex logs expose only run-total usage. Claude usage is normalized so per-call relative sizes sum to the recorded run input total.",
        "- One Luna server log reuses raw call number 80 for many distinct over-budget calls. The analyzer numbers log entries sequentially for removal accounting and preserves the raw number in `raw_n`; aggregate call counts follow rows.json/server entries.",
    ]
    return "\n".join(lines) + "\n"


def build_ledger(repo: Path, pilot: Path) -> dict[str, Any]:
    rows, scores = load_rows_scores(pilot)
    logs = pilot / "logs"
    removals = removal_estimates(rows, scores, logs)
    combined_pct = removals["overall"]["combined"]["percent_of_calls"]
    return {
        "metadata": {
            "source_pilot": str(pilot),
            "offline_only": True,
            "test_task_definitions_read": False,
            "scope": "shopping/shopping_admin WebArena-Verified pilot and dev split",
            "combined_gate_threshold_percent": 30,
            "combined_gate_pass": combined_pct >= 30,
            "call_count_theory": "supported-by-static-estimate" if combined_pct >= 30 else "weakened",
        },
        "discordant_recode": discordant_entries(rows, scores, logs),
        "call_purpose": summarize_purpose(rows, scores, logs),
        "removals": removals,
        "dev_retrieval_classification": classify_dev_tasks(repo),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pilot", type=Path, default=REPO / "runs/webarena/pilot")
    parser.add_argument("--out", type=Path, default=REPO / "runs/gaps")
    args = parser.parse_args()
    ledger = build_ledger(REPO, args.pilot)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "ledger.json").write_text(json.dumps(ledger, indent=2, sort_keys=True), encoding="utf-8")
    (args.out / "report.md").write_text(build_report(ledger), encoding="utf-8")
    overall = ledger["removals"]["overall"]
    print(f"wrote {args.out / 'ledger.json'} and {args.out / 'report.md'}")
    print(f"combined removals: {overall['combined']['calls_removed']}/{overall['calls']} ({overall['combined']['percent_of_calls']}%)")


if __name__ == "__main__":
    main()
