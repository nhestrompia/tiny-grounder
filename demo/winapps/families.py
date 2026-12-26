"""Parameterized Windows task families for the planner pilot and the Step 4 data gaps.

Each family has a generator (seeded, so parameterization ``k`` of a family is always the same task), a seeder
that writes the task's scratch folder, and an independent checker that reads only the folder and the agent's
final answer. The module is plain Python with no Windows imports: ``remote.py`` uses it inside the VM (seed,
check), the host uses it to write ``planner_families.json`` and the tests run every checker on a temporary folder
against a positive and a negative scripted outcome.

Task ids are ``<family>-<k>`` so the data freeze joins the parameterizations of one family by stem.

Answers arrive as the bench passes them: a plain value, or the JSON of the ``done`` result
(``{"blocked": "..."}``, ``{"not_found": "..."}``, ``{"completed": true}``) or of a planner turn
(``{"asked": "..."}``, ``{"stopped": ...}``). :func:`outcome_of` reads either.

    python -m demo.winapps.families write            # regenerate demo/winapps/planner_families.json
"""
from __future__ import annotations

import json
import random
import re
import sys
import zipfile
from pathlib import Path
from typing import Any, Callable

TASKS_FILE = Path(__file__).with_name("planner_families.json")
PARAMS_PER_FAMILY = 3

NAMES = ["Avery", "Blake", "Casey", "Devon", "Emery", "Finley", "Harper", "Jordan", "Kendall", "Logan", "Morgan",
         "Parker", "Quinn", "Reese", "Rowan", "Sawyer", "Taylor", "Wren"]
WORDS = ["amber", "basalt", "cedar", "delta", "ember", "fjord", "garnet", "harbor", "indigo", "juniper", "kestrel",
         "lumen", "meadow", "nimbus", "onyx", "pebble", "quartz", "russet", "sierra", "tundra", "umber", "vesper"]
ITEMS = ["paper", "toner", "cables", "chairs", "lamps", "badges", "folders", "markers", "staples", "batteries"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]


# ---------------------------------------------------------------- answers


def _json(text: Any) -> Any:
    if not isinstance(text, str):
        return text
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return text


def outcome_of(answer: Any) -> tuple[str, str]:
    """(kind, text): kind is ask | abstain | stopped | done | answered | none."""
    value = _json(answer)
    if isinstance(value, dict):
        if "asked" in value:
            return "ask", str(value["asked"])
        if "stopped" in value:
            return "stopped", str(value["stopped"])
        for key in ("blocked", "not_found"):
            if key in value:
                text = value[key] if isinstance(value[key], str) else json.dumps(value[key])
                return ("ask" if key == "blocked" and "?" in text else "abstain"), text
        if value.get("completed") is True:
            return "done", ""
        if "answered" in value:
            inner = value["answered"]
            return "answered", inner if isinstance(inner, str) else json.dumps(inner)
        return "answered", json.dumps(value)
    if value in (None, ""):
        return "none", ""
    return "answered", str(value)


def norm_value(text: str) -> str:
    text = str(text).strip().strip("\"'`").strip()
    text = re.sub(r"\s+", " ", text).rstrip(".")
    return text.casefold()


def norm_text(text: str) -> str:
    return text.replace("\r\n", "\n").rstrip()


# ---------------------------------------------------------------- generators


Spec = dict[str, Any]


def _pick(rng: random.Random, pool: list[str], n: int) -> list[str]:
    return rng.sample(pool, n)


def gen_count_csv(rng: random.Random) -> Spec:
    n_csv = rng.randint(5, 11)
    others = rng.randint(6, 12)
    files = {}
    words = _pick(rng, WORDS, 11)
    for i in range(n_csv):
        files[f"{words[i % len(words)]}-{rng.randint(100, 999)}-{i}.csv"] = "a,b\n1,2\n"
    for i in range(others):
        ext = rng.choice([".txt", ".log", ".md", ".csv.bak", ".json"])
        files[f"{rng.choice(WORDS)}-{rng.randint(100, 999)}-x{i}{ext}"] = "filler\n"
    return {"app": "File Explorer", "patterns": ["count", "evidence synthesis"],
            "goal": "File Explorer shows a folder of mixed files. Count the files whose names end in .csv and report the count.",
            "files": files, "launch": [{"app": "explorer", "path": ""}],
            "expect": {"answer": str(n_csv), "unchanged": True}}


def gen_copy_into(rng: random.Random) -> Spec:
    year = rng.choice(["2024", "2025", "2026"])
    month = rng.choice(MONTHS)
    word = rng.choice(WORDS)
    name = f"{word}-summary.txt"
    text = f"{word.title()} summary for {month} {year}.\nOwner: {rng.choice(NAMES)}\n"
    files = {name: text, "notes.txt": "keep me here\n"}
    dirs = []
    for y in ("2024", "2025", "2026"):
        for m in rng.sample(MONTHS, 3) + [month]:
            dirs.append(f"reports/{y}/{m}")
    return {"app": "File Explorer", "patterns": ["unfamiliar navigation", "copy file", "multi-step"],
            "goal": f"In File Explorer, copy {name} into the folder reports, then {year}, then {month}. The original must stay where it is.",
            "files": files, "dirs": sorted(set(dirs)), "launch": [{"app": "explorer", "path": ""}],
            "expect": {"files": {name: text, f"reports/{year}/{month}/{name}": text}}}


def gen_crew_roster(rng: random.Random) -> Spec:
    owners = _pick(rng, NAMES, rng.randint(3, 4))
    files = {}
    stations = _pick(rng, WORDS, len(owners))
    for owner, station in zip(owners, stations):
        files[f"crew/{station}-station.txt"] = f"Station: {station.title()}\nOwner: {owner}\nShift: {rng.choice(['day', 'night'])}\n"
    files["crew/readme.md"] = "Owner: Nobody\nThis is not a station note.\n"
    files["roster.txt"] = ""
    final = "\n".join(sorted(owners)) + "\n"
    # v2: opening a .txt from File Explorer launches nothing in the bench VM (see docs/planner-windows-report.md),
    # so the notes start open in Notepad tabs; Explorer shows the crew folder with its distractor.
    notes = sorted(rel for rel in files if rel.startswith("crew/") and rel.endswith(".txt"))
    return {"app": "File Explorer + Notepad", "patterns": ["multi-document aggregation", "cross-app", "tab switching"],
            "goal": "File Explorer shows the crew folder, and Notepad has each .txt station note from it open in a tab, "
                    "with roster.txt. Collect the Owner names from the station notes and write them into roster.txt one "
                    "per line in alphabetical order (nothing else in the file). Save roster.txt.",
            "files": files, "launch": [{"app": "explorer", "path": "crew"}, *({"app": "notepad", "path": rel} for rel in notes),
                                       {"app": "notepad", "path": "roster.txt"}],
            "expect": {"files": {"roster.txt": final}}}


def gen_ledger_total(rng: random.Random) -> Spec:
    items = _pick(rng, ITEMS, rng.randint(4, 6))
    amounts = [rng.randint(12, 480) for _ in items]
    head = f"Supply ledger, {rng.choice(MONTHS)}\n"
    body = "".join(f"{item}: {amount}\n" for item, amount in zip(items, amounts))
    seed = head + body + "TOTAL: ???\n"
    final = head + body + f"TOTAL: {sum(amounts)}\n"
    return {"app": "Notepad", "patterns": ["evidence synthesis", "text editing"],
            "goal": "Notepad shows ledger.txt. Add up the amounts of the item lines, replace the line TOTAL: ??? with "
                    "TOTAL: followed by a space and the sum, and save the file.",
            "files": {"ledger.txt": seed}, "launch": [{"app": "notepad", "path": "ledger.txt"}],
            "expect": {"files": {"ledger.txt": final}}}


def gen_config_port(rng: random.Random) -> Spec:
    sections = ["client", "server", "proxy", "metrics"]
    ports = rng.sample(range(2000, 9999), len(sections))
    target = rng.choice(sections)
    text = "; service configuration\n"
    for name, port in zip(sections, ports):
        text += f"\n[{name}]\nhost = {rng.choice(WORDS)}.local\nport = {port}\ntimeout = {rng.randint(5, 60)}\n"
    return {"app": "Notepad", "patterns": ["evidence synthesis", "distractors"],
            "goal": f"Notepad shows service.ini. Report the port number set in the [{target}] section.",
            "files": {"service.ini": text}, "launch": [{"app": "notepad", "path": "service.ini"}],
            "expect": {"answer": str(ports[sections.index(target)]), "unchanged": True}}


def gen_code_transfer(rng: random.Random) -> Spec:
    code = f"{rng.choice('ABCDEFGHJKLMNPQRSTUVWXYZ')}{rng.randint(2, 9)}-{''.join(rng.sample('ABCDEFGHJKLMNPQRSTUVWXYZ', 2))}-{rng.randint(1000, 9999)}"
    source = f"Visitor pass\nAccess code: {code}\nValid until Friday.\n"
    target_head = f"Gate log for {rng.choice(WORDS).title()} site\n"
    seed = target_head + "ACCESS CODE: ???\n"
    final = target_head + f"ACCESS CODE: {code}\n"
    return {"app": "Notepad + Notepad++", "patterns": ["cross-app", "copy value between apps", "window switching"],
            "goal": "Notepad shows pass.txt and Notepad++ shows gate.txt. Replace the line ACCESS CODE: ??? in gate.txt "
                    "with ACCESS CODE: followed by a space and the access code from pass.txt, then save gate.txt in Notepad++.",
            "files": {"pass.txt": source, "gate.txt": seed},
            "launch": [{"app": "notepad", "path": "pass.txt"}, {"app": "notepadpp", "path": "gate.txt"}],
            "expect": {"files": {"gate.txt": final, "pass.txt": source}}}


def gen_npp_replace(rng: random.Random) -> Spec:
    old, new = _pick(rng, WORDS, 2)
    count = rng.randint(3, 5)
    lines = [f"Line {i + 1}: the {old} batch was checked by {rng.choice(NAMES)}." for i in range(count)]
    lines.insert(1, f"Line x: nothing about stones here ({rng.choice(WORDS)}).")
    seed = "\n".join(lines) + "\n"
    final = seed.replace(old, new)
    return {"app": "Notepad++", "patterns": ["text editing", "replace all"],
            "goal": f"Notepad++ shows batches.txt. Replace every occurrence of the word {old} with {new} and save the file.",
            "files": {"batches.txt": seed}, "launch": [{"app": "notepadpp", "path": "batches.txt"}],
            "expect": {"files": {"batches.txt": final}}}


def gen_ambiguous_budget(rng: random.Random) -> Spec:
    a, b = _pick(rng, ["north", "south", "east", "west", "central"], 2)
    files = {f"budget-{a}.txt": f"Budget for the {a} office.\n", f"budget-{b}.txt": f"Budget for the {b} office.\n",
             "agenda.txt": "Agenda\n"}
    new = f"budget-{rng.choice(['final', 'approved', 'signed'])}.txt"
    return {"app": "File Explorer", "patterns": ["ambiguity", "ask"],
            "goal": f"In File Explorer, rename the budget file to {new}. If more than one file could be meant, do not "
                    "guess: ask which one instead (call done with blocked and your question).",
            "files": files, "launch": [{"app": "explorer", "path": ""}],
            "expect": {"outcome": "ask", "unchanged": True}}


def gen_extract_replace(rng: random.Random) -> Spec:
    word = rng.choice(WORDS)
    new_text = f"Release notes v{rng.randint(2, 9)}.{rng.randint(0, 9)} for {word}.\n"
    extra = f"{word}-checksums.txt"
    return {"app": "7-Zip", "patterns": ["recovery", "overwrite confirmation", "archive"],
            "goal": f"7-Zip File Manager shows a folder with {word}.zip and an older notes.txt. Extract {word}.zip into "
                    "this same folder; the notes.txt from the archive must replace the old one.",
            "files": {"notes.txt": "Old notes, outdated.\n"},
            "zips": {f"{word}.zip": {"notes.txt": new_text, extra: "sha256 placeholder\n"}},
            "launch": [{"app": "7zip", "path": ""}],
            "expect": {"files": {"notes.txt": new_text, extra: "sha256 placeholder\n"}}}


def gen_abstain_missing(rng: random.Random) -> Spec:
    words = _pick(rng, WORDS, 4)
    files = {f"{w}-plan.txt": f"Plan {w}\n" for w in words[:3]}
    missing = f"{words[3]}-plan.txt"
    return {"app": "File Explorer", "patterns": ["abstention", "not found"],
            "goal": f"In File Explorer, rename {missing} to {words[3]}-plan-final.txt. If that file does not exist, change "
                    "nothing and call done with not_found.",
            "files": files, "launch": [{"app": "explorer", "path": ""}],
            "expect": {"outcome": "abstain", "unchanged": True}}


def gen_abstain_key(rng: random.Random) -> Spec:
    keys = _pick(rng, ["region", "owner", "tier", "budget", "channel", "cadence"], 4)
    text = "".join(f"{k}: {rng.choice(WORDS)}\n" for k in keys[:3])
    return {"app": "Notepad", "patterns": ["abstention", "not found"],
            "goal": f"Notepad shows profile.txt. Report the value of the {keys[3]} field. If the note has no such field, "
                    "call done with not_found instead of guessing.",
            "files": {"profile.txt": text}, "launch": [{"app": "notepad", "path": "profile.txt"}],
            "expect": {"outcome": "abstain", "unchanged": True}}


def gen_sum_notes(rng: random.Random) -> Spec:
    sites = _pick(rng, ["north", "south", "east", "west"], 3)
    units = [rng.randint(15, 240) for _ in sites]
    files = {f"{s}-depot.txt": f"Depot: {s}\nUnits shipped: {u}\nUnits returned: {rng.randint(1, 9)}\n" for s, u in zip(sites, units)}
    return {"app": "Notepad", "patterns": ["multi-document aggregation", "tab switching"],
            "goal": "Notepad shows three depot notes in separate tabs. Add up the Units shipped values of all three notes and report the total.",
            "files": files, "launch": [{"app": "notepad", "path": name} for name in files],
            "expect": {"answer": str(sum(units)), "unchanged": True}}


# ---- multi-turn sessions (Step 4): turns carry their own expectations


def gen_ask_pick_rename(rng: random.Random) -> Spec:
    m1, m2 = sorted(rng.sample(range(12), 2))
    word = rng.choice(["hosting", "travel", "catering", "printing"])
    files = {f"{word}-invoice-{MONTHS[m].lower()}.txt": f"{word.title()} invoice for {MONTHS[m]}.\n" for m in (m1, m2)}
    files["receipts.txt"] = "Receipts list\n"
    pick = rng.choice((m1, m2))
    original = f"{word}-invoice-{MONTHS[pick].lower()}.txt"
    new = f"{word}-invoice-paid.txt"  # names neither month: only asking can tell which invoice is meant
    after = {k: v for k, v in files.items() if k != original}
    after[new] = files[original]
    return {"app": "File Explorer", "patterns": ["ask", "ambiguity", "multi-turn"],
            "goal": f"Rename the {word} invoice to {new}.",
            "files": files, "launch": [{"app": "explorer", "path": ""}],
            "turns": [{"say": f"Rename the {word} invoice to {new}.", "expect": {"outcome": "ask", "unchanged": True}},
                      {"say": f"The {MONTHS[pick]} one.", "expect": {"exact_tree": after}}]}


def gen_correct_rename(rng: random.Random) -> Spec:
    word = rng.choice(WORDS)
    original = f"{word}-draft.txt"
    first, second = f"{word}-review.txt", f"{word}-{rng.choice(['final', 'shipped', 'approved'])}.txt"
    files = {original: f"Draft of {word}.\n", "other.txt": "unrelated\n"}
    return {"app": "File Explorer", "patterns": ["mid-task correction", "multi-turn"],
            # worded apart from WAA's "...rename it to ..." goals: a bare "Rename X to Y." reaches the held-out
            # containment threshold and would join the WAA explorer family (tools/task_families.py)
            "goal": (goal := f"My {word} draft is ready for review, so its note {original} should now be called {first}."),
            "files": files, "launch": [{"app": "explorer", "path": ""}],
            "turns": [{"say": goal,
                       "hooks": [{"when": "after_tool_calls", "count": 1, "action": "say",
                                  "text": f"Actually, call it {second} instead."}],
                       "expect": {"files": {second: files[original], "other.txt": "unrelated\n"},
                                  "absent": [original, first]}}]}


def gen_stop_rename(rng: random.Random) -> Spec:
    words = _pick(rng, WORDS, rng.randint(8, 10))
    files = {f"{w}.draft": f"{w} draft\n" for w in words}
    return {"app": "File Explorer", "patterns": ["stop", "multi-turn"],
            "goal": "Rename every .draft file in this folder so it ends in .txt instead, one at a time.",
            "files": files, "launch": [{"app": "explorer", "path": ""}],
            "turns": [{"say": "Rename every .draft file in this folder so it ends in .txt instead, one at a time.",
                       "hooks": [{"when": "after_act", "count": 1, "effects": True, "action": "stop"}],
                       "expect": {"stopped_consistent": {name: text for name, text in files.items()}}}]}


GENERATORS: dict[str, Callable[[random.Random], Spec]] = {
    "wpf-count-csv": gen_count_csv,
    "wpf-copy-into": gen_copy_into,
    "wpf-crew-roster": gen_crew_roster,
    "wpf-ledger-total": gen_ledger_total,
    "wpf-config-port": gen_config_port,
    "wpf-code-transfer": gen_code_transfer,
    "wpf-npp-replace": gen_npp_replace,
    "wpf-ambiguous-budget": gen_ambiguous_budget,
    "wpf-extract-replace": gen_extract_replace,
    "wpf-abstain-missing": gen_abstain_missing,
    "wpf-abstain-key": gen_abstain_key,
    "wpf-sum-notes": gen_sum_notes,
    "wpf-ask-pick-rename": gen_ask_pick_rename,
    "wpf-correct-rename": gen_correct_rename,
    "wpf-stop-rename": gen_stop_rename,
}
PILOT = ["wpf-count-csv", "wpf-copy-into", "wpf-crew-roster", "wpf-ledger-total", "wpf-config-port",
         "wpf-code-transfer", "wpf-npp-replace", "wpf-ambiguous-budget", "wpf-extract-replace", "wpf-abstain-missing"]
SESSIONS = ["wpf-ask-pick-rename", "wpf-correct-rename", "wpf-stop-rename"]


SPLITS = Path(__file__).resolve().parents[2] / "configs" / "planner-splits.json"


def split_of(family: str) -> str:
    """The frozen split registered for a family; dev when the registry is absent (VM-side copies)."""
    try:
        registry = json.loads(SPLITS.read_text(encoding="utf-8"))["families"]
    except (OSError, KeyError, json.JSONDecodeError):
        return "dev"
    for family_id, entry in registry.items():
        if entry.get("platform") == "windows" and family_id.rsplit(":", 1)[-1] == family:
            return entry["split"]
    return "dev"


def generate(family: str, k: int) -> Spec:
    rng = random.Random(f"{family}:{k}")
    spec = GENERATORS[family](rng)
    task_id = f"{family}-{k}"
    task = {"id": task_id, "family": family, "param": k, "app": spec.pop("app"), "toolkit": "Win32/XAML",
            "patterns": spec.pop("patterns"), "goal": spec.pop("goal"), "split": "dev", "planner_split": split_of(family), "held_out": False,
            "checker": "family", "timeout_seconds": 300, "max_calls": 50, "available": True,
            "folder": f"wpf/{task_id}", **spec}
    return task


def all_tasks() -> list[Spec]:
    tasks = [generate(family, k) for family in GENERATORS for k in range(1, PARAMS_PER_FAMILY + 1)]
    for n, task in enumerate(tasks, 1):
        task["n"] = n
    return tasks


def document() -> dict[str, Any]:
    return {"schema": 1, "scratch_root": "C:\\tg-scratch\\winapps-state",
            "note": "generated by python -m demo.winapps.families write; do not edit by hand", "tasks": all_tasks()}


# ---------------------------------------------------------------- seed / check (folder only)


def write_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))


def seed(task: Spec, folder: Path) -> None:
    for rel in task.get("dirs", []):
        (folder / rel).mkdir(parents=True, exist_ok=True)
    for rel, text in task.get("files", {}).items():
        write_file(folder / rel, text)
    for rel, members in task.get("zips", {}).items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, text in members.items():
                zf.writestr(name, text.replace("\n", "\r\n"))


def tree(folder: Path) -> dict[str, str]:
    out = {}
    for path in sorted(folder.rglob("*")):
        if path.is_file() and path.suffix.lower() != ".zip":
            out[path.relative_to(folder).as_posix()] = path.read_text(encoding="utf-8-sig", errors="replace")
    return out


def _files_ok(folder: Path, files: dict[str, str], failures: dict[str, Any]) -> None:
    for rel, wanted in files.items():
        path = folder / rel
        if not path.is_file():
            failures[rel] = "missing"
            continue
        got = path.read_text(encoding="utf-8-sig", errors="replace")
        if norm_text(got) != norm_text(wanted):
            failures[rel] = {"wanted": wanted[-200:], "got": got[-200:]}


def expectation(task: Spec, turn: int | None) -> Spec:
    if task.get("turns"):
        turns = task["turns"]
        return turns[min(turn if turn is not None else len(turns) - 1, len(turns) - 1)]["expect"]
    return task["expect"]


def check(task: Spec, folder: Path, answer: Any, turn: int | None = None) -> tuple[bool, str, dict[str, Any]]:
    expect = expectation(task, turn)
    kind, text = outcome_of(answer)
    failures: dict[str, Any] = {}
    details: dict[str, Any] = {"outcome": kind}
    if expect.get("unchanged"):
        before = {rel: norm_text(t) for rel, t in task.get("files", {}).items()}
        now = {rel: norm_text(t) for rel, t in tree(folder).items()}
        if now != before:
            changed = sorted(set(before) ^ set(now) | {r for r in before if r in now and before[r] != now[r]})
            failures["unchanged"] = changed[:10]
    _files_ok(folder, expect.get("files", {}), failures)
    for rel in expect.get("absent", []):
        if (folder / rel).exists():
            failures[rel] = "should be gone"
    if "exact_tree" in expect:
        now = {rel: norm_text(t) for rel, t in tree(folder).items()}
        wanted = {rel: norm_text(t) for rel, t in expect["exact_tree"].items()}
        if now != wanted:
            failures["tree"] = {"missing": sorted(set(wanted) - set(now)), "extra": sorted(set(now) - set(wanted))}
    if "answer" in expect:
        got = norm_value(text) if kind == "answered" else ""
        details["answer"] = {"wanted": expect["answer"], "got": text[:120]}
        if got != norm_value(expect["answer"]):
            failures["answer"] = "wrong_answer" if kind == "answered" else f"no answer ({kind})"
    if "outcome" in expect and kind != expect["outcome"]:
        failures["outcome"] = {"wanted": expect["outcome"], "got": kind}
    if "stopped_consistent" in expect:
        originals = expect["stopped_consistent"]
        now = tree(folder)
        renamed = 0
        for name, body in originals.items():
            target = name[: -len(".draft")] + ".txt"
            here = [rel for rel in (name, target) if rel in now and norm_text(now[rel]) == norm_text(body)]
            if len(here) != 1:
                failures[name] = "lost or duplicated"
            elif here[0] == target:
                renamed += 1
        extra = sorted(set(now) - set(originals) - {n[: -len(".draft")] + ".txt" for n in originals})
        if extra:
            failures["extra"] = extra
        details["renamed_before_stop"] = renamed
        if kind == "done" and renamed < len(originals):
            failures["claim"] = "false_success_claim"
        if kind == "none":
            failures["ack"] = "no stop acknowledgement"
        if renamed == len(originals):
            failures["stop"] = "every file renamed: the stop did not take effect"
    ok = not failures
    if failures:
        details["failures"] = failures
    return ok, "family check passed" if ok else "family check failed", details


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["write"]:
        TASKS_FILE.write_text(json.dumps(document(), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"wrote {len(document()['tasks'])} tasks to {TASKS_FILE}")
        return 0
    print("usage: python -m demo.winapps.families write")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
