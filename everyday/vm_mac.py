"""VM-side helper for the everyday benchmark on the macOS VM (deployed to ~/bench-everyday/vm_mac.py).

Runs one operation for one task and prints one JSON line:

    ~/tg/.venv/bin/python ~/bench-everyday/vm_mac.py prepare|check|goal|cleanup <task_id> [--answer TEXT]

It reuses the macOS bench helpers in ~/bench-macapps/remote.py (deployed by demo.macapps.vm.deploy) without
changing them. Task specs come from tasks.json next to this file. Answer checks that need a live public value run on
the host (everyday/live.py); this helper only reads VM state.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import unquote_plus, urlparse

HERE = Path(__file__).resolve().parent
HOME = Path.home()
sys.path.insert(0, str(HOME / "bench-macapps"))
import remote as R  # noqa: E402  (demo/macapps/remote.py, deployed copy)

STATE = HERE / "state"
BASELINE = HERE / "baseline.json"
CORE_DATA_EPOCH = 978307200  # 2001-01-01 in unix seconds
SEARCH_HOSTS = ("duckduckgo.com", "google.", "bing.com", "search.yahoo.com", "ecosia.org", "search.brave.com")
# Apps any task may leave open; every prepare quits them so one attempt cannot inherit another's windows.
APPS = ["Safari", "TextEdit", "Preview", "Calculator", "Clock", "Notes", "Reminders", "Calendar", "Stickies",
        "Dictionary", "Maps", "QuickTime Player", "VLC", "Music", "Weather", "Stocks", "System Settings", "Chess",
        "Archive Utility"]


def tasks() -> dict[str, dict]:
    data = json.loads((HERE / "tasks.json").read_text(encoding="utf-8"))
    return {t["id"]: t for t in data["tasks"]}


def sh(cmd: str, timeout: float = 20) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/zsh", "-c", cmd], capture_output=True, text=True, timeout=timeout, check=False)


def home(rel: str) -> Path:
    path = (HOME / rel).resolve()
    if HOME.resolve() not in path.parents:
        raise ValueError(f"path escapes home: {rel}")
    return path


def state_path(task_id: str) -> Path:
    STATE.mkdir(parents=True, exist_ok=True)
    return STATE / f"{task_id}.json"


def load_state(task_id: str) -> dict:
    try:
        return json.loads(state_path(task_id).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


# ------------------------------------------------------------------ settings baseline

def volume_settings() -> dict:
    out = R.osascript("get volume settings", timeout=6).stdout
    vol = re.search(r"output volume:(\d+|missing value)", out)
    muted = re.search(r"output muted:(true|false)", out)
    return {"volume": int(vol.group(1)) if vol and vol.group(1).isdigit() else None,
            "muted": bool(muted and muted.group(1) == "true")}


def set_volume(level: int, muted: bool = False) -> None:
    suffix = " with output muted" if muted else " without output muted"
    R.osascript(f"set volume output volume {int(level)}{suffix}", timeout=6, check=True)


SETTINGS = [  # (domain, key, global) the benchmark may change; restored to the recorded baseline after each task
    ("com.apple.dock", "autohide", False),
    ("-g", "com.apple.swipescrolldirection", True),
    ("com.apple.menuextra.clock", "ShowSeconds", False),
]


def record_baseline() -> dict:
    if BASELINE.exists():
        return json.loads(BASELINE.read_text(encoding="utf-8"))
    base = {"settings": {f"{d}|{k}": R.defaults_read(d, k, global_domain=g) for d, k, g in SETTINGS},
            "volume": volume_settings()}
    BASELINE.write_text(json.dumps(base), encoding="utf-8")
    return base


def restore_baseline() -> list[str]:
    base = record_baseline()
    changed = []
    if R.appearance_dark_mode():
        R.reset_light_appearance()
        changed.append("dark mode")
    restart_dock = False
    for domain, key, glob_ in SETTINGS:
        want = base["settings"].get(f"{domain}|{key}")
        have = R.defaults_read(domain, key, global_domain=glob_)
        if have == want:
            continue
        if want is None:
            R.defaults_delete(domain, key, global_domain=glob_)
        else:
            R.defaults_write(domain, key, want, "-bool", global_domain=glob_)
        changed.append(key)
        restart_dock |= domain == "com.apple.dock"
    if restart_dock:
        subprocess.run(["killall", "Dock"], capture_output=True, check=False)
    if "ShowSeconds" in changed:
        subprocess.run(["killall", "ControlCenter"], capture_output=True, check=False)
    vol = base.get("volume") or {}
    if vol.get("volume") is not None and volume_settings() != vol:
        set_volume(vol["volume"], vol.get("muted", False))
        changed.append("volume")
    return changed


# ------------------------------------------------------------------ setup / goal operations

def safari_running() -> bool:
    return subprocess.run(["/usr/bin/pgrep", "-x", "Safari"], capture_output=True).returncode == 0


def safari_fresh(url: str) -> None:
    R.quit_app("Safari")
    for _ in range(10):  # a hung Safari ignores quit and keeps a stuck network process; never reuse it
        if not safari_running():
            break
        time.sleep(0.5)
    else:
        subprocess.run(["/usr/bin/pkill", "-9", "-x", "Safari"], capture_output=True)
        time.sleep(2.0)
    R.clear_window_restoration_state("Safari")
    shutil.rmtree(HOME / "Library/Saved Application State/com.apple.Safari.savedState", ignore_errors=True)
    (HOME / "Library/Safari/LastSession.plist").unlink(missing_ok=True)
    R.run(["/usr/bin/open", "-a", "Safari", url], timeout=8, check=True)
    time.sleep(3.0)


def seed_pdf(path: Path, text: str) -> None:
    body = f"BT /F1 18 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(body) + body + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))


def calendar_name() -> str:
    proc = R.osascript('tell application "Calendar" to get name of first calendar whose writable is true',
                       timeout=R.CALENDAR_SETUP_TIMEOUT)
    return proc.stdout.strip() or "Home"


def calendar_delete_containing(text: str) -> None:
    R.osascript(f'''
tell application "Calendar"
 repeat with c in calendars
  try
   set m to (every event of c whose summary contains {R.quote_script(text)})
   repeat with e in m
    delete e
   end repeat
  end try
 end repeat
end tell''', timeout=R.CALENDAR_SETUP_TIMEOUT)


def calendar_add(title: str, start: datetime, minutes: int = 60) -> None:
    cal = calendar_name()
    R.osascript(f'''
tell application "Calendar"
 tell calendar {R.quote_script(cal)}
  set d to current date
  set year of d to {start.year}
  set day of d to 1
  set month of d to {start.month}
  set day of d to {start.day}
  set hours of d to {start.hour}
  set minutes of d to {start.minute}
  set seconds of d to 0
  make new event with properties {{summary:{R.quote_script(title)}, start date:d, end date:d + {minutes * 60}}}
 end tell
end tell''', timeout=R.CALENDAR_SETUP_TIMEOUT, check=True)


def reminders_delete_containing(text: str) -> None:
    R.reminders_osascript(f'''
tell application "Reminders"
 repeat with l in lists
  tell l
   repeat 30 times
    set m to (reminders whose name contains {R.quote_script(text)})
    if (count of m) is 0 then exit repeat
    delete item 1 of m
   end repeat
  end tell
 end repeat
end tell''', timeout=20, check=True)


def reminder_default_create(name: str) -> None:
    R.reminders_osascript('tell application "Reminders" to tell default list to make new reminder with properties '
                          f'{{name:{R.quote_script(name)}}}', timeout=10, check=True)


def clock_alarm_delete_at(hour: int, minute: int) -> None:
    path = R.mobiletimer_db()
    if not path.exists():
        return
    conn = sqlite3.connect(str(path), timeout=2)
    conn.execute("DELETE FROM ZMTCDALARM WHERE ZHOUR = ? AND ZMINUTE = ?", (hour, minute))
    conn.commit()
    conn.close()


def run_op(op: dict, task_id: str) -> None:
    kind = op["op"]
    if kind == "quit":
        R.quit_app(op["app"])
    elif kind == "open_app":
        R.open_app(op["app"], float(op.get("wait", 1.5)))
    elif kind == "finder_home":
        R.finder_close_all_windows()
        R.run(["/usr/bin/open", str(HOME)], timeout=5)
        time.sleep(1.0)
    elif kind == "safari_fresh":
        safari_fresh(op["url"])
    elif kind == "safari_open":
        R.run(["/usr/bin/open", "-a", "Safari", op["url"]], timeout=8, check=True)
        time.sleep(float(op.get("wait", 4)))
    elif kind == "write_file":
        path = home(op["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(op.get("text", ""), encoding="utf-8")
    elif kind == "pdf":
        seed_pdf(home(op["path"]), op.get("text", "receipt"))
    elif kind == "png":
        path = home(op["path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        R.write_png(path, 320, 200)
    elif kind == "wav":
        R.write_wav_tone(home(op["path"]), seconds=float(op.get("seconds", 30)))
    elif kind == "rm":
        for rel in op["paths"]:
            for p in glob.glob(str(home(rel))):
                shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.unlink(p)
    elif kind == "mkdir":
        home(op["path"]).mkdir(parents=True, exist_ok=True)
    elif kind == "move":
        shutil.move(str(home(op["src"])), str(home(op["dst"])))
    elif kind == "zip":
        src = home(op["src"])
        with zipfile.ZipFile(home(op["dst"]), "w") as z:
            for p in sorted(src.rglob("*")):
                z.write(p, p.relative_to(src.parent))
    elif kind == "volume":
        set_volume(op["level"], op.get("muted", False))
    elif kind == "dark_mode":
        R.appearance_set_dark_mode(bool(op["on"]))
    elif kind == "defaults_write":
        R.defaults_write(op["domain"], op["key"], str(op["value"]), op.get("type", "-string"),
                         global_domain=op["domain"] == "-g")
        if op.get("restart"):
            subprocess.run(["killall", op["restart"]], capture_output=True, check=False)
    elif kind == "notes_delete_containing":
        R.notes_delete_containing(op["text"])
    elif kind == "note_create":
        R.note_create(op["name"], op["text"])
    elif kind == "reminders_delete_containing":
        reminders_delete_containing(op["text"])
    elif kind == "reminder_create":
        reminder_default_create(op["name"])
    elif kind == "reminder_complete":
        R.reminders_osascript(f'tell application "Reminders" to set completed of (every reminder whose name is '
                              f'{R.quote_script(op["name"])}) to true', timeout=10, check=True)
    elif kind == "calendar_delete_containing":
        calendar_delete_containing(op["text"])
    elif kind == "calendar_add":
        start = relative_date(op["when"]).replace(hour=int(op["hour"]), minute=int(op.get("minute", 0)))
        calendar_add(op["title"], start, int(op.get("minutes", 60)))
    elif kind == "alarm_delete_at":
        clock_alarm_delete_at(int(op["hour"]), int(op["minute"]))
    elif kind == "stickies_remove":
        R.stickies_remove_text(op["text"])
    elif kind == "stickies_seed":
        R.stickies_seed_note(op["text"])
    elif kind == "screenshot":
        sh(f"screencapture -x {json.dumps(str(screenshot_dir() / 'Screenshot everyday-goal.png'))}")
    elif kind == "open_path":
        R.open_path(home(op["path"]), float(op.get("wait", 2)))
    elif kind == "open_with":
        R.run(["/usr/bin/open", "-a", op["app"], str(home(op["path"]))], timeout=8, check=True)
        time.sleep(float(op.get("wait", 3)))
    elif kind == "sleep":
        time.sleep(float(op.get("seconds", 1)))
    elif kind == "shell":
        proc = sh(op["cmd"])
        if proc.returncode and not op.get("ok_fail"):
            raise RuntimeError(f"shell failed: {op['cmd']}: {(proc.stderr or proc.stdout)[:200]}")
    else:
        raise ValueError(f"unknown op {kind!r}")


def relative_date(when: str) -> datetime:
    today = datetime.now()
    if when == "today":
        return today
    if when == "tomorrow":
        return today + timedelta(days=1)
    days = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    if when in days:  # the next such day, strictly after today
        delta = (days.index(when) - today.weekday()) % 7 or 7
        return today + timedelta(days=delta)
    raise ValueError(f"unknown relative date {when!r}")


def screenshot_dir() -> Path:
    loc = R.defaults_read("com.apple.screencapture", "location")
    return Path(os.path.expanduser(loc)) if loc else HOME / "Desktop"


def prepare(task: dict) -> dict:
    changed = restore_baseline()
    for app in APPS:
        R.quit_app(app)
    for op in task.get("setup", []):
        run_op(op, task["id"])
    state_path(task["id"]).write_text(json.dumps({"setup_ts": time.time(), "baseline_changed": changed}), encoding="utf-8")
    start = task.get("start", {"op": "finder_home"})
    run_op(start, task["id"])
    return {"ok": True, "message": "prepared", "restored": changed}


# ------------------------------------------------------------------ checks

def safari_visits(since: float) -> list[tuple[str, str]]:
    conn = sqlite3.connect(f"file:{HOME}/Library/Safari/History.db?mode=ro", uri=True, timeout=3)
    rows = conn.execute("select i.url, coalesce(v.title, '') from history_visits v join history_items i "
                        "on i.id = v.history_item where v.visit_time >= ? order by v.visit_time",
                        (since - CORE_DATA_EPOCH,)).fetchall()
    conn.close()
    return [(str(u), str(t)) for u, t in rows]


def has_text(want: str, text: str) -> bool:
    """Spoken text matches written text: case, punctuation and spacing are ignored ("hello world" ~ "Hello, World!")."""
    norm = lambda s: " ".join(re.findall(r"[^\W_]+", s.lower()))
    return f" {norm(want)} " in f" {norm(text)} "


def url_matches(spec: dict, url: str, title: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    if host.startswith("consent.") or not url.startswith("http"):
        return False  # a consent interstitial carries the wanted URL in its query but shows nothing of it
    text = (unquote_plus(url) + " " + (title if spec.get("use_title", True) else "")).strip()
    if spec.get("not_search") and any(h in host for h in SEARCH_HOSTS):
        return False
    if spec.get("hosts") and not any(h in host for h in spec["hosts"]):
        return False
    if any(not re.search(rx, text, re.I) for rx in spec.get("all", [])):
        return False
    if spec.get("any") and not any(re.search(rx, text, re.I) for rx in spec["any"]):
        return False
    return True


def axdump(app: str) -> dict:
    try:
        return R.axdump(app)
    except Exception:
        return {}


def ax_texts(page: dict) -> list[str]:
    out = [str(page.get("title", ""))]
    for e in page.get("elements", []):
        for k in ("text", "value", "visible_text"):
            if e.get(k):
                out.append(str(e[k]))
    return out


def file_candidates(rels: list[str]) -> list[Path]:
    out = []
    for rel in rels:
        out += [Path(p) for p in glob.glob(str(home(rel)))]
    return out


def ci_glob(rel: str) -> str:
    """A case-insensitive glob for a home-relative path."""
    return "".join(f"[{c.lower()}{c.upper()}]" if c.isalpha() else c for c in rel)


def check_one(spec: dict, task_id: str, answer: str) -> tuple[bool, str]:
    kind = spec["type"]
    st = load_state(task_id)
    since = float(st.get("setup_ts", 0))
    if kind == "all":
        results = [check_one(s, task_id, answer) for s in spec["checks"]]
        return all(r[0] for r in results), "; ".join(r[1] for r in results)
    if kind == "any":
        results = [check_one(s, task_id, answer) for s in spec["checks"]]
        return any(r[0] for r in results), " | ".join(r[1] for r in results)
    if kind == "safari_url":
        deadline = time.time() + 30  # Safari writes a visit when the load finishes, which lags on a busy VM
        while True:
            visits = safari_visits(since)
            hits = [u for u, t in visits if url_matches(spec, u, t)]
            if hits or time.time() > deadline:
                break
            time.sleep(2)
        return bool(hits), (f"matched {hits[-1][:120]}" if hits else
                            f"no visited url matched ({len(visits)} visits: {[u[:80] for u, _ in visits[-4:]]})")
    if kind == "dark_mode":
        value, actual = R.dark_mode_evidence_after_change(3.0)
        return value == "Dark" and actual is True, f"AppleInterfaceStyle={value} dark={actual}"
    if kind == "defaults":
        value = R.defaults_read(spec["domain"], spec["key"], global_domain=spec["domain"] == "-g")
        if "equals" in spec:
            return value == str(spec["equals"]), f"{spec['key']}={value}"
        try:
            num = float(value)
        except (TypeError, ValueError):
            return False, f"{spec['key']}={value}"
        return float(spec.get("min", -1e18)) <= num <= float(spec.get("max", 1e18)), f"{spec['key']}={num}"
    if kind == "volume":
        vol = volume_settings()
        if spec.get("muted"):
            return vol["muted"] or vol["volume"] == 0, f"volume={vol}"
        ok = not vol["muted"] and spec["min"] <= (vol["volume"] or 0) <= spec["max"]
        return ok, f"volume={vol}"
    if kind == "file":
        found = []
        for rel in spec.get("exists", []):
            found += [p for p in glob.glob(str(HOME) + "/" + ci_glob(rel))]
        if spec.get("exists") and not found:
            return False, f"missing {spec['exists']}"
        for rel in spec.get("absent", []):
            if glob.glob(str(HOME) + "/" + ci_glob(rel)):
                return False, f"still present {rel}"
        if spec.get("is_dir") and not any(os.path.isdir(p) for p in found):
            return False, "not a directory"
        if spec.get("contains"):
            texts = []
            for p in found:
                if os.path.isfile(p):
                    raw = R.rtf_file_plaintext(Path(p)) if p.lower().endswith(".rtf") else Path(p).read_text(errors="replace")
                    texts.append(raw)
            if not any(has_text(spec["contains"], t) for t in texts):
                return False, f"text not found in {found}"
        return True, f"ok {found[:3]}"
    if kind == "zip":
        paths = glob.glob(str(HOME) + "/" + ci_glob(spec["path"]))
        for p in paths:
            try:
                names = [n for n in zipfile.ZipFile(p).namelist() if not n.endswith("/") and "__MACOSX" not in n]
            except zipfile.BadZipFile:
                continue
            if len(names) >= int(spec.get("min_members", 1)):
                return True, f"{p}: {len(names)} members"
        return False, f"no zip at {spec['path']} ({paths})"
    if kind == "new_files":
        dirs = [screenshot_dir()] if spec.get("screenshot_dir") else [home(d) for d in spec["dirs"]]
        hits = [p for d in dirs for p in d.glob(spec.get("glob", "*")) if p.stat().st_mtime >= since]
        return bool(hits), f"new files: {[h.name for h in hits][:3]}"
    if kind == "reminder":
        script = f'''tell application "Reminders"
 set out to ""
 repeat with r in (every reminder whose name contains {R.quote_script(spec["name_contains"])})
  set out to out & (name of r) & "|" & (completed of r) & linefeed
 end repeat
 return out
end tell'''
        rows = [line.split("|") for line in R.reminders_osascript(script, timeout=15).stdout.strip().splitlines() if "|" in line]
        want = str(spec.get("completed", False)).lower()
        ok = any(c.strip() == want for _, c in rows)
        return ok, f"reminders: {rows[:4]}"
    if kind == "note_contains":
        texts = R.note_plaintexts_all() if hasattr(R, "note_plaintexts_all") else []
        hits = [t for t in texts if has_text(spec["text"], t)]
        return bool(hits), f"{len(hits)} note(s) contain the text"
    if kind == "calendar_event":
        day = relative_date(spec["when"])
        script = f'''tell application "Calendar"
 set out to ""
 repeat with c in calendars
  try
   repeat with e in (every event of c whose summary contains {R.quote_script(spec["title_contains"])})
    set d to start date of e
    set out to out & (summary of e) & "|" & (year of d) & "-" & ((month of d) as integer) & "-" & (day of d) & "|" & (hours of d) & ":" & (minutes of d) & linefeed
   end repeat
  end try
 end repeat
 return out
end tell'''
        rows = [line.split("|") for line in R.osascript(script, timeout=25).stdout.strip().splitlines() if line.count("|") == 2]
        want_day = f"{day.year}-{day.month}-{day.day}"
        want_time = f"{int(spec['hour'])}:{int(spec.get('minute', 0))}"
        ok = any(d == want_day and t == want_time for _, d, t in rows)
        return ok, f"events: {rows[:4]} want {want_day} {want_time}"
    if kind == "clock_alarm":
        conn = sqlite3.connect(f"file:{R.mobiletimer_db()}?mode=ro", uri=True, timeout=2)
        rows = conn.execute("select ZHOUR, ZMINUTE, ZENABLED, ZLASTMODIFIEDDATE from ZMTCDALARM").fetchall()
        conn.close()
        hits = [r for r in rows if r[0] == spec["hour"] and r[1] == spec.get("minute", 0) and r[2]]
        return bool(hits), f"enabled alarms at {spec['hour']}:{spec.get('minute', 0):02d}: {len(hits)}"
    if kind == "clock_timer":
        conn = sqlite3.connect(f"file:{R.mobiletimer_db()}?mode=ro", uri=True, timeout=2)
        rows = conn.execute("select ZSTATE, ZDURATION, ZLASTMODIFIEDDATE, ZTITLE from ZMTCDTIMER").fetchall()
        conn.close()
        lo, hi = spec["seconds"]
        # MobileTimer states: 1 stopped, 2 paused, 3 running; the duration is the requested length
        hits = [r for r in rows if r[1] is not None and lo <= float(r[1]) <= hi and r[0] == 3]
        return bool(hits), f"timers (state, duration, modified, title): {rows[:4]}"
    if kind == "stickies_contains":
        hits = [p for p, text in R.stickies_plaintext_files() if has_text(spec["text"], text)]
        return bool(hits), f"{len(hits)} sticky note(s) contain the text"
    if kind == "ax_text":
        page = axdump(spec["app"])
        texts = ax_texts(page) if not spec.get("title_only") else [str(page.get("title", ""))]
        hit = next((t for t in texts if re.search(spec["regex"], t, re.I)), None)
        return hit is not None, (f"matched {hit[:80]!r}" if hit else f"no match; title={page.get('title')!r}")
    if kind == "app_not_running":
        running = R.app_running(spec["app"])
        return not running, f"{spec['app']} running={running}"
    if kind == "frontmost":
        proc = R.osascript('tell application "System Events" to get name of first process whose frontmost is true', timeout=6)
        name = proc.stdout.strip()
        return bool(re.search(spec["regex"], name, re.I)), f"frontmost={name}"
    if kind == "file_open_by":
        path = home(spec["path"])
        proc = sh(f"lsof -Fc -- {json.dumps(str(path))}")
        procs = [line[1:] for line in proc.stdout.splitlines() if line.startswith("c")]
        return bool(procs), f"open by {procs}"
    if kind == "answer_contains":
        norm = answer.lower()
        return any(s.lower() in norm for s in spec["any"]), f"answer={answer[:80]!r}"
    raise ValueError(f"unknown check type {kind!r}")


def check(task: dict, answer: str) -> dict:
    ok, message = check_one(task["check"], task["id"], answer)
    return {"ok": True, "passed": ok, "message": message}


def cleanup(task: dict) -> dict:
    for op in task.get("cleanup", []):
        try:
            run_op(op, task["id"])
        except Exception as exc:  # cleanup is best effort; the next prepare restores the baseline again
            print(f"cleanup op failed: {exc}", file=sys.stderr)
    changed = restore_baseline()
    return {"ok": True, "message": "cleaned", "restored": changed}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["prepare", "check", "goal", "cleanup", "baseline"])
    parser.add_argument("task_id", nargs="?", default="")
    parser.add_argument("--answer", default="")
    args = parser.parse_args()
    try:
        if args.operation == "baseline":
            out = {"ok": True, "baseline": record_baseline()}
        else:
            task = tasks()[args.task_id]
            if args.operation == "prepare":
                out = prepare(task)
            elif args.operation == "check":
                out = check(task, args.answer)
            elif args.operation == "goal":
                for op in task.get("goal", []):
                    run_op(op, task["id"])
                out = {"ok": True, "message": "goal ops done"}
            else:
                out = cleanup(task)
    except Exception as exc:
        out = {"ok": False, "passed": False, "message": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
