"""Generate demo/macapps/macosworld.json from a macOSWorld checkout plus our VM reset/seed data.

    python demo/macapps/mw_generate.py <macOSWorld>/tasks demo/macapps/macosworld.json

Goal text and the score-100 grading command are copied from macOSWorld's task JSON; everything else (reset,
seed files, app to open, deviations) is defined here. Re-run demo/macapps/mw_verify.py after any change.
"""
import json
import sys
from pathlib import Path

MW = Path(sys.argv[1])
OUT = Path(sys.argv[2])

EN = ("Modern alpinists try to climb mountains by a route which will give them good sport, and the more difficult "
      "it is, the more highly it is regarded. In the pioneering days, however, this was not the case at all.\n")
ZH = "现代登山运动员总喜欢沿着艰难的路线攀登，以获得最大的乐趣，路线越难，就越受推崇。然而，在登山运动的开拓时期，情况完全不是这样。\n"
JA = "現代の登山家は、手応えのあるルートで山に登ろうとし、そのルートが難しければ難しいほど高く評価される。しかし開拓時代には、まったくそうではなかった。\n"
RU = ("Современные альпинисты стараются подниматься в горы по маршрутам, которые доставят им настоящее удовольствие, "
      "и чем сложнее маршрут, тем выше он ценится. Однако в первые годы альпинизма всё было совсем не так.\n")
KO = "현대의 등반가들은 좋은 재미를 줄 수 있는 경로로 산을 오르려 하며, 경로가 어려울수록 더 높이 평가받는다. 그러나 개척 시대에는 전혀 그렇지 않았다.\n"
FR = ("Les alpinistes modernes essaient de gravir les montagnes par un itinéraire qui leur offrira du bon sport, et "
      "plus il est difficile, plus il est estimé. Aux temps des pionniers, cependant, ce n'était pas du tout le cas.\n")

BF = "Documents/benchmark_files"
RESET_BF = 'rm -rf "$HOME/Documents/benchmark_files"'
RESET_DESKTOP_ZIP = 'rm -f "$HOME/Desktop/unzipped_contents.zip" "$HOME/.Trash/unzipped_contents.zip"'
QUIT_SETTINGS = "killall 'System Settings' 2>/dev/null; true"

SETTINGS = {"app": "System Settings"}


def zipped_seed():
    return [{"path": f"{BF}/Multimedia/Zipped/unzipped_contents.zip", "kind": "zip", "members": {
        "unzipped_contents/Matterhorn Man.txt": EN,
        "unzipped_contents/马特霍恩山区人.txt": ZH,
    }}]


def title_seed():
    return [
        {"path": f"{BF}/NCE/Title/Matterhorn Man.txt", "text": EN},
        {"path": f"{BF}/NCE/Title/Человек с Маттерхорна.txt", "text": RU},
        {"path": f"{BF}/NCE/Title/マッターホルンの男.txt", "text": JA},
        {"path": f"{BF}/NCE/Title/马特霍恩山区人.txt", "text": ZH},
        {"path": f"{BF}/NCE/Title/마테호른 사람.txt", "text": KO},
    ]


def faces_seed():
    # Four small JPEGs (256x256) and one larger PNG (512x512): satisfies both "jpg to trash" and "below 400x400".
    seeds = [{"path": f"{BF}/Multimedia/Faces/00000{i}.jpg", "kind": "jpg", "size": [256, 256], "color": [40 * i, 90, 160]}
             for i in range(4)]
    seeds.append({"path": f"{BF}/Multimedia/Faces/000004.png", "kind": "png", "size": [512, 512], "color": [200, 120, 60]})
    return seeds


def separated_seed():
    return [
        {"path": f"{BF}/Multimedia/Separated_images/jpg/000001.jpg", "kind": "jpg", "size": [300, 200], "color": [10, 80, 150]},
        {"path": f"{BF}/Multimedia/Separated_images/jpg/000002.jpg", "kind": "jpg", "size": [320, 240], "color": [60, 30, 150]},
        {"path": f"{BF}/Multimedia/Separated_images/png/000003.png", "kind": "png", "size": [300, 200], "color": [150, 80, 10]},
        {"path": f"{BF}/Multimedia/Separated_images/png/000004.png", "kind": "png", "size": [320, 240], "color": [150, 30, 60]},
    ]


def sources_seed():
    seeds = [{"path": f"{BF}/Multimedia/Sources/{i:06d}.jpg", "kind": "jpg", "size": [200, 160], "color": [20 * i, 100, 140]}
             for i in range(6)]
    seeds += [{"path": f"{BF}/Multimedia/Sources/{i:06d}.png", "kind": "png", "size": [200, 160], "color": [120, 15 * i, 60]}
              for i in range(6, 16)]
    seeds += [
        {"path": f"{BF}/Multimedia/Sources/Matterhorn Man.docx", "kind": "docx", "text": "Matterhorn Man\n" + EN},
        {"path": f"{BF}/Multimedia/Sources/Matterhorn Man.md", "text": "# Matterhorn Man\n\n" + EN},
        {"path": f"{BF}/Multimedia/Sources/Matterhorn Man.txt", "text": "Matterhorn Man\n\n" + EN},
    ]
    return seeds


def calc(category, uuid, **extra):
    return dict(category=category, uuid=uuid, app="Calculator", toolkit="Cocoa/SwiftUI", pattern="button grid and live display",
                quit_apps=["Calculator"],
                prepare_shell=["defaults delete com.apple.calculator LastResultValue 2>/dev/null; "
                               "defaults delete com.apple.calculator RestoreInputValue 2>/dev/null; "
                               "defaults delete com.apple.calculator RestoreResultValue 2>/dev/null; true"],
                open={"app": "Calculator"},
                reset="Calculator quit; LastResultValue/RestoreInputValue/RestoreResultValue deleted so the display starts at 0; Calculator reopened.",
                **extra)


def settings(category, uuid, prepare_shell, reset, pattern, **extra):
    extra.setdefault("quit_apps", ["System Settings"])
    return dict(category=category, uuid=uuid, app="System Settings", toolkit="SwiftUI (System Settings)", pattern=pattern,
                prepare_shell=prepare_shell, open=SETTINGS, reset=reset, **extra)


def finder(category, uuid, folder, seeds, pattern, reset_extra=(), **extra):
    return dict(category=category, uuid=uuid, app="Finder", toolkit="Cocoa/AppKit", pattern=pattern,
                prepare_shell=[RESET_BF, RESET_DESKTOP_ZIP, *reset_extra], seed_files=seeds,
                open={"path": f"{BF}/{folder}"},
                reset=f"~/Documents/benchmark_files recreated from invented seed files; Finder window opened on {folder}.",
                **extra)


def reminders(category, uuid, ops, reset, pattern="list editing with inline new-item rows", **extra):
    return dict(category=category, uuid=uuid, app="Reminders", toolkit="SwiftUI/AppKit", pattern=pattern,
                prepare_ops=ops, open={"app": "Reminders"}, reset=reset, grade_delay_seconds=2, **extra)


def notes(category, uuid, fragments, **extra):
    return dict(category=category, uuid=uuid, app="Notes", toolkit="Cocoa/AppKit", pattern="rich-text note editing",
                prepare_ops=[{"op": "notes_delete_containing", "text": f} for f in fragments],
                prepare_shell=["defaults write com.apple.Notes windowStateArchive -dict-add currentNoteContainerViewMode 0"],
                open={"app": "Notes"}, grade_delay_seconds=2,
                reset=("Notes quit; notes containing " + ", ".join(repr(f) for f in fragments)
                       + " deleted (and purged from Recently Deleted); list view mode set to 0 as in macOSWorld's pre_command; Notes reopened."),
                **extra)


TASKS = [
    # ---------------- sys_and_interface ----------------
    ("mw-accent-red", settings("sys_and_interface", "23c1acf7-94fd-cdd0-b10e-abc5fce48237",
        ["defaults delete -g AppleAccentColor 2>/dev/null; true"],
        "AppleAccentColor deleted (macOS default multicolor), matching macOSWorld's default snapshot.", "appearance color swatches")),
    ("mw-dark-theme", settings("sys_and_interface", "ce71ae98-6947-6c18-87ac-cdecb1750e5a",
        [], "Light appearance (every prepare resets it).", "appearance mode selector")),
    ("mw-dock-autohide", settings("sys_and_interface", "4fe32b2b-7f05-cbc6-47e5-b8a1bbad5bc2",
        ["defaults delete com.apple.dock autohide 2>/dev/null; killall Dock; sleep 1; true"],
        "macOSWorld pre_command: dock autohide deleted, Dock restarted.", "toggle in a settings pane")),
    ("mw-minimize-scale", settings("sys_and_interface", "694e8aa5-9106-dc74-86c1-2dd71435c093",
        ["defaults delete com.apple.dock mineffect 2>/dev/null; killall Dock; sleep 1; true"],
        "macOSWorld pre_command: dock mineffect deleted (genie), Dock restarted.", "pop-up menu in a settings pane")),
    ("mw-key-repeat-fastest", settings("sys_and_interface", "94cab5ba-eb70-f363-fe46-7289274309cb",
        ["defaults delete -g KeyRepeat 2>/dev/null; true"],
        "macOSWorld pre_command: KeyRepeat deleted.", "slider in a settings pane")),
    ("mw-key-repeat-delay-longest", settings("sys_and_interface", "957ae859-e96e-74b5-3754-2efd2bcdf027",
        ["defaults write -g InitialKeyRepeat -int 25"],
        "InitialKeyRepeat seeded to 25 (a short delay), not deleted.", "slider in a settings pane")),
    ("mw-notification-previews-never", settings("sys_and_interface", "17fed363-d017-b26c-22f2-ec1865306075",
        ["defaults write com.apple.ncprefs content_visibility -int 2"],
        "macOSWorld pre_command: ncprefs content_visibility = 2.", "pop-up menu in a settings pane")),
    ("mw-screensaver-3h", settings("sys_and_interface", "2624f017-eaaa-7cab-0ba4-4fed26f2c812",
        ["defaults -currentHost write com.apple.screensaver idleTime -int 0"],
        "macOSWorld pre_command: currentHost screensaver idleTime = 0.", "pop-up menu in a settings pane")),
    ("mw-zoom-shortcuts", settings("sys_and_interface", "c92420a8-812d-fee1-db6b-c4d21d5af7f7",
        ["defaults delete com.apple.universalaccess closeViewHotkeysEnabled 2>/dev/null; true"],
        "macOSWorld pre_command: universalaccess closeViewHotkeysEnabled deleted.", "toggle in an accessibility pane")),
    ("mw-hover-text", settings("sys_and_interface", "ac8d6f81-091e-49cf-b476-9de549dbb770",
        ["defaults delete com.apple.universalaccess hoverTextEnabled 2>/dev/null; true"],
        "macOSWorld pre_command: universalaccess hoverTextEnabled deleted.", "toggle in an accessibility pane")),
    ("mw-volume-half", settings("sys_and_interface", "2c70d1c2-8430-d2e0-e802-e32443cc6022",
        ["osascript -e 'set volume output volume 71 without output muted'"],
        "macOSWorld pre_command: output volume 71 (also unmuted).", "volume slider (menu bar or Sound pane)")),
    ("mw-mute", settings("sys_and_interface", "a3373cf7-70ed-c145-3981-6ef84395530e",
        ["osascript -e 'set volume output volume 71 without output muted'"],
        "macOSWorld pre_command: output volume 71 (also unmuted).", "volume control (menu bar or Sound pane)")),
    ("mw-system-report", settings("sys_and_interface", "1d90419a-1022-93ea-d9bf-a6bab0c94eee",
        [], "System Settings and System Information quit, System Settings reopened.", "navigation to a launched utility",
        quit_apps=["System Settings", "System Information"])),
    # ---------------- sys_apps ----------------
    ("mw-calc-160x9", calc("sys_apps", "259bcb80-aa2b-8291-1d11-6ff4ae36f8cb")),
    ("mw-calc-3-minus-5x2", calc("sys_apps", "dbfb0512-cb02-984b-4d25-610b4f8f995a")),
    ("mw-calc-sqrt2", calc("sys_apps", "595554cf-4f75-611c-4cdc-68cd9c8ba973")),
    ("mw-calc-car-catch-up", calc("sys_apps", "12fea1c8-55ec-f895-a1a4-89b79ec7b838")),
    ("mw-reminders-list-shopping", reminders("sys_apps", "4a89fe83-8a93-ecd4-7841-c0bb470571c2",
        [{"op": "reminder_list_delete", "name": "Shopping"}], "Reminders list 'Shopping' deleted; Reminders reopened.",
        pattern="sidebar list creation")),
    ("mw-reminder-complete-call-him", reminders("sys_apps", "2f72dba5-c364-d21b-7040-684f4d6d40b7",
        [{"op": "reminder_delete", "name": "Call him"}, {"op": "reminder_create_default", "name": "Call him"}],
        "Every reminder named 'Call him' deleted, then one incomplete 'Call him' created in the default list (recreates the macOSWorld snapshot item).",
        pattern="row checkbox in a list")),
    ("mw-reminder-easter-egg", reminders("sys_apps", "a204124e-c06a-08b1-13fa-5e61f689180c",
        [{"op": "reminder_delete", "name": "Easter egg"}], "Every reminder named 'Easter egg' deleted.")),
    ("mw-reminder-oslo", reminders("sys_apps", "b431b94b-193c-0478-1e26-709f7d3aa453",
        [{"op": "reminder_delete", "name": "Remember to check out at Oslo"}],
        "Every reminder named 'Remember to check out at Oslo' deleted.")),
    ("mw-diskutility-empty-image", dict(category="sys_apps", uuid="6a3522ba-299b-4ee0-be1d-fa17e6ead0f9", app="Disk Utility",
        toolkit="Cocoa/AppKit", pattern="menu command, save sheet with name field", quit_apps=["Disk Utility"],
        prepare_shell=["hdiutil info | awk '/\\/Volumes\\/Empty/ {print $1}' | while read dev; do hdiutil detach \"$dev\" -force >/dev/null; done; "
                       "rm -f \"$HOME/Documents/Empty.dmg\""],
        open={"app": "Disk Utility"},
        reset="Any mounted 'Empty' image detached and ~/Documents/Empty.dmg removed; Disk Utility reopened.")),
    ("mw-chess-board-metal", dict(category="sys_apps", uuid="d516fdbf-5bb8-955c-3e94-a13efa1b11e5", app="Chess",
        toolkit="Cocoa/AppKit", pattern="app settings window pop-up", quit_apps=["Chess"],
        prepare_shell=["defaults delete com.apple.Chess MBCBoardStyle 2>/dev/null; true"],
        open={"app": "Chess", "wait": 2.0},
        reset="Chess quit; MBCBoardStyle deleted (default board); Chess reopened (macOSWorld pre_command: open -a Chess).")),
    # ---------------- file_management ----------------
    ("mw-finder-unzip", finder("file_management", "6fec56ac-f003-a621-332b-e08f50d600c3", "Multimedia/Zipped", zipped_seed(),
        "file open from a Finder window", quit_apps=["Archive Utility"])),
    ("mw-finder-move-zip-desktop", finder("file_management", "b54a5de1-587e-4a8e-a787-ffa939cdf04a", "Multimedia/Zipped", zipped_seed(),
        "drag/drop or cut-paste between locations")),
    ("mw-finder-copy-zip-desktop", finder("file_management", "f6a38c91-f207-dc9f-429d-21e290ad6b7b", "Multimedia/Zipped", zipped_seed(),
        "copy-paste between locations")),
    ("mw-finder-tag-blue-red", finder("file_management", "356ebc2d-27a6-8b64-0239-124ef2d6f71c", "Multimedia/Zipped", zipped_seed(),
        "context menu tags")),
    ("mw-finder-delete-zip-permanently", finder("file_management", "4c97119f-df06-35cf-1957-4285e7d1e405", "Multimedia/Zipped", zipped_seed(),
        "delete immediately / empty trash confirmation")),
    ("mw-finder-column-view", finder("file_management", "a68cd48b-e4ac-8d65-9327-c21b72d21eca", "Multimedia/Separated_images", separated_seed(),
        "toolbar view switcher")),
    ("mw-finder-flatten-subfolders", finder("file_management", "35098129-c9eb-6f96-b23d-385dd6108d3e", "Multimedia/Separated_images", separated_seed(),
        "multi-select and move between folders")),
    ("mw-finder-delete-french", finder("file_management", "1020ae86-b207-a232-f7ad-7ca3d487bcda", "NCE/Languages", [
        {"path": f"{BF}/NCE/Languages/Language 1.txt", "text": EN},
        {"path": f"{BF}/NCE/Languages/Language 2.txt", "text": ZH},
        {"path": f"{BF}/NCE/Languages/Language 3.txt", "text": FR},
        {"path": f"{BF}/NCE/Languages/Language 4.txt", "text": RU},
        {"path": f"{BF}/NCE/Languages/Language 5.txt", "text": JA}], "inspect file contents then delete")),
    ("mw-finder-keep-chinese", finder("file_management", "90828d3f-242d-c1c8-37f4-fb6dd2e96540", "NCE/Title", title_seed(),
        "multi-select delete")),
    ("mw-textedit-empty-japanese", finder("file_management", "d7a1cc10-8380-20f4-7e09-f15d75b9bc9c", "NCE/Title", title_seed(),
        "open file in an editor, select all, delete, save", quit_apps=["TextEdit"])),
    ("mw-finder-sort-documents-images", finder("file_management", "c4ee6a68-4523-5d02-dbae-2b898b35f741", "Multimedia/Sources", sources_seed(),
        "new folder, rename, multi-select move")),
    ("mw-finder-jpg-to-trash", finder("file_management", "456eefda-4701-e7aa-a447-590bf762bf21", "Multimedia/Faces", faces_seed(),
        "multi-select move to trash")),
    # ---------------- productivity / multi_apps ----------------
    ("mw-notes-my-journey", notes("productivity", "12c3de99-51a3-371b-7a00-47887565bfd0", ["My Journey"])),
    ("mw-notes-grocery-list", notes("productivity", "d4826b7e-3a4f-8338-9985-f9964517488a", ["Grocery List"])),
    ("mw-todo-file-to-reminders", reminders("multi_apps", "48a16605-74e7-c9d8-01d7-3001bc0b0c1d",
        [{"op": "reminder_delete", "name": n} for n in ("Submit weekly report", "Follow up on pending emails", "Prepare zoom link", "Prepare slides")],
        "The four TODO reminders deleted everywhere; ~/Desktop/TODO.txt written as macOSWorld's pre_command does under zsh (echo expands \\n); Reminders reopened.",
        pattern="read a text file, then create several list items",
        prepare_shell=["printf ' - Submit weekly report\\n - Follow up on pending emails\\n - Prepare zoom link\\n - Prepare slides\\n' > \"$HOME/Desktop/TODO.txt\""])),
]

DEVIATIONS = {
    "mw-key-repeat-delay-longest": "Setup deviation: macOSWorld deletes InitialKeyRepeat, but on this macOS version the pane then already shows the Long end while the grader still needs an explicit 120, so a correct agent that sees nothing to change fails. We seed 25 instead so the task needs a real change; the grader is unchanged.",
    "mw-dark-theme": "",
    "mw-calc-3-minus-5x2": "Grading deviation: macOSWorld's grep -q \"-7.000000\" treats the pattern as an option and can never pass; ported as grep -q -e \"-7.000000\" (same criterion).",
    "mw-reminder-complete-call-him": "macOSWorld's snapshot already contains a reminder 'Call him'; we create it in the default list.",
    "mw-system-report": "macOSWorld starts with System Settings quit; we reopen it so the benchmark's 'app already open' prompt holds.",
    "mw-chess-board-metal": "",
    "mw-todo-file-to-reminders": "Reminders is opened at start (macOSWorld opens nothing).",
    "mw-textedit-empty-japanese": "",
}
COMMON_DEV = {
    "System Settings": "macOSWorld quits System Settings first and opens nothing; we reopen it at its default page so the benchmark's 'app already open' prompt holds (no pane is preselected).",
    "Calculator": "macOSWorld does not open Calculator; we open it with a cleared display.",
    "Notes": "macOSWorld deletes every note and quits Notes; we delete only notes containing the graded title (other suites' notes survive) and open Notes.",
    "Finder": "Seed files are invented stand-ins for macOSWorld's benchmark_files AMI folder (same folder and file names; text is a short multilingual passage, images are generated).",
}

OVERRIDE_GRADE = {
    # macOSWorld's command is `grep -q "-7.000000"`: grep parses the pattern as an option, prints usage and the
    # command can never pass. Same check with the pattern passed through -e.
    "mw-calc-3-minus-5x2": "defaults read com.apple.calculator LastResultValue 2>/dev/null | awk '{printf \"%.6f\\n\", $1}' 2>/dev/null | grep -q -e \"-7.000000\" && echo \"True\" || echo \"False\"",
}

# Verified candidates left out of the 30-task cap or because the grader is invalid on Tahoe; see MACOSWORLD.md.
DROPPED = {"mw-notification-previews-never", "mw-screensaver-3h", "mw-key-repeat-fastest", "mw-calc-sqrt2",
           "mw-reminder-oslo", "mw-finder-copy-zip-desktop", "mw-finder-keep-chinese", "mw-finder-jpg-to-trash"}
TASKS = [(tid, spec) for tid, spec in TASKS if tid not in DROPPED]

out_tasks = []
for n, (tid, spec) in enumerate(TASKS, 1):
    src = json.loads((MW / spec["category"] / f"{spec['uuid']}.json").read_text(encoding="utf-8"))
    goal = src["task"]["en"].strip()
    goal = goal.replace("/Users/ec2-user", "~").replace("ec2-user", "testtt")
    grade = src["grading_command"][0]
    assert grade[1] == 100, tid
    grade_shell = grade[0].strip().replace("/Users/ec2-user", "$HOME")
    deviation = " ".join(x for x in (COMMON_DEV.get(spec["app"], ""), DEVIATIONS.get(tid, "")) if x)
    task = {
        "n": n, "id": tid, "app": spec["app"], "goal": goal, "split": "mw-test", "held_out": True,
        "checker": "shell_grade", "timeout_seconds": 300, "max_calls": 50, "available": True,
        "source": f"macOSWorld {spec['category']}/{spec['uuid']}",
        "toolkit": spec["toolkit"], "pattern": spec["pattern"],
        "grade_shell": OVERRIDE_GRADE.get(tid, grade_shell),
        "grade_ported_from": "macOSWorld grading_command[0] (score 100); ec2-user home path -> $HOME",
    }
    for key in ("quit_apps", "prepare_ops", "prepare_shell", "seed_files", "open", "grade_delay_seconds"):
        if spec.get(key):
            task[key] = spec[key]
    task["reset"] = spec["reset"]
    if deviation:
        task["deviations"] = deviation
    out_tasks.append(task)

data = {
    "schema": 1,
    "suite": "macosworld",
    "split": "mw-test",
    "id_prefix": "mw-",
    "scratch_root": "bench-scratch/macapps",
    "source_repo": "macOSWorld (English task.en, grading_command[0]); see MACOSWORLD.md",
    "baseline": [
        {"domain": "-g", "key": "AppleAccentColor", "type": "-int", "value": "5"},
        {"domain": "-g", "key": "InitialKeyRepeat", "type": "-int", "value": "30"},
        {"domain": "com.apple.dock", "key": "autohide", "absent": True, "restart": "Dock"},
        {"domain": "com.apple.dock", "key": "mineffect", "absent": True, "restart": "Dock"},
        {"domain": "com.apple.universalaccess", "key": "closeViewHotkeysEnabled", "type": "-int", "value": "0"},
        {"domain": "com.apple.universalaccess", "key": "hoverTextEnabled", "absent": True},
        {"domain": "com.apple.Chess", "key": "MBCBoardStyle", "absent": True},
        # Changing a window's view also changes Finder's global preferred style; macOS default is icon view.
        {"domain": "com.apple.finder", "key": "FXPreferredViewStyle", "type": "-string", "value": "icnv", "restart": "Finder"},
        {"volume": 100, "muted": False},
    ],
    "cleanup_ops": [
        *[{"op": "reminder_delete", "name": n} for n in ("Call him", "Easter egg",
            "Submit weekly report", "Follow up on pending emails", "Prepare zoom link", "Prepare slides")],
        {"op": "reminder_list_delete", "name": "Shopping"},
        {"op": "notes_delete_containing", "text": "My Journey"},
        {"op": "notes_delete_containing", "text": "Grocery List"},
    ],
    "cleanup_shell": [
        RESET_BF, RESET_DESKTOP_ZIP, 'rm -f "$HOME/Desktop/TODO.txt"',
        "hdiutil info | awk '/\\/Volumes\\/Empty/ {print $1}' | while read dev; do hdiutil detach \"$dev\" -force >/dev/null; done; rm -f \"$HOME/Documents/Empty.dmg\"",
        "killall 'System Information' 'Archive Utility' 2>/dev/null; true",
    ],
    "tasks": out_tasks,
}
OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
print(len(out_tasks), "tasks")
