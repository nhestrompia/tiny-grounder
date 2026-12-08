"""WebArena development tasks and read-only Playwright oracles."""
from __future__ import annotations

import json
import re
import tempfile
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from tools.canary import Attempt, Prepared, Task, Unavailable
from tools.webarena import SITES, parse_answer, resolve


TASKS = (
    Task("wa-25", "web", "shopping", "Extract reviewer names by text and rating across review pages"),
    Task("wa-43", "web", "shopping-admin", "Read the top three entries from the search terms grid"),
    Task("wa-204", "web", "shopping-admin", "Find the latest completed order and extract sorted line items"),
    Task("wa-269", "web", "shopping", "Open a category and apply a price filter"),
    Task("wa-238", "web", "shopping", "Find the priciest item in a nested category"),
    Task("web-gitlab-issues", "web", "GitLab", "Filter issues and extract multiple rows", "pending"),
    Task("web-gitlab-project", "web", "GitLab", "Look up metadata across project tabs", "pending"),
    Task("web-reddit-posts", "web", "Reddit", "Find posts by community and sort order", "pending"),
    Task("web-reddit-thread", "web", "Reddit", "Extract replies from a nested comment thread", "pending"),
    Task("web-map-route", "web", "Map", "Find a route and read its distance and duration", "pending"),
)
ACTIVE_IDS = {int(task.id.removeprefix("wa-")) for task in TASKS if task.status == "ready"}


def split_ids(path: Path, member: str) -> set[int]:
    if member not in {"dev", "pilot_exposed"}:
        raise ValueError("only the development split and pilot exclusion are supported")
    # The split manifest is not the dataset. Decode only the requested integer array.
    match = re.search(rb'"' + member.encode() + rb'"\s*:\s*(\[[\d,\s]*\])', path.read_bytes())
    if match is None:
        raise ValueError("missing development split member")
    return set(json.loads(match[1]))


def load_configs(root: Path, ids: set[int]) -> dict[int, dict[str, Any]]:
    split = root / "split/split.json"
    dataset = root / "webarena-verified/assets/dataset/webarena-verified.json"
    if not split.is_file() or not dataset.is_file():
        raise Unavailable("WebArena data is missing; pass --webarena-root from a provisioned checkout.")
    if not ids <= (split_ids(split, "dev") - split_ids(split, "pilot_exposed")):
        raise ValueError("a canary task is outside the development split")
    configs = {}
    # The existing distribution is one pretty-printed JSON array. Scan its record framing
    # as bytes, but never buffer or decode a task unless its ID is in the dev allowlist.
    with dataset.open("rb") as stream:
        if next(stream).strip() != b"[":
            raise ValueError("unexpected WebArena config layout")
        for line in stream:
            if line.strip() == b"]":
                break
            if line.rstrip() != b"  {":
                raise ValueError("unexpected WebArena record framing")
            sites, task_id = next(stream), next(stream)
            match = re.fullmatch(rb'    "task_id": (\d+),', task_id.rstrip())
            if match is None or not sites.startswith(b'    "sites":'):
                raise ValueError("unexpected WebArena record header")
            number = int(match[1])
            record = [line, sites, task_id] if number in ids else None
            for part in stream:
                if record is not None:
                    record.append(part)
                if part.rstrip() in {b"  },", b"  }"}:
                    break
            else:
                raise ValueError("unterminated WebArena record")
            if record is not None:
                configs[number] = json.loads(b"".join(record).rstrip().removesuffix(b","))
            if configs.keys() == ids:
                return configs
    raise ValueError("a development task is absent from the WebArena configs")


def canonical_value(value: Any) -> Any:
    if isinstance(value, str):
        return " ".join(value.split()).casefold()
    if isinstance(value, dict):
        return tuple(sorted((key, canonical_value(item)) for key, item in value.items()))
    if isinstance(value, list):
        return tuple(canonical_value(item) for item in value)
    if isinstance(value, bool):
        return ("bool", value)
    return value


def response_matches(attempt: Attempt, config: dict[str, Any]) -> bool:
    response = attempt.answer if isinstance(attempt.answer, dict) else parse_answer(
        attempt.answer if isinstance(attempt.answer, str) else "",
    )
    expected = config["expected"]
    if not attempt.done or not isinstance(response, dict) or "retrieved_data" not in response:
        return False
    if any(response.get(key) != expected[key] for key in ("task_type", "status")):
        return False
    actual, gold = response["retrieved_data"], expected["retrieved_data"]
    if gold is None:
        return actual is None
    if not isinstance(actual, list) or not isinstance(gold, list):
        return False
    try:
        got, want = tuple(map(canonical_value, actual)), tuple(map(canonical_value, gold))
        return got == want if config.get("ordered") else Counter(got) == Counter(want)
    except (TypeError, ValueError):
        return False


def route(config: dict[str, Any]) -> str:
    expected = config["expected"]
    address = urlsplit(resolve(expected["url"]))
    query = parse_qsl(address.query, keep_blank_values=True)
    query.extend((key, value) for key, values in expected.get("query_params", {}).items()
                 for value in (values if isinstance(values, list) else [values]))
    return urlunsplit(address._replace(query=urlencode(query)))


def route_matches(actual: str, expected: str, ignored: list[str]) -> bool:
    def parts(address: str):
        url = urlsplit(address)
        host = "localhost" if url.hostname in {"localhost", "127.0.0.1"} else url.hostname
        query = sorted((key, value) for key, value in parse_qsl(url.query, keep_blank_values=True)
                       if not any(re.search(pattern, key) for pattern in ignored))
        return url.scheme, host, url.port, url.path.rstrip("/"), query

    try:
        return parts(actual) == parts(expected)
    except ValueError:
        return False


def visit(page, url: str) -> None:
    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=25_000)
    except Exception as exc:
        raise Unavailable("Playwright could not open the WebArena page.") from exc
    if response is None or not response.ok or urlsplit(page.url).hostname not in {"localhost", "127.0.0.1"}:
        raise Unavailable("The WebArena page did not return a successful local response.")


def admin_start(page, url: str, cfg: dict[str, Any]) -> None:
    visit(page, url)
    username = page.get_by_label("Username")
    if username.count():
        username.fill(cfg["user"])
        page.get_by_label("Password").fill(cfg["password"])
        page.get_by_role("button", name="Sign in").click(no_wait_after=True)
    try:
        page.locator("#nav").wait_for(timeout=30_000)
    except Exception as exc:
        raise Unavailable("The local shopping-admin login did not reach the dashboard.") from exc


def search_terms(page) -> list[str]:
    link = page.locator("#nav a").filter(has_text=re.compile(r"^Search Terms$")).first
    url = link.get_attribute("href")
    if not url or urlsplit(url).netloc != urlsplit(page.url).netloc:
        raise Unavailable("The local Search Terms grid is missing.")
    visit(page, url)
    uses = page.get_by_role("columnheader", name="Uses", exact=True)
    table = page.locator("table").filter(has=uses)
    headers = [" ".join(text.split()) for text in table.get_by_role("columnheader").all_inner_texts()]
    term_col, uses_col = headers.index("Search Query"), headers.index("Uses")
    entries = []
    for row in table.locator("tbody tr").all():
        cells = row.locator("td").all_inner_texts()
        if len(cells) == len(headers):
            entries.append((int(cells[uses_col].replace(",", "")), cells[term_col]))
    if len(entries) < 3:
        raise Unavailable("The local Search Terms grid does not contain three rows.")
    return [term for _, term in sorted(entries, key=lambda entry: -entry[0])[:3]]


def rating_limited_reviews(page) -> list[str]:
    origin = urlsplit(page.url).netloc
    page.locator("#tab-label-reviews-title").click()
    reviewers = []
    seen = set()
    for _ in range(10):
        reviews = page.locator(".review-item")
        reviews.first.wait_for(state="attached")
        for review in reviews.all():
            title = review.locator(".review-title").text_content()
            contents = review.locator(".review-content").text_content()
            if "print quality" not in " ".join(f"{title} {contents}".lower().split()):
                continue
            rating = review.locator(".rating-result [itemprop=ratingValue]")
            display = rating.get_attribute("content") or rating.text_content()
            percentage = re.search(r"(\d+(?:\.\d+)?)\s*%", display or "")
            if percentage is None:
                raise Unavailable("The storefront did not expose a review rating percentage.")
            if float(percentage[1]) <= 60:
                reviewers.append(review.locator(".review-author .review-details-value").text_content().strip())
        next_link = page.locator("#product-review-container .pages-next, #product-review-container .action.next")
        if not next_link.count():
            return reviewers
        url = next_link.first.get_attribute("href")
        if not url or url in seen or urlsplit(url).netloc != origin:
            raise Unavailable("Storefront review pagination left the local result set.")
        seen.add(url)
        visit(page, url)
    raise Unavailable("Storefront review pagination exceeded the oracle limit.")


LIVE_RETRIEVAL = {25: ("live-reviews", rating_limited_reviews), 43: ("live-grid", search_terms)}


@contextmanager
def prepare_web(task: Task, root: Path, *, oracle_setup: Callable[[Path, dict[str, Any], Any], Path | None] | None = None):
    from playwright.sync_api import Error, sync_playwright

    tid = int(task.id.removeprefix("wa-"))
    if tid not in ACTIVE_IDS:
        raise ValueError("task is not on the web canary allowlist")
    config = load_configs(root, {tid})[tid]
    site, = config["sites"]
    if site not in {"shopping", "shopping_admin"}:
        raise ValueError("unsupported WebArena site")
    start_url = resolve(config["start_urls"][0])
    if urlsplit(start_url).netloc != urlsplit(SITES[site]["url"]).netloc:
        raise ValueError("unexpected origin in the development task config")
    evaluator, *navigation = config["eval"]
    if evaluator["evaluator"] != "AgentResponseEvaluator" or any(
        check["evaluator"] != "NetworkEventEvaluator" for check in navigation
    ) or len(navigation) > 1:
        raise ValueError("unsupported WebArena evaluator")
    expected_url = route(navigation[0]) if navigation else ""
    if expected_url and urlsplit(expected_url).netloc != urlsplit(start_url).netloc:
        raise ValueError("unexpected navigation target origin")
    ignored = (navigation[0].get("ignored_query_params_patterns") or []) if navigation else []
    oracle_kind, read_live = LIVE_RETRIEVAL.get(tid, ("source-answer", None))
    kind = evaluator["expected"]["task_type"]
    schema = json.dumps(evaluator["results_schema"], separators=(",", ":"))
    prompt = (
        f"{config['intent']}\n\nCall done(answer=...) with a JSON object containing task_type ({kind}), "
        f"status (SUCCESS if complete), retrieved_data (schema: {schema}), and error_details (null if complete)."
    )
    with tempfile.TemporaryDirectory(prefix="canary-web-") as temp, sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=True)
        except Error as exc:
            raise Unavailable("Install the repo's Playwright Chromium to run the web canary.") from exc
        try:
            context = browser.new_context()
            page = context.new_page()
            if site == "shopping_admin":
                admin_start(page, start_url, SITES[site])
            else:
                visit(page, start_url)
            storage = Path(temp) / "state.json"
            context.storage_state(path=storage)

            def verify(attempt: Attempt) -> bool:
                return response_matches(attempt, evaluator) and (
                    not expected_url or route_matches(attempt.final_url, expected_url, ignored)
                )

            def oracle() -> Attempt:
                expected = dict(evaluator["expected"])
                if expected_url:
                    visit(page, expected_url)
                elif read_live is not None:
                    expected["retrieved_data"] = read_live(page)
                return Attempt(answer=expected, final_url=page.url, done=True)

            negative = {"task_type": kind, "status": "SUCCESS",
                        "retrieved_data": None if expected_url else [], "error_details": None}
            yield Prepared(
                prompt, verify, oracle, "live-target" if expected_url else oracle_kind,
                start_url=start_url, storage_state=storage,
                start_attempt=Attempt(answer=negative, final_url=page.url, done=True),
                relevance_oracle=oracle_setup(Path(temp), config, page) if oracle_setup else None,
            )
        finally:
            browser.close()
