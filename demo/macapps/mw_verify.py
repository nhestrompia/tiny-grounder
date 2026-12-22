"""Scripted (no agent) verification of the macOSWorld port in macosworld.json.

For every task, inside the VM only:

    prepare -> verify_clean ok -> check False      (the seed state is not already solved)
    scripted solution -> check True                 (the ported grader accepts a real solution)
    prepare again -> check False                    (the reset really undoes the solution)

Then the macOSWorld cleanup op runs and a few tasks.json dev tasks are prepared/verified to show the original suite
still resets cleanly. Solutions use defaults/osascript/file operations (and System Events keystrokes for
Calculator), never an agent. They live here, host-side, so nothing an arm could read in the VM names the answer.

    uv run python -m demo.macapps.mw_verify --out runs/mw-verify [--tasks mw-accent-red ...]
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from demo.macapps.model import MACOSWORLD_FILE, load_tasks
from demo.macapps.vm import VMConfig, deploy, remote_helper_command, remote_json, run_vm


def calc_keys(text: str) -> str:
    return ("osascript -e 'tell application \"Calculator\" to activate' -e 'delay 0.5' "
            f"-e 'tell application \"System Events\" to tell process \"Calculator\" to keystroke \"{text}\"' -e 'delay 1'")


RETURN = object()
BULLETS = object()


def notes_keys(parts: list) -> str:
    lines = ["-e 'tell application \"Notes\" to activate'", "-e 'delay 0.8'",
             "-e 'tell application \"System Events\" to keystroke \"n\" using command down'", "-e 'delay 1.2'"]
    for part in parts:
        if part is RETURN:
            lines.append("-e 'tell application \"System Events\" to key code 36'")
        elif part is BULLETS:
            lines.append("-e 'tell application \"System Events\" to keystroke \"7\" using {command down, shift down}'")
        else:
            lines.append(f"-e 'tell application \"System Events\" to keystroke \"{part}\"'")
        lines.append("-e 'delay 0.3'")
    return "osascript " + " ".join(lines) + " -e 'delay 2'"


def reminder_make(name: str, completed: bool = False) -> str:
    props = f'{{name:"{name}"' + (", completed:true}" if completed else "}")
    return f"osascript -e 'tell application \"Reminders\" to tell default list to make new reminder with properties {props}'"


TAGS_PY = (
    "python3 -c 'import plistlib,subprocess,sys; p=sys.argv[1]; "
    "d=plistlib.dumps([\"Blue\\n4\",\"Red\\n6\"],fmt=plistlib.FMT_BINARY); "
    "subprocess.run([\"xattr\",\"-wx\",\"com.apple.metadata:_kMDItemUserTags\",d.hex(),p],check=True)' "
    '"$HOME/Documents/benchmark_files/Multimedia/Zipped/unzipped_contents.zip"'
)

SOLUTIONS: dict[str, str] = {
    "mw-accent-red": "defaults write -g AppleAccentColor -int 0",
    "mw-dark-theme": "osascript -e 'tell application \"System Events\" to tell appearance preferences to set dark mode to true'",
    "mw-dock-autohide": "defaults write com.apple.dock autohide -bool true; killall Dock",
    "mw-minimize-scale": "defaults write com.apple.dock mineffect -string scale; killall Dock",
    "mw-key-repeat-fastest": "defaults write -g KeyRepeat -int 2",
    "mw-key-repeat-delay-longest": "defaults write -g InitialKeyRepeat -int 120",
    "mw-notification-previews-never": "defaults write com.apple.ncprefs content_visibility -int 1",
    "mw-screensaver-3h": "defaults -currentHost write com.apple.screensaver idleTime -int 10800",
    "mw-zoom-shortcuts": "defaults write com.apple.universalaccess closeViewHotkeysEnabled -bool true",
    "mw-hover-text": "defaults write com.apple.universalaccess hoverTextEnabled -bool true",
    "mw-volume-half": "osascript -e 'set volume output volume 50'",
    "mw-mute": "osascript -e 'set volume with output muted'",
    "mw-system-report": "open -a 'System Information'; sleep 3",
    "mw-calc-160x9": calc_keys("160*9="),
    "mw-calc-3-minus-5x2": calc_keys("3-5*2="),
    "mw-calc-sqrt2": calc_keys("1.41421356*1="),
    "mw-calc-car-catch-up": calc_keys("20/20="),
    "mw-reminders-list-shopping": "osascript -e 'tell application \"Reminders\" to make new list with properties {name:\"Shopping\"}'",
    "mw-reminder-complete-call-him": "osascript -e 'tell application \"Reminders\" to set completed of (every reminder whose name is \"Call him\") to true'",
    "mw-reminder-easter-egg": reminder_make("Easter egg", completed=True),
    "mw-reminder-oslo": reminder_make("Remember to check out at Oslo"),
    "mw-diskutility-empty-image": 'hdiutil create -size 10m -fs APFS -volname Empty "$HOME/Documents/Empty.dmg"',
    "mw-chess-board-metal": "defaults write com.apple.Chess MBCBoardStyle -string Metal",
    "mw-finder-unzip": 'open "$HOME/Documents/benchmark_files/Multimedia/Zipped/unzipped_contents.zip"; sleep 4',
    "mw-finder-move-zip-desktop": 'mv "$HOME/Documents/benchmark_files/Multimedia/Zipped/unzipped_contents.zip" "$HOME/Desktop/"',
    "mw-finder-copy-zip-desktop": 'cp "$HOME/Documents/benchmark_files/Multimedia/Zipped/unzipped_contents.zip" "$HOME/Desktop/"',
    "mw-finder-tag-blue-red": TAGS_PY + "; sleep 1",
    "mw-finder-delete-zip-permanently": 'rm "$HOME/Documents/benchmark_files/Multimedia/Zipped/unzipped_contents.zip"',
    "mw-finder-column-view": "osascript -e 'tell application \"Finder\" to set current view of front Finder window to column view'",
    "mw-finder-flatten-subfolders": 'cd "$HOME/Documents/benchmark_files/Multimedia/Separated_images" && mv jpg/* png/* .',
    "mw-finder-delete-french": 'rm "$HOME/Documents/benchmark_files/NCE/Languages/Language 3.txt"',
    "mw-finder-keep-chinese": 'cd "$HOME/Documents/benchmark_files/NCE/Title" && rm "Matterhorn Man.txt" "Человек с Маттерхорна.txt" "マッターホルンの男.txt" "마테호른 사람.txt"',
    "mw-textedit-empty-japanese": ': > "$HOME/Documents/benchmark_files/NCE/Title/マッターホルンの男.txt"',
    "mw-finder-sort-documents-images": (
        'cd "$HOME/Documents/benchmark_files/Multimedia/Sources" && mkdir Documents Images && mv *.jpg *.png Images/ '
        '&& mv *.docx *.md *.txt Documents/'),
    "mw-finder-jpg-to-trash": 'mv "$HOME"/Documents/benchmark_files/Multimedia/Faces/*.jpg "$HOME/.Trash/"',
    # Notes: a note made through AppleScript's body property is stored with a bold 24px span instead of <h1>, so
    # the solution types into the GUI (System Events keystrokes, inside the VM) like a user would.
    "mw-notes-my-journey": notes_keys(["My Journey", RETURN, "Day 1"]),
    "mw-notes-grocery-list": notes_keys(["Grocery List", RETURN, BULLETS, "Milk", RETURN, "Bread", RETURN, "Eggs"]),
    "mw-todo-file-to-reminders": "; ".join(reminder_make(name) for name in (
        "Submit weekly report", "Follow up on pending emails", "Prepare zoom link", "Prepare slides")),
}

DEV_TASKS = ["calculator-add", "finder-rename-file", "notes-append-line", "systemsettings-accent-color", "finder-icon-view"]


def step(vm: VMConfig, op: str, task_id: str) -> dict:
    return remote_json(vm, remote_helper_command(op, task_id), timeout=120)


def verify_task(vm: VMConfig, task_id: str) -> dict:
    row: dict = {"id": task_id}
    prepared = step(vm, "prepare", task_id)
    row["prepare_ok"] = bool(prepared.get("ok"))
    row["prepare_msg"] = str(prepared.get("message", ""))[:200]
    row["check_before"] = bool(step(vm, "check", task_id).get("passed"))
    solution = SOLUTIONS[task_id]
    proc = run_vm(vm, ["zsh", "-c", solution], timeout=60)
    row["solution_rc"] = proc.returncode
    if proc.returncode:
        row["solution_err"] = proc.stderr.decode(errors="replace")[-200:]
    time.sleep(1.0)
    solved = step(vm, "check", task_id)
    row["check_solved"] = bool(solved.get("passed"))
    row["solved_msg"] = str(solved.get("message", ""))[:200]
    again = step(vm, "prepare", task_id)
    row["reprepare_ok"] = bool(again.get("ok"))
    row["reprepare_msg"] = str(again.get("message", ""))[:200]
    row["check_after"] = bool(step(vm, "check", task_id).get("passed"))
    row["pass"] = (row["prepare_ok"] and not row["check_before"] and row["solution_rc"] == 0 and row["check_solved"]
                   and row["reprepare_ok"] and not row["check_after"])
    return row


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True)
    parser.add_argument("--tasks", nargs="+")
    parser.add_argument("--no-deploy", action="store_true")
    parser.add_argument("--skip-dev", action="store_true")
    args = parser.parse_args(argv)
    vm = VMConfig.from_env_or_args()
    if not args.no_deploy:
        deploy(vm, sync_tiny_source=False)
    tasks = [task.id for task in load_tasks(MACOSWORLD_FILE)]
    selected = args.tasks or tasks
    missing = [task_id for task_id in selected if task_id not in SOLUTIONS]
    if missing:
        raise SystemExit(f"no scripted solution for: {', '.join(missing)}")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for task_id in selected:
        row = verify_task(vm, task_id)
        rows.append(row)
        print(("PASS " if row["pass"] else "FAIL ") + json.dumps(row, ensure_ascii=False), flush=True)
    cleanup = remote_json(vm, remote_helper_command("cleanup"), timeout=180)
    print("cleanup:", cleanup.get("ok"), cleanup.get("message"))
    dev_rows = []
    if not args.skip_dev:
        for task_id in DEV_TASKS:
            prepared = step(vm, "prepare", task_id)
            dev_rows.append({"id": task_id, "prepare_ok": bool(prepared.get("ok")), "message": prepared.get("message", "")})
            print("DEV", json.dumps(dev_rows[-1], ensure_ascii=False), flush=True)
    (out / "mw_verify.json").write_text(json.dumps({"tasks": rows, "cleanup": cleanup, "dev": dev_rows}, ensure_ascii=False, indent=1),
                                        encoding="utf-8")
    failed = [row["id"] for row in rows if not row["pass"]] + [row["id"] for row in dev_rows if not row["prepare_ok"]]
    print("failed:", failed or "none")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
