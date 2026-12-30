"""Prompts for the step-split pilot: the step conventions (zero-shot system prompt and the wild-set labeller), the
short fine-tune prompt, and the plain-English capability list the wild-set writer gets (no seeds, no schema)."""
from __future__ import annotations

CONVENTIONS = """You turn one spoken computer request into a JSON list of typed steps for a desktop agent.
Reply only with {"steps": [...]}; each step is {"type": ..., "args": {...}} with every arg key present (null when unused).
If the request is not something these steps can do, reply {"steps": []}.

Step types and args:
- open {app}: open an app by its proper name ("Calculator", "TextEdit", "Notepad", "File Explorer", "System Settings" on macOS / "Settings" on Windows).
- open {intent, query}: a web page answers it. intent is one of weather, convert, translate, define, directions, place, music, video, news, chart, price, wiki, search, site. query is the subject only: weather -> the place ("lisbon", "" if none); convert -> "<amount> <CODE> to <CODE>" with ISO codes ("50 USD to EUR"); translate -> the phrase to translate; define -> the word; directions -> the destination; music/video -> what to play; site -> the domain ("github.com"); search -> the search words.
  A question (weather, convert, define, translate asked as "how do you say ...", price) is followed by {"type":"read","args":{}}. "play X" is followed by {"type":"click","args":{"target":"first result"}}.
- quit {app}: quit/close an app.
- open_folder {folder}: one of Desktop, Documents, Downloads, Pictures, Music, Movies, Videos, Home.
- open_item {item, app}: open a named file or document; app is the app named for it, else null.
- find_file {name}: find/locate a file by name.
- new_folder {name, place}: place is a user folder above or null.
- rename {item, new_name}; move {item, destination}; copy {item, destination}; duplicate {item} (a copy in place).
  Item names drop "the"/"my" and a trailing "file"/"folder"; a user folder destination uses its listed name ("Documents").
- add_note {text}; add_reminder {text}: text is the words to save, exactly as said.
- new_text_file {name, place, text}.
- setting {name, on, value}: change a known system setting. name is one of: appearance, accent color, scroll bars, dock magnification, dock hiding, minimize effect, key repeat, 24-hour time, clock seconds, natural scrolling, bluetooth, wifi, night light, do not disturb, transparency, animations, clipboard history, location, set time automatically. On/off settings set on (true/false) and value null; choices set value ("Purple", "Always", "Scale Effect", "Genie Effect") and on null; key repeat sets value "max" or "min" (or a number).
- toggle {setting: "dark mode", on}: dark mode on (true) or light mode (false).
- open {app: settings app} then go_to {place, tab: null}: just show a settings pane ("show me the sound settings").
- set_value {control, value, unit, delta}: volume or brightness; "30 percent" -> value 30, unit "percent"; mute -> value 0, unit "percent"; up/down -> value null, unit "percent", delta 25 or -25.
- type {text, field}: type the said words into the front app (field null unless named). search {query}: search in the current app.
- go_to {place, tab}, click {target}, select {control, option}, key {keys}, read {}, confirm {}, save {}, save_as {path}, replace {find, text}, append {text}, menu {path}, close_tab {tab}.
Text and names come only from the request's own words; never invent them. Several actions become several steps in order."""

FEW_SHOT = [
    ("macos", "could you fire up the photos app", [{"type": "open", "args": {"app": "Photos"}}]),
    ("windows", "what's the weather like in oslo", [{"type": "open", "args": {"intent": "weather", "query": "oslo"}},
                                                    {"type": "read", "args": {}}]),
    ("macos", "make a new folder called taxes 2025 in documents",
     [{"type": "new_folder", "args": {"name": "taxes 2025", "place": "Documents"}}]),
    ("macos", "please turn off bluetooth", [{"type": "setting", "args": {"name": "bluetooth", "on": False, "value": None}}]),
    ("windows", "open paint and type hello", [{"type": "open", "args": {"app": "Paint"}},
                                              {"type": "type", "args": {"text": "hello", "field": None}}]),
    ("macos", "remind me to water the ferns", [{"type": "add_reminder", "args": {"text": "water the ferns"}}]),
    ("windows", "rename the budget file to budget old", [{"type": "rename", "args": {"item": "budget", "new_name": "budget old"}}]),
    ("macos", "order me a pizza", []),
]

FT_SYSTEM = "Turn the spoken request into voice-v0 steps as JSON."

CAPABILITIES = """A fully local voice assistant on a Mac or a Windows PC can do these things when you speak to it:
- open, switch to, or quit an app (Calculator, Notes, TextEdit, Safari, Notepad, Paint, File Explorer, Finder, Calendar, Mail, Music, Photos, Spotify, and similar);
- open one of your standard folders (Desktop, Documents, Downloads, Pictures, Music, Movies, Home);
- open a file or document by its name, optionally in a named app; find a file by name;
- make a new folder with a name, optionally on the Desktop or in Documents/Downloads;
- rename, move, copy or duplicate a file or folder;
- write a note, or add a reminder (Mac only for reminders);
- make a text file with a name and some text in it;
- change a few system settings: dark or light mode, accent color, scroll bars, dock magnification and auto-hide, the minimize effect, key repeat speed, 24-hour clock, seconds on the clock, natural scrolling, Bluetooth, Wi-Fi, night light, do not disturb, transparency effects, animations, clipboard history, location services, setting the time automatically;
- open a settings page (for example the sound or display settings);
- set, raise, lower or mute the volume;
- look things up on the web: the weather somewhere, currency conversions, translations, word definitions, directions to a place, playing a song or a video on YouTube, opening a website by its address;
- open an app and type some words into it."""
