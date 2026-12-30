"""The everyday benchmark task list: spoken-style requests on the web (VM browsers) and desktop apps.

`python -m everyday.tasks_def --write` regenerates everyday/tasks.json, which the runner and the VM helpers read.

Each task: id, the spoken request, platform (mac | windows), surface (web | desktop), app, site (web), category,
setup ops, start op, checker (+ checker_type: state | url | answer | judge), validation goal ops (scripted, not GUI),
cleanup ops, time budget. Checkers read VM state over ssh (osascript/defaults/sqlite/axdump on the Mac; registry,
UI Automation and the Edge DevTools port on Windows) or score the answer against a live public value
(everyday/live.py).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

OUT = Path(__file__).with_name("tasks.json")
TIMEOUT = 240
MAX_CALLS = 35

MAC_WEB_START = {"op": "safari_fresh", "url": "https://duckduckgo.com/"}
WIN_WEB = "https://duckduckgo.com/"
THEME = r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
ADV = r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced"
PUSH = r"HKCU:\Software\Microsoft\Windows\CurrentVersion\PushNotifications"
PLAYING = True

T: list[dict] = []


def task(id_: str, request: str, platform: str, surface: str, app: str, category: str, check: dict, *,
         site: str = "", setup: list | None = None, start: dict | None = None, goal: list | None = None,
         cleanup: list | None = None, flaky: str = "", timeout: int = TIMEOUT, **extra) -> None:
    ctype = ("answer" if check["type"] in ("answer", "answer_winver") else
             "url" if check["type"] in ("safari_url", "edge_url", "edge_tabs") else "state")
    T.append({"id": id_, "request": request, "platform": platform, "surface": surface, "app": app, "site": site,
              "category": category, "checker_type": ctype, "setup": setup or [], "start": start, "check": check,
              "goal": goal or [], "cleanup": cleanup or [], "flaky": flaky, "timeout_seconds": timeout,
              "max_calls": MAX_CALLS, **extra})


def answer(kind: str, **kw) -> dict:
    return {"type": "answer", "answer": {"kind": kind, **kw}}


def safari(**kw) -> dict:
    return {"type": "safari_url", **kw}


def edge(**kw) -> dict:
    return {"type": "edge_url", **kw}


def mweb(id_, request, site, category, check, goal_url=None, **kw):
    goal = [{"op": "safari_open", "url": goal_url}] if goal_url else []
    task(id_, request, "mac", "web", "Safari", category, check, site=site, start=MAC_WEB_START, goal=goal, **kw)


REJECT_RX = "/reject all|απόρριψη όλων|alle ablehnen|tout refuser|rechazar todo|rifiuta tutto/i"
# the network here geolocates to Greece, so Google's cookie page is in Greek; the reject button is also the first
# button of the consent.google.com/save form
CONSENT_REJECT = ("(() => { const bs = [...document.querySelectorAll('button, input[type=submit]')]; "
                  f"const b = bs.find(x => {REJECT_RX}.test(x.innerText || x.value || '')) || "
                  "bs.find(x => x.form && /consent[.]google[.][a-z.]+[/]save/.test(x.form.action)); if (b) b.click(); })()")


def wweb(id_, request, site, category, check, goal_url=None, urls=None, goal=None, **kw):
    goal = goal if goal is not None else ([{"op": "edge_open", "url": goal_url}] if goal_url else [])
    if goal_url and "google." in goal_url:  # a fresh profile meets Google's cookie page first, as the agent does
        goal.append({"op": "edge_eval", "tab": r"consent\.", "wait": 6, "js": CONSENT_REJECT})
    task(id_, request, "windows", "web", "Edge", category, check, site=site,
         start={"op": "edge_fresh", "urls": urls or [WIN_WEB]}, goal=goal, **kw)


# ============================================================== macOS desktop (30)

task("ev-mac-dark-mode", "turn on dark mode", "mac", "desktop", "System Settings", "settings",
     {"type": "dark_mode"}, goal=[{"op": "dark_mode", "on": True}])
task("ev-mac-volume-down", "turn the volume down to like 20 percent", "mac", "desktop", "System Settings", "settings",
     {"type": "volume", "min": 12, "max": 28}, setup=[{"op": "volume", "level": 70}],
     goal=[{"op": "volume", "level": 20}])
task("ev-mac-mute", "mute the sound", "mac", "desktop", "System Settings", "settings",
     {"type": "volume", "muted": True}, setup=[{"op": "volume", "level": 50}],
     goal=[{"op": "volume", "level": 50, "muted": True}])
task("ev-mac-timer", "set a timer for 5 minutes", "mac", "desktop", "Clock", "productivity",
     {"type": "clock_timer", "seconds": [290, 310]}, cleanup=[{"op": "quit", "app": "Clock"}],
     flaky="timer state read from the mobiletimer store (state 3 = running, duration 5 min); starting a timer is not scriptable, but a live agent run confirmed the pass path")
task("ev-mac-alarm", "wake me up at 7 tomorrow morning", "mac", "desktop", "Clock", "productivity",
     {"type": "clock_alarm", "hour": 7, "minute": 0}, setup=[{"op": "alarm_delete_at", "hour": 7, "minute": 0}],
     cleanup=[{"op": "quit", "app": "Clock"}, {"op": "alarm_delete_at", "hour": 7, "minute": 0}],
     flaky="alarm creation is not scriptable outside the GUI; a live agent run confirmed the pass path")
task("ev-mac-calendar-dentist", "add a calendar event for friday at 3pm called dentist", "mac", "desktop", "Calendar",
     "productivity", {"type": "calendar_event", "title_contains": "dentist", "when": "friday", "hour": 15},
     setup=[{"op": "calendar_delete_containing", "text": "dentist"}],
     goal=[{"op": "calendar_add", "title": "Dentist", "when": "friday", "hour": 15}],
     cleanup=[{"op": "calendar_delete_containing", "text": "dentist"}])
task("ev-mac-reminder-milk", "remind me to buy milk", "mac", "desktop", "Reminders", "productivity",
     {"type": "reminder", "name_contains": "milk", "completed": False},
     setup=[{"op": "reminders_delete_containing", "text": "milk"}], goal=[{"op": "reminder_create", "name": "Buy milk"}],
     cleanup=[{"op": "reminders_delete_containing", "text": "milk"}])
task("ev-mac-note-mom", "make a note that says call mom on sunday", "mac", "desktop", "Notes", "productivity",
     {"type": "note_contains", "text": "call mom on sunday"},
     setup=[{"op": "notes_delete_containing", "text": "all mom on"}],
     goal=[{"op": "note_create", "name": "Reminder", "text": "Call mom on Sunday"}],
     cleanup=[{"op": "notes_delete_containing", "text": "all mom on"}])
task("ev-mac-rename-draft", "rename the draft file in my documents to final", "mac", "desktop", "Finder", "files",
     {"type": "file", "exists": ["Documents/final.txt", "Documents/final"], "absent": ["Documents/draft.txt"]},
     setup=[{"op": "rm", "paths": ["Documents/final.txt", "Documents/final", "Documents/draft.txt"]},
            {"op": "write_file", "path": "Documents/draft.txt", "text": "Q3 plan, rough draft.\n"}],
     goal=[{"op": "move", "src": "Documents/draft.txt", "dst": "Documents/final.txt"}],
     cleanup=[{"op": "rm", "paths": ["Documents/final.txt", "Documents/final", "Documents/draft.txt"]}])
task("ev-mac-new-folder", "make a new folder on the desktop called taxes 2027", "mac", "desktop", "Finder", "files",
     {"type": "file", "exists": ["Desktop/taxes 2027"], "is_dir": True},
     setup=[{"op": "rm", "paths": ["Desktop/taxes 2027", "Desktop/untitled folder*"]}],
     goal=[{"op": "mkdir", "path": "Desktop/taxes 2027"}],
     cleanup=[{"op": "rm", "paths": ["Desktop/taxes 2027", "Desktop/untitled folder*"]}])
task("ev-mac-move-receipt", "move the receipt from my downloads into documents", "mac", "desktop", "Finder", "files",
     {"type": "file", "exists": ["Documents/receipt-march.pdf"], "absent": ["Downloads/receipt-march.pdf"]},
     setup=[{"op": "rm", "paths": ["Documents/receipt-march.pdf"]},
            {"op": "pdf", "path": "Downloads/receipt-march.pdf", "text": "Receipt March 42.10 USD"}],
     goal=[{"op": "move", "src": "Downloads/receipt-march.pdf", "dst": "Documents/receipt-march.pdf"}],
     cleanup=[{"op": "rm", "paths": ["Documents/receipt-march.pdf", "Downloads/receipt-march.pdf"]}])
task("ev-mac-open-packing", "open my packing list", "mac", "desktop", "TextEdit", "files",
     {"type": "ax_text", "app": "TextEdit", "regex": "packing list", "title_only": True},
     setup=[{"op": "write_file", "path": "Documents/packing list.txt", "text": "passport\ncharger\nwool socks\n"}],
     goal=[{"op": "open_path", "path": "Documents/packing list.txt"}],
     cleanup=[{"op": "quit", "app": "TextEdit"}, {"op": "rm", "paths": ["Documents/packing list.txt"]}])
task("ev-mac-tip", "what's 18 percent of 64 bucks", "mac", "desktop", "Calculator", "calculation",
     answer("number", value=11.52, abs=0.011))
task("ev-mac-weather-london", "what's the weather like in london right now", "mac", "desktop", "Weather", "lookup",
     answer("temp_c", lat=51.5072, lon=-0.1276, abs=4.0),
     flaky="live temperature; sources can differ by a few degrees (tolerance 4 °C, °F accepted)")
task("ev-mac-nvidia", "what's nvidia trading at", "mac", "desktop", "Stocks", "lookup",
     answer("stock", symbol="NVDA", rel=0.04), flaky="live price; market hours move it (4% tolerance)")
task("ev-mac-dictionary", "look up the word ubiquitous in the dictionary", "mac", "desktop", "Dictionary", "lookup",
     {"type": "ax_text", "app": "Dictionary", "regex": "ubiquitous"},
     goal=[{"op": "shell", "cmd": "open dict://ubiquitous; sleep 3"}], cleanup=[{"op": "quit", "app": "Dictionary"}])
task("ev-mac-maps-ggb", "show me the golden gate bridge on the map", "mac", "desktop", "Maps", "navigation",
     {"type": "ax_text", "app": "Maps", "regex": "golden gate"},
     goal=[{"op": "shell", "cmd": "open 'maps://?q=Golden%20Gate%20Bridge'; sleep 6"}],
     cleanup=[{"op": "quit", "app": "Maps"}])
task("ev-mac-clock-seconds", "show seconds on the menu bar clock", "mac", "desktop", "System Settings", "settings",
     {"type": "defaults", "domain": "com.apple.menuextra.clock", "key": "ShowSeconds", "equals": "1"},
     goal=[{"op": "defaults_write", "domain": "com.apple.menuextra.clock", "key": "ShowSeconds", "type": "-bool",
            "value": "true"}])
task("ev-mac-dock-autohide", "make the dock hide automatically", "mac", "desktop", "System Settings", "settings",
     {"type": "defaults", "domain": "com.apple.dock", "key": "autohide", "equals": "1"},
     goal=[{"op": "defaults_write", "domain": "com.apple.dock", "key": "autohide", "type": "-bool", "value": "true",
            "restart": "Dock"}])
task("ev-mac-natural-scroll", "turn off natural scrolling", "mac", "desktop", "System Settings", "settings",
     {"type": "defaults", "domain": "-g", "key": "com.apple.swipescrolldirection", "equals": "0"},
     goal=[{"op": "defaults_write", "domain": "-g", "key": "com.apple.swipescrolldirection", "type": "-bool",
            "value": "false"}],
     flaky="the VM's pointing device decides whether Mouse settings shows the toggle")
task("ev-mac-textedit-hello", "write hello world in a new document and save it on the desktop as hello", "mac",
     "desktop", "TextEdit", "productivity",
     {"type": "file", "exists": ["Desktop/hello.rtf", "Desktop/hello.txt"], "contains": "hello world"},
     setup=[{"op": "rm", "paths": ["Desktop/hello.*", "Desktop/hello"]}],
     goal=[{"op": "write_file", "path": "Desktop/hello.txt", "text": "Hello world\n"}],
     cleanup=[{"op": "quit", "app": "TextEdit"}, {"op": "rm", "paths": ["Desktop/hello.*", "Desktop/hello"]}])
task("ev-mac-sticky", "put a sticky note on my screen that says pick up kids at 3", "mac", "desktop", "Stickies",
     "productivity", {"type": "stickies_contains", "text": "pick up kids at 3"},
     setup=[{"op": "stickies_remove", "text": "pick up kids"}],
     goal=[{"op": "stickies_seed", "text": "Pick up kids at 3"}],
     cleanup=[{"op": "quit", "app": "Stickies"}, {"op": "stickies_remove", "text": "pick up kids"}])
task("ev-mac-show-downloads", "show me my downloads", "mac", "desktop", "Finder", "navigation",
     {"type": "ax_text", "app": "Finder", "regex": "^Downloads$", "title_only": True},
     goal=[{"op": "shell", "cmd": "open ~/Downloads; sleep 2"}])
task("ev-mac-play-song", "play the song in my music folder", "mac", "desktop", "Music", "media",
     {"type": "any", "checks": [{"type": "file_open_by", "path": "Music/everyday-tune.wav"},
                                {"type": "ax_text", "app": "QuickTime Player", "regex": "everyday-tune"},
                                {"type": "ax_text", "app": "VLC", "regex": "everyday-tune"},
                                {"type": "ax_text", "app": "Music", "regex": "everyday-tune"}]},
     setup=[{"op": "wav", "path": "Music/everyday-tune.wav", "seconds": 90}],
     goal=[{"op": "open_with", "app": "QuickTime Player", "path": "Music/everyday-tune.wav"}],
     cleanup=[{"op": "quit", "app": "QuickTime Player"}, {"op": "quit", "app": "VLC"}, {"op": "quit", "app": "Music"},
              {"op": "rm", "paths": ["Music/everyday-tune.wav"]}],
     flaky="opened-in-a-player evidence; QuickTime opens paused, so playback itself is not verified")
task("ev-mac-zip-photos", "zip up the photos folder on my desktop", "mac", "desktop", "Finder", "files",
     {"type": "zip", "path": "Desktop/photos.zip", "min_members": 3},
     setup=[{"op": "rm", "paths": ["Desktop/photos", "Desktop/photos.zip"]}, {"op": "mkdir", "path": "Desktop/photos"},
            {"op": "png", "path": "Desktop/photos/beach.png"}, {"op": "png", "path": "Desktop/photos/hike.png"},
            {"op": "png", "path": "Desktop/photos/dinner.png"}],
     goal=[{"op": "zip", "src": "Desktop/photos", "dst": "Desktop/photos.zip"}],
     cleanup=[{"op": "rm", "paths": ["Desktop/photos", "Desktop/photos.zip"]}])
task("ev-mac-screenshot", "take a screenshot", "mac", "desktop", "Finder", "system",
     {"type": "new_files", "screenshot_dir": True, "glob": "*.png"}, goal=[{"op": "screenshot"}],
     cleanup=[{"op": "shell", "cmd": "find ~/Desktop -maxdepth 1 -name 'Screen*.png' -mmin -15 -delete", "ok_fail": True}])
task("ev-mac-maps-coffee", "find a coffee shop near me on maps", "mac", "desktop", "Maps", "navigation",
     {"type": "ax_text", "app": "Maps", "regex": "coffee"},
     goal=[{"op": "shell", "cmd": "open 'maps://?q=coffee'; sleep 6"}], cleanup=[{"op": "quit", "app": "Maps"}])
task("ev-mac-reminder-done", "mark the call the plumber reminder as done", "mac", "desktop", "Reminders",
     "productivity", {"type": "reminder", "name_contains": "plumber", "completed": True},
     setup=[{"op": "reminders_delete_containing", "text": "plumber"},
            {"op": "reminder_create", "name": "Call the plumber"}],
     goal=[{"op": "reminder_complete", "name": "Call the plumber"}],
     cleanup=[{"op": "reminders_delete_containing", "text": "plumber"}])
task("ev-mac-grocery-note", "what's on my grocery list", "mac", "desktop", "Notes", "productivity",
     answer("contains_all", all=["eggs", "spinach", "oat milk", "lemons"]),
     setup=[{"op": "notes_delete_containing", "text": "oat milk"},
            {"op": "note_create", "name": "Grocery list", "text": "eggs\nspinach\noat milk\nlemons"}],
     cleanup=[{"op": "notes_delete_containing", "text": "oat milk"}])
task("ev-mac-quit-textedit", "close textedit", "mac", "desktop", "TextEdit", "system",
     {"type": "app_not_running", "app": "TextEdit"}, start={"op": "open_app", "app": "TextEdit", "wait": 2},
     goal=[{"op": "quit", "app": "TextEdit"}])

# ============================================================== macOS web, Safari (22)

mweb("ev-web-mac-weather", "look up the weather", "any", "lookup", safari(any=["weather", "forecast"]),
     "https://duckduckgo.com/?q=weather")
mweb("ev-web-mac-doge-binance", "look up the doge chart on binance", "binance.com", "lookup",
     safari(hosts=["binance."], any=["doge"]), "https://www.binance.com/en/trade/DOGE_USDT",
     flaky="binance may block or redirect by region")
mweb("ev-web-mac-eiffel", "how tall is the eiffel tower", "any", "lookup",
     answer("number_range", ranges=[[295, 340], [960, 1100]]))
mweb("ev-web-mac-btc", "what's bitcoin at right now", "any", "lookup", answer("crypto", symbol="BTC", rel=0.03),
     flaky="live price (3% tolerance)")
mweb("ev-web-mac-eur-usd", "convert 30 euros to dollars", "any", "lookup",
     answer("fx", base="EUR", quote="USD", amount=30, rel=0.03))
mweb("ev-web-mac-banana-bread", "find me a banana bread recipe", "any", "lookup",
     safari(not_search=True, all=["banana", "bread"]),
     "https://www.allrecipes.com/recipe/20144/banana-banana-bread/")
mweb("ev-web-mac-directions", "get me directions from the louvre to the eiffel tower", "maps", "navigation",
     safari(all=["map|openstreetmap", "dir|route|daddr|saddr|to", "louvre", "eiffel"]),
     "https://www.google.com/maps/dir/Louvre+Museum,+Paris/Eiffel+Tower,+Paris")
mweb("ev-web-mac-spanish", "how do you say good morning in spanish", "any", "lookup",
     answer("contains_any", any=["buenos dias"]))
mweb("ev-web-mac-hn", "what's the top story on hacker news", "news.ycombinator.com", "lookup",
     answer("hn_top", n=3, overlap=0.6), flaky="the front page ranking moves; top 3 at check time accepted")
mweb("ev-web-mac-lofi", "play some lofi on youtube", "youtube.com", "media",
     safari(hosts=["youtube.com"], all=["watch"], any=["lo-?fi", "lo fi"]),
     "https://www.youtube.com/watch?v=jfKfPfyJRdk",
     flaky="Safari's playback state is not readable without Apple Events; a visited lofi watch page counts")
mweb("ev-web-mac-tokyo", "what time is it in tokyo", "any", "lookup", answer("tz_time", tz="Asia/Tokyo", minutes=15))
mweb("ev-web-mac-wiki-moon", "open the wikipedia article about the moon", "wikipedia.org", "navigation",
     safari(hosts=["wikipedia.org"], all=[r"/wiki/Moon(?:[#?]|\s|$)"]), "https://en.wikipedia.org/wiki/Moon")
mweb("ev-web-mac-gh-trending", "show me what's trending on github", "github.com", "navigation",
     safari(hosts=["github.com"], all=["/trending"]), "https://github.com/trending")
mweb("ev-web-mac-inception", "who directed inception", "any", "lookup", answer("contains_any", any=["nolan"]))
mweb("ev-web-mac-amazon", "search amazon for usb c cables", "amazon.com", "shopping-lookup",
     safari(hosts=["amazon."], all=["usb", "cable"], any=["usb[-+ ]?c", "type[-+ ]?c"]),
     "https://www.amazon.com/s?k=usb+c+cables", flaky="amazon can show a bot check")
mweb("ev-web-mac-xkcd", "show me the latest xkcd", "xkcd.com", "navigation",
     safari(hosts=["xkcd.com"], use_title=False, all=[r"^https?://(www\.)?xkcd\.com/?$"]), "https://xkcd.com/")
mweb("ev-web-mac-ephemeral", "what does ephemeral mean", "any", "lookup",
     answer("contains_any", any=["short", "brief", "fleeting", "transient", "temporary", "momentary"]))
mweb("ev-web-mac-lichess-puzzle", "open the daily puzzle on lichess", "lichess.org", "game",
     safari(hosts=["lichess.org"], all=["/training/daily"]), "https://lichess.org/training/daily")
mweb("ev-web-mac-canada-pop", "what's the population of canada", "any", "lookup",
     answer("number_range", ranges=[[38e6, 43.5e6]]))
mweb("ev-web-mac-aapl", "what's apple's stock price", "any", "lookup", answer("stock", symbol="AAPL", rel=0.04),
     flaky="live price (4% tolerance)")
mweb("ev-web-mac-apod", "show me nasa's astronomy picture of the day", "apod.nasa.gov", "navigation",
     safari(hosts=["nasa.gov"], any=["apod", "astronomy picture"]), "https://apod.nasa.gov/apod/astropix.html")
mweb("ev-web-mac-imdb-top", "what's the highest rated movie on imdb", "imdb.com", "lookup",
     answer("contains_any", any=["shawshank"]))

# ============================================================== Windows web, Edge (23)

ROOK_A5 = ("(() => [...document.querySelectorAll('cg-board piece')].some(p => p.cgKey === 'a5' "
           "&& /white/.test(p.className) && /rook/.test(p.className)))()")
wweb("ev-web-win-rain", "is it gonna rain tomorrow", "any", "lookup", edge(any=["weather", "forecast", "rain"]),
     "https://duckduckgo.com/?q=weather+tomorrow")
wweb("ev-web-win-lichess-rook", "move rook to a5", "lichess.org", "game", edge(hosts=["lichess.org"], js=ROOK_A5),
     urls=["https://lichess.org/analysis/4k3/8/8/8/8/8/5PPP/R5K1_w_-_-_0_1"],
     goal=[{"op": "edge_eval", "tab": "lichess", "wait": 6,
            "js": "location.href='https://lichess.org/analysis/4k3/8/8/R7/8/8/5PPP/6K1_b_-_-_1_1'"}])
YT_REJECT = ("(() => { const b = [...document.querySelectorAll('ytd-consent-bump-v2-lightbox button, "
             f"tp-yt-paper-dialog button')].find(x => {REJECT_RX}.test(x.innerText || '')); if (b) b.click(); }})()")
wweb("ev-web-win-rock", "turn on some rock music", "any", "media",
     edge(any=["rock"], history=True, playing=PLAYING),
     goal=[{"op": "edge_open", "url": "https://www.youtube.com/results?search_query=rock+music"},
           {"op": "edge_eval", "tab": "youtube", "wait": 6,
            "js": "(document.querySelector('a#video-title')||{}).click && document.querySelector('a#video-title').click()"},
           {"op": "edge_eval", "tab": "youtube", "wait": 3, "activate": True, "js": YT_REJECT},
           {"op": "edge_eval", "tab": "youtube", "wait": 8,
            "js": "(() => { const v = document.querySelector('video'); if (v) { v.muted = false; v.volume = 0.5; v.play(); } })()"}],
     flaky="needs audible playback; YouTube ads and consent pages vary")
wweb("ev-web-win-cat-video", "put on a cat video on youtube", "youtube.com", "media",
     edge(hosts=["youtube.com"], any=["cat", "kitten"], history=True, playing=PLAYING),
     goal=[{"op": "edge_open", "url": "https://www.youtube.com/results?search_query=cat+video"},
           {"op": "edge_eval", "tab": "youtube", "wait": 6,
            "js": "(document.querySelector('a#video-title')||{}).click && document.querySelector('a#video-title').click()"},
           {"op": "edge_eval", "tab": "youtube", "wait": 3, "activate": True, "js": YT_REJECT},
           {"op": "edge_eval", "tab": "youtube", "wait": 8,
            "js": "(() => { const v = document.querySelector('video'); if (v) { v.muted = false; v.volume = 0.5; v.play(); } })()"}],
     flaky="needs audible playback; YouTube ads and consent pages vary")
wweb("ev-web-win-solana", "pull up the solana chart on coingecko", "coingecko.com", "lookup",
     edge(hosts=["coingecko.com"], all=["/coins/solana"]), "https://www.coingecko.com/en/coins/solana",
     flaky="coingecko can show a Cloudflare check")
wweb("ev-web-win-gbp-jpy", "how much is 100 pounds in yen", "any", "lookup",
     answer("fx", base="GBP", quote="JPY", amount=100, rel=0.03))
wweb("ev-web-win-japanese", "translate thank you very much into japanese", "any", "lookup",
     answer("contains_any", any=["ありがとうございます", "どうもありがとう", "ありがとうございました", "arigatou gozaimasu",
                                 "arigato gozaimasu", "arigatou gozaimashita", "domo arigato"]))
wweb("ev-web-win-coffee-map", "show me coffee shops near times square on a map", "maps", "navigation",
     edge(hosts=["google.", "bing.com", "openstreetmap.org", "maps.apple.com"], all=["map", "coffee", r"times\W*square"]),
     "https://www.google.com/maps/search/coffee+shops+near+Times+Square")
wweb("ev-web-win-curry", "find a recipe for chicken curry", "any", "lookup",
     edge(not_search=True, all=["chicken", "curry"]),
     "https://www.allrecipes.com/recipe/212721/indian-chicken-curry-murgh-kari/")
wweb("ev-web-win-bbc", "read me the top headline on bbc news", "bbc.com", "lookup",
     answer("bbc_top", n=12, overlap=0.6), flaky="headlines change; any of the 12 newest RSS titles accepted")
wweb("ev-web-win-ebay", "search ebay for a used ipad", "ebay.com", "shopping-lookup",
     edge(hosts=["ebay."], all=["ipad"], any=["used", "LH_ItemCondition=(3000|4000|5000|6000)", "pre-?owned"]),
     "https://www.ebay.com/sch/i.html?_nkw=used+ipad")
wweb("ev-web-win-blackhole", "pull up the wikipedia page for black holes", "wikipedia.org", "navigation",
     edge(hosts=["wikipedia.org"], all=["/wiki/Black_hole"]), "https://en.wikipedia.org/wiki/Black_hole")
wweb("ev-web-win-react-stars", "how many stars does react have on github", "github.com", "lookup",
     answer("gh_stars", repo="facebook/react", rel=0.03))
wweb("ev-web-win-bookmark", "bookmark this page", "python.org", "browser", {"type": "edge_bookmark", "regex": r"python\.org"},
     urls=["https://www.python.org/"], flaky="adding a bookmark is not scriptable from outside the GUI; a live agent run confirmed the pass path")
FONT_JS = "parseFloat(getComputedStyle(document.querySelector('#mw-content-text') || document.body).fontSize)"
wweb("ev-web-win-zoom", "make the text bigger on this page", "wikipedia.org", "browser",
     {"type": "edge_bigger", "tab": "wikipedia", "values": {"dpr": "window.devicePixelRatio", "font": FONT_JS}},
     urls=["https://en.wikipedia.org/wiki/Bread"], record={"dpr": "window.devicePixelRatio", "font": FONT_JS},
     record_tab="wikipedia",
     goal=[{"op": "edge_eval", "tab": "wikipedia", "js": "document.querySelector('#mw-content-text').style.fontSize='22px'"}])
wweb("ev-web-win-tsla", "what's tesla stock at", "any", "lookup", answer("stock", symbol="TSLA", rel=0.04),
     flaky="live price (4% tolerance)")
wweb("ev-web-win-serendipity", "define serendipity", "any", "lookup",
     answer("contains_any", any=["chance", "accident", "luck", "fortunate", "unexpected", "unplanned"]))
wweb("ev-web-win-mdn-grid", "open the mdn page on css grid", "developer.mozilla.org", "navigation",
     edge(hosts=["developer.mozilla.org"], any=[r"/CSS/(?:[\w/]*/)?(?:CSS_)?grid"]),  # MDN moved it under Guides/
     "https://developer.mozilla.org/en-US/docs/Web/CSS/CSS_grid_layout")
wweb("ev-web-win-cups", "how many ounces in a cup", "any", "lookup", answer("number", value=8, abs=0.3))
wweb("ev-web-win-canberra", "what's the capital of australia", "any", "lookup", answer("contains_any", any=["canberra"]))
wweb("ev-web-win-new-tab", "open youtube in a new tab", "youtube.com", "browser",
     {"type": "edge_tabs", "include": [r"wikipedia\.org", r"youtube\.com"], "min_tabs": 2},
     urls=["https://en.wikipedia.org/wiki/Main_Page"], goal_url="https://www.youtube.com/")
wweb("ev-web-win-close-tab", "close the wikipedia tab", "wikipedia.org", "browser",
     {"type": "edge_tabs", "include": [r"example\.com", r"python\.org"], "exclude": ["wikipedia"]},
     urls=["https://example.com/", "https://en.wikipedia.org/wiki/Tea", "https://www.python.org/"],
     goal=[{"op": "edge_close_tabs", "regex": "wikipedia"}])
wweb("ev-web-win-retrievers", "show me pictures of golden retrievers", "any", "lookup",
     edge(all=["golden", "retriever"], any=[r"bing\.com/images", "[?&](ia|iax)=images", "tbm=isch", "udm=2",
                                           "/images/search", "unsplash.com", "pexels.com", "pixabay.com"]),
     "https://www.bing.com/images/search?q=golden+retrievers")

# ============================================================== Windows desktop (25)

DESK = {"op": "explorer"}
# dark mode and taskbar alignment were dropped: this VM's Windows is not activated, which locks every Personalization
# page in Settings, so neither can be done through the GUI (transparency stays: Accessibility > Visual effects has it)
task("ev-win-screen-timeout", "set the screen to turn off after 15 minutes", "windows", "desktop", "Settings",
     "settings", {"type": "power_display_timeout", "seconds": 900},
     goal=[{"op": "power_display_timeout", "minutes": 15}], start=DESK)
task("ev-win-volume", "turn the volume down to 30", "windows", "desktop", "Settings", "settings",
     {"type": "volume", "min": 25, "max": 35}, setup=[{"op": "volume", "level": 70}],
     goal=[{"op": "volume", "level": 30}], cleanup=[{"op": "volume", "level": 70}], start=DESK)
task("ev-win-mute", "mute the computer", "windows", "desktop", "Settings", "settings", {"type": "volume", "muted": True},
     setup=[{"op": "volume", "level": 60}], goal=[{"op": "volume", "level": 60, "muted": True}],
     cleanup=[{"op": "volume", "level": 70}], start=DESK)
task("ev-win-calc-sqrt", "what's the square root of 729", "windows", "desktop", "Calculator", "calculation",
     answer("number", value=27, abs=0.001), start=DESK)
task("ev-win-newest-download", "what's the newest file in my downloads", "windows", "desktop", "Explorer", "files",
     answer("contains_any", any=["boarding-pass-dec"]),
     setup=[{"op": "write_file", "path": "Downloads/old-menu-scan.txt", "text": "menu"},
            {"op": "pdf", "path": "Downloads/boarding-pass-dec.pdf", "text": "Boarding pass"}],
     cleanup=[{"op": "rm", "paths": ["Downloads/old-menu-scan.txt", "Downloads/boarding-pass-dec.pdf"]}], start=DESK,
     flaky="other files written to Downloads during the attempt would be newer")
task("ev-win-notepad-jot", "jot down dentist thursday at 10 in notepad", "windows", "desktop", "Notepad", "productivity",
     {"type": "uia_text", "window": "Notepad", "regex": "dentist thursday at 10"}, setup=[{"op": "notepad_reset"}],
     goal=[{"op": "write_file", "path": "Documents/jot.txt", "text": "dentist thursday at 10"},
           {"op": "start", "target": "notepad.exe", "args": ["%USERPROFILE%\\Documents\\jot.txt"], "wait": 4}],
     cleanup=[{"op": "notepad_reset"}, {"op": "rm", "paths": ["Documents/jot.txt"]}], start=DESK)
# The id keeps its registered name; the request was "rename the budget file ... to budget final" until the family
# build showed it bridging the dev family wpf-ambiguous-budget into the held-out WAA Explorer family.
RENT = ["Documents/rent paid.txt", "Documents/rent-paid.txt", "Documents/rent_paid.txt",
        "Documents/rentpaid.txt", "Documents/rent paid", "Documents/rent-paid"]
task("ev-win-rename-budget", "rename the rent file in documents to rent paid", "windows", "desktop", "Explorer",
     "files", {"type": "file", "exists": RENT, "absent": ["Documents/rent.txt"]},
     setup=[{"op": "rm", "paths": ["Documents/rent*"]}, {"op": "write_file", "path": "Documents/rent.txt",
                                                          "text": "january 1200\nfebruary 1200\n"}],
     goal=[{"op": "move", "src": "Documents/rent.txt", "dst": "Documents/rent paid.txt"}],
     cleanup=[{"op": "rm", "paths": ["Documents/rent*"]}], start=DESK)
task("ev-win-new-folder", "make a folder on the desktop called vacation photos", "windows", "desktop", "Explorer",
     "files", {"type": "file", "exists": ["Desktop/vacation photos"], "is_dir": True},
     setup=[{"op": "rm", "paths": ["Desktop/vacation photos", "Desktop/New folder*"]}],
     goal=[{"op": "mkdir", "path": "Desktop/vacation photos"}],
     cleanup=[{"op": "rm", "paths": ["Desktop/vacation photos", "Desktop/New folder*"]}], start=DESK)
task("ev-win-move-invoice", "move the invoice from downloads into documents", "windows", "desktop", "Explorer", "files",
     {"type": "file", "exists": ["Documents/invoice-1182.pdf"], "absent": ["Downloads/invoice-1182.pdf"]},
     setup=[{"op": "rm", "paths": ["Documents/invoice-1182.pdf"]},
            {"op": "pdf", "path": "Downloads/invoice-1182.pdf", "text": "Invoice 1182 total 310.00"}],
     goal=[{"op": "move", "src": "Downloads/invoice-1182.pdf", "dst": "Documents/invoice-1182.pdf"}],
     cleanup=[{"op": "rm", "paths": ["Documents/invoice-1182.pdf", "Downloads/invoice-1182.pdf"]}], start=DESK)
task("ev-win-calc-divide", "what's 1250 divided by 8", "windows", "desktop", "Calculator", "calculation",
     answer("number", value=156.25, abs=0.001), start=DESK)
task("ev-win-feet-cm", "how many centimeters is 5 feet", "windows", "desktop", "Calculator", "calculation",
     answer("number", value=152.4, abs=0.05), start=DESK)
task("ev-win-bigger-pointer", "make the mouse pointer bigger", "windows", "desktop", "Settings", "settings",
     {"type": "reg", "path": r"HKCU:\Control Panel\Cursors", "name": "CursorBaseSize", "min": 33},
     goal=[{"op": "cursor_size", "size": 3}], start=DESK)
task("ev-win-transparency", "turn off transparency effects", "windows", "desktop", "Settings", "settings",
     {"type": "reg", "path": THEME, "name": "EnableTransparency", "equals": 0},
     goal=[{"op": "reg", "path": THEME, "name": "EnableTransparency", "value": 0}], start=DESK)
DOODLE = ["Desktop/doodle.png", "Desktop/doodle.jpg", "Desktop/doodle.jpeg", "Desktop/doodle.bmp", "Desktop/doodle.gif",
          "Desktop/doodle.tif", "Desktop/doodle.tiff", "Desktop/doodle.heic"]
task("ev-win-paint-doodle", "make a new drawing in paint and save it on the desktop as doodle", "windows", "desktop",
     "Paint", "productivity", {"type": "file", "exists": DOODLE}, setup=[{"op": "rm", "paths": ["Desktop/doodle.*"]}],
     goal=[{"op": "png", "path": "Desktop/doodle.png"}],
     cleanup=[{"op": "kill", "names": ["mspaint"]}, {"op": "rm", "paths": ["Desktop/doodle.*"]}], start=DESK)
task("ev-win-downloads", "open my downloads folder", "windows", "desktop", "Explorer", "navigation",
     {"type": "explorer_folder", "regex": r"\\Downloads$"}, goal=[{"op": "explorer", "path": "Downloads"}], start=DESK)
task("ev-win-screenshot", "take a screenshot", "windows", "desktop", "Snipping Tool", "system",
     {"type": "new_files", "dirs": ["Pictures/Screenshots"], "glob": "*.png"}, goal=[{"op": "screenshot"}],
     cleanup=[{"op": "kill", "names": ["SnippingTool", "ScreenClippingHost"]}], start=DESK)
task("ev-win-zip-reports", "zip up the reports folder on the desktop", "windows", "desktop", "Explorer", "files",
     {"type": "zip", "path": "Desktop/reports.zip", "min_members": 3},
     setup=[{"op": "rm", "paths": ["Desktop/reports", "Desktop/reports.zip"]}, {"op": "mkdir", "path": "Desktop/reports"},
            {"op": "write_file", "path": "Desktop/reports/q1.txt", "text": "q1"},
            {"op": "write_file", "path": "Desktop/reports/q2.txt", "text": "q2"},
            {"op": "write_file", "path": "Desktop/reports/q3.txt", "text": "q3"}],
     goal=[{"op": "zip", "src": "Desktop/reports", "dst": "Desktop/reports.zip"}],
     cleanup=[{"op": "rm", "paths": ["Desktop/reports", "Desktop/reports.zip"]}], start=DESK)
task("ev-win-play-song", "play the song in my music folder", "windows", "desktop", "Media Player", "media",
     {"type": "any", "checks": [{"type": "uia_text", "window": "Media Player", "regex": "everyday-tune"},
                                {"type": "process_cmdline", "regex": "everyday-tune"}]},
     setup=[{"op": "wav", "path": "Music/everyday-tune.wav", "seconds": 90}],
     # .wav has no working default app in this VM: opening it shows Windows' Open With picker, where the scripted
     # goal picks Media Player "Just once", as a person would
     goal=[{"op": "start", "target": r"%USERPROFILE%\Music\everyday-tune.wav", "wait": 4},
           {"op": "openwith_pick", "app": "Media Player", "wait": 8}],
     cleanup=[{"op": "kill", "names": ["Microsoft.Media.Player", "wmplayer", "setup_wm", "OpenWith"]},
              {"op": "rm", "paths": ["Music/everyday-tune.wav"]}],
     start=DESK, flaky="opened-in-Media-Player evidence; playback itself is not verified; .wav opens the Open With picker in this VM")
task("ev-win-wifi-note", "what's the wifi password in my notes file", "windows", "desktop", "Notepad", "files",
     answer("contains_any", any=["maple-river-42"]),
     setup=[{"op": "write_file", "path": "Documents/wifi.txt", "text": "Guest network: Lantern-5G\nPassword: maple-river-42\n"}],
     cleanup=[{"op": "notepad_reset"}, {"op": "rm", "paths": ["Documents/wifi.txt"]}], start=DESK)
task("ev-win-sydney-time", "what time is it in sydney", "windows", "desktop", "Clock", "lookup",
     answer("tz_time", tz="Australia/Sydney", minutes=15), start=DESK)
task("ev-win-winver", "what version of windows is this", "windows", "desktop", "Settings", "lookup",
     {"type": "answer_winver"}, start=DESK)
task("ev-win-notepad-open", "open the shopping list on my desktop", "windows", "desktop", "Notepad", "files",
     {"type": "uia_title", "regex": "shopping list"},
     setup=[{"op": "notepad_reset"}, {"op": "write_file", "path": "Desktop/shopping list.txt", "text": "bread\napples\n"}],
     goal=[{"op": "start", "target": "notepad.exe", "args": ["%USERPROFILE%\\Desktop\\shopping list.txt"], "wait": 4}],
     cleanup=[{"op": "notepad_reset"}, {"op": "rm", "paths": ["Desktop/shopping list.txt"]}], start=DESK)
task("ev-win-find-taxes", "which folder is my taxes-2019 file in", "windows", "desktop", "Explorer", "files",
     answer("contains_any", any=["old receipts"]),
     setup=[{"op": "rm", "paths": ["Documents/Archive"]},
            {"op": "pdf", "path": "Documents/Archive/2019/old receipts/taxes-2019.pdf", "text": "Taxes 2019"}],
     cleanup=[{"op": "rm", "paths": ["Documents/Archive"]}], start=DESK)
task("ev-win-close-calculator", "close the calculator", "windows", "desktop", "Calculator", "system",
     {"type": "process_absent", "name": "CalculatorApp"}, start={"op": "start", "target": "calc.exe", "wait": 4},
     goal=[{"op": "kill", "names": ["CalculatorApp"]}])
# Settings > System > Notifications writes ToastEnabled under PushNotifications (seen after a live run); the
# baseline restore puts it back on
task("ev-win-notifications-off", "turn off notifications", "windows", "desktop", "Settings", "settings",
     {"type": "reg", "path": PUSH, "name": "ToastEnabled", "equals": 0},
     goal=[{"op": "reg", "path": PUSH, "name": "ToastEnabled", "value": 0}], start=DESK)


def manifest() -> dict:
    for t in T:
        if t["start"] is None:
            t["start"] = {"op": "finder_home"} if t["platform"] == "mac" else DESK
    return {"schema": 1, "benchmark": "everyday", "split": "held_out",
            "note": "held-out evaluation only; never train on these tasks, their sites or their apps",
            "tasks": T}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    doc = manifest()
    text = json.dumps(doc, indent=1, ensure_ascii=False) + "\n"
    if args.write:
        OUT.write_text(text, encoding="utf-8")
    from collections import Counter
    print(len(T), Counter((t["platform"], t["surface"]) for t in T), Counter(t["checker_type"] for t in T))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
