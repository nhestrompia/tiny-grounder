"""Build the agent-query fine-tuning mixture.

Two additions are written under data/agentq:

* harvested NON-WebArena benchmark queries. Frozen-HAR task pages are re-extracted offline, and a
  find/observe query is paired with the element the agent then clicked or typed into. Harvesting is
  intentionally limited to the pre-action prefix of a run: that page state is exactly the frozen initial
  HAR state, so no live web access or approximate multi-step replay is needed.
* synthetic literal queries from train-split web pages: exact labels, role-augmented labels, partials,
  disjunctions, row/context forms, typos and case variation.

The final train file keeps half of its rows from a filtered sample of mix_v3, preserving the older
human-instruction and zero-overlap distribution. The dev file contains only agentq additions and is
held out by site.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from grounder.data.crawl import registrable_domain  # noqa: E402
from grounder.data.pages import load_examples, load_pages, load_pages_from, write_examples, write_page  # noqa: E402
from grounder.records import Element, Example, Page, equiv_ids  # noqa: E402
from tools.agentq_leakage import eval_keys, norm_query, train_page_index  # noqa: E402
from tools.harvest_queries import parse_action  # noqa: E402

ACTIONS = {"click", "type"}
INTERACTIVE_ROLES = {
    "button", "link", "textbox", "searchbox", "checkbox", "radio", "switch", "combobox", "option", "tab",
    "menuitem", "slider",
}
ROLE_WORD = {
    "button": "button",
    "link": "link",
    "textbox": "text field",
    "searchbox": "search box",
    "checkbox": "checkbox",
    "radio": "radio button",
    "switch": "switch",
    "combobox": "dropdown",
    "option": "option",
    "tab": "tab",
    "menuitem": "menu item",
    "slider": "slider",
}
ROLE_WORDS = {
    "button": ("button",),
    "link": ("link",),
    "textbox": ("text field", "text input", "input"),
    "searchbox": ("search box", "search input"),
    "checkbox": ("checkbox",),
    "radio": ("radio button", "radio"),
    "switch": ("switch", "toggle"),
    "combobox": ("dropdown", "select", "combobox"),
    "option": ("option",),
    "tab": ("tab",),
    "menuitem": ("menu item", "menu link"),
    "slider": ("slider",),
}
GENERIC_LABELS = {
    "home", "search", "close", "back", "next", "previous", "menu", "more", "open", "cancel", "ok", "yes", "no",
    "submit", "sign in", "log in", "login", "click here", "read more", "learn more", "show more", "view more",
}
LETTERS = "abcdefghijklmnopqrstuvwxyz"


def role_word(role: str, rng: random.Random) -> str:
    return rng.choice(ROLE_WORDS.get(role, (ROLE_WORD.get(role, role),)))


def title_fragment(title: str) -> str:
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9_.#/-]*", title or "")
    return " ".join(words[:4])[:50]


def stable_int(text: str) -> int:
    return int(hashlib.sha1(text.encode("utf-8")).hexdigest()[:12], 16)


def load_task_catalog(root: Path = ROOT) -> dict[str, dict[str, Any]]:
    """Non-WebArena task definitions by id. WebArena task files are evaluation-only and never read here."""
    tasks: dict[str, dict[str, Any]] = {}
    for path in sorted((root / "demo").glob("tasks*.yaml")):
        if "wa" in path.name:
            continue
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        except Exception:
            continue
        for item in raw:
            if isinstance(item, dict) and item.get("id"):
                tasks.setdefault(str(item["id"]), {**item, "tasks_file": str(path)})
    return tasks


def read_server_log(path: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    events: list[dict[str, Any]] = []
    summary: dict[str, Any] = {}
    with open(path, encoding="utf-8", errors="ignore") as handle:
        for line in handle:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") == "call":
                events.append(event)
            elif event.get("type") == "summary":
                summary = event
    return events, summary


def initial_query_action_pairs(events: Sequence[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    """Yield (query, action) pairs whose page state is the initial frozen-HAR state.

    Every find/observe before the first successful click/type is paired with that first action. The scan stops at
    the first action (successful or not), because later states would require action-by-action replay.
    """
    pending: list[dict[str, Any]] = []
    for event in events:
        name = event.get("name")
        if name in {"find", "observe"} and not event.get("is_error"):
            args = event.get("args") or {}
            query = str(args.get("query") or args.get("goal") or "").strip()
            if query:
                pending.append({"query": query, "tool": name, "n": event.get("n")})
            continue
        if name in ACTIONS:
            if not event.get("is_error"):
                args = event.get("args") or {}
                target_id = args.get("id")
                if isinstance(target_id, int):
                    for query in pending:
                        yield {**query, "action": name, "target_id": target_id, "action_n": event.get("n"),
                               "action_result": str(event.get("result") or "")}
            break
        if name in {"fill", "go_back", "click_xy", "type_text", "scroll"}:
            break


def task_page_id(task_id: str, start_url: str) -> str:
    digest = hashlib.sha1(f"{task_id}\0{start_url}".encode()).hexdigest()[:12]
    return f"agentq-{digest}"


def extract_one_task(item: tuple[str, dict[str, Any]]) -> tuple[str, dict[str, Any] | None, str]:
    """Extract one frozen initial page offline. This is a top-level function for process pooling."""
    task_id, task = item
    try:
        from demo.browser import BrowserSession

        har = ROOT / str(task.get("har") or "")
        if not har.exists():
            return task_id, None, f"missing HAR {har}"
        with BrowserSession(str(task["start_url"]), har=har, replay_miss="stub") as session:
            session.allow_actions = bool(task.get("allow_actions", False))
            page = session.extract()
        if not page.elements:
            return task_id, None, "no elements"
        page.page_id = task_page_id(task_id, str(task["start_url"]))
        page.site = str(task.get("site") or registrable_domain(str(task["start_url"])) or "unknown")
        return task_id, page.to_dict(), ""
    except Exception as exc:  # noqa: BLE001 - one bad archive must not stop the corpus build
        return task_id, None, f"{type(exc).__name__}: {exc}"[:300]


def extract_task_pages(tasks: dict[str, dict[str, Any]], workers: int = 4) -> tuple[dict[str, Page], dict[str, str]]:
    items = [(task_id, task) for task_id, task in sorted(tasks.items()) if task.get("har")]
    pages: dict[str, Page] = {}
    errors: dict[str, str] = {}
    if not items:
        return pages, errors
    if workers <= 1:
        results = map(extract_one_task, items)
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            results = pool.map(extract_one_task, items, chunksize=1)
    for task_id, data, error in results:
        if data is None:
            errors[task_id] = error
        else:
            pages[task_id] = Page.from_dict(data)
    return pages, errors


def same_text(a: str, b: str) -> bool:
    return re.sub(r"\s+", " ", a).strip().casefold() == re.sub(r"\s+", " ", b).strip().casefold()


def resolve_action_target(page: Page, pair: dict[str, Any]) -> tuple[Element | None, str]:
    """Map the logged click/type back onto the freshly re-extracted frozen page.

    Element ids are stable for an unchanged extractor, but some older logs predate extractor fixes. The
    action result's (role, label) is therefore authoritative. An id match is accepted immediately; otherwise
    the label match must be unambiguous up to target equivalence.
    """
    by_id = {e.id: e for e in page.elements}
    logged_id = pair["target_id"] if isinstance(pair.get("target_id"), int) else -1
    direct = by_id.get(logged_id)
    parsed = parse_action(pair.get("action_result") or "")
    if parsed is None:
        return direct, "id-only" if direct is not None else "missing-id"
    _, role, text = parsed
    if direct is not None and direct.role == role and same_text(direct.text, text):
        return direct, "id+label"
    matches = [e for e in page.elements if e.role == role and same_text(e.text, text)]
    if not matches:
        return None, "label-absent"
    equivalence = {(e.role, e.text.casefold(), e.href) for e in matches}
    if len(matches) == 1 or len(equivalence) == 1:
        return matches[0], "label-remap" if direct is None or direct not in matches else "id+label"
    return None, "label-ambiguous"


def harvest_log_examples(root: Path = ROOT, run_glob: str = "runs/*/logs/*.server.jsonl",
                         workers: int = 4) -> tuple[list[Example], dict[str, Page], dict[str, Any]]:
    catalog = load_task_catalog(root)
    selected: dict[str, list[tuple[Path, dict[str, Any], list[dict[str, Any]]]]] = defaultdict(list)
    scanned = 0
    for path in sorted(root.glob(run_glob)):
        events, summary = read_server_log(path)
        task_id = str(summary.get("task_id") or "")
        task = catalog.get(task_id)
        if not task or not task.get("har"):
            continue
        scanned += 1
        selected[task_id].append((path, summary, events))

    task_defs = {task_id: catalog[task_id] for task_id in selected}
    task_pages, extract_errors = extract_task_pages(task_defs, workers=workers)
    pages: dict[str, Page] = {}
    examples: list[Example] = []
    seen: set[tuple[str, str, int, str]] = set()
    raw_pairs = 0
    target_resolutions: Counter[str] = Counter()
    for task_id, runs in sorted(selected.items()):
        page = task_pages.get(task_id)
        if page is None:
            continue
        pages[page.page_id] = page
        resolution_counts: Counter[str] = Counter()
        for path, summary, events in runs:
            for pair in initial_query_action_pairs(events):
                raw_pairs += 1
                target, resolution = resolve_action_target(page, pair)
                resolution_counts[resolution] += 1
                target_resolutions[resolution] += 1
                query = pair["query"].strip()
                if target is None or not (2 <= len(query) <= 300):
                    continue
                key = (page.page_id, norm_query(query), target.id, pair["tool"])
                if key in seen:
                    continue
                seen.add(key)
                examples.append(Example(
                    page_id=page.page_id,
                    kind="real",
                    mode="do",
                    query=query,
                    target_id=target.id,
                    equiv_ids=equiv_ids(page.elements, target.id),
                    source=f"agentq-log-{task_id}",
                    tags=["agentq", "harvest", pair["tool"], "success" if summary.get("success") else "unsuccessful"],
                ))
    stats = {
        "log_files_scanned_with_frozen_tasks": scanned,
        "task_ids": len(selected),
        "pages_extracted": len(task_pages),
        "extract_errors": extract_errors,
        "raw_pairs": raw_pairs,
        "deduped_examples": len(examples),
        "target_resolutions": dict(sorted(target_resolutions.items())),
    }
    return examples, pages, stats


# ---- synthetic literals -------------------------------------------------------------------------------------


def label_ok(text: str) -> bool:
    text = re.sub(r"\s+", " ", text).strip()
    if not (2 <= len(text) <= 80) or not any(ch.isalnum() for ch in text):
        return False
    if text.casefold() in GENERIC_LABELS:
        return False
    return sum(ch.isalnum() for ch in text) >= 2


def typo(text: str, rng: random.Random) -> str:
    positions = [i for i, ch in enumerate(text) if ch.isalpha()]
    if not positions:
        return text
    pos = rng.choice(positions)
    ch = text[pos]
    op = rng.choice(("swapcase", "replace", "delete", "transpose"))
    if op == "swapcase":
        return text[:pos] + ch.swapcase() + text[pos + 1:]
    if op == "replace":
        replacement = rng.choice(LETTERS.replace(ch.casefold(), "") or LETTERS)
        return text[:pos] + (replacement.upper() if ch.isupper() else replacement) + text[pos + 1:]
    if op == "delete" and len(text.strip()) > 4:
        return text[:pos] + text[pos + 1:]
    if pos + 1 < len(text) and text[pos + 1].isalpha():
        return text[:pos] + text[pos + 1] + ch + text[pos + 2:]
    return text[:pos] + ch.swapcase() + text[pos + 1:]


def partial_label(text: str) -> str:
    words = text.split()
    if len(words) >= 3:
        end = max(2, (len(words) * 2 + 2) // 3)
        return " ".join(words[:end])
    if len(words) == 2 and len(words[0]) >= 3:
        return words[0]
    return ""


def context_fragment(context: str) -> str:
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9_.#/-]*", context)
    if not words:
        return ""
    coded = [w for w in words if any(ch.isdigit() for ch in w) and len(w) >= 3]
    if coded:
        return coded[-1][:40]
    return " ".join(words[-3:])[:50]


def synthetic_queries(page: Page, target: Element, sibling: Element | None, variant: str,
                      rng: random.Random) -> str:
    label = target.text.strip()
    role = role_word(target.role, rng)
    if variant == "verbatim":
        return label
    if variant == "role":
        return f"{label} {role}"
    if variant == "partial":
        return partial_label(label) or label
    if variant == "typo-case":
        text = typo(label, rng)
        if rng.random() < 0.35:
            text = text.upper() if rng.random() < 0.5 else text.casefold()
        return text
    if variant == "disjunction" and sibling is not None:
        other = sibling.text.strip()
        if rng.random() < 0.5:
            return f"{label} {role} or {other} {role}"
        return f"{other} {role} or {label} {role}"
    if variant == "agent-context":
        fragment = context_fragment(target.context) or title_fragment(page.title)
        if fragment:
            forms = (
                f"I need to open the {label} {role} in {fragment}" if target.role == "link" else f"I need to use the {label} {role} in {fragment}",
                f"Find the {label} {role} in {fragment}",
                f"To continue with {fragment}, use the {label} {role}",
                f"Open the {label} {role} in {fragment}" if target.role == "link" else f"Use the {label} {role} in {fragment}",
                f"{fragment} {label} {role}",
            )
            return rng.choice(forms)
        return f"I need to use the {label} {role}"
    if variant == "row-context":
        fragment = context_fragment(target.context)
        if fragment:
            if target.role == "link":
                return f"{label} link {rng.choice(('for', 'in', 'under'))} {fragment}"
            return f"{label} {role} in {fragment}"
    return f"{label} {role}"


def repeated_label_groups(page: Page) -> list[list[Element]]:
    """Same-role, same-label groups that are genuinely ambiguous to the ranker.

    Links with the same href are equivalent targets rather than hard negatives, so those groups need at
    least two hrefs. Non-link controls have no href; their row/container context is the only signal.
    """
    groups: dict[tuple[str, str], list[Element]] = defaultdict(list)
    for e in page.elements:
        if e.role in INTERACTIVE_ROLES and label_ok(e.text):
            groups[(e.role, e.text.casefold())].append(e)
    out = []
    for els in groups.values():
        if len(els) < 2:
            continue
        if els[0].role == "link" and len({e.href for e in els}) < 2:
            continue
        if len({e.context for e in els}) < 2:
            continue
        out.append(els)
    return out


def row_hard_query(target: Element, rng: random.Random, other: Element | None = None) -> str:
    label = target.text.strip()
    role = role_word(target.role, rng)
    fragment = context_fragment(target.context)
    if not fragment:
        return ""
    if other is not None and rng.random() < 0.35:
        other_fragment = context_fragment(other.context)
        if other_fragment and other_fragment != fragment:
            fragments = [fragment, other_fragment]
            rng.shuffle(fragments)
            return f"{label} {role} for {fragments[0]} and {fragments[1]}"
    form = rng.choice(("for", "bare", "in", "under", "for-role"))
    if form == "bare":
        return f"{label} {fragment}"
    if form == "in":
        return f"{label} {role} in {fragment}"
    if form == "under":
        return f"{label} {role} under {fragment}"
    if form == "for-role":
        return f"{label} {role} for {fragment}"
    return f"{label} for {fragment}"


def synthesize_examples(pages: dict[str, Page], per_page: int = 6, seed: int = 0,
                        blocked_queries: set[str] | None = None) -> tuple[list[Example], Counter[str]]:
    rng = random.Random(seed)
    blocked_queries = blocked_queries or set()
    variants = ("verbatim", "role", "partial", "disjunction", "row-context", "typo-case", "agent-context")
    examples: list[Example] = []
    counts: Counter[str] = Counter()
    for page in sorted(pages.values(), key=lambda p: p.page_id):
        candidates = [e for e in page.elements if e.role in INTERACTIVE_ROLES and label_ok(e.text)]
        if not candidates:
            continue
        rng.shuffle(candidates)
        # Lead with one control per non-link role when the page has them. Public train pages are
        # link-heavy, while agent-written grounding queries often target inputs, dropdowns and buttons.
        lead: list[Element] = []
        rest: list[Element] = []
        seen_roles: set[str] = set()
        for candidate in candidates:
            if candidate.role != "link" and candidate.role not in seen_roles:
                lead.append(candidate)
                seen_roles.add(candidate.role)
            else:
                rest.append(candidate)
        candidates = [*lead, *rest]
        made = 0

        # First add explicit row-disambiguation items: identical labels in other rows stay on the page
        # and are preferred by hard_negatives(), so the listwise loss sees exactly the hard negative the
        # synthesis is meant to teach. Cap these so a navigation-heavy page cannot dominate the corpus.
        hard_groups = repeated_label_groups(page)
        rng.shuffle(hard_groups)
        hard_added = 0
        for group in hard_groups:
            if hard_added >= 2 or made >= per_page:
                break
            contextual = [e for e in group if context_fragment(e.context)]
            if len(contextual) < 2:
                continue
            target = contextual[stable_int(page.page_id + str(group[0].id)) % len(contextual)]
            other = rng.choice([e for e in contextual if e.id != target.id])
            query = re.sub(r"\s+", " ", row_hard_query(target, rng, other)).strip()
            if not query or norm_query(query) in blocked_queries:
                continue
            examples.append(Example(
                page_id=page.page_id,
                kind="plain",
                mode="do",
                query=query,
                target_id=target.id,
                equiv_ids=equiv_ids(page.elements, target.id),
                source="agentq-synth",
                tags=["agentq", "synth", "row-context-hard"],
            ))
            counts["row-context-hard"] += 1
            hard_added += 1
            made += 1

        for target in candidates:
            if made >= per_page:
                break
            variant = variants[(made + stable_int(page.page_id + str(target.id))) % len(variants)]
            siblings = [
                e for e in candidates
                if e.id != target.id and e.role == target.role and e.text.casefold() != target.text.casefold()
            ]
            sibling = rng.choice(siblings) if siblings else None
            if variant == "disjunction" and sibling is None:
                variant = "role"
            query = re.sub(r"\s+", " ", synthetic_queries(page, target, sibling, variant, rng)).strip()
            if not query or norm_query(query) in blocked_queries:
                continue
            examples.append(Example(
                page_id=page.page_id,
                kind="plain",
                mode="do",
                query=query,
                target_id=target.id,
                equiv_ids=equiv_ids(page.elements, target.id),
                source="agentq-synth",
                tags=["agentq", "synth", variant],
            ))
            counts[variant] += 1
            made += 1
    return examples, counts


def load_realq_examples(root: Path = ROOT) -> list[Example]:
    path = root / "data/realq/examples.jsonl"
    if not path.exists():
        return []
    out = []
    for ex in load_examples(path):
        if ex.kind == "null" or ex.target_id is None:
            continue  # nulls do not contribute to the cross-encoder's listwise positive training
        ex.source = "realq"
        ex.tags = sorted(set(ex.tags) | {"agentq", "realq"})
        out.append(ex)
    return out


# ---- filtering, split and mixture ---------------------------------------------------------------------------


def blocked_by_keys(page_id: str, site: str, query: str, keys) -> bool:
    return page_id in keys.page_ids or site in keys.sites or norm_query(query) in keys.queries


def filter_examples(examples: Iterable[Example], page_sites: dict[str, str], keys) -> tuple[list[Example], Counter[str]]:
    out = []
    dropped: Counter[str] = Counter()
    for ex in examples:
        site = page_sites.get(ex.page_id, "")
        if blocked_by_keys(ex.page_id, site, ex.query, keys):
            dropped["eval-key"] += 1
            continue
        out.append(ex)
    return out, dropped


def split_by_site(examples: Sequence[Example], page_sites: dict[str, str], dev_percent: int = 15,
                  seed: int = 0) -> tuple[list[Example], list[Example]]:
    train, dev = [], []
    for ex in examples:
        site = page_sites.get(ex.page_id, "")
        bucket = stable_int(f"agentq-site:{seed}:{site}") % 100
        (dev if bucket < dev_percent else train).append(ex)
    return train, dev


def scan_example_page_sites(paths: Iterable[Path]) -> dict[str, str]:
    """The filename-derived page_id -> site index used to filter original mix rows without page decompression."""
    return train_page_index(ROOT)


def sample_original_mix(path: Path, count: int, keys, page_sites: dict[str, str], seed: int = 0) -> tuple[list[Example], Counter[str]]:
    rows = load_examples(path)
    rng = random.Random(seed)
    rng.shuffle(rows)
    out: list[Example] = []
    dropped: Counter[str] = Counter()
    for ex in rows:
        if len(out) >= count:
            break
        if ex.kind == "null" or ex.target_id is None:
            dropped["null"] += 1
            continue
        site = page_sites.get(ex.page_id, "")
        if blocked_by_keys(ex.page_id, site, ex.query, keys):
            dropped["eval-key"] += 1
            continue
        ex.tags = sorted(set(ex.tags) | {"mix-v3-retained"})
        out.append(ex)
    return out, dropped


def write_outputs(out_dir: Path, train: Sequence[Example], dev: Sequence[Example], pages: dict[str, Page]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    write_examples(train, out_dir / "train.jsonl")
    write_examples(dev, out_dir / "dev.jsonl")
    for page in pages.values():
        write_page(page, out_dir / "pages")


def counts_by_source(examples: Iterable[Example]) -> dict[str, int]:
    counts = Counter(ex.source or "mix-v3" for ex in examples)
    grouped: Counter[str] = Counter()
    for source, count in counts.items():
        if source.startswith("agentq-log-"):
            grouped["agentq-log"] += count
        elif source == "realq":
            grouped["realq"] += count
        elif source == "agentq-synth":
            grouped["agentq-synth"] += count
        else:
            grouped[f"mix-v3:{source or 'unknown'}"] += count
    return dict(sorted(grouped.items()))


def build(args: argparse.Namespace) -> dict[str, Any]:
    keys = eval_keys(ROOT)
    page_sites = scan_example_page_sites([])

    harvested, harvested_pages, harvest_stats = harvest_log_examples(ROOT, workers=args.workers)
    realq = load_realq_examples(ROOT)
    synth_pages = load_pages_from([ROOT / "data/pages/train"])
    synthetic, synth_variants = synthesize_examples(
        synth_pages, per_page=args.synth_per_page, seed=args.seed, blocked_queries=keys.queries,
    )

    # Sites for the harvested pages are not in the filename scan until written; add them explicitly.
    for page in harvested_pages.values():
        page_sites[page.page_id] = page.site
    realq_pages = load_pages(ROOT / "data/realq/pages") if (ROOT / "data/realq/pages").exists() else {}
    for page in realq_pages.values():
        page_sites[page.page_id] = page.site
    for page in synth_pages.values():
        page_sites.setdefault(page.page_id, page.site)

    added = [*harvested, *realq, *synthetic]
    added, dropped_added = filter_examples(added, page_sites, keys)
    added_train, added_dev = split_by_site(added, page_sites, dev_percent=args.dev_percent, seed=args.seed)
    if args.harvest_repeat > 1:
        repeated_train: list[Example] = []
        for ex in added_train:
            copies = args.harvest_repeat if ex.source.startswith("agentq-log-") else 1
            repeated_train.extend(ex for _ in range(copies))
        added_train = repeated_train

    original_count = len(added_train) if args.original_share == 0.5 else round(
        len(added_train) * args.original_share / max(1e-9, 1 - args.original_share)
    )
    original, dropped_original = sample_original_mix(
        ROOT / "data/mix_v3/train.jsonl", original_count, keys, page_sites, seed=args.seed,
    )
    train = [*added_train, *original]
    random.Random(args.seed + 1).shuffle(train)
    write_outputs(Path(args.out), train, added_dev, harvested_pages)

    result = {
        "seed": args.seed,
        "dev_percent": args.dev_percent,
        "harvest": harvest_stats,
        "realq_examples": len(realq),
        "synthetic": {"examples": len(synthetic), "variants": dict(sorted(synth_variants.items()))},
        "added_after_leakage_filter": len(added),
        "added_train": len(added_train),
        "harvest_repeat": args.harvest_repeat,
        "added_dev": len(added_dev),
        "original_retained": len(original),
        "train_total": len(train),
        "dev_total": len(added_dev),
        "dropped_added": dict(dropped_added),
        "dropped_original": dict(dropped_original),
        "train_counts_by_source": counts_by_source(train),
        "dev_counts_by_source": counts_by_source(added_dev),
        "dev_site_disjoint": not {
            page_sites.get(ex.page_id, "") for ex in added_train
        } & {
            page_sites.get(ex.page_id, "") for ex in added_dev
        },
    }
    (Path(args.out) / "counts.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="data/agentq")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--synth-per-page", type=int, default=6)
    parser.add_argument("--original-share", type=float, default=0.5)
    parser.add_argument("--harvest-repeat", type=int, default=5)
    parser.add_argument("--dev-percent", type=int, default=15)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    result = build(args)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
