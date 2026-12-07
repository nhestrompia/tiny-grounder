"""URL, query and entity-id leakage fence for binder real-page extraction.

The fence is built only from already-recorded local artifacts for frozen evaluation tasks. It never opens
or decodes the WebArena locked test split.
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from tools.binder_dataset import REPO, load_split, load_task_metadata, local_eval_task_ids
from tools.webarena import resolve

FENCE_PATH = REPO / "runs" / "binder" / "eval-url-fence.json"
WEBARENA_ROOTS = ("gate2", "gate2-followup", "gate3", "gate4", "gate4b", "compare", "compare-r7", "explore128")
BINARY_PARTS = ("/static/", "/media/", "/requirejs/", "/skin/", "/js/", "/css/")
BINARY_SUFFIXES = (
    ".css", ".js", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".woff", ".woff2", ".ico",
    ".json", ".xml", ".txt", ".pdf", ".zip",
)
URL_RE = re.compile(rb"https?://[^\s\"'<>\\)\]}]+")
TASK_RE = re.compile(r"wa-(\d+)")
ID_KEY_RE = re.compile(
    rb"(?i)(product_id|order_id|category_id|increment_id)[\\\"'\s:=/]{1,32}(0?\d{1,10})"
)
ID_PATH_RE = re.compile(rb"(?i)/(order_id|product_id|category_id)/(0?\d{1,10})(?:[/\\\"'?\s]|$)")
MAGENTO_ID_PATHS = (
    ("product", re.compile(rb"(?i)/(?:catalog/product/view|review/product/listAjax)/id/(0?\d{1,10})(?:[/\\\"'?\s]|$)")),
    ("category", re.compile(rb"(?i)/catalog/category/view/id/(0?\d{1,10})(?:[/\\\"'?\s]|$)")),
)
ROW_KEYS_RE = re.compile(rb"row_keys.{0,20}?\[(.{0,30000}?)\]", re.DOTALL)
AGGREGATE_ARTIFACT_NAMES = {"runs.jsonl", "scores.jsonl", "scores-interim64.jsonl", "verify.json", "selection.json", "futility.json"}
NUMBER_RE = re.compile(rb"(?<![\w.])(\d{2,10})(?![\w.])")
SEARCH_KEYS = {"q", "query", "search", "keyword"}
LISTING_VIEW_KEYS = {"p", "product_list_limit", "product_list_order", "product_list_dir", "limit", "dir", "order"}


def normalize_host(netloc: str) -> str:
    host, sep, port = netloc.casefold().partition(":")
    if host in {"127.0.0.1", "::1"}:
        host = "localhost"
    return f"{host}:{port}" if sep else host


def canonical_url(url: str) -> str:
    text = str(url).strip()
    if "://" not in text:
        text = "http://" + text
    parts = urlsplit(text)
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    path = path.rstrip("/") or "/"
    if path.endswith("/index"):
        path = path[: -len("/index")] or "/"
    query_items = [item for item in parse_qsl(parts.query, keep_blank_values=True) if item[0].casefold() not in LISTING_VIEW_KEYS]
    query = urlencode(sorted(query_items), doseq=True)
    return urlunsplit(("", normalize_host(parts.netloc), path.casefold(), query, "")).lstrip("/")


def document_like(url: str) -> bool:
    parts = urlsplit(url)
    if normalize_host(parts.netloc) not in {"localhost:7770", "localhost:7780"}:
        return False
    path = parts.path.casefold()
    if any(part in path for part in BINARY_PARTS) or path.endswith(BINARY_SUFFIXES):
        return False
    return True


def norm_query(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def url_search_queries(url: str) -> set[str]:
    queries = set()
    for key, value in parse_qsl(urlsplit(url).query, keep_blank_values=True):
        if key.casefold() in SEARCH_KEYS and norm_query(value):
            queries.add(norm_query(value))
    return queries


def norm_id(raw: str | bytes) -> str:
    text = raw.decode("ascii", "ignore") if isinstance(raw, bytes) else str(raw)
    return str(int(text)) if text.isdigit() else text


def id_type(raw: bytes) -> str:
    value = raw.decode("ascii", "ignore").casefold()
    if "product" in value:
        return "product"
    if "category" in value:
        return "category"
    return "order"


def empty_id_map() -> dict[str, set[str]]:
    return {"product": set(), "order": set(), "category": set()}


def row_key_context(text: bytes) -> str | None:
    compact = re.sub(rb"\\+|[\s\"']+", b"", text.lower())
    if b"order_id/" in compact or b"label:\"orders\"" in compact or b"purchase-date" in compact or b"grand-total" in compact:
        return "order"
    if b"product" in compact or (b"price" in compact and (b"title" in compact or b"cards" in compact or b"sku" in compact)):
        return "product"
    if b"category" in compact:
        return "category"
    return None


def explicit_id_map(text: bytes) -> dict[str, set[str]]:
    ids = empty_id_map()
    for match in ID_KEY_RE.finditer(text):
        ids[id_type(match.group(1))].add(norm_id(match.group(2)))
    for match in ID_PATH_RE.finditer(text):
        ids[id_type(match.group(1))].add(norm_id(match.group(2)))
    for kind, pattern in MAGENTO_ID_PATHS:
        ids[kind].update(norm_id(match.group(1)) for match in pattern.finditer(text))
    for match in ROW_KEYS_RE.finditer(text):
        start = max(0, match.start() - 3000)
        kind = row_key_context(text[start:match.end() + 3000].lower())
        for item in re.findall(rb"order_id/(\d+)", match.group(1)):
            ids["order"].add(norm_id(item))
        if kind is None:
            continue
        keys = re.findall(rb"\\?\"(\d{2,10})\\?\"", match.group(1))
        ids[kind].update(norm_id(item) for item in keys)
    return {kind: {item for item in values if item and item != "0"} for kind, values in ids.items()}


def explicit_ids(text: bytes) -> set[str]:
    ids = explicit_id_map(text)
    return set().union(*ids.values()) if ids else set()


def artifact_task_id(path: Path) -> str | None:
    match = TASK_RE.search(path.name)
    return f"wa-{match.group(1)}" if match else None


def artifact_files(root: Path, eval_tasks: set[str]) -> Iterable[Path]:
    if not root.exists():
        return
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix not in {".json", ".jsonl", ".try1", ".har"}:
            continue
        task = artifact_task_id(path)
        if task in eval_tasks or (task is None and path.name in AGGREGATE_ARTIFACT_NAMES):
            yield path


def scan_file(name: str) -> dict[str, Any]:
    path = Path(name)
    try:
        data = path.read_bytes()
    except OSError:
        return {"urls": [], "queries": [], "id_map": empty_id_map(), "bytes": 0, "files": 0}
    urls = []
    for match in URL_RE.finditer(data):
        try:
            url = match.group(0).decode("utf-8", "ignore").rstrip(".,;")
        except UnicodeDecodeError:
            continue
        if document_like(url):
            urls.append(canonical_url(url))
    queries = sorted({query for url in urls for query in url_search_queries(url)})
    tool_result = any(part in path.name for part in (".server.", ".agent.", ".transcript."))
    id_map = explicit_id_map(data) if tool_result else empty_id_map()
    serializable = {kind: sorted(values, key=int) for kind, values in id_map.items()}
    return {"urls": sorted(set(urls)), "queries": queries, "id_map": serializable, "bytes": len(data), "files": 1}


def fence_source_files(repo: Path, eval_tasks: set[str], local_tasks: set[str]) -> list[Path]:
    files = []
    for name in WEBARENA_ROOTS:
        files.extend(artifact_files(repo / "runs" / "webarena" / name, eval_tasks))
    local_root = repo / "runs" / "local-agent"
    if local_root.exists():
        for logs in local_root.glob("*/logs"):
            files.extend(artifact_files(logs, local_tasks))
    return sorted(set(files))


def merge_scan_results(results: Iterable[dict[str, Any]]) -> dict[str, Any]:
    merged = {"urls": set(), "queries": set(), "id_map": empty_id_map(), "bytes": 0, "files": 0}
    for result in results:
        merged["urls"].update(result["urls"])
        merged["queries"].update(result["queries"])
        for kind, values in result["id_map"].items():
            merged["id_map"][kind].update(values)
        merged["bytes"] += int(result["bytes"])
        merged["files"] += int(result["files"])
    return merged


def start_url_entries(eval_tasks: set[str]) -> tuple[set[str], set[str]]:
    metadata = load_task_metadata()
    urls, queries = set(), set()
    for task_id in sorted(eval_tasks):
        for raw in metadata.get(task_id, {}).get("start_urls") or []:
            url = canonical_url(resolve(str(raw)))
            urls.add(url)
            queries.update(url_search_queries(url))
    return urls, queries


def fence_task_ids(split: dict[str, Any], repo: Path = REPO) -> tuple[set[str], set[str], set[str], set[str]]:
    evaluation_tasks = set(split["evaluation_tasks"])
    heldout_tasks = set(split.get("heldout_eval_tasks") or {})
    local_tasks = local_eval_task_ids(repo)
    scanned_tasks = evaluation_tasks | heldout_tasks
    return evaluation_tasks, heldout_tasks, local_tasks, scanned_tasks


def build_fence(repo: Path = REPO, split_path: Path | None = None, workers: int = 6) -> dict[str, Any]:
    split = load_split(split_path or repo / "runs" / "binder" / "split.json")
    evaluation_tasks, heldout_tasks, local_tasks, scanned_tasks = fence_task_ids(split, repo)
    files = fence_source_files(repo, scanned_tasks, local_tasks)
    with mp.Pool(processes=max(1, workers)) as pool:
        merged = merge_scan_results(pool.map(scan_file, [str(path) for path in files], chunksize=4))
    start_urls, start_queries = start_url_entries(scanned_tasks)
    urls = merged["urls"] | start_urls
    queries = merged["queries"] | start_queries
    return {
        "version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "basis": "recorded evaluation-task URLs, search queries, start URLs and tool-result entity ids",
        "evaluation_tasks": sorted(evaluation_tasks),
        "heldout_eval_tasks": sorted(heldout_tasks),
        "scanned_task_ids": sorted(scanned_tasks | local_tasks),
        "local_eval_tasks": sorted(local_tasks),
        "artifact_files": int(merged["files"]),
        "artifact_bytes": int(merged["bytes"]),
        "canonical_urls": sorted(urls),
        "search_queries": sorted(queries),
        "product_ids": sorted(merged["id_map"]["product"], key=int),
        "order_ids": sorted(merged["id_map"]["order"], key=int),
        "category_ids": sorted(merged["id_map"]["category"], key=int),
        "entity_ids": sorted(set().union(*merged["id_map"].values()), key=int),
    }


def write_fence(path: Path = FENCE_PATH, repo: Path = REPO, workers: int = 6) -> dict[str, Any]:
    fence = build_fence(repo=repo, workers=workers)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(fence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return fence


_FENCE_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}


def load_fence(path: Path = FENCE_PATH) -> dict[str, Any]:
    try:
        stat = path.stat()
        cache_key = (str(path), stat.st_mtime_ns, stat.st_size)
        if cache_key in _FENCE_CACHE:
            return _FENCE_CACHE[cache_key]
        fence = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"URL fence is unreadable; fail closed: {exc}") from exc
    for key in ("canonical_urls", "search_queries", "product_ids", "order_ids", "category_ids", "entity_ids"):
        if key not in fence or not isinstance(fence[key], list):
            raise ValueError(f"URL fence missing {key}; fail closed")
    fence["canonical_urls"] = sorted({canonical_url(item) for item in fence["canonical_urls"]})
    fence["_id_sets"] = {kind: {str(item) for item in fence[f"{kind}_ids"]} for kind in ("product", "order", "category")}
    _FENCE_CACHE.clear()
    _FENCE_CACHE[cache_key] = fence
    return fence


def url_id_map(url: str) -> dict[str, set[str]]:
    return explicit_id_map(str(url).encode("utf-8", "ignore"))


def url_ids(url: str) -> set[str]:
    ids = url_id_map(url)
    return set().union(*ids.values()) if ids else set()


def typed_fence_hit(ids: dict[str, set[str]], fence: dict[str, Any]) -> str | None:
    cached = fence.get("_id_sets") or {}
    for kind in ("product", "order", "category"):
        blocked = cached.get(kind) or {str(item) for item in fence[f"{kind}_ids"]}
        if ids.get(kind, set()) & blocked:
            return f"{kind}_id"
    return None


def fence_url_reason(url: str, fence: dict[str, Any]) -> str | None:
    canonical = canonical_url(url)
    if canonical in set(fence["canonical_urls"]):
        return "canonical_url"
    if url_search_queries(url) & set(fence["search_queries"]):
        return "search_query"
    hit = typed_fence_hit(url_id_map(url), fence)
    return f"entity_id_in_url:{hit}" if hit else None


def row_entity_id_map(row: dict[str, Any], default_type: str | None = None) -> dict[str, set[str]]:
    ids = empty_id_map()
    key = str(row.get("key") or "")
    if key.isdigit() and default_type in ids:
        ids[default_type].add(norm_id(key))
    for match in re.finditer(r"(order_id|product_id|category_id)/(\d{1,10})", key, flags=re.IGNORECASE):
        ids[id_type(match.group(1).encode())].add(norm_id(match.group(2)))
    for column, field in (row.get("fields") or {}).items():
        name = str(column).casefold()
        kind = None
        if re.search(r"product[-_]?id", name):
            kind = "product"
        elif re.search(r"category[-_]?id", name):
            kind = "category"
        elif re.search(r"order[-_]?id|^increment[-_]?id", name):
            kind = "order"
        if kind:
            for value in ((field or {}).get("text"), (field or {}).get("value")):
                if str(value or "").isdigit():
                    ids[kind].add(norm_id(str(value)))
    return ids


def row_entity_ids(row: dict[str, Any], default_type: str | None = None) -> set[str]:
    ids = row_entity_id_map(row, default_type)
    return set().union(*ids.values()) if ids else set()


def row_fence_hit(row: dict[str, Any], fence: dict[str, Any], default_type: str | None = None) -> str | None:
    return typed_fence_hit(row_entity_id_map(row, default_type), fence)


def filter_fenced_rows(rows: list[dict[str, Any]], fence: dict[str, Any],
                       default_type: str | None = None) -> tuple[list[dict[str, Any]], int]:
    kept, dropped = [], 0
    for row in rows:
        if row_fence_hit(row, fence, default_type):
            dropped += 1
        else:
            kept.append(row)
    return kept, dropped


def collection_rows_fence_hit(rows: list[dict[str, Any]], fence: dict[str, Any], default_type: str | None = None) -> int:
    return sum(1 for row in rows if row_fence_hit(row, fence, default_type))


def collection_fence_reason(url: str, rows: list[dict[str, Any]], fence: dict[str, Any]) -> str | None:
    reason = fence_url_reason(url, fence)
    if reason:
        return reason
    for row in rows:
        if row_fence_hit(row, fence):
            return "entity_id_in_rows"
    return None


def loose_text(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", str(value).casefold())).strip()


def fenced_product_title_norms(fence: dict[str, Any]) -> set[str]:
    cached = fence.get("_product_title_norms")
    if cached is not None:
        return set(cached)
    titles = set()
    for url in fence.get("canonical_urls") or []:
        path = urlsplit("http://" + str(url)).path
        slug = path.rstrip("/").rsplit("/", 1)[-1]
        if slug.endswith(".html") and slug.count("-") >= 3:
            titles.add(loose_text(slug[:-5]))
    fence["_product_title_norms"] = sorted(titles)
    return titles


def synthetic_row_fence_hit(row: dict[str, Any], fence: dict[str, Any]) -> str | None:
    key = str(row.get("key") or "")
    product_ids = (fence.get("_id_sets") or {}).get("product") or {str(item) for item in fence.get("product_ids") or []}
    if key.isdigit() and str(int(key)) in product_ids:
        return "product_id"
    fields = row.get("fields") or {}
    title_field = fields.get("title") or fields.get("product") or {}
    title = loose_text(str((title_field or {}).get("text") or (title_field or {}).get("value") or ""))
    if title and title in fenced_product_title_norms(fence):
        return "product_title"
    return None


def fence_stats(fence: dict[str, Any]) -> dict[str, int]:
    return {"urls": len(fence["canonical_urls"]), "queries": len(fence["search_queries"]),
            "product_ids": len(fence["product_ids"]), "order_ids": len(fence["order_ids"]),
            "category_ids": len(fence["category_ids"]), "entity_ids": len(fence["entity_ids"]),
            "files": int(fence.get("artifact_files") or 0)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(FENCE_PATH))
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args(argv)
    fence = write_fence(Path(args.out), workers=args.workers)
    print(json.dumps({"out": args.out, **fence_stats(fence)}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
