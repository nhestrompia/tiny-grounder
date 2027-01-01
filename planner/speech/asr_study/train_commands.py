"""Training sentences for the TinyASR fine-tune pilot (never used for testing).

Template sentences over app, setting, file and site vocabulary. They share vocabulary with real use
(app names are a closed set, and learning them is the point of the fine-tune), but no sentence equals a
test sentence: ``build_sets.py --split train`` asserts that. Phrasing patterns differ from the test
lists on purpose ("could you pull up X", "X please", "jump into X").
"""
from __future__ import annotations

import random

APPS = ["Finder", "Notes", "Safari", "Mail", "Calendar", "Messages", "Music", "Photos", "Maps", "Preview",
        "TextEdit", "Numbers", "Pages", "Keynote", "Reminders", "Terminal", "Contacts", "App Store",
        "System Settings", "Activity Monitor", "Calculator", "Spotify", "Slack", "Discord", "Zoom", "Firefox",
        "Google Chrome", "Visual Studio Code", "Xcode", "Microsoft Word", "Microsoft Excel", "Microsoft Outlook",
        "PowerPoint", "Microsoft Teams", "Notion", "Obsidian", "Figma", "FaceTime", "Podcasts", "Books",
        "Weather", "Clock", "Shortcuts", "Disk Utility", "Font Book", "QuickTime Player", "Photo Booth",
        "Voice Memos", "Keychain Access", "Console", "Freeform", "Stocks", "Home", "News", "iTerm", "Brave"]
SETTINGS = ["Wi-Fi", "Bluetooth", "Battery", "Displays", "Sound", "Focus", "Do Not Disturb", "Night Shift",
            "Trackpad", "Keyboard", "Mouse", "Wallpaper", "Notifications", "AirDrop", "VPN", "Network",
            "Privacy and Security", "Software Update", "Accessibility", "Screen Time", "Desktop and Dock",
            "Spotlight", "Siri", "Passwords", "Printers", "Users and Groups", "Lock Screen", "Appearance"]
SITES = [("youtube.com", "youtube dot com"), ("wikipedia.org", "wikipedia dot org"), ("github.com", "github dot com"),
         ("reddit.com", "reddit dot com"), ("amazon.com", "amazon dot com"), ("gmail.com", "gmail dot com"),
         ("netflix.com", "netflix dot com"), ("linkedin.com", "linkedin dot com"), ("apple.com", "apple dot com"),
         ("bbc.co.uk", "bbc dot co dot uk"), ("espn.com", "espn dot com"), ("imdb.com", "imdb dot com")]
FILE_WORDS = ["hosting", "invoice", "budget", "report", "notes", "meeting", "expenses", "travel", "receipt",
              "photo", "contract", "lease", "tax", "resume", "proposal", "slides", "draft", "final", "summary",
              "agenda", "schedule", "roster", "statement", "quote", "plan", "backup", "screenshot", "playlist",
              "recipe", "itinerary", "insurance", "warranty", "payslip", "timesheet", "letter", "memo"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
EXTS = [("pdf", "P D F"), ("docx", "docx"), ("xlsx", "X L S X"), ("txt", "T X T"), ("png", "P N G"),
        ("jpg", "J P G"), ("zip", "zip"), ("key", "key"), ("csv", "C S V"), ("pages", "pages")]
NUM_WORDS = {2: "two", 3: "three", 4: "four", 6: "six", 8: "eight", 9: "nine", 11: "eleven", 15: "fifteen",
             16: "sixteen", 25: "twenty five", 30: "thirty", 50: "fifty", 60: "sixty", 75: "seventy five"}

APP_T = ["Could you pull up {a}", "{a} please", "Jump into {a}", "I need {a} open", "Bring {a} to the front",
         "Get out of {a}", "Shut down {a} for me", "Can you launch {a} again", "Put {a} in full screen",
         "Show all windows of {a}"]
SET_T = ["Go into the {s} settings", "Toggle {s}", "Disable {s} for now", "Where are my {s} options",
         "Open {s} in System Settings", "Please switch {s} back on"]
FILE_T = ["Pull up {f}", "Throw {f} in the trash", "Where did I save {f}", "Send {f} to Sam",
          "Make a copy of {f}", "Show {f} in Finder", "Open the file named {f}"]
SITE_T = ["Take me to {w}", "Load {w} in a new tab", "Visit {w}", "Browse to {w}"]
NUM_T = ["Scroll to row {n}", "Wait {n} seconds then continue", "Pick option {n}", "Set the timer to {n} minutes",
         "Skip ahead {n} pages", "Make it {n} pixels wider", "Remind me about this in {n} minutes"]
STOPS = ["Stop right there", "Okay stop now", "Please stop", "Stop stop", "Hang on, cancel", "Cancel everything",
         "Never mind that", "Forget it", "Abort the task", "Pause for a moment", "Wait, hold on", "Quit it",
         "Halt", "That's it, stop", "No, cancel please", "Stop doing that"]
MISC = ["Undo that please", "Redo the last step", "Copy that text", "Paste here", "Select the whole line",
        "Make the heading bigger", "Italicize that word", "Close this window", "Open a new tab",
        "Go back one page", "Scroll up a bit", "Zoom out please", "Search my files for passport",
        "Empty the trash", "Lock the screen", "Turn the volume up", "Turn the volume down", "Mute everything",
        "Play some music", "Pause the music", "Next track please", "Previous track", "Read me the first result",
        "What time is it in Tokyo", "Show my downloads", "Open the newest download", "Show hidden files"]


def _fname(r: random.Random) -> tuple[str, str]:
    words = r.sample(FILE_WORDS, r.choice([2, 2, 3]))
    if r.random() < 0.35:
        words.insert(r.randrange(len(words) + 1), r.choice(MONTHS))
    ext, ext_say = r.choice(EXTS)
    base = " ".join(words)
    return f"{base}.{ext}", f"{base} dot {ext_say}"


def train_rows(seed: int = 5, n_app: int = 110, n_set: int = 50, n_file: int = 90, n_site: int = 24,
               n_num: int = 40) -> list[dict]:
    r = random.Random(seed)
    rows: list[dict] = []

    def add(text: str, critical: list[str], cat: str, say: str = "", ctx: list[str] | None = None, stop: bool = False):
        rows.append({"id": f"x{len(rows) + 1:04d}", "text": text, "say": say, "critical": critical, "category": cat,
                     "stop": stop, "ctx": ctx or [], "set": "train"})

    for _ in range(n_app):
        a = r.choice(APPS)
        add(r.choice(APP_T).format(a=a), [a.lower()], "app", ctx=[a])
    for _ in range(n_set):
        s = r.choice(SETTINGS)
        add(r.choice(SET_T).format(s=s), [s.lower()], "setting", ctx=[s])
    for _ in range(n_file):
        f, fs = _fname(r)
        t = r.choice(FILE_T)
        add(t.format(f=f), [f], "file", say=t.format(f=fs), ctx=[f])
    for _ in range(n_site):
        w, ws = r.choice(SITES)
        t = r.choice(SITE_T)
        add(t.format(w=w), [w], "web", say=t.format(w=ws))
    for _ in range(n_num):
        n = r.choice(list(NUM_WORDS))
        t = r.choice(NUM_T)
        add(t.format(n=n), [str(n)], "number", say=t.format(n=NUM_WORDS[n]))
    for s in STOPS:
        add(s, [], "stop", stop=True)
    for m in MISC:
        add(m, [], "misc")
    seen, out = set(), []
    for row in rows:
        if row["text"].lower() not in seen:
            seen.add(row["text"].lower())
            out.append(row)
    return out


if __name__ == "__main__":
    import json

    for row in train_rows():
        print(json.dumps(row))
