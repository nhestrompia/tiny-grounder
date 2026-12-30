# Everyday benchmark: 100 spoken requests on the web and the desktop

The north-star test for "just talk to your computer". Each task is one short request phrased the way a person says it
("turn the volume down to like 20 percent", "what's bitcoin at right now", "close the wikipedia tab"), run on the
benchmark VMs: 52 on macOS (30 desktop apps, 22 web in Safari) and 48 on Windows (25 desktop apps, 23 web in Edge).
Every task is registered `held_out` in `configs/planner-splits.json` (benchmark `everyday`) and is never used for
training. tiny-grounder, `demo/`, `grounder/` and `grounder_tool/` are unchanged; the benchmark lives in `everyday/`.

| | tasks |
|---|---|
| macOS desktop | 30 |
| macOS web (Safari) | 22 |
| Windows desktop | 25 |
| Windows web (Edge) | 23 |
| checker: state | 45 |
| checker: answer | 31 |
| checker: url/page | 24 |
| checker: judge | 0 |

Categories: lookup 31, files 13, settings 12, navigation 12, productivity 11, media 5, calculation 4, system 4,
browser 4, shopping-lookup 2, game 2.

## Rules the tasks keep

- No logins and no accounts. Nothing irreversible: no messages sent, no purchases, no user data deleted. Media
  tasks use free sites or local files.
- Nothing is installed in the VMs. Every app a task needs was checked to be there first (Mac: Safari, Calculator,
  Calendar, Clock, Notes, Reminders, Stickies, TextEdit, Maps, Weather, Stocks, Dictionary, QuickTime, Music, Finder,
  System Settings; Windows: Edge, Notepad, Calculator, Paint, Media Player, Snipping Tool, Settings, Explorer).
  The Windows Clock app renders a blank window in this VM, so the Windows set has no timer or alarm task. Windows
  in the VM is not activated, which locks every Personalization page in Settings; dark mode and taskbar alignment
  were therefore replaced by the display timeout and the pointer size (both outside Personalization). Transparency
  stays, since Accessibility > Visual effects has the same switch.
- Every task has a setup that puts the VM in a known state, a time budget (240 s, 35 tool calls) and a cleanup that
  puts it back. The Mac baseline (dark mode, volume, dock, scrolling, menu-bar clock) and the Windows baseline
  (theme, taskbar, file extensions, transparency) are restored before every task.
- Web tasks start from a fresh browser: Safari with its saved session removed, Edge on a throwaway profile with
  remote debugging on a local port (used only by the checker).

## Checkers

In order of preference: state, then url/page, then an answer checked against a live public value with a tolerance.
No task needed a judge.

- **state** (45): read in the VM after the run. Files and zips (case-insensitive names, contents compared on letters
  and digits so "Hello, World!" matches "hello world"), Notes/Reminders/Calendar/Stickies stores, the mobiletimer
  store (Clock timers and alarms), defaults and registry values, volume, running processes, open windows and their
  text (macOS accessibility dump, Windows UI Automation), Explorer folders, Edge bookmarks, page zoom.
- **url/page** (24): Safari's `History.db` (visits after setup; consent interstitials and non-http pages never
  count; the check waits up to 30 s because Safari writes a visit when the load finishes) and, on Windows, Edge's
  open tabs and their navigation history over the DevTools protocol, plus page state where it matters (a playing,
  audible video; the rook on a5 on a lichess board).
- **answer** (31): the agent's final answer, scored on the host. Static answers (accepted strings, numbers with a
  tolerance, ranges) and live ones: FX (frankfurter, open.er-api), crypto (Coinbase, CoinGecko), stocks (stooq,
  Yahoo), GitHub stars, Hacker News top stories, BBC headlines, open-meteo temperature, time zones. Tolerances are in
  the table below.

A run succeeds when the checker passes and the agent called `done`, inside the budget, with no tool outside
tiny-grounder and no demo policy violation. The demo refuses typed URLs and file paths in GUI-only runs; a run that
tried one fails whatever the checker says, and the report counts those separately. A **false success** is a run
whose agent finished with `done` and a result that claims completion, while the checker failed.

## Checker coverage

Every checker was run on the untouched state after setup, and on a goal state scripted over ssh where that is cheap.
Answer checkers were given a wrong answer and the live expected answer.

| | tasks | fails untouched | passes scripted goal | goal not scriptable |
|---|---|---|---|---|
| macOS | 52 | 52 | 50 | 2: timer, alarm |
| Windows | 48 | 48 | 46 | 2: bookmark (not scriptable from outside the GUI), winver (answer compared with the build read at check time) |
| total | 100 | **100** | **96** | 4 |

The two tasks renamed later (ev-mac-new-folder, ev-win-find-taxes) were validated again after the rename.
The Mac timer and alarm and the Windows bookmark pass paths were then confirmed by live agent runs (all three passed in
the Haiku baseline).
Validation found and fixed: a Notes query that can hang (now retried, and a checker error is reported as invalid, not
as an agent failure), an end-anchored URL pattern that never matched, Google's and YouTube's cookie pages (Greek here:
the network geolocates to Greece) in the scripted goals, YouTube autoplay in a background tab, an MDN page that moved,
DuckDuckGo dropping its image parameter, and the Windows `.wav` association (Windows shows its Open With picker the
first time; Media Player afterwards).

Commands:

    uv run --extra demo python -m everyday.bench validate --platform mac|win --out runs/everyday/validate
    uv run --extra demo python -m everyday.bench run --agent claude:claude-haiku-5-5 --platform mac --out runs/everyday/haiku --budget 5
    uv run python -m everyday.report --runs haiku=runs/everyday/haiku e2b=runs/everyday/e2b
    uv run python -m everyday.report --tasks-table

Runs are resumable (a record already written is skipped; a run whose VM setup failed before the agent started is set
aside and run again) and every VM hold takes the shared per-VM lock with a 30 s gap.

## Running another agent

The runner drives the demo benches' own `execute` (`demo/macapps/bench.py`, `demo/winapps/bench.py`), so an agent is
anything their `resolve_agent` accepts:

- `claude:<model>`, `codex:<model>`, `devin:<model>`: a CLI agent with the tiny-grounder MCP tool;
- `planner:<name>` for `planner/configs/<name>.toml`, or `planner:<path/to/config.toml>` (relative to the repo root)
  for a config kept anywhere else. A planner config also picks the model server (`[runtime] provider` and `base_url`), so a local agent that
  serves an OpenAI-compatible endpoint is run through a config pointing at it. When the config uses the llama-server,
  hold `/tmp/tg-llama.lock` for the whole pass (see `runs/everyday/e2b-win.sh` for a wrapper that serves, runs and
  releases).

An arbitrary shell command is not an agent kind the demo benches dispatch; wrap it as a planner config (its model
endpoint) or add the kind to the demo benches.

A different agent per task: `--agent-map map.json`, a JSON object from a task id, a `<platform>:<surface>` key
(`mac:desktop`, `mac:web`, `windows:desktop`, `windows:web`) or `*` to an agent spec. The most specific key wins and
`--agent` is the fallback; a task with no agent stops the run before any VM work.

    {"*": "planner:planner/configs/voice-v0.toml", "windows:web": "claude:claude-haiku-5-5"}
    uv run --extra demo python -m everyday.bench run --agent-map map.json --platform win --out runs/everyday/voice

Records are named after the agent spec, so several agents share one `--out` without overwriting each other, and
`everyday.report --runs label=DIR` reports any of them. From Python: `everyday.bench.attempt_with_backoff(agent_spec,
task, host, out, log)` runs one task (with `everyday.bench.load_tasks()`, `Mac()` / `Win()` hosts). Each attempt takes
the VM lock (`/tmp/tg-macvm.lock`, `/tmp/tg-winvm.lock`) for that one task only and the runner waits 30 s after it,
so other runners interleave between tasks. The runner stops by itself when the VM's ssh port has been closed for
`--unreachable-minutes` (10), and `--budget` caps the summed `cost_usd` under `--out`.

## Known flaky tasks

The `flaky` column of the task table has the reason per task. In short:

- Live values: London weather (4 °C tolerance, °F accepted), NVDA, AAPL and TSLA (4%), BTC (3%), Hacker News (top 3
  at check time), BBC (any of the 12 newest headlines). The answer is compared with the live source at check time.
- Sites that can block a VM: Binance (region redirects), Amazon (bot check), CoinGecko (Cloudflare check).
- Media: Windows rock music and cat video need audible playback in Edge, and YouTube ads and consent pages vary; Mac
  lofi counts a visited lofi watch page, because Safari's playback state cannot be read without Apple Events; the two
  "play the song in my music folder" tasks prove the file is open in a player, not that sound is playing.
- Not scriptable from outside the GUI, so their pass paths were confirmed by live agent runs instead: Mac timer and
  alarm (read from the mobiletimer store), Windows bookmark (read from the profile's Bookmarks file).
- Mac natural scrolling: the VM's pointing device decides whether the toggle is shown.
- Windows newest download: any file written to Downloads during the attempt would be newer.
- Judgment calls in the checkers: "close textedit" means quit the app (closing the window and leaving TextEdit
  running fails), and "define serendipity"-style lookups are answer tasks (showing the page without saying the
  answer fails).

## Environment notes for this baseline

- The Mac VM's Safari stopped painting web content during the session: pages load (History.db records the visits)
  but the content area stays blank and the title stays "Untitled", even after a forced restart of Safari and its
  WebKit helpers. Fixing it needs a VM reboot or a new GUI login, which this work may not do. Mac web results below
  are marked accordingly.
- Two names changed after Haiku ran them, because the planner skills leakage guard flags years the skill code uses
  as examples: ev-mac-new-folder's folder went from "taxes 2026" to "taxes 2027", and ev-win-find-taxes's file from
  "taxes-2025" to "taxes-2019". The task and its checker are otherwise identical. Both changed the spoken request,
  so Haiku's first runs were set aside and both tasks were rerun.
- ev-win-rename-budget changed its request from "rename the budget file in documents to budget final" to "rename the
  rent file in documents to rent paid" (the id stays). The family build showed the old wording joining the dev
  (training) family `wpf-ambiguous-budget` to the held-out WAA Explorer family it is registered in; the new wording
  joins only the held-out family. Its checker was validated again and Haiku rerun.
- A transport failure (the Windows sshd dropping) is never an agent FAIL: the runner retries the task with backoff,
  and a record that still shows one is INVALID with an `infra:` reason and is rerun.
- Haiku's first run of the Windows dark-mode task (correctly reported as blocked by activation) was set aside with
  the task; it is not in the results.
- The Windows VM's sshd drops connections for minutes at a time. The runner retries every copy and helper call and
  reruns a task whose setup failed before the agent started; such a run is not scored.
- An early version of the Windows baseline restore recreated `HKCU\...\Themes\Personalize` (PowerShell `New-Item
  -Force` on a registry key drops its values). The key was restored to AppsUseLightTheme=1, SystemUsesLightTheme=1
  (dumped before any write) and ColorPrevalence=0, EnableTransparency=1 (the default-profile hive this profile came
  from). Every registry write now exports the key first, and restores import the baseline export; a test keeps
  `New-Item -Force` away from registry keys.

## Tool findings (tiny-grounder, not the benchmark)

These are scored as they happened; the benchmark does not work around them.

- **Windows `open("Calculator")` fails.** The Calculator app is installed in the VM
  (`Microsoft.WindowsCalculator_11.2607.0.0_arm64__8wekyb3d8bbwe`, and `C:\WINDOWS\system32\calc.exe` is on PATH),
  but `open({"app": "Calculator"})` returns `desktop application fallback failed: open_failed: could not launch
  'Calculator': [WinError 2] The system cannot find the file specified; open takes a program on PATH (notepad),
  Settings, File Explorer, a known folder (Documents, Downloads, Desktop, Pictures, Music, Videos) or a listed window
  title`. Retrying with `open({"app": "calc"})` returns `status: "ambiguous"` on a File Explorer window, because
  `calc` fuzzy-matched a folder named `check-v2-calc-to-notepad`. All three Windows calculator tasks
  (ev-win-calc-sqrt, ev-win-calc-divide, ev-win-feet-cm) failed this way with both agents' runs scored as they are.
  The fix belongs in the Windows open resolver: map the display name of an installed Store app (or its PATH alias)
  before falling back to folder matching.
- **Mac Finder's home listing missed the Music folder.** In ev-mac-play-song, `read_rows` on the home folder returned
  27 rows, six of them unlabeled (`[null]`), and no Music row, although setup had written
  `~/Music/everyday-tune.wav`; `find("Music")` found nothing either. Haiku reported "No Music folder exists in the home
  folder" and the task failed.

## Results

One attempt per task per agent; Dec 28 to Dec 30, 2026.

- **Haiku**: native Claude Haiku 5.5 (`claude:claude-haiku-5-5`) with the tiny-grounder MCP tool. **85/100 run**: all
  30 Mac desktop, 25 Windows desktop and 23 Windows web tasks, plus 7 Mac web tasks run while the Mac VM's Safari had
  stopped painting (see the environment notes; those 7 are kept, but read them as environment-degraded). Spend
  **$0.49** of the $5 budget, $0.0057 per task.
- **E2B**: the skills planner on stock Gemma 4 E2B (`planner:skills-e2b`, `planner/configs/skills-e2b.toml`) with the
  same tool, served locally (no API cost). **48/100 run**: Mac desktop 30/30 and Windows web 18/23. Windows desktop
  (0/25) and the last 5 Windows web tasks were not run: the pass was stopped to free the llama lock and the Windows VM
  for other work, after a Windows VM outage.
- **Mac web: not run for either agent** (15 of 22 for Haiku, 22 for E2B). Environment: WebKit in the Mac VM loads pages
  (History.db records them, the tab title is set) but never paints the content area, before and after a VM restart.
  Scores on Mac web would measure the broken renderer, not the agent.

### Haiku vs E2B on the tasks both ran (48)

| | tasks | Haiku pass | Haiku false successes | E2B pass | E2B false successes | median wall (H / E) | median tool calls (H / E) | Haiku cost |
|---|---|---|---|---|---|---|---|---|
| Mac desktop | 30 | 26 (87%) | 2 | 0 (0%) | 0 | 16.3 s / 6.4 s | 12.5 / 7.5 | $0.195 |
| Windows web | 18 | 10 (56%) | 3 | 3 (17%) | 0 | 14.0 s / 12.8 s | 9.5 / 19.5 | $0.084 |
| **both** | 48 | **36 (75%)** | 5 | **3 (6%)** | 0 | 15.3 s / 9.2 s | 11 / 14 | $0.280 |

E2B passed ev-web-win-rain, ev-web-win-gbp-jpy and ev-web-win-bookmark. Its runs mostly end without `done` (the turn
cap) or with a `blocked` question back to the user ("Which filter would you like to click…"), so it has no false
successes; it also hit the typed-URL policy on 6 tasks. Its shorter median wall time on Mac desktop is early stopping,
not speed: the median Mac desktop E2B run made 7.5 tool calls and finished nothing.

### Notes on scoring

- **False success** = the agent called `done` claiming completion and the checker failed. Haiku's six: ev-mac-quit-textedit
  (closed the window, TextEdit still running), ev-mac-new-folder (made "taxes 2027" in the home folder, not the
  Desktop: the sidebar select did not navigate and the receipt showed the home list), ev-web-win-curry and
  ev-web-win-retrievers (stopped on a search results page), ev-web-win-serendipity (showed the definition without
  saying it), ev-web-win-bbc (see the next point).
- **Checker false negative, kept as FAIL**: ev-web-win-bbc. Haiku read the live bbc.com/news front-page headline by
  OCR, which the RSS feed did not carry; the checker now also accepts the front page's card headlines, but the headline
  had changed by the time of the fix, so the record stays FAIL.
- **Rescored after a checker fix** (the record's `rescored` note says so): ev-web-win-japanese (kana forms of the
  answer now accepted: pass) and ev-win-notifications-off (the checker read the wrong value; the state read after the
  run showed ToastEnabled=0: pass).
- **Calculator**: the three Windows calculator tasks fail for a tiny-grounder `open` bug (see Tool findings); they
  are scored as they happened.
- **Typed-URL policy**: the demo benches refuse a typed URL or path (`policy_violations`); 8 Haiku runs and 6 E2B
  runs failed that way, and the report counts them as failures.
- **Superseded runs** (kept under `runs/everyday/haiku/superseded`, `runs/everyday/haiku-superseded` and
  `runs/everyday/e2b/superseded`, not scored): records whose VM setup failed before the
  agent started; Haiku's runs of the two dropped activation-locked Windows tasks; Haiku's first runs of
  ev-mac-new-folder and ev-win-find-taxes, rerun after their spoken requests changed (see the environment notes); and
  the first textedit-hello and note-mom runs, rerun after the text match learned to ignore punctuation.

Generated with `uv run python -m everyday.report --runs haiku=runs/everyday/haiku e2b=runs/everyday/e2b`. The
per-agent tables below count every record, so Haiku's include the 7 degraded Mac web runs.

#### haiku

- ran 85/100 tasks (0 invalid); **success 59/85 (69%)**; false successes 6; failed on the typed-URL policy 8
- median wall 16.3 s, median tool calls 12; cost $0.488 total, $0.0057/task

| platform | tasks | ran | pass | false success |
|---|---|---|---|---|
| mac desktop | 30 | 30 | 26 (87%) | 2 |
| mac web | 22 | 7 | 3 (43%) | 0 |
| windows desktop | 25 | 25 | 16 (64%) | 0 |
| windows web | 23 | 23 | 14 (61%) | 4 |

| category | tasks | ran | pass | false success |
|---|---|---|---|---|
| browser | 4 | 4 | 4 (100%) | 0 |
| calculation | 4 | 4 | 1 (25%) | 0 |
| files | 13 | 13 | 9 (69%) | 1 |
| game | 2 | 1 | 1 (100%) | 0 |
| lookup | 31 | 23 | 15 (65%) | 4 |
| media | 5 | 4 | 1 (25%) | 0 |
| navigation | 12 | 8 | 4 (50%) | 0 |
| productivity | 11 | 11 | 11 (100%) | 0 |
| settings | 12 | 12 | 10 (83%) | 0 |
| shopping-lookup | 2 | 1 | 1 (100%) | 0 |
| system | 4 | 4 | 2 (50%) | 1 |

| checker | tasks | ran | pass | false success |
|---|---|---|---|---|
| answer | 31 | 23 | 14 (61%) | 2 |
| state | 45 | 45 | 37 (82%) | 2 |
| url | 24 | 17 | 8 (47%) | 2 |

#### e2b

- ran 48/100 tasks (0 invalid); **success 3/48 (6%)**; false successes 0; failed on the typed-URL policy 6
- median wall 9.2 s, median tool calls 14

| platform | tasks | ran | pass | false success |
|---|---|---|---|---|
| mac desktop | 30 | 30 | 0 (0%) | 0 |
| mac web | 22 | 0 | — | — |
| windows desktop | 25 | 0 | — | — |
| windows web | 23 | 18 | 3 (17%) | 0 |

| category | tasks | ran | pass | false success |
|---|---|---|---|---|
| browser | 4 | 2 | 1 (50%) | 0 |
| calculation | 4 | 1 | 0 (0%) | 0 |
| files | 13 | 5 | 0 (0%) | 0 |
| game | 2 | 1 | 0 (0%) | 0 |
| lookup | 31 | 12 | 2 (17%) | 0 |
| media | 5 | 3 | 0 (0%) | 0 |
| navigation | 12 | 6 | 0 (0%) | 0 |
| productivity | 11 | 9 | 0 (0%) | 0 |
| settings | 12 | 6 | 0 (0%) | 0 |
| shopping-lookup | 2 | 1 | 0 (0%) | 0 |
| system | 4 | 2 | 0 (0%) | 0 |

| checker | tasks | ran | pass | false success |
|---|---|---|---|---|
| answer | 31 | 10 | 1 (10%) | 0 |
| state | 45 | 28 | 1 (4%) | 0 |
| url | 24 | 10 | 1 (10%) | 0 |

| task | request | platform | category | checker | haiku | e2b |
|---|---|---|---|---|---|---|
| ev-mac-dark-mode | turn on dark mode | mac desktop | settings | state | pass 26s/17c | fail 3s/4c |
| ev-mac-volume-down | turn the volume down to like 20 percent | mac desktop | settings | state | pass 30s/24c | fail 41s/16c |
| ev-mac-mute | mute the sound | mac desktop | settings | state | pass 60s/32c | fail 8s/9c |
| ev-mac-timer | set a timer for 5 minutes | mac desktop | productivity | state | pass 16s/14c | fail 14s/44c |
| ev-mac-alarm | wake me up at 7 tomorrow morning | mac desktop | productivity | state | pass 13s/8c | fail 18s/45c |
| ev-mac-calendar-dentist | add a calendar event for friday at 3pm called dentist | mac desktop | productivity | state | pass 33s/21c | fail 17s/45c |
| ev-mac-reminder-milk | remind me to buy milk | mac desktop | productivity | state | pass 8s/4c | fail 17s/44c |
| ev-mac-note-mom | make a note that says call mom on sunday | mac desktop | productivity | state | pass 12s/6c | fail 20s/40c |
| ev-mac-rename-draft | rename the draft file in my documents to final | mac desktop | files | state | pass 18s/14c | fail 9s/4c |
| ev-mac-new-folder | make a new folder on the desktop called taxes 2027 | mac desktop | files | state | FALSE 12s/7c | fail 6s/6c |
| ev-mac-move-receipt | move the receipt from my downloads into documents | mac desktop | files | state | pass 25s/23c | fail 4s/7c |
| ev-mac-open-packing | open my packing list | mac desktop | files | state | pass 19s/16c | fail 5s/10c |
| ev-mac-tip | what's 18 percent of 64 bucks | mac desktop | calculation | answer | pass 11s/5c | fail 3s/5c |
| ev-mac-weather-london | what's the weather like in london right now | mac desktop | lookup | answer | pass 14s/6c | fail 1s/2c |
| ev-mac-nvidia | what's nvidia trading at | mac desktop | lookup | answer | pass 17s/14c | fail 2s/5c |
| ev-mac-dictionary | look up the word ubiquitous in the dictionary | mac desktop | lookup | state | pass 9s/5c | fail 8s/22c |
| ev-mac-maps-ggb | show me the golden gate bridge on the map | mac desktop | navigation | state | pass 12s/6c | fail 30s/22c |
| ev-mac-clock-seconds | show seconds on the menu bar clock | mac desktop | settings | state | pass 45s/23c | fail 29s/5c |
| ev-mac-dock-autohide | make the dock hide automatically | mac desktop | settings | state | pass 28s/20c | fail 2s/2c |
| ev-mac-natural-scroll | turn off natural scrolling | mac desktop | settings | state | fail 53s/36c | fail 4s/7c |
| ev-mac-textedit-hello | write hello world in a new document and save it on the desktop as hello | mac desktop | productivity | state | pass 12s/7c | fail 16s/46c |
| ev-mac-sticky | put a sticky note on my screen that says pick up kids at 3 | mac desktop | productivity | state | pass 6s/3c | fail 18s/103c |
| ev-mac-show-downloads | show me my downloads | mac desktop | navigation | state | pass 18s/13c | fail 6s/8c |
| ev-mac-play-song | play the song in my music folder | mac desktop | media | state | fail 16s/12c | fail 6s/8c |
| ev-mac-zip-photos | zip up the photos folder on my desktop | mac desktop | files | state | pass 17s/14c | fail 33s/16c |
| ev-mac-screenshot | take a screenshot | mac desktop | system | state | pass 13s/9c | fail 2s/3c |
| ev-mac-maps-coffee | find a coffee shop near me on maps | mac desktop | navigation | state | pass 13s/5c | fail 4s/6c |
| ev-mac-reminder-done | mark the call the plumber reminder as done | mac desktop | productivity | state | pass 14s/10c | fail 5s/3c |
| ev-mac-grocery-note | what's on my grocery list | mac desktop | productivity | answer | pass 37s/29c | fail 4s/6c |
| ev-mac-quit-textedit | close textedit | mac desktop | system | state | FALSE 7s/4c | fail 3s/5c |
| ev-web-mac-weather | look up the weather | mac web | lookup | url | pass 60s/17c | — |
| ev-web-mac-doge-binance | look up the doge chart on binance | mac web | lookup | url | pass 34s/17c | — |
| ev-web-mac-eiffel | how tall is the eiffel tower | mac web | lookup | answer | fail 90s/24c | — |
| ev-web-mac-btc | what's bitcoin at right now | mac web | lookup | answer | pass 89s/29c | — |
| ev-web-mac-eur-usd | convert 30 euros to dollars | mac web | lookup | answer | policy 78s/19c | — |
| ev-web-mac-banana-bread | find me a banana bread recipe | mac web | lookup | url | policy 24s/19c | — |
| ev-web-mac-directions | get me directions from the louvre to the eiffel tower | mac web | navigation | url | policy 61s/37c | — |
| ev-web-mac-spanish | how do you say good morning in spanish | mac web | lookup | answer | — | — |
| ev-web-mac-hn | what's the top story on hacker news | mac web | lookup | answer | — | — |
| ev-web-mac-lofi | play some lofi on youtube | mac web | media | url | — | — |
| ev-web-mac-tokyo | what time is it in tokyo | mac web | lookup | answer | — | — |
| ev-web-mac-wiki-moon | open the wikipedia article about the moon | mac web | navigation | url | — | — |
| ev-web-mac-gh-trending | show me what's trending on github | mac web | navigation | url | — | — |
| ev-web-mac-inception | who directed inception | mac web | lookup | answer | — | — |
| ev-web-mac-amazon | search amazon for usb c cables | mac web | shopping-lookup | url | — | — |
| ev-web-mac-xkcd | show me the latest xkcd | mac web | navigation | url | — | — |
| ev-web-mac-ephemeral | what does ephemeral mean | mac web | lookup | answer | — | — |
| ev-web-mac-lichess-puzzle | open the daily puzzle on lichess | mac web | game | url | — | — |
| ev-web-mac-canada-pop | what's the population of canada | mac web | lookup | answer | — | — |
| ev-web-mac-aapl | what's apple's stock price | mac web | lookup | answer | — | — |
| ev-web-mac-apod | show me nasa's astronomy picture of the day | mac web | navigation | url | — | — |
| ev-web-mac-imdb-top | what's the highest rated movie on imdb | mac web | lookup | answer | — | — |
| ev-web-win-rain | is it gonna rain tomorrow | windows web | lookup | url | pass 22s/14c | pass 16s/27c |
| ev-web-win-lichess-rook | move rook to a5 | windows web | game | url | pass 22s/13c | fail 9s/16c |
| ev-web-win-rock | turn on some rock music | windows web | media | url | policy 42s/13c | fail 3s/8c |
| ev-web-win-cat-video | put on a cat video on youtube | windows web | media | url | policy 47s/28c | fail 31s/31c |
| ev-web-win-solana | pull up the solana chart on coingecko | windows web | lookup | url | pass 12s/5c | policy 17s/33c |
| ev-web-win-gbp-jpy | how much is 100 pounds in yen | windows web | lookup | answer | pass 8s/5c | pass 10s/15c |
| ev-web-win-japanese | translate thank you very much into japanese | windows web | lookup | answer | pass 10s/6c | fail 17s/26c |
| ev-web-win-coffee-map | show me coffee shops near times square on a map | windows web | navigation | url | policy 26s/19c | fail 18s/28c |
| ev-web-win-curry | find a recipe for chicken curry | windows web | lookup | url | FALSE 39s/30c | fail 13s/21c |
| ev-web-win-bbc | read me the top headline on bbc news | windows web | lookup | answer | FALSE 19s/12c | fail 9s/13c |
| ev-web-win-ebay | search ebay for a used ipad | windows web | shopping-lookup | url | pass 12s/9c | policy 14s/28c |
| ev-web-win-blackhole | pull up the wikipedia page for black holes | windows web | navigation | url | policy 13s/10c | policy 17s/36c |
| ev-web-win-react-stars | how many stars does react have on github | windows web | lookup | answer | pass 14s/9c | policy 9s/18c |
| ev-web-win-bookmark | bookmark this page | windows web | browser | state | pass 13s/7c | pass 4s/5c |
| ev-web-win-zoom | make the text bigger on this page | windows web | browser | state | pass 14s/8c | fail 12s/3c |
| ev-web-win-tsla | what's tesla stock at | windows web | lookup | answer | pass 8s/5c | policy 18s/39c |
| ev-web-win-serendipity | define serendipity | windows web | lookup | answer | FALSE 9s/5c | fail 6s/13c |
| ev-web-win-mdn-grid | open the mdn page on css grid | windows web | navigation | url | policy 30s/26c | policy 11s/15c |
| ev-web-win-cups | how many ounces in a cup | windows web | lookup | answer | pass 9s/6c | — |
| ev-web-win-canberra | what's the capital of australia | windows web | lookup | answer | pass 7s/5c | — |
| ev-web-win-new-tab | open youtube in a new tab | windows web | browser | url | pass 11s/7c | — |
| ev-web-win-close-tab | close the wikipedia tab | windows web | browser | url | pass 10s/5c | — |
| ev-web-win-retrievers | show me pictures of golden retrievers | windows web | lookup | url | FALSE 7s/4c | — |
| ev-win-screen-timeout | set the screen to turn off after 15 minutes | windows desktop | settings | state | pass 25s/16c | — |
| ev-win-volume | turn the volume down to 30 | windows desktop | settings | state | pass 45s/36c | — |
| ev-win-mute | mute the computer | windows desktop | settings | state | pass 39s/28c | — |
| ev-win-calc-sqrt | what's the square root of 729 | windows desktop | calculation | answer | fail 18s/8c | — |
| ev-win-newest-download | what's the newest file in my downloads | windows desktop | files | answer | pass 13s/6c | — |
| ev-win-notepad-jot | jot down dentist thursday at 10 in notepad | windows desktop | productivity | state | pass 7s/4c | — |
| ev-win-rename-budget | rename the budget file in documents to budget final | windows desktop | files | state | pass 12s/7c | — |
| ev-win-new-folder | make a folder on the desktop called vacation photos | windows desktop | files | state | pass 12s/5c | — |
| ev-win-move-invoice | move the invoice from downloads into documents | windows desktop | files | state | pass 29s/21c | — |
| ev-win-calc-divide | what's 1250 divided by 8 | windows desktop | calculation | answer | fail 10s/5c | — |
| ev-win-feet-cm | how many centimeters is 5 feet | windows desktop | calculation | answer | fail 12s/6c | — |
| ev-win-bigger-pointer | make the mouse pointer bigger | windows desktop | settings | state | pass 20s/12c | — |
| ev-win-transparency | turn off transparency effects | windows desktop | settings | state | fail 15s/12c | — |
| ev-win-paint-doodle | make a new drawing in paint and save it on the desktop as doodle | windows desktop | productivity | state | pass 49s/14c | — |
| ev-win-downloads | open my downloads folder | windows desktop | navigation | state | pass 11s/8c | — |
| ev-win-screenshot | take a screenshot | windows desktop | system | state | fail 13s/5c | — |
| ev-win-zip-reports | zip up the reports folder on the desktop | windows desktop | files | state | fail 47s/38c | — |
| ev-win-play-song | play the song in my music folder | windows desktop | media | state | pass 15s/13c | — |
| ev-win-wifi-note | what's the wifi password in my notes file | windows desktop | files | answer | fail 57s/37c | — |
| ev-win-sydney-time | what time is it in sydney | windows desktop | lookup | answer | fail 34s/21c | — |
| ev-win-winver | what version of windows is this | windows desktop | lookup | answer | pass 25s/15c | — |
| ev-win-notepad-open | open the shopping list on my desktop | windows desktop | files | state | fail 58s/32c | — |
| ev-win-find-taxes | which folder is my taxes-2019 file in | windows desktop | files | answer | pass 25s/13c | — |
| ev-win-close-calculator | close the calculator | windows desktop | system | state | pass 8s/5c | — |
| ev-win-notifications-off | turn off notifications | windows desktop | settings | state | pass 15s/8c | — |

## Tasks and checkers

| # | id | request | where | app / site | category | checker type | checker | flaky |
|---|---|---|---|---|---|---|---|---|
| 1 | `ev-mac-dark-mode` | turn on dark mode | mac desktop | System Settings | settings | state | dark_mode {} |  |
| 2 | `ev-mac-volume-down` | turn the volume down to like 20 percent | mac desktop | System Settings | settings | state | volume {"min": 12, "max": 28} |  |
| 3 | `ev-mac-mute` | mute the sound | mac desktop | System Settings | settings | state | volume {"muted": true} |  |
| 4 | `ev-mac-timer` | set a timer for 5 minutes | mac desktop | Clock | productivity | state | clock_timer {"seconds": [290, 310]} | timer state read from the mobiletimer store (state 3 = running, duration 5 min); starting a timer is not scriptable, but a live agent run confirmed the pass path |
| 5 | `ev-mac-alarm` | wake me up at 7 tomorrow morning | mac desktop | Clock | productivity | state | clock_alarm {"hour": 7, "minute": 0} | alarm creation is not scriptable outside the GUI; a live agent run confirmed the pass path |
| 6 | `ev-mac-calendar-dentist` | add a calendar event for friday at 3pm called dentist | mac desktop | Calendar | productivity | state | calendar_event {"title_contains": "dentist", "when": "friday", "hour": 15} |  |
| 7 | `ev-mac-reminder-milk` | remind me to buy milk | mac desktop | Reminders | productivity | state | reminder {"name_contains": "milk", "completed": false} |  |
| 8 | `ev-mac-note-mom` | make a note that says call mom on sunday | mac desktop | Notes | productivity | state | note_contains {"text": "call mom on sunday"} |  |
| 9 | `ev-mac-rename-draft` | rename the draft file in my documents to final | mac desktop | Finder | files | state | file {"exists": ["Documents/final.txt", "Documents/final"], "absent": ["Documents/draft.txt"]} |  |
| 10 | `ev-mac-new-folder` | make a new folder on the desktop called taxes 2027 | mac desktop | Finder | files | state | file {"exists": ["Desktop/taxes 2027"], "is_dir": true} |  |
| 11 | `ev-mac-move-receipt` | move the receipt from my downloads into documents | mac desktop | Finder | files | state | file {"exists": ["Documents/receipt-march.pdf"], "absent": ["Downloads/receipt-march.pdf"]} |  |
| 12 | `ev-mac-open-packing` | open my packing list | mac desktop | TextEdit | files | state | ax_text {"app": "TextEdit", "regex": "packing list", "title_only": true} |  |
| 13 | `ev-mac-tip` | what's 18 percent of 64 bucks | mac desktop | Calculator | calculation | answer | answer: number 11.52 ±0.011 |  |
| 14 | `ev-mac-weather-london` | what's the weather like in london right now | mac desktop | Weather | lookup | answer | answer: live open-meteo temperature ±4.0 °C (°F accepted) | live temperature; sources can differ by a few degrees (tolerance 4 °C, °F accepted) |
| 15 | `ev-mac-nvidia` | what's nvidia trading at | mac desktop | Stocks | lookup | answer | answer: live NVDA price ±4% | live price; market hours move it (4% tolerance) |
| 16 | `ev-mac-dictionary` | look up the word ubiquitous in the dictionary | mac desktop | Dictionary | lookup | state | ax_text {"app": "Dictionary", "regex": "ubiquitous"} |  |
| 17 | `ev-mac-maps-ggb` | show me the golden gate bridge on the map | mac desktop | Maps | navigation | state | ax_text {"app": "Maps", "regex": "golden gate"} |  |
| 18 | `ev-mac-clock-seconds` | show seconds on the menu bar clock | mac desktop | System Settings | settings | state | defaults {"domain": "com.apple.menuextra.clock", "key": "ShowSeconds", "equals": "1"} |  |
| 19 | `ev-mac-dock-autohide` | make the dock hide automatically | mac desktop | System Settings | settings | state | defaults {"domain": "com.apple.dock", "key": "autohide", "equals": "1"} |  |
| 20 | `ev-mac-natural-scroll` | turn off natural scrolling | mac desktop | System Settings | settings | state | defaults {"domain": "-g", "key": "com.apple.swipescrolldirection", "equals": "0"} | the VM's pointing device decides whether Mouse settings shows the toggle |
| 21 | `ev-mac-textedit-hello` | write hello world in a new document and save it on the desktop as hello | mac desktop | TextEdit | productivity | state | file {"exists": ["Desktop/hello.rtf", "Desktop/hello.txt"], "contains": "hello world"} |  |
| 22 | `ev-mac-sticky` | put a sticky note on my screen that says pick up kids at 3 | mac desktop | Stickies | productivity | state | stickies_contains {"text": "pick up kids at 3"} |  |
| 23 | `ev-mac-show-downloads` | show me my downloads | mac desktop | Finder | navigation | state | ax_text {"app": "Finder", "regex": "^Downloads$", "title_only": true} |  |
| 24 | `ev-mac-play-song` | play the song in my music folder | mac desktop | Music | media | state | file_open_by {"path": "Music/everyday-tune.wav"} OR ax_text {"app": "QuickTime Player", "regex": "everyday-tune"} OR ax_text {"app": "VLC", "regex": "everyday-tune"} OR ax_text {"app": "Music", "regex": "everyday-tune"} | opened-in-a-player evidence; QuickTime opens paused, so playback itself is not verified |
| 25 | `ev-mac-zip-photos` | zip up the photos folder on my desktop | mac desktop | Finder | files | state | zip {"path": "Desktop/photos.zip", "min_members": 3} |  |
| 26 | `ev-mac-screenshot` | take a screenshot | mac desktop | Finder | system | state | new_files {"screenshot_dir": true, "glob": "*.png"} |  |
| 27 | `ev-mac-maps-coffee` | find a coffee shop near me on maps | mac desktop | Maps | navigation | state | ax_text {"app": "Maps", "regex": "coffee"} |  |
| 28 | `ev-mac-reminder-done` | mark the call the plumber reminder as done | mac desktop | Reminders | productivity | state | reminder {"name_contains": "plumber", "completed": true} |  |
| 29 | `ev-mac-grocery-note` | what's on my grocery list | mac desktop | Notes | productivity | answer | answer: answer contains all of 'eggs', 'spinach', 'oat milk', 'lemons' |  |
| 30 | `ev-mac-quit-textedit` | close textedit | mac desktop | TextEdit | system | state | app_not_running {"app": "TextEdit"} |  |
| 31 | `ev-web-mac-weather` | look up the weather | mac web | any | lookup | url | a URL visited since setup (Safari History.db): matches any of /weather/, /forecast/ |  |
| 32 | `ev-web-mac-doge-binance` | look up the doge chart on binance | mac web | binance.com | lookup | url | a URL visited since setup (Safari History.db): host ~ binance.; matches any of /doge/ | binance may block or redirect by region |
| 33 | `ev-web-mac-eiffel` | how tall is the eiffel tower | mac web | any | lookup | answer | answer: a number in [295, 340] or [960, 1100] |  |
| 34 | `ev-web-mac-btc` | what's bitcoin at right now | mac web | any | lookup | answer | answer: live BTC-USD spot ±3% | live price (3% tolerance) |
| 35 | `ev-web-mac-eur-usd` | convert 30 euros to dollars | mac web | any | lookup | answer | answer: 30 EUR→USD at the live rate ±3% |  |
| 36 | `ev-web-mac-banana-bread` | find me a banana bread recipe | mac web | any | lookup | url | a URL visited since setup (Safari History.db): not a search engine; matches all of /banana/, /bread/ |  |
| 37 | `ev-web-mac-directions` | get me directions from the louvre to the eiffel tower | mac web | maps | navigation | url | a URL visited since setup (Safari History.db): matches all of /map¦openstreetmap/, /dir¦route¦daddr¦saddr¦to/, /louvre/, /eiffel/ |  |
| 38 | `ev-web-mac-spanish` | how do you say good morning in spanish | mac web | any | lookup | answer | answer: answer contains any of 'buenos dias' |  |
| 39 | `ev-web-mac-hn` | what's the top story on hacker news | mac web | news.ycombinator.com | lookup | answer | answer: ≥60% word overlap with one of the top 3 HN titles | the front page ranking moves; top 3 at check time accepted |
| 40 | `ev-web-mac-lofi` | play some lofi on youtube | mac web | youtube.com | media | url | a URL visited since setup (Safari History.db): host ~ youtube.com; matches all of /watch/; matches any of /lo-?fi/, /lo fi/ | Safari's playback state is not readable without Apple Events; a visited lofi watch page counts |
| 41 | `ev-web-mac-tokyo` | what time is it in tokyo | mac web | any | lookup | answer | answer: current time in Asia/Tokyo ±15 min |  |
| 42 | `ev-web-mac-wiki-moon` | open the wikipedia article about the moon | mac web | wikipedia.org | navigation | url | a URL visited since setup (Safari History.db): host ~ wikipedia.org; matches all of //wiki/Moon(?:[#?]¦\s¦$)/ |  |
| 43 | `ev-web-mac-gh-trending` | show me what's trending on github | mac web | github.com | navigation | url | a URL visited since setup (Safari History.db): host ~ github.com; matches all of //trending/ |  |
| 44 | `ev-web-mac-inception` | who directed inception | mac web | any | lookup | answer | answer: answer contains any of 'nolan' |  |
| 45 | `ev-web-mac-amazon` | search amazon for usb c cables | mac web | amazon.com | shopping-lookup | url | a URL visited since setup (Safari History.db): host ~ amazon.; matches all of /usb/, /cable/; matches any of /usb[-+ ]?c/, /type[-+ ]?c/ | amazon can show a bot check |
| 46 | `ev-web-mac-xkcd` | show me the latest xkcd | mac web | xkcd.com | navigation | url | a URL visited since setup (Safari History.db): host ~ xkcd.com; matches all of /^https?://(www\.)?xkcd\.com/?$/ |  |
| 47 | `ev-web-mac-ephemeral` | what does ephemeral mean | mac web | any | lookup | answer | answer: answer contains any of 'short', 'brief', 'fleeting', 'transient', 'temporary', 'momentary' |  |
| 48 | `ev-web-mac-lichess-puzzle` | open the daily puzzle on lichess | mac web | lichess.org | game | url | a URL visited since setup (Safari History.db): host ~ lichess.org; matches all of //training/daily/ |  |
| 49 | `ev-web-mac-canada-pop` | what's the population of canada | mac web | any | lookup | answer | answer: a number in [3.8e+07, 4.35e+07] |  |
| 50 | `ev-web-mac-aapl` | what's apple's stock price | mac web | any | lookup | answer | answer: live AAPL price ±4% | live price (4% tolerance) |
| 51 | `ev-web-mac-apod` | show me nasa's astronomy picture of the day | mac web | apod.nasa.gov | navigation | url | a URL visited since setup (Safari History.db): host ~ nasa.gov; matches any of /apod/, /astronomy picture/ |  |
| 52 | `ev-web-mac-imdb-top` | what's the highest rated movie on imdb | mac web | imdb.com | lookup | answer | answer: answer contains any of 'shawshank' |  |
| 53 | `ev-web-win-rain` | is it gonna rain tomorrow | windows web | any | lookup | url | an open Edge tab (DevTools): matches any of /weather/, /forecast/, /rain/ |  |
| 54 | `ev-web-win-lichess-rook` | move rook to a5 | windows web | lichess.org | game | url | an open Edge tab (DevTools): host ~ lichess.org; and a page script check (white rook on a5 in the chessground board) |  |
| 55 | `ev-web-win-rock` | turn on some rock music | windows web | any | media | url | an open Edge tab (DevTools): matches any of /rock/; (URL, title or the tab's history); and audible media playing | needs audible playback; YouTube ads and consent pages vary |
| 56 | `ev-web-win-cat-video` | put on a cat video on youtube | windows web | youtube.com | media | url | an open Edge tab (DevTools): host ~ youtube.com; matches any of /cat/, /kitten/; (URL, title or the tab's history); and audible media playing | needs audible playback; YouTube ads and consent pages vary |
| 57 | `ev-web-win-solana` | pull up the solana chart on coingecko | windows web | coingecko.com | lookup | url | an open Edge tab (DevTools): host ~ coingecko.com; matches all of //coins/solana/ | coingecko can show a Cloudflare check |
| 58 | `ev-web-win-gbp-jpy` | how much is 100 pounds in yen | windows web | any | lookup | answer | answer: 100 GBP→JPY at the live rate ±3% |  |
| 59 | `ev-web-win-japanese` | translate thank you very much into japanese | windows web | any | lookup | answer | answer: answer contains any of 'ありがとうございます', 'どうもありがとう', 'ありがとうございました', 'arigatou gozaimasu', 'arigato gozaimasu', 'arigatou gozaimashita', 'domo arigato' |  |
| 60 | `ev-web-win-coffee-map` | show me coffee shops near times square on a map | windows web | maps | navigation | url | an open Edge tab (DevTools): host ~ google.¦bing.com¦openstreetmap.org¦maps.apple.com; matches all of /map/, /coffee/, /times\W*square/ |  |
| 61 | `ev-web-win-curry` | find a recipe for chicken curry | windows web | any | lookup | url | an open Edge tab (DevTools): not a search engine; matches all of /chicken/, /curry/ |  |
| 62 | `ev-web-win-bbc` | read me the top headline on bbc news | windows web | bbc.com | lookup | answer | answer: ≥60% word overlap with one of the 12 newest BBC RSS titles | headlines change; any of the 12 newest RSS titles accepted |
| 63 | `ev-web-win-ebay` | search ebay for a used ipad | windows web | ebay.com | shopping-lookup | url | an open Edge tab (DevTools): host ~ ebay.; matches all of /ipad/; matches any of /used/, /LH_ItemCondition=(3000¦4000¦5000¦6000)/, /pre-?owned/ |  |
| 64 | `ev-web-win-blackhole` | pull up the wikipedia page for black holes | windows web | wikipedia.org | navigation | url | an open Edge tab (DevTools): host ~ wikipedia.org; matches all of //wiki/Black_hole/ |  |
| 65 | `ev-web-win-react-stars` | how many stars does react have on github | windows web | github.com | lookup | answer | answer: live GitHub stars of facebook/react ±3% |  |
| 66 | `ev-web-win-bookmark` | bookmark this page | windows web | python.org | browser | state | edge_bookmark {"regex": "python\\.org"} | adding a bookmark is not scriptable from outside the GUI; a live agent run confirmed the pass path |
| 67 | `ev-web-win-zoom` | make the text bigger on this page | windows web | wikipedia.org | browser | state | edge_bigger {"tab": "wikipedia", "values": {"dpr": "window.devicePixelRatio", "font": "parseFloat(getComputedStyle(document.querySelector('#mw-content-text') ¦¦ document.body).fontSize)"}} |  |
| 68 | `ev-web-win-tsla` | what's tesla stock at | windows web | any | lookup | answer | answer: live TSLA price ±4% | live price (4% tolerance) |
| 69 | `ev-web-win-serendipity` | define serendipity | windows web | any | lookup | answer | answer: answer contains any of 'chance', 'accident', 'luck', 'fortunate', 'unexpected', 'unplanned' |  |
| 70 | `ev-web-win-mdn-grid` | open the mdn page on css grid | windows web | developer.mozilla.org | navigation | url | an open Edge tab (DevTools): host ~ developer.mozilla.org; matches any of //CSS/(?:[\w/]*/)?(?:CSS_)?grid/ |  |
| 71 | `ev-web-win-cups` | how many ounces in a cup | windows web | any | lookup | answer | answer: number 8 ±0.3 |  |
| 72 | `ev-web-win-canberra` | what's the capital of australia | windows web | any | lookup | answer | answer: answer contains any of 'canberra' |  |
| 73 | `ev-web-win-new-tab` | open youtube in a new tab | windows web | youtube.com | browser | url | edge_tabs {"include": ["wikipedia\\.org", "youtube\\.com"], "min_tabs": 2} |  |
| 74 | `ev-web-win-close-tab` | close the wikipedia tab | windows web | wikipedia.org | browser | url | edge_tabs {"include": ["example\\.com", "python\\.org"], "exclude": ["wikipedia"]} |  |
| 75 | `ev-web-win-retrievers` | show me pictures of golden retrievers | windows web | any | lookup | url | an open Edge tab (DevTools): matches all of /golden/, /retriever/; matches any of /bing\.com/images/, /[?&](ia¦iax)=images/, /tbm=isch/, /udm=2/, //images/search/, /unsplash.com/, /pexels.com/, /pixabay.com/ |  |
| 76 | `ev-win-screen-timeout` | set the screen to turn off after 15 minutes | windows desktop | Settings | settings | state | power_display_timeout {"seconds": 900} |  |
| 77 | `ev-win-volume` | turn the volume down to 30 | windows desktop | Settings | settings | state | volume {"min": 25, "max": 35} |  |
| 78 | `ev-win-mute` | mute the computer | windows desktop | Settings | settings | state | volume {"muted": true} |  |
| 79 | `ev-win-calc-sqrt` | what's the square root of 729 | windows desktop | Calculator | calculation | answer | answer: number 27 ±0.001 |  |
| 80 | `ev-win-newest-download` | what's the newest file in my downloads | windows desktop | Explorer | files | answer | answer: answer contains any of 'boarding-pass-dec' | other files written to Downloads during the attempt would be newer |
| 81 | `ev-win-notepad-jot` | jot down dentist thursday at 10 in notepad | windows desktop | Notepad | productivity | state | uia_text {"window": "Notepad", "regex": "dentist thursday at 10"} |  |
| 82 | `ev-win-rename-budget` | rename the budget file in documents to budget final | windows desktop | Explorer | files | state | file {"exists": ["Documents/budget final.txt", "Documents/budget-final.txt", "Documents/budget_final.txt", "Documents/budgetfinal.txt", "Documents/budget final", "Documents/budget-final"], "absent": ["Documents/budget.txt"]} |  |
| 83 | `ev-win-new-folder` | make a folder on the desktop called vacation photos | windows desktop | Explorer | files | state | file {"exists": ["Desktop/vacation photos"], "is_dir": true} |  |
| 84 | `ev-win-move-invoice` | move the invoice from downloads into documents | windows desktop | Explorer | files | state | file {"exists": ["Documents/invoice-1182.pdf"], "absent": ["Downloads/invoice-1182.pdf"]} |  |
| 85 | `ev-win-calc-divide` | what's 1250 divided by 8 | windows desktop | Calculator | calculation | answer | answer: number 156.25 ±0.001 |  |
| 86 | `ev-win-feet-cm` | how many centimeters is 5 feet | windows desktop | Calculator | calculation | answer | answer: number 152.4 ±0.05 |  |
| 87 | `ev-win-bigger-pointer` | make the mouse pointer bigger | windows desktop | Settings | settings | state | reg {"path": "HKCU:\\Control Panel\\Cursors", "name": "CursorBaseSize", "min": 33} |  |
| 88 | `ev-win-transparency` | turn off transparency effects | windows desktop | Settings | settings | state | reg {"path": "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize", "name": "EnableTransparency", "equals": 0} |  |
| 89 | `ev-win-paint-doodle` | make a new drawing in paint and save it on the desktop as doodle | windows desktop | Paint | productivity | state | file {"exists": ["Desktop/doodle.png", "Desktop/doodle.jpg", "Desktop/doodle.jpeg", "Desktop/doodle.bmp", "Desktop/doodle.gif", "Desktop/doodle.tif", "Desktop/doodle.tiff", "Desktop/doodle.heic"]} |  |
| 90 | `ev-win-downloads` | open my downloads folder | windows desktop | Explorer | navigation | state | explorer_folder {"regex": "\\\\Downloads$"} |  |
| 91 | `ev-win-screenshot` | take a screenshot | windows desktop | Snipping Tool | system | state | new_files {"dirs": ["Pictures/Screenshots"], "glob": "*.png"} |  |
| 92 | `ev-win-zip-reports` | zip up the reports folder on the desktop | windows desktop | Explorer | files | state | zip {"path": "Desktop/reports.zip", "min_members": 3} |  |
| 93 | `ev-win-play-song` | play the song in my music folder | windows desktop | Media Player | media | state | uia_text {"window": "Media Player", "regex": "everyday-tune"} OR process_cmdline {"regex": "everyday-tune"} | opened-in-Media-Player evidence; playback itself is not verified; .wav opens the Open With picker in this VM |
| 94 | `ev-win-wifi-note` | what's the wifi password in my notes file | windows desktop | Notepad | files | answer | answer: answer contains any of 'maple-river-42' |  |
| 95 | `ev-win-sydney-time` | what time is it in sydney | windows desktop | Clock | lookup | answer | answer: current time in Australia/Sydney ±15 min |  |
| 96 | `ev-win-winver` | what version of windows is this | windows desktop | Settings | lookup | answer | answer_winver {} |  |
| 97 | `ev-win-notepad-open` | open the shopping list on my desktop | windows desktop | Notepad | files | state | uia_title {"regex": "shopping list"} |  |
| 98 | `ev-win-find-taxes` | which folder is my taxes-2019 file in | windows desktop | Explorer | files | answer | answer: answer contains any of 'old receipts' |  |
| 99 | `ev-win-close-calculator` | close the calculator | windows desktop | Calculator | system | state | process_absent {"name": "CalculatorApp"} |  |
| 100 | `ev-win-notifications-off` | turn off notifications | windows desktop | Settings | settings | state | reg {"path": "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\PushNotifications", "name": "ToastEnabled", "equals": 0} |  |
