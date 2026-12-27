"""Public UI-grounding data -> plain-arm planner examples in tiny-grounder's own receipt format.

    uv run --extra datasets-convert python -m tools.public_grounding_convert build \\
        --data-root ~/Projects/tiny-grounder/data --schemas runs/planner-ft/native/schemas.json
    uv run python -m tools.public_grounding_convert mix --native runs/planner-sft/native-v1 --share 0.2
    uv run python -m tools.public_grounding_convert act-ref --native runs/planner-sft/native-v1

Each public example (a UI tree plus an instruction naming one target element) becomes one plain-arm turn, the shape
of ``runs/planner-sft/native-v1`` (``grounder_planner.distill.native``):

* system and tools: the planner's plain-arm system prompt and tool schemas for the platform (``--schemas``, from a
  plain-arm trace's ``session_start``);
* user: the bench's own goal message for the platform (``demo.macapps.bench.build_prompt``,
  ``demo.winapps.bench.build_prompt``, ``tools.local_agent_bench.task_user_message``) with the public instruction;
* history: ``snapshot`` (and, when the target is not in it, ``find``) as assistant tool calls whose receipts are
  produced by tiny-grounder itself. The public tree is handed to a ``GrounderCore`` through an adapter (the real
  ``AXAdapter`` with an injected dumper on macOS; a static adapter named ``web`` or ``uia`` otherwise) and the MCP
  tools are called, so roles, labels, values, refs, budgets and omission are the server's, never imitated;
* target: the next call, an ``act`` on the target's ref with the dataset's op (click, type with its text, select).

Multi-step Mind2Web tasks are replayed step by step: the act is dispatched, the adapter moves to the next step's page
and the act receipt the core returns is what the next step sees, windowed as the planner windows it.

Nothing about tiny-grounder changes. Sources and their licences are in ``SOURCES`` (train_ok only) and
``EXCLUDED``; see docs/data-licenses.md and docs/planner-public-grounding.md. Output goes to
``runs/planner-sft/public-grounding/`` (gitignored). Every example passes ``tools.split_guard`` and the data-freeze
rights rule before it is written.
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import copy
import hashlib
import json
import random
import re
import signal
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "runs/planner-sft/public-grounding"
KEEP_RECEIPTS = 3  # native-v1 card: keep_receipts, stub_chars, result_chars
STUB_CHARS = 120
RESULT_CHARS = 12000
STUB_MARK = " …[older receipt elided by the planner]"
VM_DATE = "2026-12-25"
TASK_SECONDS = 20  # a tree the core cannot render in this time is counted and skipped


@dataclass(frozen=True)
class Source:
    name: str
    platform: str  # how tiny-grounder presents it: web, mac (ax) or windows (uia)
    license: str
    rights: str  # tools.planner_data_freeze.PUBLIC_DATASET_RIGHTS: train_ok, or research_only (offline experiments only)
    pages: str  # under --data-root
    examples: str
    kinds: tuple[str, ...]
    credit: str


SOURCES: dict[str, Source] = {
    "mind2web": Source("mind2web", "web", "CC-BY-4.0", "research_only", "mind2web/pages/train", "mind2web/train.jsonl",
                       ("goal",), "Deng et al. 2023, Mind2Web (NeurIPS); train split only"),
    "screen2ax": Source("screen2ax", "mac", "Apache-2.0", "train_ok", "pages_s2ax/train",
                        "teacher/google_gemma-4-26b-a4b-it-pages_s2ax-train.jsonl", ("goal", "paraphrase"),
                        "Muryn et al. 2025, arXiv:2507.16704 (MacPaw); queries by Gemma 4 (Apache-2.0)"),
    "deskforge": Source("deskforge", "windows", "MIT", "train_ok", "deskforge/pages/train", "deskforge/examples/train.jsonl",
                        ("plain", "paraphrase"), "Gurbuz et al. 2026, arXiv:2610.02320; instructions by Qwen3.6-27B"),
}
# Licence-checked but not converted: why each one cannot be rendered as a tiny-grounder receipt (or is not cleared).
EXCLUDED: dict[str, str] = {
    "groundcua": "MIT, but no accessibility tree: flat human-drawn boxes with a category and a label, no hierarchy, "
                 "state or value, so a snapshot of it would be invented, not rendered",
    "agentnet": "MIT, but screenshots only (our earlier converter used OCR lines as candidates); no tree",
    "screen2ax-task": "Apache-2.0, but screenshot + box + command with no tree; Screen2AX-Tree trees are not paired with it",
    "uipad": "MIT; 352 macOS screens, ~240 with trees, and only 122 coordinate questions (Q&A otherwise): too few "
             "act targets for this round",
    "os-atlas": "card Apache-2.0, but it aggregates sources under their own licences (Rico, SeeClick/Common Crawl, ...) "
                "and ships screenshots + boxes, no trees: unclear and not renderable",
    "guirilla-task": "CC-BY-NC-4.0: non-commercial, evaluation only (docs/data-licenses.md)",
    "mind2web-test": "Mind2Web asks that the test splits are not redistributed and they are our evaluation sets",
    "deskforge-test_app": "DeskForge's held-out-application split is an evaluation set",
}

DOC_APPS = {"pages": "Pages", "numbers": "Numbers", "key": "Keynote", "txt": "TextEdit", "rtf": "TextEdit",
            "md": "TextEdit", "png": "Preview", "jpg": "Preview", "jpeg": "Preview", "pdf": "Preview", "heic": "Preview",
            "docx": "Microsoft Word", "xlsx": "Microsoft Excel", "pptx": "Microsoft PowerPoint"}
WORD = re.compile(r"[a-z0-9]+")
STOP = {"the", "a", "an", "to", "of", "in", "on", "for", "and", "or", "with", "at", "by", "from", "this", "that", "is",
        "it", "your", "my", "button", "click", "open", "select", "menu", "field", "icon", "tab", "item", "option"}


def words(text: str) -> set[str]:
    return {w for w in WORD.findall((text or "").casefold()) if w not in STOP and len(w) > 1}


def stable_hash(*parts: Any) -> str:
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ pages


def norm_label(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("_", " ")).strip().casefold()


def target_problem(page: Any, target_id: int, equiv: Iterable[int]) -> str | None:
    """Why the target cannot be named from the receipt's text: missing, unlabeled, or sharing its role and label
    with another element (the instruction would not tell them apart). ``None`` when it is identifiable."""
    by_id = {e.id: e for e in page.elements}
    target = by_id.get(target_id)
    if target is None:
        return "target_missing"
    label = norm_label(target.text)
    if not label:
        return "unlabeled_target"
    if not target.enabled:
        return "target_disabled"
    same = set(equiv) | {target_id}
    for e in page.elements:
        if e.id not in same and e.role == target.role and norm_label(e.text) == label:
            return "ambiguous_target"
    return None


def app_of_title(title: str) -> str:
    """Screen2AX names no app; a document title's extension does (``Untitled.pages`` -> Pages)."""
    stem, _, ext = (title or "").rpartition(".")
    if stem and ext.casefold() in DOC_APPS:
        return DOC_APPS[ext.casefold()]
    first = WORD.findall((title or "").casefold())
    return (" ".join(first[:2]) or "app")[:24]


def site_url(website: str) -> str:
    return f"https://{website}/" if "." in website else f"https://www.{website}.com/"


def prepare_page(source: str, page: Any, target_id: int) -> tuple[Any, str]:
    """A copy of the page as the platform's extractor would hand it to the core, plus its app or site scope.

    web: node ids ``n<id>``, the title is the site (Mind2Web's page title is the task text, which would leak the
    goal), the url the site's. windows: one owning application's window (DeskForge scenes hold several; a UIA surface
    is one window), titled by its window and with ``uia-h<digest>`` node ids. mac: the ``AXAdapter`` assigns ids."""
    page = copy.deepcopy(page)
    if source == "mind2web":
        page.title = page.site
        page.url = site_url(page.site)
        for e in page.elements:
            e.node_id = f"n{e.id}"
        return page, page.site
    if source == "deskforge":
        target = next(e for e in page.elements if e.id == target_id)
        owner = (target.context or "").split(" · ")[0]
        segs = (target.context or "").split(" · ")
        title = segs[1] if len(segs) > 1 else owner
        kept = []
        for e in page.elements:
            parts = (e.context or "").split(" · ")
            if parts[0] != owner:
                continue
            e.context = " · ".join(parts[1:])
            e.node_id = "uia-h" + stable_hash(e.role, e.text, e.context, e.id)[:8]
            e.source = "ax"
            kept.append(e)
        page.elements = kept
        page.title = title or owner
        page.url = f"uia://{owner}"
        return page, owner or page.site
    if source == "screen2ax":
        return page, app_of_title(page.title)
    raise ValueError(source)


# ------------------------------------------------------------------ rendering through tiny-grounder


class ScriptedAdapter:
    """A web tab that shows one page per step; a dispatched action moves to the next page."""

    name = "web"
    kind = "web.tab"

    def __init__(self, pages: list[Any]) -> None:
        from grounder_tool.server.web import WEB_CAPABILITIES

        self.capabilities = dict(WEB_CAPABILITIES)
        self.capability_notes: dict[str, str] = {}
        self.sid = "web-1"
        self.pages = pages
        self.step = 0

    @property
    def page(self) -> Any:
        return self.pages[min(self.step, len(self.pages) - 1)]

    def list_surfaces(self) -> list[dict[str, Any]]:
        return [{"id": self.sid, "kind": self.kind, "parent": None, "title": self.page.title, "url": self.page.url,
                 "active": True, "adapter": self.name}]

    def surfaces(self) -> list[dict[str, Any]]:
        return self.list_surfaces()

    def supported_operations(self) -> list[str]:
        return sorted(k for k, v in self.capabilities.items() if v)

    def extract(self, surface: str) -> Any:
        return self.page

    def body_text(self, surface: str) -> str:
        return " ".join(e.text for e in self.page.elements if e.text)

    def resolve(self, surface: str, node_id: str) -> dict[str, Any] | None:
        from grounder_tool.server.adapter import DesktopAdapter

        return DesktopAdapter.resolve_page(self.page, node_id)

    def dispatch(self, surface: str, action: dict[str, Any], node_id: str | None = None) -> dict[str, Any]:
        self.step += 1
        return {"ok": True, "method": "scripted"}

    def close(self) -> None:
        pass


def scripted_uia(pages: list[Any]) -> Any:
    """A Windows window (a ``DesktopAdapter`` named ``uia``, as the live one is, so the core ranks its controls by
    the session goal) that shows one page per step."""
    from grounder_tool.server.adapter import DesktopAdapter
    from grounder_tool.server.uia import UIA_CAPABILITIES

    class ScriptedUIA(DesktopAdapter):
        name = "uia"
        capabilities = dict(UIA_CAPABILITIES)

        def __init__(self) -> None:
            self.sid = "uia-" + str(int(stable_hash(pages[0].title)[:6], 16) * 4 + 65536)
            self.step = 0

        @property
        def page(self) -> Any:
            return pages[min(self.step, len(pages) - 1)]

        def surfaces(self) -> list[dict[str, Any]]:
            return [{"id": self.sid, "kind": "desktop.window", "parent": None, "title": self.page.title,
                     "url": self.page.url, "active": True, "adapter": self.name}]

        def snapshot(self, surface: str) -> Any:
            return self.page

        def act(self, surface: str, action: dict[str, Any], node_id: str | None = None) -> dict[str, Any]:
            self.step += 1
            return {"ok": True, "method": "UIA"}

        def open_target(self, kind: str, target: str, disposition: str = "current") -> str:
            return self.sid

        def crop_bounds(self, surface: str, node_id: str) -> list[float] | None:
            return None

    return ScriptedUIA()


class Renderer:
    """One fresh tiny-grounder session over the given pages; ``call`` returns the receipt text the agent sees."""

    def __init__(self, platform: str, pages: list[Any], goal: str, app: str = "") -> None:
        from grounder_tool.server.binder import GoalContext
        from grounder_tool.server.core import GrounderCore
        from grounder_tool.server.mcp_app import build_mcp

        self.platform = platform
        self.pages = pages
        if platform == "mac":
            from grounder_tool.server.ax import AXAdapter

            state = {"step": 0}
            self._mac_state = state

            def dump(*, app: str, **_kw: Any) -> Any:
                return copy.deepcopy(pages[min(state["step"], len(pages) - 1)])

            def run_action(*, app: str, action: dict[str, Any], node_id: Any = None, expected: Any = None, **_kw: Any) -> dict[str, Any]:
                state["step"] += 1
                return {"ok": True, "method": "AX"}

            self.adapter: Any = AXAdapter(opener=lambda _app: None, dumper=dump, action_runner=run_action, open_timeout=0.1)
            self.adapter.open_target("app", app or "App")
        elif platform == "web":
            self.adapter = ScriptedAdapter(pages)
        else:
            self.adapter = scripted_uia(pages)
        self.core = GrounderCore(self.adapter, session_context=GoalContext(goal=goal if platform != "web" else ""))
        self.mcp, self.pool = build_mcp(self.core)

    async def _call(self, tool: str, args: dict[str, Any]) -> str:
        res = await self.mcp.call_tool(tool, args)
        blocks = res[0] if isinstance(res, tuple) else res
        return "".join(getattr(b, "text", "") for b in blocks)

    def call(self, tool: str, args: dict[str, Any]) -> str:
        return asyncio.run(self._call(tool, args))

    def ref_of(self, element_id: int) -> str:
        """The public ref the core gives an element of the current page (revision included)."""
        from grounder_tool.server.refs import ref_for_element

        states = list(self.core.states.values())
        if not states:
            return ""
        state = states[-1]
        page = state.page
        if page is None:
            return ""
        el = next((e for e in page.elements if e.id == element_id), None)
        return ref_for_element(state, el) if el is not None else ""

    def close(self) -> None:
        self.pool.shutdown(wait=False)


def shows_ref(text: str, ref: str) -> bool:
    """Whether a receipt lists the ref: JSON (``"ref":"web-1:r1:n7"``) or a UIA text block line (``u00:00s button``)."""
    return bool(ref) and re.search(rf"(?<![\w:-]){re.escape(ref)}(?![\w:-])", text) is not None


def receipt_failed(text: str) -> bool:
    """A receipt is a JSON envelope, optionally followed by a text block (UIA); an ``error`` object means failure."""
    try:
        rec, _ = json.JSONDecoder().raw_decode((text or "").lstrip())
    except (json.JSONDecodeError, TypeError):
        return True
    return not isinstance(rec, dict) or isinstance(rec.get("error"), dict) or rec.get("ok") is False


def clip(text: str) -> str:
    return text if len(text) <= RESULT_CHARS else (
        text[:RESULT_CHARS] + f"\n[truncated by the planner: {len(text) - RESULT_CHARS} characters omitted]")


def stub(text: str) -> str:
    flat = re.sub(r"\s+", " ", text or "").strip()
    return flat if len(flat) <= STUB_CHARS else flat[:STUB_CHARS] + STUB_MARK


def window_messages(messages: list[dict[str, Any]], keep: int = KEEP_RECEIPTS) -> list[dict[str, Any]]:
    """``grounder_planner.history.window_messages``: all but the last ``keep`` receipts cut to stubs."""
    tool_idx = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    old = set(tool_idx[:-keep]) if len(tool_idx) > keep else set()
    return [{**m, "content": stub(str(m.get("content") or ""))} if i in old else m for i, m in enumerate(messages)]


def action_for(op: str, ref: str, value: str, receipt: str) -> dict[str, Any] | None:
    """The act a dataset step means, spelled as the receipt's own example for that ref spells it."""
    example = None
    for m in re.finditer(r'"example":(\{[^{}]*\})', receipt):
        try:
            ex = json.loads(m.group(1))
        except json.JSONDecodeError:
            continue
        if ex.get("ref") == ref:
            example = ex
            break
    op = op.upper()
    if op == "CLICK":
        return {"op": "click", "ref": ref}
    if op == "TYPE":
        if not value:
            return None
        act = {"op": "type", "ref": ref, "text": value}
        if example and example.get("op") == "type" and example.get("replace"):
            act["replace"] = True
        return act
    if op == "SELECT":
        if not value:
            return None
        if example and example.get("op") == "select":
            return {"op": "select", "ref": ref}
        return {"op": "select_option", "ref": ref, "values": [value]}
    return None


# ------------------------------------------------------------------ examples


@dataclass
class Step:
    page: Any
    target_id: int
    op: str = "CLICK"
    value: str = ""


@dataclass
class Task:
    source: str
    task_key: str
    goal: str
    scope: str
    steps: list[Step]
    kind: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


def user_message(platform: str, goal: str, start_url: str = "") -> str:
    if platform == "web":
        return f"The browser is already open at the task start page: {start_url}\n\nTask: {goal}"
    if platform == "mac":
        from demo.macapps.bench import build_prompt as mac_prompt

        return mac_prompt(goal, VM_DATE)
    from demo.winapps.bench import build_prompt as win_prompt

    return win_prompt(goal)


def call_msg(n: int, name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": f"call_{n}_0", "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


def tool_msg(n: int, name: str, text: str) -> dict[str, Any]:
    return {"role": "tool", "tool_call_id": f"call_{n}_0", "name": name, "content": clip(text)}


def render_task(task: Task, schema: dict[str, Any], validators: dict[str, Any], stats: collections.Counter,
                find_fallback: bool = True) -> list[dict[str, Any]]:
    """Replay a task through tiny-grounder; one example per step whose target is identifiable and visible."""
    src = SOURCES[task.source]
    plat = src.platform
    pages = [s.page for s in task.steps]
    r = Renderer(plat, pages, task.goal, app=task.scope)
    out: list[dict[str, Any]] = []
    try:
        messages = [{"role": "system", "content": schema["system_prompt"]},
                    {"role": "user", "content": user_message(plat, task.goal, pages[0].url)}]
        n = 0
        last = ""
        for k, step in enumerate(task.steps):
            visible = ""
            if k == 0 or not last:
                n += 1
                last = r.call("snapshot", {})
                messages += [call_msg(n, "snapshot", {}), tool_msg(n, "snapshot", last)]
            ref = r.ref_of(step.target_id)
            if shows_ref(last, ref):
                visible = last
            elif k > 0:  # an act receipt that does not show the target: the agent re-snapshots
                n += 1
                last = r.call("snapshot", {})
                messages += [call_msg(n, "snapshot", {}), tool_msg(n, "snapshot", last)]
                ref = r.ref_of(step.target_id)
                visible = last if shows_ref(last, ref) else ""
            if not visible and find_fallback:
                target = next(e for e in step.page.elements if e.id == step.target_id)
                if words(target.text) & words(task.goal):
                    query = target.text if len(target.text) <= 40 else " ".join(target.text.split()[:5])
                    n += 1
                    last = r.call("find", {"text": query})
                    messages += [call_msg(n, "find", {"text": query}), tool_msg(n, "find", last)]
                    ref = r.ref_of(step.target_id)
                    visible = last if shows_ref(last, ref) else ""
                    stats[f"{task.source}:" + ("find_fallback_used" if visible else "find_fallback_missed")] += 1
            if not visible:
                stats[f"{task.source}:drop_step:target_not_in_receipt"] += 1
                break  # later steps would need a history the agent never had
            action = action_for(step.op, ref, step.value, visible)
            if action is None:
                stats[f"{task.source}:drop_step:op_unmappable:{step.op}"] += 1
                break
            args = {"action": action}
            v = validators.get("act")
            if v is not None and any(True for _ in v.iter_errors(args)):
                stats[f"{task.source}:drop_step:schema_mismatch"] += 1
                break
            n += 1
            target_msg = call_msg(n, "act", args)
            context = window_messages(messages)
            receipt = r.call("act", args)
            if receipt_failed(receipt):  # e.g. the safety policy refuses it: never a target (native-v1 keeps none)
                try:
                    code = (json.JSONDecoder().raw_decode(receipt.lstrip())[0].get("error") or {}).get("code") or "unknown"
                except (json.JSONDecodeError, AttributeError):
                    code = "unparsable"
                stats[f"{task.source}:drop_step:server_refused:{code}"] += 1
                break
            out.append({"messages": [*context, target_msg], "tools": schema["tools"],
                        "platform": plat, "task_id": f"pub-{task.source}-{task.task_key}"[:80], "family": f"pub:{task.source}:{task.scope}",
                        "scope": task.scope, "goal": task.goal, "step": n, "tool": "act", "op": action["op"],
                        "after_error": False, "source": f"public:{task.source}", "kind": task.kind,
                        "public_step": k, **task.meta})
            stats[f"{task.source}:kept_step"] += 1
            last = receipt
            messages += [target_msg, tool_msg(n, "act", last)]
    finally:
        r.close()
    return out


# ------------------------------------------------------------------ sources


def mind2web_ops(raw_dir: Path, cache: Path) -> dict[str, list[str]]:
    """``action_uid`` -> [op, value] from the raw train files (each action's ``action_uid`` precedes its
    ``operation`` object; escaped HTML inside strings can never match the unescaped key pattern)."""
    if cache.is_file():
        return json.loads(cache.read_text())
    uid_re = re.compile(rb'"action_uid": ?"([^"]+)"')
    op_re = re.compile(rb'"operation": ?(\{[^{}]*\})')
    ops: dict[str, list[str]] = {}
    for path in sorted(raw_dir.glob("train_*.json")):
        data = path.read_bytes()
        uids = [(m.start(), m.group(1).decode()) for m in uid_re.finditer(data)]
        opm = [(m.start(), m.group(1)) for m in op_re.finditer(data)]
        j = 0
        for i, (pos, uid) in enumerate(uids):
            end = uids[i + 1][0] if i + 1 < len(uids) else len(data)
            while j < len(opm) and opm[j][0] < pos:
                j += 1
            if j < len(opm) and opm[j][0] < end:
                o = json.loads(opm[j][1])
                ops[uid] = [str(o.get("op") or ""), str(o.get("value") or "")]
        del data
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(ops))
    return ops


def load_examples(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def page_index(pages_dir: Path) -> dict[str, Path]:
    return {p.name.removesuffix(".json.gz"): p for p in pages_dir.rglob("*.json.gz")}


def build_tasks(source: str, data_root: Path, stats: collections.Counter, max_tasks: int, seed: int) -> list[Task]:
    from grounder.data.pages import load_page

    src = SOURCES[source]
    index = page_index(data_root / src.pages)
    rows = [r for r in load_examples(data_root / src.examples) if r.get("kind") in src.kinds]
    stats[f"rows:{source}"] = len(rows)
    rng = random.Random(seed)
    tasks: list[Task] = []
    if source == "mind2web":
        ops = mind2web_ops(data_root / "mind2web_raw", OUT / "cache/mind2web_ops.json")
        by_goal: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for r in rows:
            by_goal[r["query"]].append(r)
        goals = sorted(by_goal)
        rng.shuffle(goals)
        for goal in goals:
            steps: list[Step] = []
            site = ""
            for r in sorted(by_goal[goal], key=lambda r: len(r.get("history") or [])):
                if len(steps) != len(r.get("history") or []) and len(r.get("history") or []) < 3:
                    break  # a missing step (no positive candidate): the chain would skip an action
                path = index.get(r["page_id"])
                op = ops.get(r["page_id"].removeprefix("m2w-"))
                if path is None or op is None:
                    stats[f"{source}:drop_step:page_or_op_missing"] += 1
                    break
                page = load_page(path)
                problem = target_problem(page, r["target_id"], r.get("equiv_ids") or [])
                if problem:
                    stats[f"{source}:drop_step:{problem}"] += 1
                    break
                prepared, site = prepare_page(source, page, r["target_id"])
                steps.append(Step(prepared, r["target_id"], op[0], op[1]))
            if steps:
                tasks.append(Task(source, stable_hash(goal)[:12], goal, site, steps, "goal"))
            if len(tasks) >= max_tasks:
                break
        return tasks
    rng.shuffle(rows)
    for r in rows:
        path = index.get(r["page_id"])
        if path is None:
            stats[f"{source}:drop:page_missing"] += 1
            continue
        page = load_page(path)
        problem = target_problem(page, r["target_id"], r.get("equiv_ids") or [])
        if problem:
            stats[f"{source}:drop:{problem}"] += 1
            continue
        prepared, scope = prepare_page(source, page, r["target_id"])
        if not any(e.id == r["target_id"] for e in prepared.elements):
            stats[f"{source}:drop:target_outside_window"] += 1
            continue
        tasks.append(Task(source, stable_hash(r["page_id"], r["query"])[:12], r["query"], scope,
                          [Step(prepared, r["target_id"])], r.get("kind", ""), {"page_id": r["page_id"]}))
        if len(tasks) >= max_tasks:
            break
    return tasks


# ------------------------------------------------------------------ guards


def public_rights(source: str, platform: str, scope: str) -> str:
    """The dataset's own clearance, narrowed by the data-freeze rule for the example's site: a public example on a
    host the freeze marks evaluation only (Wikipedia, GitHub, ...) stays out even when the dataset is cleared."""
    from tools.planner_data_freeze import PUBLIC_DATASET_RIGHTS, rights_of

    rights = PUBLIC_DATASET_RIGHTS.get(source, "unclear")
    if rights not in ("train_ok", "research_only"):
        return rights
    host_rule = rights_of(platform, scope) if platform == "web" else "ours"
    return "eval_only" if host_rule == "eval_only" else rights


def blocked_scopes(native_valid: Path | None) -> set[str]:
    """Apps and sites of our validation families (native-v1 valid) and held-out benchmarks' apps: public examples on
    them would leak the offline evaluation's screens."""
    out = {"vlc", "finder", "preview", "system settings", "notepad", "file explorer", "calculator"}
    if native_valid and native_valid.is_file():
        for line in native_valid.open(encoding="utf-8"):
            fam = json.loads(line).get("family") or ""
            parts = fam.split(":")
            if len(parts) >= 3:
                out.add(parts[1].replace("-", " ").casefold())
    return out


def scope_key(scope: str) -> str:
    return re.sub(r"[-_]+", " ", (scope or "").casefold()).strip()


def guard_examples(rows: list[dict[str, Any]], guard: Any, stats: collections.Counter) -> list[dict[str, Any]]:
    """Drop every example ``tools.split_guard`` flags (eval or held-out family, near duplicate, same answer)."""
    kept = []
    for row in rows:
        problems = guard.check(row)
        if problems:
            for p in problems:
                stats[f"split_guard:{p}"] += 1
            continue
        kept.append(row)
    return kept


def cap(rows: list[dict[str, Any]], per_scope: int, stats: collections.Counter) -> list[dict[str, Any]]:
    counts: collections.Counter = collections.Counter()
    out = []
    for row in rows:
        key = (row["source"], scope_key(row["scope"]))
        if counts[key] >= per_scope:
            stats[f"cap_dropped:{row['source']}"] += 1
            continue
        counts[key] += 1
        out.append(row)
    return out


def is_eval_scope(source: str, scope: str, frac: float) -> bool:
    """The public held-out slice: whole apps or sites, by hash."""
    return int(stable_hash("public-eval", source, scope_key(scope))[:8], 16) / 16 ** 8 < frac


class TaskTimeout(Exception):
    pass


def _alarm(_signum: int, _frame: Any) -> None:
    raise TaskTimeout()


def build(args: argparse.Namespace) -> dict[str, Any]:
    from jsonschema import Draft202012Validator

    from tools.planner_data_freeze import EXPERIMENT_RIGHTS

    signal.signal(signal.SIGALRM, _alarm)
    stats: collections.Counter = collections.Counter()
    schemas = json.loads(Path(args.schemas).read_text())
    blocked = blocked_scopes(Path(args.native) / "valid.jsonl" if args.native else None)
    rows: list[dict[str, Any]] = []
    for name in args.sources:
        src = SOURCES[name]
        schema = schemas[src.platform]
        validators = {t["function"]["name"]: Draft202012Validator(t["function"].get("parameters") or {}) for t in schema["tools"]}
        tasks = build_tasks(name, Path(args.data_root).expanduser(), stats, args.max_tasks, args.seed)
        stats[f"tasks:{name}"] = len(tasks)
        seen: set[tuple[str, str]] = set()
        done_tasks = 0
        for task in tasks:
            if scope_key(task.scope) in blocked:
                stats[f"drop:blocked_scope:{name}"] += 1
                continue
            rights = public_rights(name, src.platform, task.scope)
            if rights not in EXPERIMENT_RIGHTS:
                stats[f"drop:rights_{rights}:{name}"] += 1
                continue
            key = (norm_label(task.goal), task.scope)
            if key in seen:
                stats[f"drop:duplicate_goal:{name}"] += 1
                continue
            seen.add(key)
            started = time.monotonic()
            signal.alarm(TASK_SECONDS)
            try:
                got = render_task(task, schema, validators, stats)
            except TaskTimeout:
                stats[f"drop:render_timeout:{name}"] += 1
                print(f"timeout {name} {task.task_key} {task.scope!r}", file=sys.stderr, flush=True)
                continue
            except Exception as exc:  # noqa: BLE001 - one bad tree must not stop the run; counted
                stats[f"drop:render_error:{type(exc).__name__}"] += 1
                continue
            finally:
                signal.alarm(0)
            elapsed = time.monotonic() - started
            if elapsed > 3:
                stats[f"slow_task:{name}"] += 1
                print(f"slow {name} {task.task_key} {elapsed:.1f}s", file=sys.stderr, flush=True)
            done_tasks += 1
            if done_tasks % 250 == 0:
                print(f"{name}: {done_tasks} tasks rendered, {len(rows)} rows", file=sys.stderr, flush=True)
            for row in got:
                row["rights"] = rights
                row["license"] = src.license
            rows += got
    before = len(rows)
    from tools.split_guard import load_guard

    rows = guard_examples(rows, load_guard(Path(args.split)), stats)
    stats["split_guard_dropped"] = before - len(rows)
    rows = cap(rows, args.max_per_scope, stats)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    split_rows = {"train": [], "eval": []}
    for row in rows:
        split_rows["eval" if is_eval_scope(row["source"].split(":")[1], row["scope"], args.eval_frac) else "train"].append(row)
    for name, part in split_rows.items():
        with (out / f"{name}.jsonl").open("w", encoding="utf-8") as fh:
            for row in part:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    card = {
        "format": "plain-arm native tool calls (public grounding, receipts rendered by tiny-grounder)",
        "keep_receipts": KEEP_RECEIPTS, "stub_chars": STUB_CHARS, "result_chars": RESULT_CHARS,
        "sources": {n: {"license": SOURCES[n].license, "rights": SOURCES[n].rights, "platform": SOURCES[n].platform,
                        "kinds": list(SOURCES[n].kinds), "credit": SOURCES[n].credit} for n in args.sources},
        "excluded_sources": EXCLUDED,
        "counts": {name: dict(collections.Counter(r["source"] for r in part)) for name, part in split_rows.items()},
        "ops": dict(collections.Counter((r["source"], r["op"]) for r in rows).most_common()) and
               {f"{k[0]}:{k[1]}": v for k, v in collections.Counter((r["source"], r["op"]) for r in rows).items()},
        "scopes": {name: len({(r["source"], scope_key(r["scope"])) for r in part}) for name, part in split_rows.items()},
        "multi_step": sum(1 for r in rows if r.get("public_step", 0) > 0),
        "with_find": sum(1 for r in rows if any(m.get("name") == "find" for m in r["messages"] if m.get("role") == "tool")),
        "blocked_scopes": sorted(blocked),
        "args": {k: v for k, v in vars(args).items() if k not in {"func"}},
        "pipeline": dict(sorted(stats.items())),
    }
    (out / "card.json").write_text(json.dumps(card, indent=1, ensure_ascii=False))
    return card


# ------------------------------------------------------------------ mixes and eval sets


def act_refs(args: Any) -> list[str]:
    """Every ref an act names, in order: ``action.ref``, ``actions[*].ref`` and form ``fields[*].ref``. Structural,
    so the short UIA refs (``u00:00s``) count as refs, which a ``surface:rN:node`` regex would miss."""
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return []
    if not isinstance(args, dict):
        return []
    steps = args.get("actions") if isinstance(args.get("actions"), list) else [args.get("action")]
    out: list[str] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        if isinstance(step.get("ref"), str) and step["ref"]:
            out.append(step["ref"])
        for f in step.get("fields") or []:
            if isinstance(f, dict) and isinstance(f.get("ref"), str) and f["ref"]:
                out.append(f["ref"])
    return out


def has_ref_act(row: dict[str, Any]) -> bool:
    fn = row["messages"][-1]["tool_calls"][0]["function"]
    return fn["name"] == "act" and bool(act_refs(fn["arguments"]))


def mix(args: argparse.Namespace) -> dict[str, Any]:
    """Native train plus public train at ``share`` of the mixed total (same native rows in every mix); the valid file
    is the native valid set, used only for the trainer's loss-based checkpoint choice."""
    rng = random.Random(args.seed)
    native = load_examples(Path(args.native) / "train.jsonl")
    public = [r for r in load_examples(Path(args.public) / "train.jsonl")
              if r["source"].removeprefix("public:") not in set(args.exclude_sources or [])]
    rng.shuffle(public)
    n_pub = round(args.share / (1 - args.share) * len(native)) if args.share < 1 else len(public)
    if n_pub > len(public):
        raise SystemExit(f"share {args.share} needs {n_pub} public rows, only {len(public)} exist")
    # balance public sources: round-robin over sources so one large set does not fill the share alone
    by_src: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for row in public:
        by_src[row["source"]].append(row)
    picked: list[dict[str, Any]] = []
    order = sorted(by_src)
    while len(picked) < n_pub and any(by_src.values()):
        for s in order:
            if by_src[s] and len(picked) < n_pub:
                picked.append(by_src[s].pop())
    train = native + picked
    rng.shuffle(train)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    keys = ("messages", "tools", "platform", "task_id", "family", "step", "tool", "op", "source", "rights")
    with (out / "train.jsonl").open("w", encoding="utf-8") as fh:
        for row in train:
            fh.write(json.dumps({k: row[k] for k in keys if k in row}, ensure_ascii=False) + "\n")
    valid = load_examples(Path(args.native) / "valid.jsonl")
    rng.shuffle(valid)
    with (out / "valid.jsonl").open("w", encoding="utf-8") as fh:
        for row in valid[: args.valid_rows]:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    from tools.planner_data_freeze import promotion_problems

    blocking = promotion_problems(picked)
    card = {"share": args.share, "native_train": len(native), "public_train": len(picked),
            "excluded_sources": sorted(args.exclude_sources or []),
            "promotable": not blocking, "blocking_rows": blocking,
            "public_by_source": dict(collections.Counter(r["source"] for r in picked)), "valid_rows": min(len(valid), args.valid_rows),
            "seed": args.seed}
    (out / "card.json").write_text(json.dumps(card, indent=1))
    return card


def act_ref(args: argparse.Namespace) -> dict[str, Any]:
    """The act-with-ref decisions of native valid, and a public eval slice, as offline eval files."""
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    valid = [r for r in load_examples(Path(args.native) / "valid.jsonl") if has_ref_act(r)]
    with (out / "native-valid-act-ref.jsonl").open("w", encoding="utf-8") as fh:
        for row in valid:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    rng = random.Random(args.seed)
    pub = load_examples(Path(args.public) / "eval.jsonl")
    by_src: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for row in pub:
        by_src[row["source"]].append(row)
    sample = []
    for s, part in sorted(by_src.items()):
        rng.shuffle(part)
        sample += part[: args.per_source]
    with (out / "public-eval.jsonl").open("w", encoding="utf-8") as fh:
        for row in sample:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"native_valid_act_ref": len(valid), "by_platform": dict(collections.Counter(r["platform"] for r in valid)),
            "public_eval": len(sample), "public_by_source": dict(collections.Counter(r["source"] for r in sample))}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--data-root", required=True, help="the converted public pages (gitignored data/ of a checkout)")
    b.add_argument("--schemas", required=True, help="plain-arm system prompts and tool schemas per platform")
    b.add_argument("--native", default="runs/planner-sft/native-v1", help="native-v1 dir: its valid apps are blocked")
    b.add_argument("--split", default=str(REPO / "configs/planner-splits.json"))
    b.add_argument("--sources", nargs="+", default=list(SOURCES), choices=list(SOURCES))
    b.add_argument("--max-tasks", type=int, default=3000, help="tasks rendered per source (before filters)")
    b.add_argument("--max-per-scope", type=int, default=60, help="examples per app or site")
    b.add_argument("--eval-frac", type=float, default=0.12, help="share of apps/sites held out as the public eval slice")
    b.add_argument("--seed", type=int, default=17)
    b.add_argument("--out", default=str(OUT))
    m = sub.add_parser("mix")
    m.add_argument("--native", default="runs/planner-sft/native-v1")
    m.add_argument("--public", default=str(OUT))
    m.add_argument("--share", type=float, required=True)
    m.add_argument("--exclude-sources", nargs="*", default=[], choices=list(SOURCES),
                   help="leave these public sources out (e.g. mind2web, research_only: the licence-clean subset)")
    m.add_argument("--valid-rows", type=int, default=120)
    m.add_argument("--seed", type=int, default=17)
    m.add_argument("--out", required=True)
    e = sub.add_parser("act-ref")
    e.add_argument("--native", default="runs/planner-sft/native-v1")
    e.add_argument("--public", default=str(OUT))
    e.add_argument("--per-source", type=int, default=60)
    e.add_argument("--seed", type=int, default=17)
    e.add_argument("--out", default=str(OUT / "eval"))
    args = ap.parse_args(argv)
    result = {"build": build, "mix": mix, "act-ref": act_ref}[args.cmd](args)
    print(json.dumps({k: v for k, v in result.items() if k not in ("pipeline", "args", "excluded_sources", "blocked_scopes")}, indent=1))
    if "pipeline" in result:
        print(json.dumps(result["pipeline"], indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
