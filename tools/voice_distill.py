"""Distillation data for a small voice planner model: E4B's own outputs on the voice agent's four model calls.

    python tools/voice_distill.py teacher OUT_DIR --url http://127.0.0.1:8092 --pilot PILOT_DATA_DIR \
        --exclude runs/voice/model-size/cases.jsonl [--dev DEV_DIR ...]

Inputs, none of them a gate case (no request or question of tools/voice_model_replay.py's cases file or of the step-split
pilot's eval sets; the check is on the request text):
- split: the pilot's train and valid requests, and the split requests of older dev traces (--dev);
- re-plan: the re-plan turns of older dev traces, and one synthetic recovery turn per pilot request, built from the
  teacher's own split of it (a step fails with a generic reason; generic window titles and labels);
- pick: the pick turns of older dev traces, and synthetic picks over generic label lists;
- read: the read turns of older dev traces, and synthetic screens (generic browser chrome, a title line and
  sometimes a value line written for this tool).
The teacher answers each input as the session asks it (tools/voice_model_replay.py's request builder). Each row keeps
the prompt exactly as llama-server renders it (/apply-template) and the teacher's completion, so training and serving
see the same tokens. Writes OUT_DIR/train.jsonl and OUT_DIR/valid.jsonl (gitignored runs/); prints counts only.
"""
from __future__ import annotations

import collections
import json
import random
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "planner" / "src"))
import voice_model_replay as vr  # noqa: E402
from grounder_planner.assistant import split  # noqa: E402

REQ = re.compile(r"(?:Question|Request): (.*)")

CHROME = {"windows": ["Close", "Back", "Refresh", "Address and search bar", "Settings and more (Alt+F)", "New Tab",
                      "Close tab", "Search", "Skip to content", "Feedback", "Sign in", "Images", "Videos", "Maps", "News"],
          "macos": ["Back", "Forward", "Show sidebar", "Smart Search Field", "Reload this page", "Share", "New Tab",
                    "Show tab overview", "Search", "Sign in", "Images", "Videos", "Maps", "News", "Settings"]}
LABELS = {"windows": ["Home", "System", "Bluetooth & devices", "Network & internet", "Personalization", "Apps",
                      "Accounts", "Time & language", "Gaming", "Accessibility", "Privacy & security", "Windows Update",
                      "File", "Edit", "View", "Help", "Save", "Open", "New", "Cancel", "OK", "Search", "More options"],
          "macos": ["Recents", "Applications", "Desktop", "Documents", "Downloads", "AirDrop", "Search", "New Note",
                    "Share", "Delete", "Edit", "View", "Window", "Help", "Wi-Fi", "Bluetooth", "Appearance",
                    "Displays", "Sound", "Focus", "General", "OK", "Cancel", "Done", "Add"]}
FRONT = {"windows": ["Settings", "File Explorer", "Notepad", "New tab - Profile 1 - Microsoft Edge", "Calculator"],
         "macos": ["Finder", "Notes", "Safari", "System Settings", "TextEdit", "Reminders", "Calendar"]}
VALUES = {"weather": ["14°C", "Partly cloudy · 61°F", "Light rain, 9 °C", "High 22° Low 13°"],
          "convert": ["1 GBP = 190.12 JPY", "42.17 Euro", "68.40 US Dollar", "3.1 miles"],
          "define": ["showing great pleasure; cheerful", "a feeling of pensive sadness", "the quality of being very old"],
          "translate": ["bonjour", "gracias", "danke schön", "arrivederci"],
          "price": ["$128.44", "€2,310.00", "USD 57.10"],
          "wiki": ["Population 1,418,118 (2021)", "Elevation 4,808 m", "Founded 1891", "Length 6,650 km"]}


def post(url: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
    req = urllib.request.Request(url.rstrip("/") + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as resp:
        return json.loads(resp.read())


def render(url: str, msgs: list[dict[str, str]]) -> str:
    return post(url, "/apply-template", {"messages": msgs, "add_generation_prompt": True,
                                         "chat_template_kwargs": {"enable_thinking": False}})["prompt"]


def key(user: str) -> str:
    m = REQ.search(user)
    return m.group(1).strip().casefold() if m else ""


def synth_replan(rng: random.Random, platform: str, request: str, steps: list[dict[str, Any]]) -> str | None:
    if not steps:
        return None
    i = rng.randrange(len(steps))
    failed = steps[i]
    a = failed.get("args", {})
    what = next((str(v) for k, v in a.items() if k in ("target", "place", "item", "name", "app", "query", "setting")
                 and v), failed["type"])
    reason = rng.choice([f"not_found: nothing here matches {what!r}", f"could not open {what!r}: no control here is {what!r}",
                         "the step changed nothing", f"{what} did not open", "unverified"])
    front = rng.choice(FRONT[platform])
    labels = rng.sample(LABELS[platform], rng.randint(3, 10))
    if rng.random() < 0.5 and what:
        labels.insert(rng.randrange(len(labels) + 1), rng.choice([what.title(), what + " & more", what.capitalize() + "…"]))
    done = [(s, f"ok; front window {front!r}") for s in steps[:i]]
    return split.recovery_turn(platform, request, done, failed, reason, front, labels)


def synth_pick(rng: random.Random, platform: str, request: str, steps: list[dict[str, Any]]) -> str | None:
    cands = [s for s in steps if s["type"] in ("click", "go_to", "toggle", "setting", "open_item")]
    if not cands:
        return None
    s = rng.choice(cands)
    a = s.get("args", {})
    want = str(a.get("target") or a.get("place") or a.get("setting") or a.get("name") or a.get("item") or "")
    if not want:
        return None
    labels = rng.sample(LABELS[platform], rng.randint(4, 12))
    if rng.random() < 0.6:
        labels.insert(rng.randrange(len(labels) + 1), rng.choice([want, want.title(), want + " settings", "All " + want]))
    listing = "\n".join(f"- {lab}" for lab in labels)
    return (f"Request: {request}\nStep: {s['type']} {want!r}\nControls on screen:\n{listing}\n"
            'Which control is the same thing the step names? A broader section that might contain it is not it. '
            'Reply {"pick": "<label>"}, or {"pick": "none"} if no control here is that thing.')


def synth_read(rng: random.Random, platform: str, request: str, steps: list[dict[str, Any]]) -> str | None:
    web = [s for s in steps if s["type"] == "open" and s.get("args", {}).get("intent") in VALUES]
    if not web:
        return None
    intent, query = web[0]["args"]["intent"], str(web[0]["args"].get("query") or request)
    lines = [f"{query} - Search"] * rng.randint(1, 3) + rng.sample(CHROME[platform], rng.randint(5, 12))
    if rng.random() < 0.7:
        lines.insert(rng.randint(1, len(lines)), rng.choice(VALUES[intent]))
    if rng.random() < 0.5:
        lines.insert(rng.randint(1, len(lines)), query)
    return (f"Question: {request}\nScreen text:\n" + "\n".join(lines)[:6000] +
            '\nCopy the shortest exact value from the screen text that answers the question. '
            'Reply {"answer": "<value>"} or {"answer": ""} if the text does not answer it.')


def teacher(out: Path, url: str, pilot: Path, exclude: list[Path], devs: list[str]) -> int:
    rng = random.Random(7)
    banned: set[str] = set()
    for f in exclude:
        for c in map(json.loads, f.read_text().splitlines()):
            banned.add(key(c["user"]))
    for s in ("A", "B", "C", "C_haiku"):
        for r in map(json.loads, (pilot / f"eval{s}.jsonl").read_text().splitlines()):
            banned.add(r["request"].strip().casefold())
    inputs: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(kind: str, user: str, src: str) -> None:
        if key(user) in banned or (kind, user) in seen:
            return
        seen.add((kind, user))
        inputs.append({"kind": kind, "user": user, "src": src})

    pilot_reqs = []
    for f in ("train.jsonl", "valid.jsonl"):
        for r in map(json.loads, (pilot / f).read_text().splitlines()):
            pilot_reqs.append((r["platform"], r["request"]))
            add("split", split.user_turn(r["platform"], r["request"]), "pilot")
    tmp = out / "dev_cases.jsonl"
    out.mkdir(parents=True, exist_ok=True)
    if devs:
        vr.extract(tmp, devs)
        for c in map(json.loads, tmp.read_text().splitlines()):
            add(c["kind"], c["user"], "dev")
    rows = []

    def ask(inp: dict[str, Any]) -> dict[str, Any] | None:
        msgs, extra, slot = vr.build(inp)
        try:
            r = vr.ask(url, msgs, extra, slot)
        except (OSError, ValueError, KeyError):
            return None
        row = {**inp, "prompt": render(url, msgs), "completion": r["content"]}
        rows.append(row)
        return row

    splits: dict[str, Any] = {}
    for inp in list(inputs):
        row = ask(inp)
        if row and inp["kind"] == "split" and inp["src"] == "pilot":
            try:
                splits[inp["user"]] = json.loads(row["completion"]).get("steps") or []
            except ValueError:
                pass
    for platform, request in pilot_reqs:
        steps = splits.get(split.user_turn(platform, request))
        if steps is None:
            continue
        for kind, make in (("replan", synth_replan), ("pick", synth_pick), ("read", synth_read)):
            user = make(rng, platform, request, steps)
            if user and key(user) not in banned and (kind, user) not in seen:
                seen.add((kind, user))
                ask({"kind": kind, "user": user, "src": "synthetic"})
    rng.shuffle(rows)
    nv = max(20, len(rows) // 20)
    (out / "valid.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows[:nv]))
    (out / "train.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows[nv:]))
    print(dict(collections.Counter((r["kind"], r["src"]) for r in rows)), "rows;", nv, "valid")
    return 0


def main(argv: list[str]) -> int:
    if argv[1:2] != ["teacher"]:
        raise SystemExit(__doc__)
    opt = lambda name, default=None: argv[argv.index(name) + 1] if name in argv else default  # noqa: E731
    devs = [argv[i + 1] for i, a in enumerate(argv) if a == "--dev"]
    return teacher(Path(argv[2]), opt("--url", "http://127.0.0.1:8092"), Path(opt("--pilot")),
                   [Path(p) for p in (opt("--exclude") or "").split(",") if p], devs)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
