"""Offline evidence evaluation for compact collection views (WebArena dev split only).

The live-capture half is read-only: it opens URLs already visited by successful pilot runs with the saved
login storage states and saves extraction JSON. The evaluation half never touches the locked test split.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

from grounder.records import Collection, Page, Row
from grounder_tool.views import _collection_render, est_tokens, render

REPO = Path(__file__).resolve().parent.parent
WA = REPO / "runs/webarena"
DATASET = WA / "webarena-verified/assets/dataset/webarena-verified.json"
SPLIT = WA / "split/split.json"
SCORES = WA / "pilot/scores.jsonl"
LOGS = WA / "pilot/logs"
OUT = REPO / "runs/evidence"
PAGES = OUT / "pages"
PAGES_ALL = OUT / "pages-all"
RESULTS = OUT / "results.md"
BUDGETS = (200, 300, 400, 600)
MAX_TASK_URLS = 25
LOCAL_URLS = ("http://localhost:7770", "http://localhost:7780", "http://127.0.0.1:7770", "http://127.0.0.1:7780")
MUTATING_PATH_PARTS = ("checkout", "cart/add", "delete", "save", "wishlist/add", "review/post")


@dataclass(frozen=True)
class EvidenceTask:
    task_id: int
    intent: str
    gold: list[Any]
    runs: list[str]
    urls: list[str]


def norm_text(text: Any) -> str:
    """Casefolded, whitespace-collapsed text used for gold and page matching."""
    text = str(text).casefold()
    return re.sub(r"\s+", " ", text).strip()


def normalize_gold(value: Any) -> list[str]:
    """Normalise one scalar gold value; floats get both compact and two-decimal spellings."""
    if isinstance(value, bool):
        return ["true" if value else "false"]
    if isinstance(value, int):
        return [str(value), f"{value}.00"]
    if isinstance(value, float):
        compact = f"{value:g}"
        return list(dict.fromkeys([compact, f"{value:.2f}"]))
    return [norm_text(value)]


def flatten_gold(value: Any) -> list[Any]:
    """Flatten retrieved_data objects/lists into scalar evidence values, preserving order."""
    if isinstance(value, dict):
        out: list[Any] = []
        for key in sorted(value):
            out.extend(flatten_gold(value[key]))
        return out
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            out.extend(flatten_gold(item))
        return out
    if value is None or value == "":
        return []
    return [value]


def task_expected(task: dict[str, Any]) -> dict[str, Any]:
    return next(e["expected"] for e in task["eval"] if e["evaluator"] == "AgentResponseEvaluator")


def task_type(task: dict[str, Any]) -> str:
    return task_expected(task)["task_type"]


def gold_values(task: dict[str, Any]) -> list[Any]:
    return flatten_gold(task_expected(task).get("retrieved_data") or [])


def _numeric_present(haystack: str, needle: str) -> bool:
    return re.search(rf"(?<![\w.]){re.escape(needle)}(?![\w.])", haystack) is not None


def value_present(page_text: str, value: Any) -> bool:
    haystack = norm_text(page_text)
    variants = normalize_gold(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return any(_numeric_present(haystack, variant) for variant in variants)
    return any(variant in haystack for variant in variants)


def flat_text(page: Page) -> str:
    """Every potentially evidence-bearing text on a captured page, collection structure included."""
    parts = [page.url, page.title]
    for element in page.elements:
        parts.extend([element.role, element.text, element.context, element.value or ""])
    for collection in page.collections:
        parts.extend([collection.label, collection.sort, collection.filter])
        parts.extend(c.get("label", "") for c in collection.columns)
        for row in collection.rows:
            parts.append(row.key)
            for cell in row.cells:
                parts.append(cell.text)
                if cell.value is not None:
                    parts.append(f"{cell.value:g}")
                if "checked_of" in cell.state:
                    parts.append("/".join(str(x) for x in cell.state["checked_of"]))
    return norm_text(" ".join(p for p in parts if p))


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def navigation_urls(net_log: Path) -> list[str]:
    """Successful HTML navigation GETs in one pilot network log, in trace order."""
    urls: list[str] = []
    seen = set()
    for line in net_log.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        request = event.get("request", {})
        response = event.get("response", {})
        accept = " ".join(h.get("value", "") for h in request.get("headers", [])
                          if h.get("name", "").casefold() == "accept")
        url = request.get("url", "").split("#", 1)[0]
        if (request.get("method") == "GET" and response.get("status") == 200 and "text/html" in accept
                and url.startswith(LOCAL_URLS) and url not in seen):
            seen.add(url)
            urls.append(url)
    return urls


def mutating_url(url: str) -> bool:
    """Whether a URL path is on the small denylist of state-changing WebArena routes."""
    path = urlparse(url).path.casefold()
    return (any(part in path for part in MUTATING_PATH_PARTS)
            or re.search(r"/review/(?:product/)?post(?:/|$)", path) is not None)


def pilot_logs_by_task(logs_dir: Path) -> dict[int, list[Path]]:
    """Every pilot network log keyed by its WebArena task id, regardless of arm or outcome."""
    logs: dict[int, list[Path]] = {}
    for path in sorted(logs_dir.glob("*.net.jsonl")):
        match = re.search(r"__wa-(\d+)__", path.name)
        if match:
            logs.setdefault(int(match.group(1)), []).append(path)
    return logs


def evidence_tasks(
    dataset_path: Path = DATASET, split_path: Path = SPLIT, scores_path: Path = SCORES, logs_dir: Path = LOGS,
    pages_from: str = "success-runs",
) -> list[EvidenceTask]:
    """Dev retrieve tasks with non-empty gold and evidence URLs for the requested page set.

    `success-runs` is the original slice: pages from successful pilot runs only. `all-runs` uses the
    official start URLs plus successful HTML navigations from every pilot run of the task, removes
    clearly mutating routes, deduplicates, and caps the result at 25 URLs per task.
    """
    if pages_from not in {"success-runs", "all-runs"}:
        raise ValueError(f"unknown pages_from mode: {pages_from}")
    dataset = {t["task_id"]: t for t in json.loads(dataset_path.read_text(encoding="utf-8"))}
    dev = set(json.loads(split_path.read_text(encoding="utf-8"))["dev"])
    successful: dict[int, list[str]] = {}
    for score in load_jsonl(scores_path):
        if score.get("score") != 1.0:
            continue
        task_id = int(str(score.get("task", "")).removeprefix("wa-"))
        if task_id in dev:  # the pilot never exposed test ids; this guard is the hard boundary
            successful.setdefault(task_id, [])
            if score["run"] not in successful[task_id]:
                successful[task_id].append(score["run"])
    all_logs = pilot_logs_by_task(logs_dir) if pages_from == "all-runs" else {}
    if pages_from == "all-runs":
        from tools.webarena import resolve
    else:
        resolve = None

    def add_url(urls: list[str], seen: set[str], url: str) -> None:
        url = url.split("#", 1)[0]
        if url.startswith(LOCAL_URLS) and not mutating_url(url) and url not in seen:
            seen.add(url)
            urls.append(url)

    out: list[EvidenceTask] = []
    for task_id in sorted(dev):
        task = dataset[task_id]
        if task_type(task) != "retrieve":
            continue
        gold = gold_values(task)
        if not gold:
            continue
        urls: list[str] = []
        seen: set[str] = set()
        if pages_from == "success-runs":
            for run in sorted(successful.get(task_id, [])):
                path = logs_dir / f"{run}.net.jsonl"
                if not path.exists():
                    continue
                for url in navigation_urls(path):
                    add_url(urls, seen, url)
        else:
            # Start URLs are entry points rather than logged responses, so several are redirects; they are
            # still part of the requested read-only capture set. Logged navigations remain status-200 GETs.
            for url in task.get("start_urls", []):
                add_url(urls, seen, resolve(url))
            for path in all_logs.get(task_id, []):
                for url in navigation_urls(path):
                    add_url(urls, seen, url)
            urls = urls[:MAX_TASK_URLS]
        out.append(EvidenceTask(task_id, task["intent"], gold, sorted(successful.get(task_id, [])), urls))
    return out


def _site_state(url: str) -> Path:
    if ":7770" in url:
        return REPO / "data/webarena/state-shopping.json"
    return REPO / "data/webarena/state-shopping_admin.json"


def _prepare_capture(page, url: str) -> None:
    """Wait for dynamic content; open the read-only reviews tab when the page has one."""
    # The initial document has already reached load; Magento grids are waited for explicitly below.
    # A long networkidle wait only amplifies analytics/websocket noise and adds no extraction signal.
    if ":7780" in url:
        try:
            page.wait_for_selector("table.data-grid tbody tr", state="visible", timeout=2000)
        except Exception:
            pass
        page.wait_for_timeout(400)
    else:
        page.wait_for_timeout(700)
        try:
            tab = page.locator("#tab-label-reviews-title")
            if tab.count() and tab.first.is_visible():
                tab.first.click(force=True, timeout=3000)
                page.wait_for_timeout(500)
        except Exception:
            pass


def capture_pages(
    tasks: Iterable[EvidenceTask], pages_dir: Path = PAGES, cache_dirs: Iterable[Path] = ()
) -> dict[str, Any]:
    """Capture missing evidence pages with headless Chromium and the saved storage states."""
    from playwright.sync_api import sync_playwright

    from grounder.extract.web import DOM_JS, page_from_raw

    pages_dir.mkdir(parents=True, exist_ok=True)
    summary = {"captured": 0, "reused": 0, "skipped_mutating": 0, "failed": []}
    url_cache: dict[str, dict[str, Any]] = {}
    for cache_dir in [pages_dir, *cache_dirs]:
        for existing in cache_dir.glob("*/*.json"):
            try:
                data = json.loads(existing.read_text(encoding="utf-8"))
                if data.get("url"):
                    url_cache.setdefault(data["url"], data)
            except Exception:
                pass
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        contexts: dict[Path, Any] = {}
        try:
            for task in tasks:
                if not task.urls:
                    continue
                task_dir = pages_dir / str(task.task_id)
                task_dir.mkdir(parents=True, exist_ok=True)
                for index, url in enumerate(task.urls):
                    if mutating_url(url):
                        summary["skipped_mutating"] += 1
                        continue
                    target = task_dir / f"{index}.json"
                    if target.exists():
                        summary["reused"] += 1
                        continue
                    if url in url_cache:
                        cached = dict(url_cache[url])
                        cached["page_id"] = f"wa-{task.task_id}-{index}"
                        target.write_text(json.dumps(cached, ensure_ascii=False), encoding="utf-8")
                        summary["reused"] += 1
                        continue
                    state = _site_state(url)
                    if state not in contexts:
                        contexts[state] = browser.new_context(storage_state=str(state), viewport={"width": 1280, "height": 800})
                    page = contexts[state].new_page()
                    try:
                        page.goto(url, wait_until="load", timeout=30000)
                        _prepare_capture(page, page.url)
                        raw = page.evaluate(DOM_JS)
                        record = page_from_raw(raw, page.url, f"wa-{task.task_id}-{index}", "webarena")
                        record_dict = record.to_dict()
                        url_cache[url] = record_dict
                        target.write_text(json.dumps(record_dict, ensure_ascii=False), encoding="utf-8")
                        summary["captured"] += 1
                        print(f"captured task={task.task_id} page={index} elements={len(record.elements)} "
                              f"collections={len(record.collections)}", flush=True)
                    except Exception as exc:
                        summary["failed"].append({"task": task.task_id, "url": url, "error": str(exc).splitlines()[0]})
                        print(f"capture failed task={task.task_id} url={url}: {exc}", file=sys.stderr, flush=True)
                    finally:
                        page.close()
        finally:
            for context in contexts.values():
                context.close()
            browser.close()
    return summary


def webarena_command(args: list[str], timeout: int = 180) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "tools.webarena", *args],
        cwd=REPO, capture_output=True, text=True, timeout=timeout,
    )


def check_state() -> tuple[bool, str]:
    result = webarena_command(["check-state"])
    return result.returncode == 0, (result.stdout + result.stderr).strip()


def require_clean_state() -> None:
    clean, output = check_state()
    if output:
        print(output, flush=True)
    if not clean:
        raise RuntimeError("WebArena state is dirty before capture; refusing read-only evidence capture")


def verify_state_after_capture() -> str:
    clean, output = check_state()
    if clean:
        if output:
            print(output, flush=True)
        return "clean"
    print("state differs after capture; attempting restore-light for shopping_admin", flush=True)
    print(output, flush=True)
    restore = webarena_command(["restore-light", "--site", "shopping_admin"])
    if (restore.stdout + restore.stderr).strip():
        print((restore.stdout + restore.stderr).strip(), flush=True)
    clean_after, output_after = check_state()
    if output_after:
        print(output_after, flush=True)
    if not clean_after or restore.returncode:
        raise RuntimeError(
            "WebArena state is still dirty after restore-light; run tools.webarena reset and inspect the diff"
        )
    return "restored"


def load_page(path: Path) -> Page:
    return Page.from_dict(json.loads(path.read_text(encoding="utf-8")))


def page_files(task_id: int, pages_dir: Path = PAGES) -> list[Path]:
    directory = pages_dir / str(task_id)
    if not directory.exists():
        return []
    return sorted(directory.glob("*.json"), key=lambda p: int(p.stem) if p.stem.isdigit() else p.stem)


def observability(page: Page, gold: list[Any]) -> tuple[bool, int]:
    text = flat_text(page)
    present = sum(value_present(text, value) for value in gold)
    return present == len(gold), present


class LexicalSelector:
    """BM25 of the goal over row text; collection score is its best row plus label evidence."""

    def __init__(self, goal: str) -> None:
        from grounder.features import content_tokens, query_tokens

        self.goal = goal
        self.query = sorted(query_tokens(goal))
        self.content_tokens = content_tokens
        self._scores: dict[tuple[str, int], list[float]] = {}

    def _collection_scores(self, collection: Collection) -> list[float]:
        key = (collection.id, len(collection.rows))
        if key not in self._scores:
            self._scores[key] = bm25_scores(self.goal, collection.rows)
        return self._scores[key]

    def score_collection(self, collection: Collection) -> float:
        scores = self._collection_scores(collection) if collection.rows else [0.0]
        label_bonus = len(self.content_tokens(collection.label) & set(self.query))
        return (max(scores) if scores else 0.0) + label_bonus

    def score_row(self, collection: Collection, row: Row) -> float:
        scores = self._collection_scores(collection)
        try:
            return scores[collection.rows.index(row)]
        except (ValueError, IndexError):
            return 0.0


def bm25_scores(goal: str, rows: list[Row]) -> list[float]:
    from rank_bm25 import BM25Okapi

    from grounder.features import content_tokens, query_tokens

    query = sorted(query_tokens(goal))
    docs = [sorted(content_tokens(" ".join(c.text for c in row.cells))) for row in rows]
    if not rows or not query or not any(docs):
        return [0.0 for _ in rows]
    return [float(x) for x in BM25Okapi(docs).get_scores(query)]


class OracleSelector:
    """Upper-bound selector: rows containing any normalised gold value first."""

    def __init__(self, gold: list[Any]) -> None:
        self.gold = gold

    def _hits(self, row: Row) -> int:
        text = norm_text(" ".join([row.key, *(c.text for c in row.cells)]))
        return sum(value_present(text, value) for value in self.gold)

    def score_collection(self, collection: Collection) -> float:
        return float(max((self._hits(row) for row in collection.rows), default=0))

    def score_row(self, collection: Collection, row: Row) -> float:
        return float(self._hits(row))


def full_view_text(page: Page) -> str:
    """Every element line plus every collection rendered whole, with no budget."""
    lines = [f"url: {page.url}", f"title: {page.title}"]
    for index, collection in enumerate(page.collections, 1):
        columns = [c.get("id", "") for c in collection.columns]
        body, _cost = _collection_render(collection, f"C{index}", collection.rows, columns, [], 1_000_000)
        lines.extend(body)
    lines.append("--- other controls ---")
    for element in page.elements:
        value = f"|value={element.value}" if element.value is not None else ""
        lines.append(f"{element.id}|{element.role}|{element.text}|{element.context}{value}")
    return "\n".join(lines)


def digest_text(page: Page, goal: str, budget: int) -> str:
    from grounder_tool.digest import observe
    from grounder_tool.rankers import ExactRanker

    return observe(page, goal, ExactRanker(), budget=budget)


def evidence_rows(page: Page, gold: list[Any]) -> list[tuple[Collection, Row]]:
    rows: list[tuple[Collection, Row]] = []
    for collection in page.collections:
        for row in collection.rows:
            text = norm_text(" ".join([row.key, *(c.text for c in row.cells)]))
            if any(value_present(text, value) for value in gold):
                rows.append((collection, row))
    return rows


def row_intact_score(page: Page, gold: list[Any], view_text: str) -> float:
    """Fraction of gold-bearing collection rows whose kept cell values survive on one line."""
    rows = evidence_rows(page, gold)
    if not rows:
        return 1.0
    lines = view_text.splitlines()
    schema_at_line: list[list[str]] = []
    schema_columns: list[str] = []
    for line in lines:
        if line.startswith("#key|"):
            schema_columns = line[5:].split("|")
        schema_at_line.append(list(schema_columns))
    intact = 0
    for _collection, row in rows:
        index = next((i for i, candidate in enumerate(lines) if candidate.startswith(row.key + "|")), None)
        if index is None:
            continue
        # Intact means one atomic line carrying every kept column, not that clipped free text survived
        # byte-for-byte. The key plus one field per schema column is exactly that structural test.
        fields = lines[index].split("|")
        columns = schema_at_line[index]
        if not columns or len(fields) == len(columns) + 1:
            intact += 1
    return intact / len(rows)


def evaluate_view(text: str, page: Page, gold: list[Any]) -> dict[str, float]:
    present = sum(value_present(text, value) for value in gold)
    return {
        "value_recall": present / len(gold) if gold else 1.0,
        "task_complete": float(present == len(gold)),
        "row_intact": row_intact_score(page, gold, text),
        "tokens": float(est_tokens(text)),
    }


def mean(rows: list[dict[str, float]], key: str) -> float:
    return sum(row[key] for row in rows) / len(rows) if rows else 0.0


def failure_reason(task: EvidenceTask, page: Page | None, text: str) -> str:
    if page is None:
        return "no successful pilot evidence page"
    full = full_view_text(page)
    missing = [value for value in task.gold if not value_present(full, value)]
    if missing:
        return "value off-page"
    rows = evidence_rows(page, task.gold)
    if rows:
        keys_present = [line.split("|", 1)[0] for line in text.splitlines() if "|" in line]
        if any(row.key in keys_present for _collection, row in rows):
            return "row cut"
    return "budget"


def row_text(row: Row) -> str:
    return " ".join(c.text for c in row.cells)


def _short_value(value: Any, limit: int = 42) -> str:
    text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def diagnose_lexical_miss(task: EvidenceTask, page: Page, budget: int) -> str:
    """One concrete reason rows+lex loses to oracle on a task, for selector-design evidence."""
    lexical_view = render(page, task.intent, budget, selector=LexicalSelector(task.intent))
    oracle_view = render(page, task.intent, budget, selector=OracleSelector(task.gold))
    missing = [
        value for value in task.gold
        if value_present(oracle_view.text, value) and not value_present(lexical_view.text, value)
    ]
    if not missing:
        return "oracle packs the same evidence into fewer rows; lexical selection spends budget on distractors"
    value = missing[0]
    prefix = f"missing {_short_value(value)!r}: "
    candidates = []
    for collection, row in evidence_rows(page, task.gold):
        text = norm_text(" ".join([row.key, row_text(row)]))
        if value_present(text, value):
            candidates.append((collection, row))
    if not candidates:
        return prefix + "the value is outside collection rows, so row-level lexical selection cannot rank it"

    collection, row = candidates[0]
    if row.key in lexical_view.shown.get(collection.id, []):
        return prefix + f"{row.key} was selected, but the value was clipped or its column was dropped"

    from grounder.features import content_tokens, query_tokens

    query = query_tokens(task.intent)
    row_overlap = content_tokens(row_text(row)) & query
    label_overlap = content_tokens(collection.label) & query
    top_overlap = None
    try:
        position = next(index for index, candidate in enumerate(collection.rows) if candidate is row)
        scores = bm25_scores(task.intent, collection.rows)
        order = sorted(range(len(collection.rows)), key=lambda index: (-scores[index], index))
        rank = order.index(position) + 1
        if order:
            top_overlap = content_tokens(row_text(collection.rows[order[0]])) & query
    except (StopIteration, ValueError):
        rank = 0
    if not row_overlap:
        if query & {"top", "newest", "oldest"}:
            return (prefix + f"positional evidence: {row.key} is defined by rank or date rather than words in the row, "
                    "so BM25 has no signal for it")
        if query & {"most", "total", "number", "count"}:
            return (prefix + f"aggregate evidence: {_short_value(value)!r} must be derived across rows rather than "
                    "read from one lexically marked row")
        if label_overlap:
            return (prefix + f"value only in non-matching row {row.key}: the collection label matches the intent, "
                    "but the row shares no intent tokens with it")
        return prefix + f"paraphrase: gold row {row.key} shares no intent tokens with the task wording"
    if rank:
        if top_overlap == row_overlap:
            detail = "the decisive constraint is not represented as usable row text"
            if query & {"star", "rat", "rating", "below", "above"}:
                detail = "the star-rating constraint is not represented as usable row text"
            return (prefix + f"non-lexical constraint: rows tie on the same intent tokens and {detail}, "
                    "so BM25 prefers distractors through length noise")
        return (prefix + f"weak lexical match: gold row {row.key} ranks {rank}/{len(collection.rows)} "
                "for the intent, behind distractor rows")
    return prefix + f"weak lexical match: gold row {row.key} is not distinguishable by intent tokens"


def evaluate(tasks: list[EvidenceTask], pages_dir: Path = PAGES) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    for task in tasks:
        paths = page_files(task.task_id, pages_dir)
        pages = []
        for path in paths:
            try:
                pages.append(load_page(path))
            except Exception as exc:
                print(f"skipping unreadable page {path}: {exc}", file=sys.stderr)
        if not pages:
            records.append({"task": task, "pages": 0, "observable": False, "reason": "no successful pilot evidence page"})
            continue
        scored = [(observability(page, task.gold), page) for page in pages]
        best_count = max(count for (_all, count), _page in scored)
        best_page = next(page for (all_done, count), page in scored if count == best_count)
        observable = any(all_done for (all_done, _count), _page in scored)
        views: dict[int, dict[str, dict[str, float]]] = {}
        full_text = full_view_text(best_page)
        for budget in BUDGETS:
            rows_view = render(best_page, task.intent, budget)
            lexical_view = render(best_page, task.intent, budget, selector=LexicalSelector(task.intent))
            oracle_view = render(best_page, task.intent, budget, selector=OracleSelector(task.gold))
            candidates = {
                "digest": digest_text(best_page, task.intent, budget),
                "rows": rows_view.text,
                "rows+lex": lexical_view.text,
                "oracle": oracle_view.text,
                "full": full_text,
            }
            views[budget] = {name: evaluate_view(text, best_page, task.gold) for name, text in candidates.items()}
        records.append({
            "task": task, "pages": len(pages), "observable": observable,
            "best_page_gold": best_count, "gold_count": len(task.gold), "views": views,
            "best_page": best_page.url, "full_tokens": est_tokens(full_text),
            "reason": None if observable else "value off-page",
        })
    return aggregate(records)


def aggregate(records: list[dict[str, Any]]) -> dict[str, Any]:
    evaluated = [r for r in records if r.get("views")]
    observable = [r for r in evaluated if r["observable"]]
    tables: dict[int, dict[str, dict[str, float]]] = {}
    for budget in BUDGETS:
        tables[budget] = {}
        for name in ("digest", "full", "rows", "rows+lex", "oracle"):
            rows = [r["views"][budget][name] for r in observable]
            tables[budget][name] = {key: mean(rows, key) for key in ("value_recall", "task_complete", "row_intact", "tokens")}
    headroom: dict[int, float] = {}
    for budget in BUDGETS:
        deterministic_at_budget = max(
            (tables[budget][name]["task_complete"] for name in ("digest", "rows", "rows+lex")), default=0.0
        )
        headroom[budget] = (tables[budget]["oracle"]["task_complete"] if observable else 0.0) - deterministic_at_budget
    full_complete = tables[400]["full"]["task_complete"] if observable else 0.0
    gate = {
        "full_task_complete": full_complete,
        "full_pass": full_complete >= 0.95,
        "oracle_minus_deterministic_400": headroom[400],
        "oracle_minus_deterministic": headroom,
        "selector_pass": headroom[400] >= 0.05,
    }
    failures: dict[str, list[dict[str, Any]]] = {name: [] for name in ("digest", "rows", "rows+lex", "oracle")}
    for record in observable:
        task = record["task"]
        for name in failures:
            if record["views"][400][name]["task_complete"] < 1.0:
                failures[name].append({"task": task.task_id, "intent": task.intent, "reason": record.get("failure_reasons", {}).get(name, "budget")})
    unobservable = [
        {"task": r["task"].task_id, "intent": r["task"].intent, "pages": r["pages"],
         "gold_present": r.get("best_page_gold", 0), "gold_count": r.get("gold_count", len(r["task"].gold)),
         "reason": r["reason"]}
        for r in evaluated if not r["observable"]
    ]
    no_pages = [
        {"task": r["task"].task_id, "intent": r["task"].intent, "reason": r["reason"]}
        for r in records if not r.get("views")
    ]
    return {"records": records, "tables": tables, "gate": gate, "observable_count": len(observable),
            "unobservable": unobservable, "no_pages": no_pages, "failures": failures}


def pct(value: float) -> str:
    return f"{value * 100:.1f}"


def report_lines(result: dict[str, Any], heading_level: int = 1, include_title: bool = True) -> list[str]:
    heading = "#" * heading_level
    section = "#" * (heading_level + 1)
    subsection = "#" * (heading_level + 2)
    lines: list[str] = []
    if include_title:
        lines.extend([f"{heading} Stage 1 evidence evaluation", ""])
    lines.extend([
        f"Observable tasks: **{result['observable_count']}**; unobservable tasks: **{len(result['unobservable'])}**; "
        f"dev retrieve tasks without captured evidence pages: **{len(result['no_pages'])}**.",
        "",
        "Metrics are means over observable tasks. `digest` uses the pilot observe renderer at the same nominal "
        "budget and is then measured with the shared ceil(chars/3.5) estimator.",
    ])
    for budget in BUDGETS:
        lines.extend(["", f"{section} Budget {budget} tokens", "",
                      "| view | task_complete % | value_recall % | row_intact % | tokens |",
                      "|---|---:|---:|---:|---:|"])
        for name in ("digest", "full", "rows", "rows+lex", "oracle"):
            row = result["tables"][budget][name]
            lines.append(f"| {name} | {pct(row['task_complete'])} | {pct(row['value_recall'])} | "
                         f"{pct(row['row_intact'])} | {row['tokens']:.0f} |")
    gate = result["gate"]
    lines.extend(["", f"{section} Gate", "",
                  f"- full records task_complete at 400: **{pct(gate['full_task_complete'])}%** "
                  f"(need ≥95%): **{'PASS' if gate['full_pass'] else 'FAIL'}**",
                  f"- oracle − best deterministic at 400: **{gate['oracle_minus_deterministic_400'] * 100:.1f} points** "
                  f"(need ≥5): **{'PASS' if gate['selector_pass'] else 'FAIL'}**",
                  f"- overall: **{'PASS' if gate['full_pass'] and gate['selector_pass'] else 'FAIL'}**",
                  "", f"{section} Selector headroom", "",
                  "| budget | oracle − best deterministic (points) |",
                  "|---:|---:|"])
    headroom = gate.get("oracle_minus_deterministic", {})
    for budget in BUDGETS:
        value = headroom.get(budget, headroom.get(str(budget), 0.0))
        lines.append(f"| {budget} | {value * 100:.1f} |")
    lines.extend(["", f"{section} Failing tasks at 400 tokens"])
    for name, rows in result["failures"].items():
        lines.append(f"\n{subsection} {name}")
        if not rows:
            lines.append("None.")
        for row in rows:
            lines.append(f"- wa-{row['task']}: {row['reason']} — {row['intent']}")
    lines.extend(["", f"{section} Lexical selection misses"])
    misses = result.get("lexical_misses", [])
    if not misses:
        lines.append("None.")
    for row in misses:
        budgets = "/".join(str(budget) for budget in row["budgets"])
        lines.append(f"- wa-{row['task']} (oracle passes at {budgets}): {row['note']} — {row['intent']}")
    lines.extend(["", f"{section} Unobservable tasks"])
    if not result["unobservable"]:
        lines.append("None.")
    for row in result["unobservable"]:
        lines.append(f"- wa-{row['task']}: {row['reason']} ({row['gold_present']}/{row['gold_count']} gold values "
                     f"on best page) — {row['intent']}")
    lines.extend(["", f"{section} No captured evidence pages"])
    if not result["no_pages"]:
        lines.append("None.")
    for row in result["no_pages"]:
        lines.append(f"- wa-{row['task']}: {row['reason']} — {row['intent']}")
    return lines


def write_report(result: dict[str, Any], path: Path = RESULTS) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(report_lines(result)) + "\n", encoding="utf-8")


def write_combined_report(results: dict[str, dict[str, Any]], path: Path = RESULTS) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Stage 1 evidence evaluation", ""]
    for index, (label, result) in enumerate(results.items()):
        if index:
            lines.append("")
        lines.append(f"## {label}")
        lines.extend(report_lines(result, heading_level=2, include_title=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def add_failure_reasons(result: dict[str, Any], pages_dir: Path = PAGES) -> None:
    """Annotate evaluated records with exact failure and lexical-miss reasons before reporting."""
    for record in result["records"]:
        if not record.get("views"):
            continue
        task = record["task"]
        paths = page_files(task.task_id, pages_dir)
        if not paths:
            continue
        # Re-select the same best page used by evaluate().
        pages = [load_page(path) for path in paths]
        best_count = max(observability(page, task.gold)[1] for page in pages)
        page = next(p for p in pages if observability(p, task.gold)[1] == best_count)
        reasons = {}
        for name in ("digest", "rows", "rows+lex", "oracle"):
            if record["views"][400][name]["task_complete"] < 1.0:
                if name == "digest":
                    text = digest_text(page, task.intent, 400)
                elif name == "rows":
                    text = render(page, task.intent, 400).text
                elif name == "rows+lex":
                    text = render(page, task.intent, 400, selector=LexicalSelector(task.intent)).text
                else:
                    text = render(page, task.intent, 400, selector=OracleSelector(task.gold)).text
                reasons[name] = failure_reason(task, page, text)
        record["failure_reasons"] = reasons
        if record["observable"]:
            miss_budgets = [
                budget for budget in BUDGETS
                if record["views"][budget]["rows+lex"]["task_complete"] < 1.0
                and record["views"][budget]["oracle"]["task_complete"] == 1.0
            ]
            if miss_budgets:
                budget = miss_budgets[0]
                record["lexical_miss"] = {
                    "budgets": miss_budgets,
                    "note": diagnose_lexical_miss(task, page, budget),
                }


def finalize_result(result: dict[str, Any], pages_dir: Path = PAGES) -> dict[str, Any]:
    add_failure_reasons(result, pages_dir)
    # Rebuild failure lists now that reasons have been annotated.
    result["failures"] = {name: [] for name in ("digest", "rows", "rows+lex", "oracle")}
    lexical_misses = []
    for record in result["records"]:
        if not record.get("views") or not record["observable"]:
            continue
        for name in result["failures"]:
            if record["views"][400][name]["task_complete"] < 1.0:
                result["failures"][name].append({
                    "task": record["task"].task_id, "intent": record["task"].intent,
                    "reason": record.get("failure_reasons", {}).get(name, "budget"),
                })
        if "lexical_miss" in record:
            lexical_misses.append({
                "task": record["task"].task_id,
                "intent": record["task"].intent,
                "budgets": record["lexical_miss"]["budgets"],
                "note": record["lexical_miss"]["note"],
            })
    result["lexical_misses"] = lexical_misses
    return result


def serializable_result(result: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in result.items() if key != "records"}


def pages_dir_for(args: argparse.Namespace) -> Path:
    if args.pages_dir:
        return Path(args.pages_dir)
    return PAGES_ALL if args.pages_from == "all-runs" else PAGES


def cmd_capture(args: argparse.Namespace) -> None:
    tasks = evidence_tasks(pages_from=args.pages_from)
    if args.limit:
        tasks = tasks[: args.limit]
    pages_dir = pages_dir_for(args)
    require_clean_state()
    cache_dirs = (PAGES,) if args.pages_from == "all-runs" and pages_dir != PAGES else ()
    summary = capture_pages(tasks, pages_dir, cache_dirs=cache_dirs)
    summary["state_after"] = verify_state_after_capture()
    print(json.dumps(summary, indent=2, sort_keys=True))


def cmd_evaluate(args: argparse.Namespace) -> None:
    out = Path(args.out)
    machine = out.with_suffix(".json")
    if args.pages_from == "all-runs":
        success = finalize_result(evaluate(evidence_tasks(pages_from="success-runs"), PAGES), PAGES)
        widened_dir = pages_dir_for(args)
        widened = finalize_result(
            evaluate(evidence_tasks(pages_from="all-runs"), widened_dir), widened_dir
        )
        write_combined_report({"success-pages": success, "all-pages": widened}, out)
        machine_data = serializable_result(widened)
        machine_data["sets"] = {
            "success-pages": serializable_result(success),
            "all-pages": serializable_result(widened),
        }
        machine.write_text(json.dumps(machine_data, indent=2), encoding="utf-8")
        print(f"results -> {args.out}; success-pages observable={success['observable_count']} "
              f"all-pages observable={widened['observable_count']} "
              f"unobservable={len(widened['unobservable'])} no_pages={len(widened['no_pages'])}")
        return

    tasks = evidence_tasks(pages_from=args.pages_from)
    pages_dir = pages_dir_for(args)
    result = finalize_result(evaluate(tasks, pages_dir), pages_dir)
    write_report(result, out)
    machine.write_text(json.dumps(serializable_result(result), indent=2), encoding="utf-8")
    print(f"results -> {args.out}; observable={result['observable_count']} "
          f"unobservable={len(result['unobservable'])} no_pages={len(result['no_pages'])}")

def cmd_run(args: argparse.Namespace) -> None:
    cmd_capture(args)
    cmd_evaluate(args)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command")
    for name, fn in (("capture", cmd_capture), ("evaluate", cmd_evaluate), ("run", cmd_run)):
        p = sub.add_parser(name)
        p.add_argument("--pages-dir")
        p.add_argument("--pages-from", choices=("success-runs", "all-runs"), default="success-runs")
        p.add_argument("--out", default=str(RESULTS))
        p.add_argument("--limit", type=int)
        p.set_defaults(fn=fn)
    args_list = sys.argv[1:] if argv is None else argv
    if not args_list:
        args_list = ["run"]
    args = parser.parse_args(args_list)
    args.fn(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
