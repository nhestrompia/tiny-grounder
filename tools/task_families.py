"""Group benchmark tasks into task families for the planner data freeze (Step 0/4 of the local agent plan).

A family is one site or app plus one intent template. Parameter variants (``v3-explorer-largest-file`` and
``v5-explorer-largest-file``), value swaps (other file names, numbers, dates) and paraphrases collapse into it.

Families are built from the task specs, not from run records:

* WebArena: one family per ``(site, intent_template_id)`` from the WebArena-Verified dataset;
* everything else: tasks on the same platform and site/app are joined when their ids agree after the version
  prefix is removed, or when their normalized goals are similar (:func:`similarity` >= ``FAMILY_THRESHOLD``).

A family is held out entirely when any of its tasks comes from an external benchmark: WebArena TEST (the frozen
``split.json``), Windows Agent Arena, macOSWorld or the invoice demo. Joining by similarity is what carries a near
duplicate of a held-out task (``systemsettings-dark-mode`` beside macOSWorld's dark-theme task) into the held-out
family instead of into training.

``python -m tools.task_families --inventory runs/planner-data/inventory --out runs/planner-data/families`` writes
``families.json`` (members, goals and per-platform run/success counts). It holds task text, so it stays under
``runs/``.
"""
from __future__ import annotations

import argparse
import collections
import dataclasses
import glob
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Iterable, Iterator
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[1]
FAMILY_THRESHOLD = 0.6  # similarity that joins two of our tasks (docs/planner-data-freeze.md)
HELD_OUT_CONTAINMENT = 0.5  # weighted containment that pulls a task into a held-out benchmark family
WEBARENA_DATASET = "runs/webarena/webarena-verified/assets/dataset/webarena-verified.json"
WEBARENA_SPLIT = "runs/webarena/split/split.json"
WAA_SPEC = "demo/winapps/waa.json"

# External benchmarks: never trained on, never used as dev, validation or confirmation material.
HELD_OUT_BENCHMARKS = ("webarena-test", "waa", "macosworld", "invoice-demo", "everyday")
EVERYDAY_SPEC = "everyday/tasks.json"

STOPWORDS = frozenset(
    """a an the and or of to in on for with by from at as is are be it its this that these those then than into
    onto your you my me i we our use using via only exact exactly just which what who whom whose when where how
    there their them they do does did not no all any each one two three first last please answer report return
    open opened window bench scratch folder graphical interface current currently""".split()
)
MONTHS = re.compile(
    r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
    r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b"
)
WA_OBJECTIVE = re.compile(r"Task Objective:\**\s*`([^`]+)`", re.S)


@dataclasses.dataclass
class TaskSpec:
    platform: str  # web | mac | windows
    task_id: str
    goal: str
    scope: str  # site host or app name
    source: str  # spec file, repo-relative
    template: str = ""  # explicit template id (WebArena intent_template_id)
    held_out: str = ""  # external benchmark name from HELD_OUT_BENCHMARKS, or ''
    tool_held_out: bool = False  # a tool-benchmark held-out set (winapps heldout_v*, macapps held-out)
    answers: tuple[str, ...] = ()  # known correct answer values, for the same-site-same-answer guard

    @property
    def key(self) -> tuple[str, str]:
        return (self.platform, self.task_id)


# ---------------------------------------------------------------- normalization and similarity


def objective(goal: str) -> str:
    """The task objective of a goal; WebArena prompts wrap it in a long site-context preamble."""
    match = WA_OBJECTIVE.search(goal or "")
    return match.group(1) if match else (goal or "")


def stem_word(word: str) -> str:
    if word.endswith("ss"):
        return word
    for suffix in ("ing", "ies", "ed", "es", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)] + ("y" if suffix == "ies" else "")
    return word


def template_text(goal: str) -> str:
    """Lowercased objective with values replaced by placeholders: quoted text, file names, URLs, numbers, months."""
    text = objective(goal).casefold()
    text = re.sub(r"https?://\S+", " <url> ", text)
    text = re.sub(r"[\"“”`]([^\"“”`]{1,80})[\"“”`]", " <q> ", text)
    text = re.sub(r"\b[\w-]+\.(?:txt|md|csv|log|rtf|odt|ods|docx?|xlsx?|png|jpe?g|pdf|zip|7z|json|html?|py)\b", " <file> ", text)
    text = MONTHS.sub(" <month> ", text)
    text = re.sub(r"[$€£]?\d[\d,.:/-]*%?", " <num> ", text)
    return re.sub(r"\s+", " ", text).strip()


def template_tokens(goal: str) -> frozenset[str]:
    words = re.findall(r"<\w+>|[a-z][a-z0-9+#]*", template_text(goal))
    return frozenset(stem_word(w) for w in words if w not in STOPWORDS and (len(w) > 1 or w.startswith("<")))


def shingles(goal: str, n: int = 5) -> frozenset[str]:
    text = " ".join(sorted(template_tokens(goal)))
    return frozenset(text[i : i + n] for i in range(max(1, len(text) - n + 1)))


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


@dataclasses.dataclass(frozen=True)
class GoalSig:
    tokens: frozenset[str]
    grams: frozenset[str]

    @classmethod
    def of(cls, goal: str) -> "GoalSig":
        return cls(template_tokens(goal), shingles(goal))


def similarity(a: GoalSig, b: GoalSig) -> float:
    """Max of content-token Jaccard and character 5-gram Jaccard over the normalized templates.

    The token score catches value swaps (every value is a placeholder); the 5-gram score catches paraphrases that
    reuse word stems with other inflections or compounds."""
    return max(jaccard(a.tokens, b.tokens), jaccard(a.grams, b.grams))


class Idf:
    """Inverse document frequency of template tokens over a goal corpus (the task specs)."""

    def __init__(self, goals: Iterable[str]) -> None:
        df: collections.Counter = collections.Counter()
        n = 0
        for goal in goals:
            n += 1
            df.update(template_tokens(goal))
        self.n = max(n, 1)
        self.df = df

    def weight(self, token: str) -> float:
        return max(math.log(self.n / (1 + self.df.get(token, 0))), 0.1)

    def containment(self, a: frozenset[str], b: frozenset[str]) -> float:
        """IDF-weighted overlap over the smaller token set: high when the rarer content words of one goal all
        appear in the other, as in a paraphrase or a value swap that adds words ("Change the system to dark
        theme" / "switch the system appearance to Dark")."""
        if not a or not b:
            return 0.0
        wa = sum(self.weight(t) for t in a)
        wb = sum(self.weight(t) for t in b)
        return sum(self.weight(t) for t in a & b) / min(wa, wb)


def task_stem(task_id: str) -> str:
    """Task id without benchmark version markers: ``v5-explorer-largest-file`` -> ``explorer-largest-file``."""
    stem = re.sub(r"^v\d+-", "", task_id.casefold())
    stem = re.sub(r"-v\d+$", "", stem)
    return re.sub(r"-\d+$", "", stem)


def scope_of_url(url: str) -> str:
    host = urlparse(url or "").hostname or ""
    host = host.removeprefix("www.")
    if host in {"localhost", "127.0.0.1"}:
        return f"localhost:{urlparse(url).port or ''}"
    return host


SCOPE_NOISE = {"microsoft", "file", "manager", "media", "player", "app"}


def norm_scope(scope: str) -> str:
    """Canonical site or app: ``VLC media player`` and ``VLC`` agree, and a multi-app task (``Calculator +
    Notepad``) is scoped by its first app."""
    text = (scope or "").casefold()
    if not text.startswith(("webarena:", "localhost")) and "." not in text:
        text = text.split("+")[0]
        words = [w for w in re.findall(r"[a-z0-9]+", text) if w not in SCOPE_NOISE]
        text = "-".join(words) or "-".join(re.findall(r"[a-z0-9]+", text))
    return re.sub(r"[^a-z0-9.:+]+", "-", text).strip("-")


def normalize_answer(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, ensure_ascii=False)
    try:  # done(result={"answered": v}) and {"answer": v} wrappers
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            if parsed.get("completed") is True and len(parsed) == 1:
                return "completed"
            for key in ("answered", "answer", "retrieved_data", "result"):
                if key in parsed:
                    return normalize_answer(parsed[key])
        if isinstance(parsed, list) and len(parsed) == 1:
            return normalize_answer(parsed[0])
    except (json.JSONDecodeError, TypeError):
        pass
    return re.sub(r"[\s\"'`.,;:!]+", " ", str(text).casefold()).strip()


TRIVIAL_ANSWERS = frozenset({"", "yes", "no", "true", "false", "none", "null", "done", "ok", "completed", "success"})


def answer_hash(value: Any) -> str:
    """sha256 of a normalized answer, or '' for answers too generic to identify a task: yes/no and status words,
    numbers under 1000, and single short words (``Manual``, ``stopped``)."""
    text = normalize_answer(value)
    if text in TRIVIAL_ANSWERS or len(text) < 3 or re.fullmatch(r"-?\d{1,3}", text) or re.fullmatch(r"[a-z]{1,9}", text):
        return ""
    return hashlib.sha256(text.encode()).hexdigest()


# ---------------------------------------------------------------- spec loading


def find_file(rel: str, roots: Iterable[Path]) -> Path | None:
    for base in [REPO, *roots]:
        path = Path(base) / rel
        if path.is_file():
            return path
    return None


def default_roots() -> list[Path]:
    from tools.trajectory_inventory import DEFAULT_ROOT_GLOBS

    return sorted({Path(p) for pattern in DEFAULT_ROOT_GLOBS for p in glob.glob(pattern) if Path(p).is_dir()})


def _json_tasks(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return list(data.get("tasks", []) if isinstance(data, dict) else data)


def _answers(*values: Any) -> tuple[str, ...]:
    out = []
    for value in values:
        if value in (None, "", [], {}):
            continue
        out.append(value if isinstance(value, str) else json.dumps(value, sort_keys=True, ensure_ascii=False))
    return tuple(out)


def load_web_yaml(path: Path, rel: str) -> Iterator[TaskSpec]:
    import yaml

    for item in yaml.safe_load(path.read_text(encoding="utf-8")) or []:
        task_id = str(item.get("id", ""))
        if not task_id or task_id.startswith("wa-"):  # WebArena tasks come from the dataset with their template
            continue
        yield TaskSpec("web", task_id, str(item.get("goal", "")), scope_of_url(item.get("start_url", "")), rel,
                       answers=_answers(item.get("answer")))


def load_desktop_yaml(path: Path, rel: str) -> Iterator[TaskSpec]:
    import yaml

    for item in yaml.safe_load(path.read_text(encoding="utf-8")) or []:
        yield TaskSpec("mac", str(item["id"]), str(item.get("goal", "")), str(item.get("app", "")), rel)


def load_app_json(path: Path, rel: str, platform: str, benchmark: str = "") -> Iterator[TaskSpec]:
    for item in _json_tasks(path):
        held = bool(item.get("held_out")) or str(item.get("split", "")).replace("-", "") in {"heldout", "test"}
        yield TaskSpec(
            platform, str(item["id"]), str(item.get("goal", "")), str(item.get("app", "")), rel,
            held_out=benchmark, tool_held_out=held and not benchmark,
            answers=_answers(item.get("expected"), item.get("answer"), item.get("renamed")),
        )


def webarena_expected(task: dict[str, Any]) -> tuple[str, ...]:
    for item in task.get("eval") or []:
        if item.get("evaluator") == "AgentResponseEvaluator":
            data = (item.get("expected") or {}).get("retrieved_data")
            if data:
                return _answers(data[0] if isinstance(data, list) and len(data) == 1 else data)
    return ()


def load_webarena(dataset: Path, split: Path | None, rel: str) -> Iterator[TaskSpec]:
    test: set[int] = set()
    if split is not None:
        test = set(json.loads(split.read_text(encoding="utf-8")).get("test", []))
    for task in json.loads(dataset.read_text(encoding="utf-8")):
        task_id = int(task["task_id"])
        site = "+".join(task.get("sites") or []) or "webarena"
        yield TaskSpec(
            "web", f"wa-{task_id}", str(task.get("intent", "")), f"webarena:{site}", rel,
            template=f"wa:{site}:{task['intent_template_id']}",
            held_out="webarena-test" if task_id in test else "",
            answers=webarena_expected(task),
        )


def fixture_specs() -> Iterator[TaskSpec]:
    try:
        from tools.local_agent_bench import fixture_tasks
    except Exception:  # pragma: no cover - optional heavy imports
        return
    for task in fixture_tasks("http://fixture.local"):
        yield TaskSpec("web", task.id, task.goal, "fixture", "tools/local_agent_bench.py")


def planner_web_specs() -> Iterator[TaskSpec]:
    """The planner web families (tools/planner_web_tasks.py): fixture families are scoped ``fixture`` like the
    Step 0 fixtures; live docs families by their start URL's host."""
    from tools.planner_web_tasks import task_specs  # an import error must fail the freeze, not drop families
    for task_id, goal, start_url in task_specs():
        scope = "fixture" if task_id.startswith("fx-") else scope_of_url(start_url)
        yield TaskSpec("web", task_id, goal, scope, "tools/planner_web_tasks.py")


def load_session_json(path: Path, rel: str, platform: str) -> Iterator[TaskSpec]:
    """Multi-turn sessions (demo/macapps/planner_mac.json): one spec per session, its utterances as the goal."""
    data = json.loads(path.read_text(encoding="utf-8"))
    for item in data.get("sessions", []):
        goal = " / ".join(str(t.get("say", "")) for t in item.get("turns", []))
        yield TaskSpec(platform, str(item["id"]), goal, str(item.get("app", "")), rel)


def load_everyday(path: Path, rel: str) -> Iterator[TaskSpec]:
    """The everyday benchmark (spoken requests, held-out evaluation only). Web tasks are scoped by their site (the
    open web when a request names none) so training data can exclude the site; desktop tasks by their app."""
    for item in _json_tasks(path):
        web = item.get("surface") == "web"
        site = str(item.get("site", ""))
        scope = (site if site not in ("", "any") else "open-web") if web else str(item.get("app", ""))
        spec = (item.get("check") or {}).get("answer") or {}
        # every string a contains_all answer needs, but only the canonical first one of a contains_any list: the rest
        # are synonyms ("brief", "transient"), general vocabulary rather than values of the task
        yield TaskSpec("web" if web else str(item["platform"]), str(item["id"]), str(item.get("request", "")), scope,
                       rel, held_out="everyday", answers=_answers(*(spec.get("all") or spec.get("any", [])[:1])))


def load_specs(roots: Iterable[Path] = ()) -> tuple[list[TaskSpec], list[str]]:
    """Every task spec known to the repo (plus WAA and WebArena data found in other roots). Returns the specs and
    the list of spec sources that were read."""
    roots = list(roots)
    specs: list[TaskSpec] = []
    sources: list[str] = []

    def add(rel: str, loader, *args) -> None:
        path = find_file(rel, roots)
        if path is None:
            return
        sources.append(rel)
        specs.extend(loader(path, *args))

    for rel in sorted(str(p.relative_to(REPO)) for p in (REPO / "demo").glob("tasks*.yaml")):
        if rel.endswith("tasks_desktop.yaml"):
            add(rel, load_desktop_yaml, rel)
        else:
            add(rel, load_web_yaml, rel)
    add("demo/macapps/tasks.json", load_app_json, "demo/macapps/tasks.json", "mac")
    add("demo/macapps/macosworld.json", load_app_json, "demo/macapps/macosworld.json", "mac", "macosworld")
    add("demo/macapps/invoice_demo.json", load_app_json, "demo/macapps/invoice_demo.json", "mac", "invoice-demo")
    add("demo/macapps/planner_mac.json", load_session_json, "demo/macapps/planner_mac.json", "mac")
    for rel in sorted(str(p.relative_to(REPO)) for p in (REPO / "demo/winapps").glob("*.json")):
        add(rel, load_app_json, rel, "windows")
    add(WAA_SPEC, load_app_json, WAA_SPEC, "windows", "waa")
    add(EVERYDAY_SPEC, load_everyday, EVERYDAY_SPEC)
    dataset = find_file(WEBARENA_DATASET, roots)
    if dataset is not None:
        sources.append(WEBARENA_DATASET)
        split = find_file(WEBARENA_SPLIT, roots)
        if split is not None:
            sources.append(WEBARENA_SPLIT)
        specs.extend(load_webarena(dataset, split, WEBARENA_DATASET))
    fixtures = list(fixture_specs())
    if fixtures:
        sources.append("tools/local_agent_bench.py")
        specs.extend(fixtures)
    planner_web = list(planner_web_specs())
    if planner_web:
        sources.append("tools/planner_web_tasks.py")
        specs.extend(planner_web)
    return merge_specs(specs), sources


def merge_specs(specs: Iterable[TaskSpec]) -> list[TaskSpec]:
    """One spec per (platform, task id). A task listed in several files keeps every goal wording (joined by the
    family as paraphrases), the strongest held-out label and all answers."""
    merged: dict[tuple[str, str], TaskSpec] = {}
    extra_goals: dict[tuple[str, str], list[str]] = collections.defaultdict(list)
    for spec in specs:
        if spec.task_id.startswith("waa-") and not spec.held_out:
            spec = dataclasses.replace(spec, held_out="waa", tool_held_out=False)
        old = merged.get(spec.key)
        if old is None:
            merged[spec.key] = spec
            continue
        if spec.goal and spec.goal != old.goal and spec.goal not in extra_goals[spec.key]:
            extra_goals[spec.key].append(spec.goal)
        merged[spec.key] = dataclasses.replace(
            old,
            held_out=old.held_out or spec.held_out,
            tool_held_out=old.tool_held_out or spec.tool_held_out,
            answers=tuple(dict.fromkeys(old.answers + spec.answers)),
            source=old.source if spec.source in old.source.split(",") else f"{old.source},{spec.source}",
        )
    for key, goals in extra_goals.items():
        merged[key].goal = "\n".join([merged[key].goal, *goals])
    return list(merged.values())


def goals_of(spec: TaskSpec) -> list[str]:
    return [g for g in spec.goal.split("\n") if g.strip()] or [spec.task_id]


def fallback_spec(platform: str, task_id: str) -> TaskSpec:
    """A spec for an inventory task id that no spec file lists: its own family, keyed by the id stem."""
    held = "waa" if task_id.startswith("waa-") else "macosworld" if task_id.startswith("mw-") else ""
    if task_id.startswith("inv-"):
        held = "invoice-demo"
    return TaskSpec(platform, task_id, task_id.replace("-", " "), "", "inventory-only", held_out=held)


# ---------------------------------------------------------------- families


class UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def task_hash(platform: str, task_id: str) -> str:
    return hashlib.sha256(f"{platform}:{task_id}".encode()).hexdigest()[:16]


@dataclasses.dataclass
class Family:
    family_id: str
    platform: str
    scope: str
    members: list[TaskSpec]
    held_out: str = ""  # external benchmark(s), comma-joined

    @property
    def tool_held_out(self) -> bool:
        return any(m.tool_held_out for m in self.members)

    @property
    def task_hashes(self) -> list[str]:
        return sorted(task_hash(m.platform, m.task_id) for m in self.members)


def build_families(
    specs: list[TaskSpec], threshold: float = FAMILY_THRESHOLD, containment: float = HELD_OUT_CONTAINMENT
) -> list[Family]:
    """Join tasks into families (see the module docstring). Within one platform and canonical scope, two tasks
    without an explicit template join when their ids share a stem, when their goals reach ``threshold``
    similarity, or, when one of them belongs to a held-out benchmark, when their IDF-weighted containment reaches
    ``containment``. WebArena tasks join only by ``intent_template_id``."""
    specs = sorted(specs, key=lambda s: (s.platform, s.task_id))
    uf = UnionFind(len(specs))
    sigs = [[GoalSig.of(g) for g in goals_of(s)] for s in specs]
    idf = Idf(g for s in specs for g in goals_of(s))
    by_group: dict[tuple[str, str], list[int]] = collections.defaultdict(list)
    first_by_key: dict[tuple[str, ...], int] = {}
    for i, spec in enumerate(specs):
        by_group[(spec.platform, norm_scope(spec.scope))].append(i)
        for key in (("template", spec.template) if spec.template else None,
                    ("stem", spec.platform, norm_scope(spec.scope), task_stem(spec.task_id)) if not spec.template else None):
            if key is None:
                continue
            if key in first_by_key:
                uf.union(first_by_key[key], i)
            else:
                first_by_key[key] = i
    for members in by_group.values():
        for x, i in enumerate(members):
            if specs[i].template:
                continue  # WebArena templates are authoritative
            for j in members[x + 1 :]:
                if specs[j].template:
                    continue
                if max(similarity(a, b) for a in sigs[i] for b in sigs[j]) >= threshold:
                    uf.union(i, j)
                elif (specs[i].held_out or specs[j].held_out) and max(
                    idf.containment(a.tokens, b.tokens) for a in sigs[i] for b in sigs[j]
                ) >= containment:
                    uf.union(i, j)
    groups: dict[int, list[TaskSpec]] = collections.defaultdict(list)
    for i, spec in enumerate(specs):
        groups[uf.find(i)].append(spec)
    families = []
    for members in groups.values():
        members.sort(key=lambda s: s.task_id)
        head = members[0]
        if head.template:
            fid = head.template
        else:
            fid = f"{head.platform}:{norm_scope(head.scope) or 'unknown'}:{task_stem(head.task_id)}"
        held = ",".join(sorted({m.held_out for m in members if m.held_out}))
        families.append(Family(fid, head.platform, head.scope, members, held))
    families.sort(key=lambda f: f.family_id)
    return families


def family_index(families: Iterable[Family]) -> dict[tuple[str, str], Family]:
    return {m.key: fam for fam in families for m in fam.members}


def attach_inventory_tasks(families: list[Family], inventory_rows: Iterable[dict[str, Any]]) -> list[Family]:
    """Add a fallback family for every inventory task id that no spec lists."""
    index = family_index(families)
    missing = sorted({(r["platform"], r["task_id"]) for r in inventory_rows} - set(index))
    extra = build_families([fallback_spec(p, t) for p, t in missing if t])
    return sorted(families + extra, key=lambda f: f.family_id)


# ---------------------------------------------------------------- report


def read_rows(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def usable(row: dict[str, Any]) -> bool:
    return bool(row["tiny_grounder"] and row["success"] and row["valid"] and not row["held_out"])


def family_report(families: list[Family], rows: list[dict[str, Any]]) -> dict[str, Any]:
    index = family_index(families)
    stats: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for row in rows:
        fam = index.get((row["platform"], row["task_id"]))
        if fam is None:
            continue
        c = stats[fam.family_id]
        c["runs"] += 1
        c["success"] += bool(row["success"])
        c["tiny_runs"] += bool(row["tiny_grounder"])
        c["tiny_success"] += bool(row["tiny_grounder"] and row["success"])
        c["usable"] += usable(row)
    per_platform: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for fam in families:
        p = per_platform[fam.platform]
        p["families"] += 1
        p["held_out_families"] += bool(fam.held_out)
        p["families_with_runs"] += stats[fam.family_id]["runs"] > 0
        p["families_with_usable"] += stats[fam.family_id]["usable"] > 0
        p["tasks"] += len(fam.members)
        for key, value in stats[fam.family_id].items():
            p[key] += value
    return {
        "families": len(families),
        "threshold": FAMILY_THRESHOLD,
        "by_platform": {k: dict(v) for k, v in sorted(per_platform.items())},
        "per_family": {
            fam.family_id: {
                "platform": fam.platform,
                "scope": fam.scope,
                "held_out": fam.held_out,
                "tool_held_out": fam.tool_held_out,
                "tasks": [m.task_id for m in fam.members],
                "goals": [g for m in fam.members for g in goals_of(m)][:6],
                **dict(stats[fam.family_id]),
            }
            for fam in families
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--inventory", default="runs/planner-data/inventory", help="trajectory_inventory output")
    parser.add_argument("--out", default="runs/planner-data/families", help="output directory (under runs/)")
    args = parser.parse_args(argv)
    specs, sources = load_specs(default_roots())
    rows = read_rows(Path(args.inventory) / "runs.jsonl")
    families = attach_inventory_tasks(build_families(specs), rows)
    report = family_report(families, rows)
    report["spec_sources"] = sources
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "families.json").write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"families": report["families"], "by_platform": report["by_platform"]}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
