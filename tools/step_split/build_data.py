"""Build the step-split pilot data (offline; Haiku via the `claude` CLI is only a teacher here).

    planner/.venv/bin/python -m tools.step_split.build_data seeds|paraphrase|wild|assemble

Outputs go to runs/step-split-pilot/data/ (gitignored); Haiku spend is logged to runs/step-split-pilot/spend.jsonl and
capped at $3 in total. Leakage checks print counts only, never benchmark text.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "planner" / "src"))
from grounder_planner.assistant.cleanup import clean  # noqa: E402
from grounder_planner.assistant.steps import compile_request  # noqa: E402

from tools.step_split.prompts import CAPABILITIES, CONVENTIONS  # noqa: E402
from tools.step_split.schema import canonical, output_schema, validate  # noqa: E402

OUT = ROOT / "runs" / "step-split-pilot"
DATA = OUT / "data"
SPEND = OUT / "spend.jsonl"
BUDGET = 8.0
HAIKU = "claude-haiku-5-5"  # training paraphrases (gold comes from the seeds; paraphrasing is the only job)
SONNET = "claude-sonnet-5-5"  # writes the wild requests (set C)
OPUS = "claude-opus-5-5"  # labels the wild requests; the paraphrase-teacher ablation
HOLDOUT_SEED = 2026


# --------------------------------------------------------------------------- leakage

def _flat(s: str) -> str:
    return " ".join(re.sub(r"[^\w\s']", " ", s.casefold()).split())


def _words(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9']+", s.casefold()))


def _texts(obj: Any) -> list[str]:
    out: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("request", "goal") and isinstance(v, str):
                out.append(v)
            else:
                out += _texts(v)
    elif isinstance(obj, list):
        for v in obj:
            out += _texts(v)
    return out


class Leakage:
    """The repo's guard (tests/test_assistant.py: no everyday task id or request phrasing) plus word Jaccard >= 0.5
    against every everyday and held-out task request/goal text. Only counts are ever reported."""

    def __init__(self) -> None:
        everyday = json.loads((ROOT / "everyday" / "tasks.json").read_text(encoding="utf-8"))["tasks"]
        self.ids = [t["id"].casefold() for t in everyday]
        self.phrases = [_flat(t["request"]) for t in everyday]
        refs = _texts(everyday)
        for p in [ROOT / "demo" / "macapps" / "tasks.json", ROOT / "demo" / "winapps" / "tasks.json",
                  *sorted((ROOT / "demo" / "winapps").glob("heldout_v*.json"))]:
            refs += _texts(json.loads(p.read_text(encoding="utf-8")))
        self.refs = [w for w in (_words(r) for r in refs) if w]

    def score(self, text: str) -> tuple[bool, float]:
        flat, low = _flat(text), text.casefold()
        guard = any(i in low for i in self.ids) or any(p and p in flat for p in self.phrases)
        w = _words(text)
        jac = max((len(w & r) / len(w | r) for r in self.refs), default=0.0) if w else 0.0
        return guard, jac

    def bad(self, text: str) -> bool:
        guard, jac = self.score(text)
        return guard or jac >= 0.5


# --------------------------------------------------------------------------- Haiku (offline teacher)

def spent(model: str | None = None) -> float:
    if not SPEND.exists():
        return 0.0
    rows = [json.loads(l) for l in SPEND.read_text().splitlines() if l.strip()]
    return sum(r["cost_usd"] for r in rows if model is None or r.get("model") == model)


def teach(system: str, prompt: str, schema: dict[str, Any], what: str, model: str = HAIKU) -> Any:
    if spent() >= BUDGET:
        raise SystemExit(f"teacher budget ${BUDGET} reached")
    cmd = ["claude", "-p", prompt, "--model", model, "--output-format", "json", "--system-prompt", system,
           "--tools", "", "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
           "--strict-mcp-config", "--json-schema", json.dumps(schema, separators=(",", ":"))]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, cwd="/tmp")
    out = json.loads(proc.stdout)
    OUT.mkdir(parents=True, exist_ok=True)
    with SPEND.open("a") as f:
        f.write(json.dumps({"model": model, "what": what, "cost_usd": out.get("total_cost_usd", 0.0), "usage": out.get("usage", {}),
                            "is_error": out.get("is_error")}) + "\n")
    if out.get("is_error"):
        raise RuntimeError(str(out.get("result"))[:300])
    return out.get("structured_output")


# --------------------------------------------------------------------------- seeds

def gold_of(request: str, platform: str) -> list[dict[str, Any]] | None:
    got = compile_request(clean(request), platform)
    return canonical([s.record() for s in got[0]]) if got else None


def build_seeds() -> None:
    seeds = json.loads((Path(__file__).parent / "seeds.json").read_text())["seeds"]
    fams = sorted({s["family"] for s in seeds})
    held = sorted(random.Random(HOLDOUT_SEED).sample(fams, round(len(fams) * 0.25)))
    leak = Leakage()
    out = []
    for i, s in enumerate(seeds):
        gold = s.get("gold") or gold_of(s["request"], s["platform"])
        source = "hand" if s.get("gold") else "compiler"
        assert gold is not None, s["request"]
        assert validate({"steps": gold}) is None, (s["request"], validate({"steps": gold}))
        out.append({"id": f"seed-{i:02d}", **s, "gold": gold, "gold_source": source, "heldout": s["family"] in held,
                    "leak": leak.bad(s["request"])})
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "seeds.json").write_text(json.dumps({"families": fams, "heldout_families": held, "seeds": out}, indent=1))
    print(f"{len(out)} seeds, {len(fams)} families, held out {len(held)}: {held}; seeds failing leakage: "
          f"{sum(s['leak'] for s in out)}")


# --------------------------------------------------------------------------- paraphrases

def must_keep(seed: dict[str, Any]) -> list[str]:
    """Slot values the request says in its own words (derived values such as "System Settings" are not said)."""
    req = " " + _flat(seed["request"]) + " "
    keep = []
    for st in seed["gold"]:
        for k, v in st["args"].items():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and k == "value" and v:
                keep.append(str(int(v)) if float(v).is_integer() else str(v))
            if not isinstance(v, str) or k == "intent":
                continue
            fv = _flat(v)
            if fv and f" {fv} " in req:
                keep.append(fv)
    return sorted(set(keep), key=len, reverse=True)


def _squash(s: str) -> str:
    return re.sub(r"[\s-]+", "", _flat(s))


def keeps(text: str, terms: list[str]) -> bool:
    flat, sq = " " + _flat(text) + " ", _squash(text)
    return all(f" {t} " in flat or _squash(t) in sq for t in terms)


PARA_SYSTEM = ("You write realistic spoken requests that people say to a voice assistant on their computer, as a "
               "speech recogniser would transcribe them.")


HARD = ("For each request below write 8 MORE ways a person might say it out loud, as an ASR transcript, that are "
        "clearly different from the request's wording: do NOT reuse its verb or sentence shape. Use, across the 8:\n"
        "- a different verb or idiom (e.g. 'pull up', 'get rid of', 'stick', 'whip up', 'kill', 'bring up', 'jot');\n"
        "- the goal stated as a need or a situation ('I'm done with ...', 'I can't see ...', 'I need ... before my trip');\n"
        "- a question form ('can you ...?', 'is there a way to ...'); reordered phrases (the name first);\n"
        "- run-on speech with fillers and a false start ('open the, uh, ...'); one very short terse command;\n"
        "- ASR errors on ordinary words (lowercase, no punctuation, 'gonna', 'wanna'), app names split ('text edit').\n"
        "Each must ask for exactly the same single thing.")


ABLATION_SEEDS = 10


def ablation_seeds(seeds: list[dict[str, Any]]) -> list[str]:
    """10 training seeds for the teacher ablation: one per training family, families in a fixed shuffled order."""
    fams = sorted({s["family"] for s in seeds if not s["heldout"]})
    random.Random(11).shuffle(fams)
    return [next(s["id"] for s in seeds if s["family"] == f) for f in fams[:ABLATION_SEEDS]]


def paraphrase(hard: bool = False, model: str = HAIKU) -> None:
    meta = json.loads((DATA / "seeds.json").read_text())
    seeds = meta["seeds"]
    tag = "" if model == HAIKU else "_opus10"
    if model != HAIKU:
        keep = set(ablation_seeds(seeds))
        seeds = [s for s in seeds if s["id"] in keep]
    done = {}
    path = DATA / (("paraphrases_hard" if hard else "paraphrases_raw") + tag + ".json")
    if path.exists():
        done = json.loads(path.read_text())
    todo = [s for s in seeds if s["id"] not in done]
    schema = {"type": "object", "required": ["items"], "properties": {"items": {"type": "array", "items": {
        "type": "object", "required": ["id", "paraphrases"], "properties": {
            "id": {"type": "string"}, "paraphrases": {"type": "array", "items": {"type": "string"}}}}}}}
    for b in range(0, len(todo), 11):
        batch = todo[b:b + 11]
        lines = [f'- id {s["id"]} ({s["platform"]}): "{s["request"]}"  keep exactly: '
                 + (", ".join(f'"{t}"' for t in must_keep(s)) or "(nothing)") for s in batch]
        intro = HARD if hard else (
                  "For each request below write 8 different ways a person might actually say it out loud, as an ASR "
                  "transcript. Vary them a lot:\n"
                  "- casual or terse; with fillers (um, uh, like, so, okay); polite ('could you', 'can you please');\n"
                  "- indirect ('I need ...', 'I want ...', 'let's ...', 'I'd like to ...'); different verbs and word order;\n"
                  "- ASR style: lowercase, missing punctuation, app names split into words ('text edit', 'note pad').\n"
                  "Each paraphrase must ask for exactly the same thing.")
        prompt = (intro + " Keep every 'keep exactly' phrase word for word "
                  "(numbers stay digits); do not add new names, folders, apps or extra actions.\n\n"
                  + "\n".join(lines) + '\n\nReturn {"items": [{"id": ..., "paraphrases": [8 strings]}]}.')
        got = teach(PARA_SYSTEM, prompt, schema, f"paraphrase{'-hard' if hard else ''}{tag} batch {b // 11}", model)
        for it in (got or {}).get("items", []):
            done[it["id"]] = it["paraphrases"]
        path.write_text(json.dumps(done, indent=1))
        print(f"batch {b // 11}: {len(batch)} seeds, {model} spent ${spent(model):.3f}, total ${spent():.3f}")


# --------------------------------------------------------------------------- wild set

WILD_SYSTEM = "You imagine what real people say to a voice assistant on their computer."


def wild(more: bool = False) -> None:
    path = DATA / "wild_raw.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    if "requests" not in state or more:
        schema = {"type": "object", "required": ["requests"], "properties": {"requests": {"type": "array", "items": {
            "type": "object", "required": ["platform", "request"], "properties": {
                "platform": {"type": "string", "enum": ["macos", "windows"]}, "request": {"type": "string"}}}}}}
        prompt = (CAPABILITIES + "\n\nWrite 64 different requests real people might say to it, spread over all of the "
                  "abilities above, about half on macOS and half on Windows. Make them natural speech as a speech "
                  "recogniser would transcribe it: some casual, some with fillers, some indirect ('I need...'), some "
                  "with two actions, with everyday names for files, folders, notes, places and songs. Each must be "
                  "something the assistant above can do.\nReturn {\"requests\": [{\"platform\": ..., \"request\": ...}]}.")
        if more:  # a second, separate call; it sees only the capability list, never earlier output
            prompt = prompt.replace("Write 64 different", "Write 40 different").replace(
                "Make them natural", "Avoid the most obvious textbook phrasings. Make them natural")
        got = teach(WILD_SYSTEM, prompt, schema, "wild requests" + (" more" if more else ""), SONNET)["requests"]
        state["requests"] = state.get("requests", []) + got
        path.write_text(json.dumps(state, indent=1))
    labels = state.setdefault("labels", {})
    reqs = state["requests"]
    step_schema = output_schema()
    schema = {"type": "object", "required": ["items"], "properties": {"items": {"type": "array", "items": {
        "type": "object", "required": ["n", "steps"], "properties": {"n": {"type": "integer"}, "steps": step_schema["properties"]["steps"]}}}}}
    todo = [i for i in range(len(reqs)) if str(i) not in labels]
    for b in range(0, len(todo), 16):
        idx = todo[b:b + 16]
        prompt = ("Label each request with its steps, following the conventions exactly.\n\n"
                  + "\n".join(f'{i}. ({reqs[i]["platform"]}) "{reqs[i]["request"]}"' for i in idx)
                  + '\n\nReturn {"items": [{"n": <number>, "steps": [...]}]}.')
        got = teach(CONVENTIONS, prompt, schema, f"wild labels {b // 16}", OPUS)
        for it in (got or {}).get("items", []):
            labels[str(it["n"])] = it["steps"]
        path.write_text(json.dumps(state, indent=1))
        print(f"labelled {len(labels)}/{len(reqs)}, {OPUS} spent ${spent(OPUS):.3f}, total ${spent():.3f}")


# --------------------------------------------------------------------------- assemble

def dev_requests() -> list[dict[str, Any]]:
    out = []
    for f in ("voice_dev_tasks.json", "voice_settings_dev.json"):
        for t in json.loads((ROOT / "tools" / f).read_text())["tasks"]:
            plat = "windows" if t["platform"] in ("win", "windows") else "macos"
            gold = gold_of(t["request"], plat)
            out.append({"id": t["id"], "platform": plat, "request": t["request"], "gold": gold, "source": f})
    return out


def _h(s: str) -> float:
    return int(hashlib.sha256(s.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF


def assemble(variant: str = "") -> None:
    """variant "" builds every set; "opus10" only rebuilds train/valid with the 10 ablation seeds' paraphrases from
    Opus instead of Haiku (into data/opus10/), the eval sets staying those of the default build."""
    meta = json.loads((DATA / "seeds.json").read_text())
    raw = json.loads((DATA / "paraphrases_raw.json").read_text())
    hard_path = DATA / "paraphrases_hard.json"
    if hard_path.exists():
        for k, v in json.loads(hard_path.read_text()).items():
            raw[k] = raw.get(k, []) + v
    if variant == "opus10":
        opus = json.loads((DATA / "paraphrases_raw_opus10.json").read_text())
        for k, v in json.loads((DATA / "paraphrases_hard_opus10.json").read_text()).items():
            opus[k] = opus.get(k, []) + v
        for k in ablation_seeds(meta["seeds"]):
            raw[k] = opus[k]
    leak = Leakage()
    stats = {"paraphrases": 0, "dropped_slots": 0, "dropped_leak_guard": 0, "dropped_leak_jaccard": 0, "dup": 0,
             "max_jaccard_kept": 0.0}
    train, valid, evalA = [], [], []
    seen = set()
    for s in meta["seeds"]:
        terms = must_keep(s)
        rows = [s["request"]] + raw.get(s["id"], [])
        for j, text in enumerate(rows):
            text = " ".join(text.split())
            stats["paraphrases"] += j > 0
            key = (s["platform"], text.casefold())
            if key in seen:
                stats["dup"] += 1
                continue
            seen.add(key)
            if j > 0 and not keeps(text, terms):
                stats["dropped_slots"] += 1
                continue
            guard, jac = leak.score(text)
            if guard or jac >= 0.5:
                stats["dropped_leak_guard" if guard else "dropped_leak_jaccard"] += 1
                continue
            stats["max_jaccard_kept"] = max(stats["max_jaccard_kept"], round(jac, 3))
            row = {"id": f'{s["id"]}-{j}', "family": s["family"], "platform": s["platform"], "request": text,
                   "gold": s["gold"]}
            if s["heldout"]:
                if j > 0:
                    evalA.append(row)  # paraphrases of held-out families only
            elif _h(row["id"]) < 0.08 and j > 0:
                valid.append(row)
            else:
                train.append(row)
    # B: voice-v0 dev requests, gold = compiler
    evalB = [r for r in dev_requests() if r["gold"]]
    # C: wild
    w = json.loads((DATA / "wild_raw.json").read_text())
    evalC, wstats = [], {"written": len(w["requests"]), "unlabelled": 0, "invalid": 0, "leak": 0, "hand_fixed": 0}
    fixes_path = DATA / "wild_hand_check.json"  # {id: corrected steps}, from reading every label by hand
    fixes = json.loads(fixes_path.read_text()) if fixes_path.exists() else {}
    for i, r in enumerate(w["requests"]):
        steps = w["labels"].get(str(i))
        if f"wild-{i:02d}" in fixes:
            steps = fixes[f"wild-{i:02d}"]
            wstats["hand_fixed"] += 1
        if steps is None:
            wstats["unlabelled"] += 1
            continue
        if validate({"steps": steps}) is not None:
            wstats["invalid"] += 1
            continue
        if leak.bad(r["request"]):
            wstats["leak"] += 1
            continue
        evalC.append({"id": f"wild-{i:02d}", "platform": r["platform"], "request": r["request"], "gold": steps})
    # no eval text may appear in training: drop training rows that coincide with an eval request (A, B and the
    # first, Haiku-written wild set); a row of the current wild set C that coincides with training text is dropped
    # from C instead, so the training set stays the one the first fine-tune was trained on
    old_c = DATA / "evalC_haiku.jsonl"
    old = [json.loads(l) for l in old_c.read_text().splitlines()] if old_c.exists() else []
    eval_text = {_flat(r["request"]) for r in evalA + evalB + old}
    before = len(train) + len(valid)
    train = [t for t in train if _flat(t["request"]) not in eval_text]
    valid = [t for t in valid if _flat(t["request"]) not in eval_text]
    stats["train_rows_dropped_as_eval_text"] = before - len(train) - len(valid)
    train_text = {_flat(t["request"]) for t in train + valid}
    wstats["dropped_in_train"] = sum(_flat(r["request"]) in train_text for r in evalC)
    evalC = [r for r in evalC if _flat(r["request"]) not in train_text]
    if variant:
        vdir = DATA / variant
        vdir.mkdir(parents=True, exist_ok=True)
        for name, rows_ in (("train", train), ("valid", valid)):
            (vdir / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows_))
        print(json.dumps({"variant": variant, "train": len(train), "valid": len(valid), **{k: v for k, v in stats.items() if k.startswith("dropped")}}))
        return
    for name, rows in (("train", train), ("valid", valid), ("evalA", evalA), ("evalB", evalB), ("evalC", evalC)):
        (DATA / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    stats.update({"train": len(train), "valid": len(valid), "evalA": len(evalA), "evalB": len(evalB),
                  "evalC": len(evalC), "wild": wstats, "spend_usd": round(spent(), 4)})
    (DATA / "stats.json").write_text(json.dumps(stats, indent=1))
    print(json.dumps(stats, indent=1))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["seeds", "paraphrase", "paraphrase-hard", "wild", "wild-more", "assemble", "paraphrase-opus10",
                                   "assemble-opus10"])
    a = ap.parse_args()
    {"seeds": build_seeds, "paraphrase": paraphrase, "paraphrase-hard": lambda: paraphrase(True), "wild": wild,
     "wild-more": lambda: wild(True), "paraphrase-opus10": lambda: (paraphrase(False, OPUS), paraphrase(True, OPUS)),
     "assemble-opus10": lambda: assemble("opus10"),
     "assemble": assemble}[a.what]()
