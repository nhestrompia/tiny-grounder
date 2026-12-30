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
  "taxes-2025" to "taxes-2019". The task and its checker are otherwise identical; Haiku's records are kept.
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

RESULTS_PLACEHOLDER

## Tasks and checkers

TASKS_PLACEHOLDER
