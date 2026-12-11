"""WebArena development tasks and read-only Playwright oracles."""
from __future__ import annotations

import json
import os
import re
import tempfile
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from tools.canary import Attempt, InvalidAuth, Prepared, Task, Unavailable
from tools.webarena import SITES, login_page, parse_answer, resolve


TUNE_TASKS = (
    Task("wa-25", "web", "shopping", "Extract reviewer names by text and rating across review pages",
         task_group="tune", category="filter-heavy"),
    Task("wa-43", "web", "shopping-admin", "Read the top three entries from the search terms grid",
         task_group="tune", category="admin-grid"),
    Task("wa-204", "web", "shopping-admin", "Find the latest completed order and extract sorted line items",
         task_group="tune", category="aggregation-sort"),
    Task("wa-269", "web", "shopping", "Open a category and apply a price filter",
         task_group="tune", category="navigation-url"),
    Task("wa-238", "web", "shopping", "Find the priciest item in a nested category",
         task_group="tune", category="navigation-url"),
)

# One task per eligible non-pilot intent family outside the tuning families. Reasons are selection rationale,
# not answers: every row is in the frozen dev split, excludes wa-793's state-changing cart objective, and uses
# either a retrieval-only evaluator or a read-only GET navigation target.
HELDOUT_TASKS = (
    Task("wa-4", "web", "shopping-admin", "Extract top-N bestselling product names for a fixed month",
         task_group="heldout", category="admin-grid"),
    Task("wa-109", "web", "shopping-admin", "Extract monthly completed-order counts over a date range",
         task_group="heldout", category="aggregation-sort"),
    Task("wa-120", "web", "shopping-admin", "Extract review title and rating rows above a rating threshold",
         task_group="heldout", category="filter-heavy"),
    Task("wa-148", "web", "shopping", "Look up a purchased item attribute as a string",
         task_group="heldout", category="string-answer"),
    Task("wa-209", "web", "shopping-admin", "Look up customer identity fields through an exact phone filter",
         task_group="heldout", category="admin-grid"),
    Task("wa-213", "web", "shopping-admin", "Extract low-rated review title and rating rows",
         task_group="heldout", category="filter-heavy"),
    Task("wa-231", "web", "shopping", "Look up the latest order number matching an order status",
         task_group="heldout", category="string-answer"),
    Task("wa-245", "web", "shopping-admin", "Identify the most dissatisfied customer for a product line",
         task_group="heldout", category="admin-grid"),
    Task("wa-274", "web", "shopping", "Open a storefront search-results URL",
         task_group="heldout", category="navigation-url"),
    Task("wa-279", "web", "shopping", "Extract product names and a price range for a brand/category query",
         task_group="heldout", category="aggregation-sort"),
    Task("wa-284", "web", "shopping", "Open the least expensive product matching capacity and price constraints",
         task_group="heldout", category="filter-heavy"),
    Task("wa-288", "web", "shopping-admin", "Look up the customer email associated with the most cancellations",
         task_group="heldout", category="aggregation-sort"),
    Task("wa-300", "web", "shopping", "Open the latest order-details page matching an order status",
         task_group="heldout", category="navigation-url"),
    Task("wa-320", "web", "shopping", "Calculate a monthly refund total including shipping",
         task_group="heldout", category="aggregation-sort"),
    Task("wa-325", "web", "shopping", "Open a search-results URL sorted by descending price",
         task_group="heldout", category="navigation-url"),
    Task("wa-331", "web", "shopping", "Calculate a monthly spend total excluding shipping",
         task_group="heldout", category="aggregation-sort"),
    Task("wa-334", "web", "shopping", "Look up the most recent purchase date for a product as a string",
         task_group="heldout", category="string-answer"),
    Task("wa-345", "web", "shopping-admin", "Count reviews inside a calendar-month filter",
         task_group="heldout", category="admin-grid"),
    Task("wa-387", "web", "shopping", "Extract reviewers matching brand and rating filters",
         task_group="heldout", category="filter-heavy"),
    Task("wa-704", "web", "shopping-admin", "Open an admin sales-report URL for a relative date range",
         task_group="heldout", category="navigation-url"),
)

HELDOUT_SELECTION_REASONS = {
    "wa-4": "admin top-N sales aggregation; independent intent family; retrieval-only evaluator",
    "wa-109": "admin monthly order-count aggregation over a date range; independent intent family; retrieval-only evaluator",
    "wa-120": "admin review-grid rating filter; independent intent family; retrieval-only evaluator",
    "wa-148": "storefront purchase-attribute lookup with a string answer; independent intent family; retrieval-only evaluator",
    "wa-209": "admin customer-grid exact filter; independent intent family; retrieval-only evaluator",
    "wa-213": "admin low-rating review-grid filter; independent intent family; retrieval-only evaluator",
    "wa-231": "storefront order-status lookup with a string answer; independent intent family; retrieval-only evaluator",
    "wa-245": "admin review aggregation for the most dissatisfied customer; independent intent family; retrieval-only evaluator",
    "wa-274": "storefront search-results URL navigation; independent intent family; read-only GET target",
    "wa-279": "storefront product-name and price-range aggregation; independent intent family; retrieval-only evaluator",
    "wa-284": "storefront price/capacity-filtered product navigation; independent intent family; read-only GET target",
    "wa-288": "admin cancellation-history customer lookup; independent intent family; retrieval-only evaluator; avoids the smoke-exposed sibling",
    "wa-300": "storefront status-filtered order-detail navigation; independent intent family; read-only GET target",
    "wa-320": "storefront monthly refund aggregation; independent intent family; retrieval-only evaluator",
    "wa-325": "storefront descending-price sorted listing URL; independent intent family; read-only GET target",
    "wa-331": "storefront monthly spend aggregation excluding shipping; independent intent family; retrieval-only evaluator",
    "wa-334": "storefront last-order date lookup with a string answer; independent intent family; retrieval-only evaluator",
    "wa-345": "admin review-count aggregation over a date filter; independent intent family; retrieval-only evaluator",
    "wa-387": "storefront reviewer retrieval with brand and rating filters; independent intent family; retrieval-only evaluator",
    "wa-704": "admin sales-report navigation over a relative date range; independent intent family; read-only GET target",
}

# Fresh sibling instantiations for a second held-out regression group. The rows cover the same non-mutating
# non-tuning intent families as the first held-out set where eligible instantiations exist, but no task ID is
# reused. Reasons are selection rationale, not answers.
HELDOUT2_TASKS = (
    Task("wa-3", "web", "shopping-admin", "Extract top-two bestselling product names for a calendar year",
         task_group="heldout2", category="admin-grid"),
    Task("wa-107", "web", "shopping-admin", "Extract monthly completed-order counts over a date range",
         task_group="heldout2", category="aggregation-sort"),
    Task("wa-123", "web", "shopping-admin", "Extract review title and rating rows above a rating threshold",
         task_group="heldout2", category="filter-heavy"),
    Task("wa-146", "web", "shopping", "Look up the dimensions of a purchased item",
         task_group="heldout2", category="string-answer"),
    Task("wa-210", "web", "shopping-admin", "Look up customer identity fields through an exact phone filter",
         task_group="heldout2", category="admin-grid"),
    Task("wa-215", "web", "shopping-admin", "Extract low-rated review title and rating rows",
         task_group="heldout2", category="filter-heavy"),
    Task("wa-233", "web", "shopping", "Look up the latest order number matching an order status",
         task_group="heldout2", category="string-answer"),
    Task("wa-246", "web", "shopping-admin", "Identify the most dissatisfied customer for a product line",
         task_group="heldout2", category="admin-grid"),
    Task("wa-275", "web", "shopping", "Open a storefront search-results URL",
         task_group="heldout2", category="navigation-url"),
    Task("wa-281", "web", "shopping", "Extract product names and a price range for a product query",
         task_group="heldout2", category="aggregation-sort"),
    Task("wa-285", "web", "shopping", "Open the least expensive product matching storage-capacity constraints",
         task_group="heldout2", category="filter-heavy"),
    Task("wa-290", "web", "shopping-admin", "Extract SKUs from cancellations by the customer with the most cancellations",
         task_group="heldout2", category="aggregation-sort"),
    Task("wa-301", "web", "shopping", "Open the latest order-details page matching an order status",
         task_group="heldout2", category="navigation-url"),
    Task("wa-319", "web", "shopping", "Calculate a monthly refund total including shipping",
         task_group="heldout2", category="aggregation-sort"),
    Task("wa-326", "web", "shopping", "Open a search-results URL sorted by relevance",
         task_group="heldout2", category="navigation-url"),
    Task("wa-332", "web", "shopping", "Calculate monthly spend totals excluding shipping",
         task_group="heldout2", category="aggregation-sort"),
    Task("wa-335", "web", "shopping", "Look up the most recent purchase date for a product",
         task_group="heldout2", category="string-answer"),
    Task("wa-336", "web", "shopping", "Look up the most recent purchase date for another product",
         task_group="heldout2", category="string-answer"),
    Task("wa-344", "web", "shopping-admin", "Count all reviews received by the shop",
         task_group="heldout2", category="admin-grid"),
    Task("wa-705", "web", "shopping-admin", "Open an admin sales-report URL for a relative date range",
         task_group="heldout2", category="navigation-url"),
)

HELDOUT2_SELECTION_REASONS = {
    "wa-3": "admin top-N sales aggregation; fresh sibling instantiation; retrieval-only evaluator",
    "wa-107": "admin monthly order-count aggregation over a date range; fresh sibling instantiation; retrieval-only evaluator",
    "wa-123": "admin review-grid rating filter; fresh sibling instantiation; retrieval-only evaluator; avoids the smoke-exposed sibling",
    "wa-146": "storefront purchase-attribute lookup for the customer's own order; fresh sibling instantiation; retrieval-only evaluator",
    "wa-210": "admin customer-grid exact filter; fresh sibling instantiation; retrieval-only evaluator",
    "wa-215": "admin low-rating review-grid filter; fresh sibling instantiation; retrieval-only evaluator",
    "wa-233": "storefront order-status lookup for the customer's own order; fresh sibling instantiation; retrieval-only evaluator",
    "wa-246": "admin review aggregation for the most dissatisfied customer; fresh sibling instantiation; retrieval-only evaluator",
    "wa-275": "storefront search-results URL navigation; fresh sibling instantiation; read-only GET target",
    "wa-281": "storefront product-name and price-range aggregation; fresh sibling instantiation; retrieval-only evaluator",
    "wa-285": "storefront capacity-filtered product navigation; fresh sibling instantiation; read-only GET target",
    "wa-290": "admin cancellation-history retrieval; fresh sibling instantiation; retrieval-only evaluator; avoids the smoke-exposed sibling",
    "wa-301": "storefront status-filtered order-detail navigation; fresh sibling instantiation; read-only GET target",
    "wa-319": "storefront monthly refund aggregation; fresh sibling instantiation; retrieval-only evaluator",
    "wa-326": "storefront relevance-sorted listing URL navigation; fresh sibling instantiation; read-only GET target",
    "wa-332": "storefront monthly spend aggregation excluding shipping; fresh sibling instantiation; retrieval-only evaluator",
    "wa-335": "storefront last-order date lookup for the customer's own order; fresh sibling instantiation; retrieval-only evaluator",
    "wa-336": "storefront last-order date lookup for the customer's own order; second fresh sibling instantiation; retrieval-only evaluator",
    "wa-344": "admin review-count retrieval; fresh sibling instantiation; retrieval-only evaluator",
    "wa-705": "admin sales-report navigation over a relative date range; fresh sibling instantiation; read-only GET target",
}

CUSTOM_TASKS = (
    Task("web-gitlab-issues", "web", "GitLab", "Filter issues and extract multiple rows", "not-live-verified",
         task_group="custom", category="filter-heavy"),
    Task("web-gitlab-project", "web", "GitLab", "Look up metadata across project tabs", "not-live-verified",
         task_group="custom", category="string-answer"),
    Task("web-reddit-posts", "web", "Reddit", "Find posts by community and sort order", "not-live-verified",
         task_group="custom", category="aggregation-sort"),
    Task("web-reddit-thread", "web", "Reddit", "Extract replies from a nested comment thread", "not-live-verified",
         task_group="custom", category="filter-heavy"),
    Task("web-map-route", "web", "Map", "Find a route and read its distance and duration", "not-live-verified",
         task_group="custom", category="string-answer"),
)

TASKS = TUNE_TASKS + HELDOUT_TASKS + HELDOUT2_TASKS + CUSTOM_TASKS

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


def terminal_prompts(intent: str, kind: str, schema: str) -> tuple[str, str]:
    answer_shape = (
        f"a JSON object containing task_type ({kind}), status (SUCCESS if complete), "
        f"retrieved_data (schema: {schema}), and error_details (null if complete)"
    )
    result_prompt = (
        f"{intent}\n\nCall done(result={{\"answered\": ...}}) where the answered value is "
        f"{answer_shape}."
    )
    legacy_prompt = f"{intent}\n\nCall done(answer=...) with {answer_shape}."
    return result_prompt, legacy_prompt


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
    if any(token(response.get(key)) != token(expected[key]) for key in ("task_type", "status")):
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



def origin(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, "", "", ""))


def custom_site_urls() -> dict[str, str]:
    """Resolve custom local-site roots when a run starts, not when the module is imported."""
    return {
        "gitlab": os.environ.get("CANARY_GITLAB_URL", "http://localhost:8023").rstrip("/"),
        "reddit": os.environ.get("CANARY_REDDIT_URL", "http://localhost:9999").rstrip("/"),
        "map": os.environ.get("CANARY_MAP_URL", "http://localhost:3000").rstrip("/"),
    }


def custom_envelope(data: Any) -> dict[str, Any]:
    return {"task_type": "retrieve", "status": "SUCCESS", "retrieved_data": data, "error_details": None}


def token(value: Any) -> str:
    return str(value or "").casefold()


def custom_response_matches(attempt: Attempt, expected: dict[str, Any]) -> bool:
    response = attempt.answer if isinstance(attempt.answer, dict) else parse_answer(
        attempt.answer if isinstance(attempt.answer, str) else "",
    )
    if not attempt.done or not isinstance(response, dict):
        return False
    if token(response.get("task_type")) != token(expected.get("task_type")):
        return False
    if token(response.get("status")) != token(expected.get("status")):
        return False
    actual = response.get("retrieved_data")
    wanted = expected.get("retrieved_data")
    if isinstance(actual, dict) and isinstance(wanted, dict) and "duration_minutes" in wanted:
        if set(actual) != set(wanted):
            return False
        try:
            numeric = (
                abs(float(actual.get("distance_value")) - float(wanted["distance_value"])) <= 0.2,
                abs(float(actual.get("duration_minutes")) - float(wanted["duration_minutes"])) <= 1.0,
            )
        except (TypeError, ValueError):
            return False
        return all(numeric) and token(actual.get("distance_unit")) == token(wanted.get("distance_unit"))
    return canonical_value(actual) == canonical_value(wanted)


def links(page, scope: str = "main") -> list[tuple[str, str]]:
    root = page.locator(scope).first
    if not root.count():
        return []
    raw = root.evaluate(
        """node => Array.from(node.querySelectorAll('a[href]')).map(a => [a.href, (a.innerText || a.textContent || '').trim()])"""
    )
    return [(str(href), " ".join(str(text).split())) for href, text in raw]


def gitlab_project_link(page) -> tuple[str, str]:
    forbidden = {"explore", "help", "users", "dashboard", "admin", "search", "user"}
    for scope in ("main ul.projects-list", "main .projects-list", "main"):
        for href, text in links(page, scope):
            parts = [part for part in urlsplit(href).path.split("/") if part]
            if len(parts) == 2 and parts[0] not in forbidden and text:
                return "/".join(parts), text
    raise Unavailable("GitLab Explore did not expose a public project link in the projects list.")


def first_gitlab_project(page) -> tuple[str, str]:
    base = custom_site_urls()["gitlab"]
    visit(page, f"{base}/explore/projects")
    return gitlab_project_link(page)


def gitlab_project_title(page, project: str, fallback: str) -> str:
    base = custom_site_urls()["gitlab"]
    visit(page, f"{base}/{project}")
    heading = page.locator("main h1, .project-title h1, h1").first
    title = " ".join((heading.text_content() or "").split()) if heading.count() else ""
    return title or fallback


def gitlab_issue_titles(page) -> list[str]:
    scope = page.locator("main .issues-list, main .content-list, main").first
    anchors = scope.locator("a[href*='/-/issues/']").all() if scope.count() else []
    titles = []
    for anchor in anchors:
        href = anchor.get_attribute("href") or ""
        path = urlsplit(href).path
        if "#notes" in href or not re.search(r"/-/issues/\d+$", path):
            continue
        text = " ".join((anchor.text_content() or "").split())
        if text and text not in titles:
            titles.append(text)
    return titles


def gitlab_issues_expected(page) -> dict[str, Any]:
    base = custom_site_urls()["gitlab"]
    project, listed_title = first_gitlab_project(page)
    project_title = gitlab_project_title(page, project, listed_title)
    visit(page, f"{base}/{project}/-/issues?scope=all&sort=created_desc")
    titles = gitlab_issue_titles(page)
    if len(titles) < 3:
        raise Unavailable("The first GitLab project does not expose three issue title links.")
    return {"project": project, "project_title": project_title, "issue_titles": titles[:3]}


def gitlab_project_expected(page) -> dict[str, Any]:
    project, listed_title = first_gitlab_project(page)
    title = gitlab_project_title(page, project, listed_title)
    branch = ""
    for href, _text in links(page, "main"):
        marker = f"/{project}/-/tree/"
        path = urlsplit(href).path
        if marker in path:
            branch = path.split(marker, 1)[1].strip("/").split("/", 1)[0]
            break
    body = " ".join((page.locator("main").inner_text() or "").split()) if page.locator("main").count() else ""
    if not branch:
        match = re.search(r"\bdefault branch\s+([A-Za-z0-9_.\-/]+)", body, re.I)
        branch = match[1] if match else ""
    if not title or not branch:
        raise Unavailable("The first GitLab project did not expose its title and default branch.")
    return {"project": project, "project_title": title, "default_branch": branch}


def reddit_forum_links(page) -> list[str]:
    forums = []
    for scope in ("main .forum-list", "main table", "main"):
        for href, _text in links(page, scope):
            match = re.fullmatch(r"/f/([A-Za-z0-9_]+)", urlsplit(href).path)
            if match and match[1] != "all" and match[1] not in forums:
                forums.append(match[1])
        if forums:
            return forums
    return []


def first_reddit_forum(page) -> str:
    base = custom_site_urls()["reddit"]
    visit(page, f"{base}/forums")
    forums = reddit_forum_links(page)
    if not forums:
        visit(page, f"{base}/forums/by_category")
        forums = reddit_forum_links(page)
    if not forums:
        raise Unavailable("Postmill did not expose a forum directory row.")
    return forums[0]


def submission_rows(page) -> list[dict[str, str]]:
    rows = []
    for row in page.locator("main .submission-row, .submission-list .submission-row").all():
        link = row.locator("a.submission-link, .submission-title a").first
        if not link.count():
            continue
        title = " ".join((link.text_content() or "").split())
        href = ""
        # Link submissions use `.submission-link` for the external destination. The thread oracle needs
        # the local comments/permalink URL instead, so prefer explicit local permalink anchors in page order.
        for anchor in row.locator("a").all():
            candidate = anchor.get_attribute("href") or ""
            if candidate.startswith("/f/") and "/user/" not in candidate:
                href = candidate
                break
        if not href:
            candidate = link.get_attribute("href") or ""
            href = candidate if candidate.startswith("/") else ""
        author = row.locator(".submission-user, .submission-author, a[href^='/user/']").first
        author_text = " ".join((author.text_content() or "").split()) if author.count() else ""
        if title:
            rows.append({"title": title, "author": author_text, "href": href})
    return rows


def reddit_posts_expected(page) -> dict[str, Any]:
    base = custom_site_urls()["reddit"]
    forum = first_reddit_forum(page)
    visit(page, f"{base}/f/{forum}/new")
    rows = submission_rows(page)
    if len(rows) < 3:
        raise Unavailable("The first Postmill forum does not expose three submissions.")
    return {"forum": forum, "posts": [{"title": row["title"], "author": row["author"]} for row in rows[:3]]}


def comment_rows(page, body_chars: int = 200) -> list[dict[str, str]]:
    comments = []
    for node in page.locator("main .comment, .comments .comment").all():
        author = node.locator(".comment-user, .comment-author, a[href^='/user/']").first
        body = node.locator(".comment-body, .comment-text, .formatted").first
        author_text = " ".join((author.text_content() or "").split()) if author.count() else ""
        body_text = " ".join((body.text_content() or "").split()) if body.count() else ""
        if author_text and body_text:
            comments.append({"author": author_text, "body_prefix": body_text[:body_chars]})
    return comments


def reddit_thread_expected(page) -> dict[str, Any]:
    base = custom_site_urls()["reddit"]
    forum = first_reddit_forum(page)
    visit(page, f"{base}/f/{forum}/new")
    rows = submission_rows(page)
    if not rows:
        raise Unavailable("The first Postmill forum does not expose a submission.")
    href = rows[0]["href"]
    if href.startswith("/"):
        href = base + href
    visit(page, href)
    comments = comment_rows(page)
    if len(comments) < 3:
        raise Unavailable("The first Postmill thread does not expose at least three comments.")
    return {"forum": forum, "post_title": rows[0]["title"], "comments": comments[:3]}


CMU = (40.4442, -79.9427)
CATHEDRAL = (40.4444, -79.9532)
MAP_ENGINE = "fossgis_osrm_car"


def parse_duration_minutes(text: str) -> float | None:
    clock = re.search(r"\b(\d+):(\d{2})\b", text)
    if clock:
        return float(int(clock[1]) * 60 + int(clock[2]))
    hours = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours)\b", text, re.I)
    minutes = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:min|mins|minute|minutes)\b", text, re.I)
    if hours or minutes:
        return (float(hours[1]) * 60 if hours else 0.0) + (float(minutes[1]) if minutes else 0.0)
    return None


def parse_distance(text: str) -> tuple[float, str] | None:
    match = re.search(r"\b(\d+(?:\.\d+)?)\s*(km|m|mi|ft)\b", text, re.I)
    if not match:
        return None
    return float(match[1]), match[2].casefold()


def parse_directions_text(text: str) -> dict[str, Any] | None:
    compact = " ".join(text.split())
    distance = parse_distance(compact)
    duration = parse_duration_minutes(compact)
    if distance is None or duration is None:
        return None
    return {"distance_value": distance[0], "distance_unit": distance[1], "duration_minutes": duration}


def map_route_expected(page) -> dict[str, Any]:
    base = custom_site_urls()["map"]
    route = f"{CMU[0]},{CMU[1]};{CATHEDRAL[0]},{CATHEDRAL[1]}"
    visit(page, f"{base}/directions?engine={MAP_ENGINE}&route={route}")
    container = page.locator("#sidebar_content, .directions, .routing-panel, main").first
    try:
        container.wait_for(state="visible", timeout=10_000)
    except Exception as exc:
        raise Unavailable("The local map did not render a directions result container.") from exc
    parsed = parse_directions_text(container.inner_text() or "")
    if parsed is None:
        raise Unavailable("The local map did not expose a parseable route distance and duration.")
    return parsed


def schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


STRING = {"type": "string"}
NUMBER = {"type": "number"}
CUSTOM_SCHEMAS = {
    "web-gitlab-issues": schema({
        "project": STRING, "project_title": STRING,
        "issue_titles": {"type": "array", "items": STRING, "minItems": 3, "maxItems": 3},
    }, ["project", "project_title", "issue_titles"]),
    "web-gitlab-project": schema({"project": STRING, "project_title": STRING, "default_branch": STRING},
                                 ["project", "project_title", "default_branch"]),
    "web-reddit-posts": schema({
        "forum": STRING,
        "posts": {"type": "array", "minItems": 3, "maxItems": 3,
                  "items": schema({"title": STRING, "author": STRING}, ["title", "author"])},
    }, ["forum", "posts"]),
    "web-reddit-thread": schema({
        "forum": STRING, "post_title": STRING,
        "comments": {"type": "array", "minItems": 3, "maxItems": 3,
                     "items": schema({"author": STRING, "body_prefix": STRING}, ["author", "body_prefix"])},
    }, ["forum", "post_title", "comments"]),
    "web-map-route": schema({"distance_value": NUMBER, "distance_unit": STRING, "duration_minutes": NUMBER},
                            ["distance_value", "distance_unit", "duration_minutes"]),
}

CUSTOM_WEB = {
    "web-gitlab-issues": {
        "site": "gitlab", "start": "/explore/projects", "oracle": gitlab_issues_expected,
        "intent": "Open the first public project row in the GitLab Explore projects list, open its issues sorted by newest first, "
                  "and report exactly these keys: project (namespace/path), project_title, and issue_titles (exactly the first three issue title texts).",
    },
    "web-gitlab-project": {
        "site": "gitlab", "start": "/explore/projects", "oracle": gitlab_project_expected,
        "intent": "Open the first public project row in the GitLab Explore projects list and report exactly these keys: "
                  "project (namespace/path), project_title, and default_branch.",
    },
    "web-reddit-posts": {
        "site": "reddit", "start": "/forums", "oracle": reddit_posts_expected,
        "intent": "Open the first forum directory row on the Postmill forums page (not /f/all), choose the New sort, and report exactly "
                  "these keys: forum and posts. posts must contain exactly the first three rows, each with title and author.",
    },
    "web-reddit-thread": {
        "site": "reddit", "start": "/forums", "oracle": reddit_thread_expected,
        "intent": "Open the first forum directory row on the Postmill forums page (not /f/all), choose New, open the first post, and report exactly "
                  "these keys: forum, post_title, and comments. comments must contain exactly the first three comments in page order, each with author and body_prefix "
                  "(the normalized whitespace body prefix, maximum 200 characters).",
    },
    "web-map-route": {
        "site": "map", "start": "/", "oracle": map_route_expected,
        "intent": f"Use the pinned driving route engine {MAP_ENGINE} from coordinates {CMU[0]},{CMU[1]} to {CATHEDRAL[0]},{CATHEDRAL[1]} "
                  "(Carnegie Mellon University to Cathedral of Learning). Report exactly distance_value, distance_unit, and duration_minutes. "
                  "Convert H:MM or hours/minutes text to decimal minutes.",
    },
}


@contextmanager
def prepare_custom_web(task: Task):
    from playwright.sync_api import Error, sync_playwright

    spec = CUSTOM_WEB[task.id]
    base = custom_site_urls()[spec["site"]]
    start_url = base + spec["start"]
    schema = json.dumps(CUSTOM_SCHEMAS[task.id], separators=(",", ":"))
    prompt, prompt_answer = terminal_prompts(spec["intent"], "retrieve", schema)
    with tempfile.TemporaryDirectory(prefix="canary-web-") as temp, sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=True)
        except Error as exc:
            raise Unavailable("Install the repo's Playwright Chromium to run the web canary.") from exc
        try:
            context = browser.new_context()
            page = context.new_page()
            visit(page, start_url)
            expected_data = spec["oracle"](page)
            expected = custom_envelope(expected_data)
            visit(page, start_url)
            storage = Path(temp) / "state.json"
            context.storage_state(path=storage)

            def verify(attempt: Attempt) -> bool:
                return custom_response_matches(attempt, expected)

            def oracle() -> Attempt:
                return Attempt(answer=expected, final_url=page.url, done=True)

            negative = {"task_type": "retrieve", "status": "SUCCESS", "retrieved_data": None, "error_details": None}
            yield Prepared(
                prompt, verify, oracle, "live-custom", start_url=start_url, storage_state=storage,
                start_attempt=Attempt(answer=negative, final_url=page.url, done=True), prompt_answer=prompt_answer,
                allowed_origins=(origin(base),),
            )
        finally:
            browser.close()


LIVE_RETRIEVAL = {25: ("live-reviews", rating_limited_reviews), 43: ("live-grid", search_terms)}


@dataclass
class WebArenaAuthShare:
    """One per-repeat storage-state artifact shared by every arm, with lazy validation inside task setup."""

    site: str
    path: Path
    ready: bool = False
    error: str | None = None


def webarena_auth_site(task: Task) -> str | None:
    if task.id in CUSTOM_WEB or not task.id.startswith("wa-"):
        return None
    site = task.app.replace("-", "_")
    if site not in {"shopping", "shopping_admin"}:
        raise ValueError(f"unsupported WebArena auth site for {task.id}: {task.app}")
    return site


@contextmanager
def shared_webarena_auth(task: Task):
    site = webarena_auth_site(task)
    if site is None:
        yield None
        return
    with tempfile.TemporaryDirectory(prefix="canary-webarena-auth-") as temp:
        yield WebArenaAuthShare(site, Path(temp) / "state.json")


def storage_state_problem(document: Any, site: str) -> str | None:
    """Validate the shape and local scope of a storage-state document without reading session values."""
    if not isinstance(document, dict):
        return "storage state is not a JSON object"
    cookies = document.get("cookies")
    if not isinstance(cookies, list) or not cookies:
        return "storage state has no cookies"
    expected_host = urlsplit(SITES[site]["url"]).hostname or ""
    local_hosts = {"localhost", "127.0.0.1"}
    saw_expected = False
    for cookie in cookies:
        if not isinstance(cookie, dict) or not isinstance(cookie.get("name"), str) or not cookie.get("name"):
            return "storage state contains a malformed cookie"
        domain = str(cookie.get("domain") or "").lstrip(".")
        if domain not in local_hosts:
            return "storage state contains a non-local cookie domain"
        saw_expected = saw_expected or domain == expected_host
    if not saw_expected:
        return f"storage state has no cookie for {expected_host}"
    origins = document.get("origins", [])
    if not isinstance(origins, list):
        return "storage state origins are malformed"
    expected_origin = origin(SITES[site]["url"])
    for entry in origins:
        if not isinstance(entry, dict) or entry.get("origin") != expected_origin:
            return "storage state contains an unexpected origin"
    return None


def write_fresh_login_state(browser, site: str, path: Path) -> None:
    context = browser.new_context()
    try:
        page = context.new_page()
        page.set_default_timeout(120_000)
        try:
            authenticated = login_page(page, site)
        except Exception as exc:
            raise InvalidAuth(f"{site} login did not reach an authenticated page ({type(exc).__name__})") from exc
        if not authenticated:
            raise InvalidAuth(f"{site} login did not reach an authenticated page")
        context.storage_state(path=str(path))
    finally:
        context.close()


def authenticated_page_problem(page, site: str) -> str | None:
    if site == "shopping_admin":
        if page.get_by_label("Username").count():
            return "admin login form is visible"
        try:
            page.locator("#nav").wait_for(timeout=15_000)
        except Exception:
            return "admin navigation is absent"
        return None
    path = urlsplit(page.url).path.casefold()
    if "login" in path:
        return "customer login page is visible"
    if "/customer/account" in path:
        return None
    if page.get_by_role("link", name=re.compile("Sign Out", re.I)).count():
        return None
    return "customer account markers are absent"


def validate_auth_state(browser, site: str, path: Path) -> None:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InvalidAuth(f"{site} storage state could not be read after login") from exc
    if problem := storage_state_problem(document, site):
        raise InvalidAuth(f"{site} storage state is invalid: {problem}")
    context = browser.new_context(storage_state=str(path))
    try:
        page = context.new_page()
        probe = (
            SITES[site]["url"] if site == "shopping_admin"
            else f"{SITES[site]['url']}/customer/account/"
        )
        try:
            page.goto(probe, wait_until="domcontentloaded", timeout=25_000)
            problem = authenticated_page_problem(page, site)
        except Exception as exc:
            raise InvalidAuth(f"{site} auth validation failed to open the local probe ({type(exc).__name__})") from exc
        if problem:
            raise InvalidAuth(f"{site} storage state failed fresh-context validation: {problem}")
    finally:
        context.close()


def ensure_webarena_auth(browser, auth: WebArenaAuthShare) -> Path:
    if auth.error:
        raise InvalidAuth(auth.error)
    try:
        if not auth.ready:
            write_fresh_login_state(browser, auth.site, auth.path)
            auth.ready = True
        validate_auth_state(browser, auth.site, auth.path)
    except InvalidAuth as exc:
        auth.error = str(exc)
        raise
    except Exception as exc:
        auth.error = f"{auth.site} auth preparation failed ({type(exc).__name__})"
        raise InvalidAuth(auth.error) from exc
    return auth.path


@contextmanager
def prepare_web(task: Task, root: Path, *, oracle_setup: Callable[[Path, dict[str, Any], Any], Path | None] | None = None,
                auth: WebArenaAuthShare | None = None):
    from playwright.sync_api import Error, sync_playwright

    if task.id in CUSTOM_WEB:
        with prepare_custom_web(task) as prepared:
            yield prepared
        return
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
    if evaluator["expected"]["task_type"] == "mutate" or any(
        str(check["expected"].get("http_method", "GET")).upper() != "GET"
        or check["expected"].get("post_data") is not None
        or check["expected"].get("event_type") == "modification"
        for check in navigation
    ):
        raise ValueError("state-mutating WebArena tasks are excluded from the canary")
    expected_url = route(navigation[0]) if navigation else ""
    if expected_url and urlsplit(expected_url).netloc != urlsplit(start_url).netloc:
        raise ValueError("unexpected navigation target origin")
    ignored = (navigation[0].get("ignored_query_params_patterns") or []) if navigation else []
    oracle_kind, read_live = LIVE_RETRIEVAL.get(tid, ("source-answer", None))
    kind = evaluator["expected"]["task_type"]
    schema = json.dumps(evaluator["results_schema"], separators=(",", ":"))
    prompt, prompt_answer = terminal_prompts(config["intent"], kind, schema)
    with tempfile.TemporaryDirectory(prefix="canary-web-") as temp, sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=True)
        except Error as exc:
            raise Unavailable("Install the repo's Playwright Chromium to run the web canary.") from exc
        try:
            auth = auth or WebArenaAuthShare(site, Path(temp) / "state.json")
            storage = ensure_webarena_auth(browser, auth)
            context = browser.new_context(storage_state=str(storage))
            page = context.new_page()
            visit(page, start_url)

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
                prompt_answer=prompt_answer, allowed_origins=(origin(SITES[site]["url"]),),
            )
        finally:
            browser.close()
