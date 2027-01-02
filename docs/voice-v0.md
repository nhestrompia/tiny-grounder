# voice-v0: a fully local voice computer agent on tiny-grounder

You say a request. The agent does it on the computer (one of the benchmark VMs), then prints, and can say, what it
did and whether it checked the result. No cloud model runs at any point: speech is TinyASR (66 M params, int4, one
resident helper process, ~60 ms from speech end to text; Parakeet TDT stays a config option), the only language model is Gemma 4 E4B (Q4_K_M, llama.cpp, local; E2B in voice-v0), and every action goes through
tiny-grounder's MCP tools.

The desktop app talks to the engine daemon (`grounder-voice serve`): protocol, sidecar layout and setup are in
[voice-engine-protocol.md](voice-engine-protocol.md).

## Run it (current setup: voice-v5, Gemma 4 E4B, `planner/configs/voice-v5.toml`)

Everything runs on the host Mac. The only GUI it drives is the VM's (`--target mac-vm` or `--target win-vm`); the
host microphone is used only for push to talk. One shell for the model server, one for the agent.

```sh
cd <repo>                                        # this worktree
(cd planner && uv sync --extra speech)           # once: sounddevice (+ Parakeet ONNX, the optional recognizer)
planner/speech/tinyasr_helper/fetch.sh           # once: TinyASR crate + weights (pinned, sha256-checked), cargo build

# shell 1: the local E4B server on 127.0.0.1:8091. It takes /tmp/tg-llama.lock and refuses to start if another
# model server holds it; Ctrl-C stops the server and releases the lock. Ready in ~10 s.
tools/voice_serve.sh                             # = grounder-planner serve --config planner/configs/voice-v5.toml (-np 3); runs fetch.sh first (a no-op when done)

# shell 2: the agent. The VM credentials come from the existing env scripts (MACVM_*, winenv.sh);
# runs/voice/env.sh (local, not in git) sources them.
source runs/voice/env.sh
planner/.venv/bin/grounder-voice --target mac-vm --say       # push to talk: Enter, speak, Enter; Ctrl-C to quit
planner/.venv/bin/grounder-voice --target win-vm --say       # the same against the Windows VM
```

Other modes (all take `--target`):

```sh
grounder-voice --listen                                  # hands-free: no key per turn, talk over it to interrupt (voice-ux v1)
grounder-voice --once "make a note that says buy milk"   # one typed request, then exit
grounder-voice --typed                                   # type requests instead of speaking
grounder-voice --audio a.wav b.wav                       # 16 kHz mono WAV files instead of the microphone
grounder-voice --no-learn ...                            # don't read or write learned recipes (on by default)
grounder-voice --no-address-bar ...                      # strict mode, see below
grounder-voice recipes list|show ID|delete ID|clear
```

`--config` defaults to `planner/configs/voice-v5.toml` (rules, then the E4B grammar splitter, no free planner; the
server keeps 3 prompt slots: split, re-plan, other). One grounder-voice run opens one `tools/vm_mcp.py --session`
relay and keeps it for all its requests: the VM's lock (`/tmp/tg-macvm.lock` or `/tmp/tg-winvm.lock`) is held for the
session and released on exit and on Ctrl-C. A dropped connection is reopened once (a request that had not acted yet
is rerun; one that had acted asks to be said again). On Windows the relay carries its ssh and tunnels over one mux
master (`tools/sshmux`). `--fresh-session` brings back one relay per request. If another run holds the lock the
session waits. Each request ends with one line: `done-verified`, `done-unverified`, `asked: <question>` or
`blocked: <reason>`, plus timings (speech end → transcript, → first action, → done) and the path that handled each
step. Sessions are logged to `~/.grounder-voice/sessions.jsonl` (no audio is kept).

Shell skills (voice-v5): volume, mute, dark mode, screenshots, reminder completion and a few file and Maps checks run
as commands in the VM's logged-in session (`tools/vm_shell.py`: osascript on the Mac, PowerShell without admin on
Windows), inside the session that holds the VM lock. `--target mac-vm|win-vm` sets `GROUNDER_VOICE_SHELL` itself;
unset it (or set it empty) to run GUI-only. The benchmark passes it the same way (`runs/voice/bench5.sh`, local).

Windows: the VM's sshd resets new tunnels after several in a row; `--session` puts `tools/sshmux` (an ssh/scp shim:
one ControlMaster connection, forwards carried over it, 0.3 s between new connections) first on PATH by itself.

Stop everything: Ctrl-C in shell 2 (the relay releases the VM lock when it exits), then Ctrl-C in shell 1 (the
server exits and `/tmp/tg-llama.lock` is removed). Check: `ls -d /tmp/tg-*.lock` lists nothing of yours, and
`LC_ALL=C pgrep -fl llama-server` is empty. Remove a lock by hand only when no process is running that holds it
(the `owner` file inside names it).

Checked on Dec 31 with typed requests: Mac "make a note that says buy fresh bread" (done-verified, 0 model calls, first
action 0.8 s, done 2.4 s); Mac spoken clip "um, open my documents folder" (ASR 84 ms, done-verified, done 4.7 s);
Windows "what's the weather in Lisbon" (done-verified with the reading, 1 model call, MCP setup 3.2 s, done 9.0 s).
Each check released its VM lock; the server was stopped and `/tmp/tg-llama.lock` removed afterwards.

### What to expect today

Works well (most dev and benchmark passes):
- Mac: notes and reminders; open, new folder, rename, move, copy for items in a named folder ("in Downloads");
  "open my <file>" with no folder (the front folder, then a home search; it asks when several match); timers, alarms, calendar events (Clock and Calendar); opening apps and common Settings panes.
- Windows web (Edge): weather, unit and currency conversions, "search X", "open X on <site>", play a video on a
  named site, new tab, bookmark this page.
- Windows Settings toggles that exist on the unactivated VM: clipboard history, scroll bars, animations,
  Do not disturb.

Known to fail or be unreliable:
- Reading facts off a page (prices, tips, definitions, numbers in prose), on both OSes: v4 reads tables and OCR and
  copies only a value of the asked type, so it rarely invents one, but it often ends done-unverified.
- Volume and mute on the Mac (the slider doesn't take the value).
- Windows desktop file operations (Explorer shows extensions, names don't match); the Windows no-folder search is
  untested.
- Windows Personalization settings (disabled: the VM isn't activated), games (chess moves), multi-site
  comparisons, and anything that needs more than 6 steps or 2 re-plans.
- macOS autocorrect can change typed note text; the agent then says done-unverified rather than claiming success.
- A request it can't split into known steps becomes a question (`asked: ...`); rephrasing as one action helps.

In the everyday benchmark the agent is `planner:planner/configs/voice-v4.toml` (product mode); the older
`voice-v0.toml` / `voice-v0-strict.toml` (E2B) still work and set `planner.mode = "voice"` too.

## Architecture: the model chooses, it never plans freely

```
speech ─ Parakeet ─ transcript ─ cleanup ─┬─ URL intents (one-step plans, no model)
                                          ├─ step grammar  ──┐
                                          └─ E2B split (json_schema, last resort)
                                                             ▼
                              step executor on tiny-grounder (rule resolve → skill macro → E2B pick)
                                                             ▼
                                finish rule (every step settled on a receipt) → done / hand over
```

1. **Cleanup** (`assistant/cleanup.py`): fillers, stutters, politeness, and spoken corrections ("open notepad,
   actually open file explorer" → "open file explorer"; "at 5, sorry, at 6" replaces the prepositional phrase).
2. **URL intents** (`assistant/steps.py: web_intent`): weather, conversions, translations, definitions, directions,
   places, prices and charts, music and video, news, encyclopedia lookups, site searches. Each becomes a one-step
   plan `open(url)` plus `read(...)` for questions or `click(first_result)` for "play". Written from general
   knowledge of what people ask voice assistants, not from the benchmark (see "Fairness").
3. **Step grammar**: splits on and/then/commas only before a known verb, maps verbs to step types (`open`, `go_to`,
   `search`, `click`, `type`, `toggle`, `select`, `set_value`, `read`, `save`, `save_as`, `rename`, `replace`,
   `copy`, `move`, `menu`, `confirm`, ...). Typed text comes only from the request's own words, with its original case
   and punctuation.
4. **Model split**: only when the grammar can't parse the request, one E2B call with a json_schema response returns
   `[{type, args}]`; a step whose text isn't in the request is refused.
5. **Executor** (`assistant/session.py: VoiceSession`): candidates come from `find` and receipts, never a screenshot.
   **Lexical matching picks by default**: a control acts only when its label is the step's word, or a label the alias
   skill (below) names for that word, and exactly one such label is on screen. Before deciding there is none, a
   virtualized list (the macOS Settings sidebar shows ~19 of its ~35 rows) is scrolled and re-read, bounded by the
   list's own scroll range (at most 6 pages). If there is still no match, the agent **asks**. E2B never acts on its
   pick; it only fills the suggestion in the question ("I can't find 'alerts' here. Did you mean 'Notifications'?").
   The skills library runs as step-level macros (save/save_as, rename, menu paths, select_option, replace/append
   text, copy/move file) with their false-success guards. Toggles read the state first and do nothing if it already
   matches. Every act must show a change in its receipt; `read` must quote the screen.
6. **Finish rule**: done-verified only when every step settled with a confirming receipt, and the skills planner's
   goal-derived postcondition still runs (a verified plan only covers the case where the goal's wording maps to no
   skill kind, e.g. "use light mode"). A step that doesn't settle hands the request to the E2B skills planner with
   the same guards (`voice_planner_fallback`), and that is logged as path `planner`.
7. **Learned recipes** (`assistant/memory.py`, `~/.grounder-voice/recipes.jsonl`, never committed): step memory
   (window signature + step type + normalised target → resolved label/role/ancestors, never refs) and request memory
   (slotted pattern → step list). Values are slots, not text; secure fields and passwords are never stored. A
   verified hit raises confidence, a failure lowers it, two failures delete the entry. A pattern seen 3+ times is
   written to `~/.grounder-voice/learned/` as a candidate skill marked "review: not enabled"; it is never loaded
   automatically. **Learning is off in every benchmark config** (`voice_learn = false`), and a test enforces it.

Every step logs its path: `url`, `rule`, `alias`, `skill`, `memory`, `confirmed`, `ask`, `planner`. The trace also
records each alias expansion used (`voice_alias`), each question asked (`voice_ask_pending`), each confirmation and
whether it was learned or rejected (`voice_ask_confirmed`, `voice_alias_learned`, `voice_alias_rejected`), and list
scrolls (`voice_scroll_list`). Those pairs are training data for a small local label matcher later.

### Picking a control: lexical first, aliases as data, asks that teach

**Why lexical.** I collected 20 pick cases from the Mac run traces (a spoken word, the candidate labels on screen, the pane the
request meant) and compared pickers offline (`tools/pick_compare.py`, no VM):

| picker | right | asked (gold was a label) | wrong |
|---|---|---|---|
| (a) E2B json_schema pick over all candidates | 3 | 0 | 17 |
| (b) lexical: exact/normalised label, else ask | 11 | 4 | 5 |
| tiny-grounder ranker m-s2, top-1 above its null score | 1 | 1 | 18 |
| tiny-grounder ranker xs-s0, top-1 above its null score | 10 | 0 | 10 |
| ranker xs-s0 blended with lexical (alpha 8) | 7 | 0 | 13 |
| (c) m-s2 top-3 + E2B | 8 | 1 | 11 |
| (c) blend top-3 + E2B | 8 | 1 | 11 |
| (c) xs-s0 top-3 + E2B | 9 | 1 | 10 |

In 9 of the 20 cases no candidate was right (the gold answer is "none"), so "right" includes correctly refusing.

The trained rankers are web-trained and don't know OS synonyms; E2B is worse than chance among ~35 similar labels. A
wrong click that verifies is the worst outcome (it looks like success), so lexical with an ask wins.

**Alias skill** (`skills/library/aliases.json`, a data file, not code). It maps spoken words to the labels each OS
actually shows, per app: on macOS System Settings battery → Battery | Energy, voice assistant → Siri | Apple
Intelligence & Siri, background → Wallpaper, search → Spotlight, users → Users & Groups, privacy → Privacy & Security;
on Windows Settings battery → Power & battery, background → Background | Personalization, users → Accounts | Other
users, and so on. **Where the entries came from:** every entry was written from general knowledge of the section names
Apple (macOS 15–26 System Settings) and Microsoft (Windows 11 Settings) publish, plus common everyday words for them.
None was taken from benchmark task text or checkers; the leakage test covers this file too. Lexical matching runs on
the request's word plus its expansions.

**Learning from asks.** When the user answers the question ("yes", or "no, I meant Sound"), the agent clicks that
label, then checks the **original request's** goal-derived postcondition on the landed pane. Only when it holds is the
alias stored in the local recipe store (phrase → label, per app; same confidence and demotion as step memory: a failed
hit lowers it, two failures delete it). A confirmed click that doesn't satisfy the request stores nothing and says so.
The next time the phrase comes up, the learned alias acts directly with no model call.


### Address bar: product mode and strict mode

Typing a site address (scheme-less, e.g. `duckduckgo.com/?q=...`) into the browser's address bar is a normal
product feature, and product mode uses it. It is also a shortcut a GUI-only agent doesn't take, so strict mode
(`--no-address-bar`, `voice-v0-strict.toml`) never types an address: it uses the browser's default search from the
address bar with the request's words, then the site's own search box. Both modes ran on the everyday web tasks; the
strict number is the one to compare with native Haiku.

## Fairness: what the benchmark saw and when

- Intents and grammar were written from general knowledge of what people ask voice assistants, without reading
  `everyday/tasks.json` or its checkers. `test_no_benchmark_leakage_in_intent_code` fails if the assistant package or
  its tests contain a benchmark task id or an exact task phrasing. It caught two of my own comments during this work.
- It is not a clean held-out run. An aborted first dev pass (Win web and Mac desktop) showed failures by task, and
  some generic fixes followed: question requests get a read step, "turn on <media>" plays, the weather answer kind.
  Later the orchestrator asked me to look at the first failures of each frozen pass before going on. The systematic
  bugs found that way were fixed and the pass restarted from task 1:
  - keys sent to the wrong window;
  - the YouTube consent dialog outside the screen read;
  - the launch retry;
  - substring place matches.
  Each fix is generic, with a unit test, and is listed in the git log.
- **The Mac everyday number below is the recorded held-out result. Everything run after it is post-hoc** and sits in
  its own table.

## Results

Typed mode (the request text goes in as if transcribed), on the benchmark VMs, against the existing records of
native Haiku 5.5 with tiny-grounder (the same harness; no Haiku was run on this branch) and plain E2B (the skills
planner). Each run reports pass / false successes / median wall seconds on the tasks they share.

### macOS desktop, everyday (30 tasks), frozen commit 61b63770: the held-out number

| agent | pass | false successes | median s |
|---|---|---|---|
| **voice-v0** | **1/30 (3%)** | **5** | 9.2 |
| Haiku 5.5 + tiny-grounder | 26/30 (87%) | 2 | 16.3 |
| plain E2B skills planner | 0/30 | 0 | 6.3 |

Paths: the step compiler handled 5 of 30 without the E2B planner (1 with no model call at all); 25 fell back to the
E2B skills planner, which rarely recovers. That ratio is the health metric of this approach, and on the Mac it is
poor. The 5 false successes came from the old voice finish rule ("every planned step verified") on plans that fell
short of the request: an app opened but not the named item, a window closed but the app still running, an answer
read from the front window's title instead of the named item. That rule is gone. Done is now gated on the
skills planner's goal-derived postcondition (`skills/intents.py`), with the spoken shapes added behind `spoken=True`
(quit an app, open a named item, answer from a named item, spoken settings). The skills planner's own intents are
unchanged, and a test checks that.

### Windows web (product and strict), Windows settings, Windows half of the spoken demo, frozen commit cf41fde2

Run on Dec 30, after the admin PowerShell window was closed. The scope was cut after the web result: the 20 Windows
dev requests were skipped, because they are post-hoc and would not change the decision. No fixes were made in this
round.

**Windows web, 23 tasks, every record valid** (0 transport resets, 0 dead-server files):

| | pass | false successes | median wall | median tool calls | model calls | handled by the compiler (no planner hand-over) | cost |
|---|---|---|---|---|---|---|---|
| product | 3/23 (13%) | 5 | 7.1 s | 17 | planner turns median 3 (103 total) + 12 compiler model reads | 7/23 (30%) | $0 |
| strict | 3/23 (13%) | 6 | 14.1 s | 20 | planner turns median 5 (99 total) + 18 compiler model reads | 7/23 (30%) | $0 |
| Haiku (same tasks) | 14/23 (61%) | 4 | 12.8 s | 8 | median 9 turns | n/a | $0.097 |

voice-v0 loses clearly on pass rate and on false successes. Product's shorter median wall time comes from failing
early, not from speed. Root causes, read from the records after the run:

1. **Self-verifying model reads (most of the false successes):** the compiler's `model_read` step accepts its own
   answer. A page title read back as the answer, or the word "text" for a unit question, counts as verified.
2. **Tab rules fail to open:** the new-tab and close-tab rules end in `open_failed`.
3. **Planner hand-overs:** 16/23 tasks go to the E2B planner, which rarely finishes; most of those runs end without
   `done` or with a `blocked` question.

**Harness item (separate from the agent):** the first pass of each mode lost 13 tasks to "Connection reset by
192.168.64.2 port 22" while setting up the MCP tunnel (0 calls, 0.4 s). There are two problems here:
- everyday.bench's `INFRA_PATTERNS` matches "Connection reset by peer" but not "Connection reset by <host> port", so
  it recorded these as agent results and never retried them;
- each task's `ssh -N -L` tunnel opened a fresh TCP connection, and the connection limit in front of the guest's sshd
  resets those after a few tasks. The guest was clean (3 sshd processes, 1 established connection).

The run-local ssh shim now carries the forward over the live ssh master (`-O forward`, held until TERM, then
`-O cancel`). Each invalid task then got one valid run; the voided records are kept aside.

**Windows settings check (4 registry-checked requests): 0/4, 1 false success.** Edge, left in front by the web bench,
stayed the front window: the Settings app never took focus.
- dark appearance: verified itself off an Edge window-title change (false success);
- clipboard history: compiled to the old toggle rule instead of the settings step, and searched Edge;
- 24-hour time and scroll bars: the pane wasn't found ("no control here is 'General'").

**Windows half of the spoken demo (5 `say` clips): 1/5.**
- ASR heard 4/5 correctly. "quit note pad" was heard as "Quick Notepad".
- Timing: 53–106 ms from speech end to transcript, 2.7–2.9 s from speech end to the first action.
- The text file request passed. Open Documents, new folder and clipboard history fell through to the planner and
  didn't finish.

### Post-hoc (after the done-rule, learning and candidate fixes): Mac dev split, frozen commit 59f0

The skills planner's Mac dev tasks (`demo/macapps/tasks.json`, split `dev` in `configs/planner-splits.json`; 30
run, 2 with a failed VM setup), one task per Mac lock hold. They are post-hoc: run after the fixes, not held out.

| agent | valid | pass | false successes | median s | handled by the step compiler |
|---|---|---|---|---|---|
| voice-v0 (59f0) | 27 | 1 | 0 | 14.0 | 0 of 26 traced (all fell back to the E2B planner) |
| plain E2B skills planner (v3, from `docs/planner-skills.md`) | 29 | 1 | 0 | — | — |

These goals are written, not spoken ("Open the TextEdit document … and …"), so the voice grammar parses none of them,
and voice-v0 is the E2B skills planner plus a failed first look. The pass was mainly a regression check of the new
done rule (no false successes), not a measure of the voice path.

### Desktop dev split: step-compiler coverage (Mac), commits 428b → 33da8dae

`tools/voice_dev_tasks.json` holds 40 spoken desktop requests (20 macOS, 20 Windows). Each has its own setup, check
and cleanup, and `tools/voice_dev.py` runs them one per VM lock hold.

**Where the requests came from.** I wrote all 40 from everyday phrasing ("rename budget draft to budget final",
"put the photo list in the archive folder", "remind me to water the plants"). None was copied from the everyday
benchmark's tasks or its held-out families. I checked overlap mechanically, printing only scores and never the bench
text. Five requests scored a word Jaccard of 0.5 or more, so I rephrased them; the highest overlap is now 0.45.
Windows has no Reminders app, so its two reminder slots became one more new-folder request and one more open-folder
request.

**It is a dev split.** I changed the code while looking at these tasks' traces, so the "after" row measures coverage,
not generalization. The held-out number is the single everyday Mac rerun at the end.

| run | pass | false successes | handled by the step compiler (no planner) | model calls | median s |
|---|---|---|---|---|---|
| before (428b) | 5/20 | 0 | 9/20 (1 of them passed) | 14 | 6.9 |
| after (33da8dae) | **20/20** | 0 | **20/20** | **0** | 3.8 |

What changed:

- **New step kinds:**
  - open a user folder (Finder's Go shortcuts, else the sidebar);
  - open an item (select it, open it, raise its window by name);
  - find a file (the window's search; it must be the exact file, and a near name asks);
  - new folder in a named place;
  - duplicate;
  - move to a user folder (copy, open the folder, paste-move);
  - add a note or reminder (`create_new`);
  - a new text file (`append_text` + `save_as`).
- **Grammar:** spoken shapes such as "change the name of X to Y", "put X in the Y folder", "make a copy of X",
  "open notes and add X" and "set up a receipts folder on my desktop".
- **Done gate:** spoken file intents, so it checks these requests too. They are parsed from the request text, not
  taken from the compiler's steps.
- **Keys:** all go through one helper. A row key is batched after selecting the row. Windows never gets a keyless key.

Problems the passes found in the harness, not the agent:

- **Finder window state.** The first baseline attempt clicked rows without usable on-screen bounds. Its Finder
  windows lacked the Mac bench's list view and fixed bounds. Fixed, and that attempt was discarded.
- **Dead model server.** That attempt's planner fallbacks also hit a model server that had died. It was discarded
  whole; 10 tasks were affected. Since then a keeper restarts the server under the llama lock if `/health` fails,
  and the runner waits for `/health` before each task. A task that hits a dead server is scored INVALID and rerun
  once (0 so far).
- **Search check.** The Finder search check read `name of selection`, which errors on a list. Two right selections
  were therefore scored as false successes, and the check was fixed.
- **System alert.** An alert ("You can't open the application because it is not responding.") was covering Finder.
  I dismissed it with its only button, OK.
- **Decoy folder.** A `~/taxes 2026` folder from Dec 28 predates these runs and was left alone. It is a real-world
  decoy, and an exact-name rule now handles it.

Windows dev: skipped in the final round (post-hoc; it would not change the decision).

### Post-hoc: Mac everyday desktop again, frozen commit 59f0

The same 30 everyday Mac tasks, rerun after the done-rule and learning fixes. **Post-hoc, not held out:** these tasks
had already been seen once (as results, never as task text while writing intents). The headline stays the 61b63770 row.

| run | pass | false successes | median s | no model call, no planner | handed to the E2B planner |
|---|---|---|---|---|---|
| voice-v0 59f0 (post-hoc) | 1/30 | 2 | 8.0 | 2 | 27 |
| Haiku (reused, shared tasks) | 26/30 | 2 | 16.3 | — | — |

The 2 false successes were both done-rule gaps, and both were fixed in ceef1c31:

- an open of "my X" landed on another window but passed;
- a read answered with a window title.

In each case the request's own words, carried in a step's arguments, counted as proof that the item was shown. Since
ceef1c31 only what a verified step showed counts.

### Post-hoc: Mac everyday desktop, final frozen row, commit b87fa310

The single final post-hoc Mac row. It ran on a frozen worktree at **b87fa310**. That commit is docs only on top of
33da8dae, so the code is that of the desktop dev split's "after" run. Learning was off and each task ran as a fresh
process. The same 30 tasks were used, so this row is post-hoc, not held out. No Mac-path code was changed from its
traces.

| run | pass | false successes | median s | handled by the compiler (no model call, no planner) | handed to the E2B planner | E2B calls (total) |
|---|---|---|---|---|---|---|
| voice-v0 b87fa310 (post-hoc) | 4/30 | 1 | 13.7 | 4 | 17 | 21 |
| voice-v0 59f0 (post-hoc) | 1/30 | 2 | 8.0 | 2 | 27 | — |
| Haiku (reused, shared tasks) | 26/30 | 2 | 16.3 | — | — | — |

- **What passed:** the 4 passes were all compiled steps: a note, a quit, a reminder and opening a folder, in 1.1–9.7 s.
- **The false success:** a web fact read, where E2B's read gave the wrong answer.
- **The model server:** it never died during the run, so no task was invalid and nothing was rerun.
- **Against the dev split:** its 20/20 does not carry over. The macros match the dev phrasings far better than
  held-out ones.

Bugs this row showed, written down and **not fixed** (fixing them would make the row a tuning set):

1. URL intents on the desktop surface (maps, music, weather) fail at the open step.
2. The System Settings set and toggle skills return `not_found`: appearance, sound, scrolling, the clock, alarms and
   timers. This is the largest group.
3. The file macros miss held-out phrasings of new folder, rename, move, zip, and open or write into a document.
4. The Dock, dictionary and sticky-note requests stop in the search skill (`unsupported`/`not_actionable`) or in an
   ask.
5. One wrong E2B read answer, which counted as a false success.

### Spoken demo, Mac half (commit b87fa310)

Five spoken requests went end to end through the real speech path. Each request is a macOS `say` clip at 16 kHz,
passed to `grounder-voice --audio`, and goes through:

1. Parakeet ASR;
2. cleanup;
3. the step compiler;
4. the executor on the Mac VM.

Each request ran under one Mac lock hold, with learning off. The requests are new phrasings, not dev-split text. The
clips are not committed. "First action" is from the end of speech to the first tool dispatch; "done" is from the end
of speech to the final result. Model load (Parakeet and the MCP server) happens before the speech ends and is not in
these times. The MCP connection setup (0.5–0.7 s) is included.

| said | heard (Parakeet) | ASR ms | first action ms | done ms | path | E2B calls | checked in the VM |
|---|---|---|---|---|---|---|---|
| "um, open my documents folder" | Um, open my documents folder. | 77 | 733 | 2149 | rule | 0 | pass |
| "make a new folder called demo photos on the desktop" | Make a new folder called Demo Photos on the Desktop. | 106 | 649 | 4108 | skill | 0 | pass |
| "remind me to call the dentist" | Remind me to call the dentist. | 67 | 625 | 3426 | skill | 0 | pass |
| "take a note that says the demo works" | Take a note that says the demo works. | 76 | 616 | 19823 | skill | 0 | pass |
| "quit text edit" | Quit text edit. | 53 | 795 | 61612 | rule → planner | 0 | fail |

- **Result:** 4/5 passed, with 0 model calls and 0 false successes.
- **The failure:** ASR wrote "text edit" as two words, the quit rule didn't match it to the app "TextEdit", and the
  planner ended blocked after 62 s. App names need matching that ignores spaces. This is recorded, not fixed.
- **The slow note:** the note took 20 s because Notes opened slowly in the VM.

### Learning demo: asks that teach (Mac, 10 generic settings requests, two passes, scratch store), commit 428b129f

Ten requests, run twice on the Mac VM with learning on (`GROUNDER_VOICE_HOME` pointing at a scratch store). Five use
words that are in neither the pane labels nor the alias skill (alerts, sleep, parental controls, hearing, hot corners).
Five are controls: one matches its label (bluetooth), one uses a seeded alias (battery), and three are rows below the
fold of the virtualized sidebar (users, privacy, keyboard). After each question in pass 1, a scripted user answers
"yes" when the suggestion is the pane they mean, otherwise "no, I meant <pane>". The script is run-local and not
committed.

| pass | requests | asked | landed on the meant pane (window title) | model calls | median s |
|---|---|---|---|---|---|
| 1 | 10 | 5 (the 5 unknown words) | 5 controls; after the reply, 5/5 learned | 5 (one suggestion per question) | 1.2 (replies 0.7) |
| 2 | 10 | 0 | 10/10 | **0** | 0.84 |

E2B's suggestion was the right pane in 1 of 5 questions (parental controls → Screen Time). The other four
suggestions were "General" or "Menu Bar", so the scripted user had to name the pane. That is the point of
asking: a wrong guess costs one question, never a wrong action, and the answer is kept.

Three things this demo caught before it came out clean, all fixed:

1. **The sidebar reopens where it was left.** Rows above the visible window (Bluetooth, Energy) were invisible to a
   downward-only scroll. The list is now scrolled down, then up, until it stops moving.
2. **Scrolling past the match.** The scroll ran to the end and the row scrolled away before the click. It now stops on
   the page that shows the row.
3. **A selected row is not an opened pane.** "Desktop & Dock" was selected while the window stayed on Accessibility,
   and the alias was learned anyway, because the click's own target counted as evidence. A place now settles only
   when the front window's title (or a page heading, for Windows Settings) is the label. Navigate postconditions count
   only what is shown.

Earlier, at 59f0, with E2B picks acting, the same kind of demo gave 1 done of 10 per pass and 2 of 9 right picks.

### Fixes after the final row (post-hoc, no everyday rows rerun), commits 8f97ac9e → 70b87912

These were made after the frozen row. Each fix is generic and has unit tests, and none was diagnosed from held-out
traces. Diagnosis used my own dev requests (`tools/voice_settings_dev.json`, from general knowledge) and the
skills-gate dev Mac families (`demo/macapps/tasks.json` `systemsettings-*`). Because the fixes touch families that
are also in the held-out set (settings, web lookups, quit), no everyday Mac row was rerun after them.

1. **App names ignore spacing and case** (388365f8).
   - Speech writes "text edit". The compiler's app lookup and the done rule's name match now treat it as TextEdit.
   - The demo's failed quit had in fact quit TextEdit. The done rule refused it on the name, and the planner it handed
     over to then relaunched the app.
2. **Web requests from the desktop.** Commits c2c859d6, 3bcb1fd1, 90b73cc4 and ed1e68ed. They fix three things:
   - **Opening the browser:** on macOS the step now opens Safari by name. It used to try Windows' desktop-shortcut
     launch and stop with "no browser window".
   - **Typing the address:** no scheme is typed, because the GUI-only bench proxies refuse `http://` arguments. An
     inline completion the field shows is dropped before Enter.
   - **The done rule:** it now knows "look up / search for / on a map / directions to" from the desktop, so the page
     must show the query.
   - **Verification:** only a real window title counts, never the address field. The field shows the typed address
     while a page is still loading, which first gave false successes.
3. **A settings step** (70b87912).
   - **Before:** toggle, select and set_value acted on whatever app was in front. In the "before" run of the 7
     Settings dev requests, every one failed in about 4 s against TextEdit's own controls.
   - **Compiler:** a change to a known setting now compiles to one `setting` step. The index is
     `skills/library/settings.json`: about 20 common settings per OS, with spoken phrases, the pane path, the control
     label and the kind, written from OS knowledge.
   - **Executor:** it opens Settings and goes down the pane path. Each place must be shown, by its title or a heading.
     It then sets the control by kind (toggle, choice, select or slider) and reads it back.
   - **What stays the same:** opening a pane stays navigation, and dark mode keeps its measured path.
   - **Status:** on Windows it was checked live at cf41fde2: 0/4, because Settings never took focus (see the Windows
     section). On macOS it is blocked by the AX gap
     below.

Live status on the Mac VM:

- **Web requests, before the VM restart:** Safari loaded the HTML but never painted the page. The tab was titled
  "banana bread - Search" while the window stayed blank, and the grounder read the title as "Untitled" or "Start
  Page". The network was fine: curl gets 200 in 0.2–0.3 s.
- **Web requests, after a full VM restart (Dec 30), frozen commit cf41fde2:** Safari paints again. The 5 u-\* desktop
  web dev requests scored 3/5 with 1 false success (scored by hand from the recorded titles):

  | request | landed on | result |
  |---|---|---|
  | u-wiki | "Eiffel Tower - Wikipedia" | pass |
  | u-search | "banana bread recipes - Search" | pass |
  | u-weather | "weather tokyo - Search", answer "Mostly cloudy 6° high is 10" | pass |
  | u-site | an old video page: Safari's history top hit replaced the typed site | **false success** |
  | u-map | "Παρίσι - Χάρτες Google" (the VM's Maps locale); not verified, then the planner stalled | fail, not claimed |

  Two agent bugs, both recorded and not fixed:
  1. On macOS the address step accepts Safari's top hit, so a bare site name can land on a history page. The title
     check passed because that page's title contained the site's name.
  2. The verification words for a map are English-only, so a localized Maps title never verifies.
- **Checking web results:** my u-\* checks can't use Apple events, because an ssh shell may not send them to Safari
  (-1743) and System Events lists no Safari windows. They read the grounder's own view instead.

### System Settings controls on macOS 26: repro for the grounder team

Environment:

- **VM:** macOS 26.6.2 (25G83), arm64, the Mac VM at 192.168.65.2.
- **Server:** tiny-grounder MCP server "ui" 1.30.0, through `tools.vm_mcp mac`.
- **Probe scripts:** run-local, not committed. They only read: open, snapshot, find, sidebar clicks, screenshot.

1. **The AX tree stays stale after a sidebar pane switch.**
   - Steps:
     1. Quit System Settings.
     2. From the shell, `open -a 'System Settings'` and wait 6 s.
     3. Call `open {"app": "System Settings"}`, then `snapshot`.
     4. `act click` the sidebar row "Appearance" (from the snapshot's `navigation`) and wait 3.5 s.
     5. Call `snapshot {"budget": 5000}`.
   - What happens:
     - The breadcrumb is now `["Appearance"]`, and a screenshot shows the Appearance pane (Appearance Auto/Light/Dark,
       the Color swatches, Show scroll bars).
     - But `other_controls` still lists General's buttons (About, Software Update, Storage, AirDrop & Continuity, …).
     - `find "Dark"`, `find "Accent"`, `find "Purple"` and `find "Always"` all return `absent`.
     - Waiting 4 s more or calling `open` again doesn't change it.
   - The same happens for Keyboard (`find "Key repeat rate"`), Desktop & Dock (`"Magnification"`,
     `"Automatically hide and show the Dock"`) and Sound (`"Output volume"`, `"Mute"`).
   - Contrast: when Settings is launched straight into a pane (the skills-gate bench setup), `find "Dark"` does
     return the pane's buttons.
2. **Sidebar `select` doesn't switch the pane.**
   - Steps: as in 1, but with `act select` on the sidebar row.
   - What happens: the act returns ok, but the breadcrumb and the pane stay on General. `click` does switch the pane.
3. **A cold or reopened Settings has no window.**
   - Steps (cold): quit System Settings, then call `open {"app": "System Settings"}` with no shell launch first.
   - Steps (reopen): with Settings open, `act key CMD+W`, then `open {"app": "System Settings"}`.
   - What happens in both cases: `unavailable: pid … has no accessible window`. This repeats for 8 tries over about
     30 s, and the same answer follows a `CMD+Q` and re-`open`.
   - A shell `open -a 'System Settings'` gives a window.

Until these are fixed, every macOS settings change through the grounder stops at `not_found`. The step's error says
so ("the pane's controls are not in the accessibility tree").

### voice-v1: the E4B slot-form splitter (post-hoc, commit c37c82e1, Dec 30)

**What changed.** The order is now rules first, then the E4B splitter when the rules decline, then the executor. This
follows the step-split pilot (`t3/step-split-pilot` 8ad15a14, `docs/step-split-pilot.md`): E4B zero-shot under a GBNF
step grammar got 93.6% exact on its wild set, against 75.6% for the rules.

- **Code:** `planner/src/grounder_planner/assistant/split.py` ports the pilot's schema, GBNF and conventions prompt,
  with six abstention examples added.
- **Call:** the splitter sends a raw `grammar`, not `response_format`.
- **Conversion:** slot steps go back to the executor's steps; a web `open {intent, query}` goes through the
  compiler's own URL templates.
- **Refusals:** invented text, and a setting with no place on this OS, are refused.
- **Abstention:** `{"steps": []}` becomes a question to the user.
- **No autonomous planner** (`voice_planner_fallback = false`): a step that doesn't settle is an honest stop.
- **Unchanged:** word-match picking, the postcondition done rule and learning.
- **Config:** `planner/configs/voice-v1.toml` runs `unsloth/gemma-4-E4B-it-GGUF` Q4_K_M at revision bfc15c38, on port
  8091 under the llama lock. E4B also does the picks and answer reads.

**The json_schema bug reported by the pilot did not reproduce on voice-v0's payload.** voice-v0's `model_split`
request returned its content:
- on the E2B server: 1.3 s, 88 tokens, finish=stop;
- on E4B: 0.5–0.7 s, including the pilot's full anyOf step schema;
- with an empty `reasoning_content` every time, with or without `thinking_budget_tokens`.

voice-v0's provider sends `chat_template_kwargs.enable_thinking=false` and `thinking_budget_tokens=0` with every
schema. The E2B split's real problem was quality: `open_item` for Calculator, and invented text.

**Memory (peak, M5 host and Mac VM):**

| process | peak |
|---|---|
| E4B llama-server | 5.8 GB RSS, which counts the mmapped weights and the 32k-context KV cache; physical footprint 887 MB (peak 926 MB) |
| Parakeet (onnx-asr, int8, CPU) | 911 MB RSS |
| tiny-grounder MCP server (desktop, in the Mac VM) | 70 MB RSS |

**Tests:** planner 780 passed, root 3416 passed and 81 skipped. They cover:
- the conversion;
- abstention and refusals;
- that a raw grammar is sent, not `response_format`;
- that an abstention asks and never runs the planner;
- that no prompt example is within word Jaccard 0.5 of any everyday or demo benchmark text (the failure message gives
  only a count).

**Dev check (Mac, my own requests):**
- the 20 desktop requests: 19/20, 0 false successes;
- 7 settings requests: 4/7, 0 false successes.

Both were 100% rules: E4B was never needed, because the rules cover the dev set. The dev check doesn't exercise the
splitter.

**Everyday runs, post-hoc, frozen at c37c82e1.** Both were stopped early under the stop-early rule, after 15 Mac and 10
Windows tasks:

| set | tasks | voice-v1 pass | Haiku pass, same tasks | voice-v1 false successes | Haiku claimed-but-failed | median wall (v1 / Haiku) | median tool calls (v1 / Haiku) | model calls (v1 / Haiku) | rules / E4B split / ask / stop |
|---|---|---|---|---|---|---|---|---|---|
| Mac desktop | 15 of 30 | 4 | 14 | 0 | 1 | 4.5 s / 16.9 s | 7 / 14 | 7 / 226 | 11 / 1 / 3 / 9 |
| Win web, product | 10 of 23 | 1 | 5 | 1 | 5 | 3.2 s / 21.9 s | 5.5 / 13 | 2 / 155 | 9 / 1 / 0 / 9 |
| Win settings (dev) | 4 | 0 | n/a | 0 | n/a | 9.2 s | n/a | 3 | 4 / 0 / 0 / 1 |

The last column gives the path each request took. "Stop" counts the requests that ended at a step that didn't settle,
some of them after the rules or the splitter had planned them.

**Root causes.** The splitter is not what decides these numbers:

1. **The splitter is rarely reached, and the rules are confidently wrong.** The rules took 11/15 Mac and 9/10 Windows
   requests, and E4B split only one request in each set. Some of those rule plans are wrong in a way E4B never gets
   to correct:
   - a rename and a move kept the location in the item name ("draft file in my documents", "receipt from my
     downloads");
   - a chess move on a web page became a file `move`.

   The pilot measured the rules at 12.8–29% confident-wrong. Rules-first ordering keeps those errors.
2. **The executor and the done rule fail after a good plan.** On Windows web, 9 of 10 requests ended at a step that
   didn't settle:
   - the done rule refused a verified page open 3 times ("the goal's change could not be identified");
   - "click the first result" changed nothing twice;
   - the answer read found nothing on the screen.

   On the Mac, set_value volume found no slider (the known AX gap) twice, and answer reads failed three times.
3. **Without the planner there is no recovery.** There were 0 planner hand-overs. Each failed step became an honest
   stop, which is fast (4.5 s and 3.2 s medians) but finishes nothing.
4. **The abstentions were right.** E4B asked on 3 Mac requests (a timer, an alarm and a calendar event). None of these
   is a step in the schema, so the agent asked instead of guessing.

The false success on Windows is a rule read of a wrong number on an exchange-rate page.

## voice-v2: E4B first, a bounded recovery loop, executor fixes (frozen commit 46fce86a)

**What changed** (commits ddeeecd4 and 46fce86a; the runs use `planner/configs/voice-v1.toml`, whose
`voice_splitter = "grammar"` now selects the v2 path):
- **E4B splits every request.** The rules keep only the parse shapes that were at least 98% exact (n ≥ 3) on the
  step-split pilot's sets A, C and C_haiku (`tools/voice_rule_shapes.py`):
  - open:convert+read 18/18, add_note 7/7, open_item 5/5, add_reminder 5/5, open+go_to 5/5, find_file 4/4,
    open:site 4/4, open_folder 3/3, open:directions+read 3/3;
  - dropped: setting 45/46, open 21/29, move 11/16, copy 7/15, go_to 0/16, read 0/12, and others.

  The rules take over only when E4B abstains or returns an unusable split and they have a full parse
  ("rules-fallback").
- **Recovery.** A step that doesn't settle is re-planned by E4B under the same grammar. The input is:
  - the request;
  - the done steps with compact receipts;
  - the failed step and its reason;
  - the front window and up to 30 visible labels.

  Limits and guards:
  - at most 2 re-plans and 6 steps per request;
  - `[]` asks the user;
  - a re-plan that repeats the failed step is not taken;
  - a re-plan that quits or closes something the request didn't ask for, or accepts cookies, is refused.

  Learning stores only the final plan. The prompt has 5 recovery examples written from generic UI knowledge.
- **Executor fixes:**
  - A verified navigation landing whose title shows the query is the change, except for questions and play/watch
    requests.
  - The first result is a content link outside the page navigation and the browser's controls, verified by the
    title changing.
  - Answers come from the page's main text, with the matches near the asked field first (how tall → Elevation). The
    answer must be of the asked value type, and a weather answer must carry a temperature. Otherwise the agent asks.
  - "X in my documents" splits into the item and its folder, in the rules and in E4B's slots.
- **Windows web fixes found by the dev check:**
  - **Fresh trees after a load.** After a page loads, the grounder keeps the previous page's UIA tree until the next
    dispatch: the window list's title is new, but the refs are old. `refresh()` sees that the tree's title differs
    and re-walks (focus the address field, Escape). A declined consent dialog closes without a title change, so the
    tree is always re-walked after it.
  - **Keyboard fallback.** A consent or result button that ignores the click is pressed with the keyboard (focus,
    Enter).
  - **Questions read their answer.** A question always gets a read step; E4B often plans the open alone.
  - **Play/watch requests** open the first result.
  - **Bing Maps for Windows place requests.** Google's consent page on the Windows VM takes no decline, only "Accept
    all".
- **Harness fix:** `tools/voice_dev.py` ran Windows tasks with `--platform desktop`, so E4B was told macOS and the
  keyboard fallback pressed CMD+L. The everyday bench was not affected.

**Dev check (my own requests):**
- Mac desktop: 20/20, 0 false successes. Splits: E4B 12, rules 8. Recovery was used on 1 request.
- Windows web (`tools/voice_web_dev.json`, 10 requests Jaccard-checked against everyday): 7/10, 1 false success.
  Splits: E4B 10/10. Recovery was used on 1 request.
  - The false success was a weather answer without a temperature. It is fixed at 46fce86a but was not rerun.
  - Still failing: a YouTube "watch" (the result link doesn't navigate, even with Enter) and a "define" (no
    definition found in the page text, so the agent asks).

**Everyday runs, post-hoc, frozen at 46fce86a.** The Mac run was stopped early under the stop-early rule, after 14
tasks (5 against Haiku's 13). Windows web ran all 23 tasks.

| set | tasks | voice-v2 pass | Haiku pass, same tasks | voice-v2 claimed-but-failed | Haiku claimed-but-failed | median wall (v2 / Haiku) | median tool calls (v2 / Haiku) | model calls (v2) / Haiku turns | E4B / rules / rules-fallback / ask / stop | recovery used (re-plans) |
|---|---|---|---|---|---|---|---|---|---|---|
| Mac desktop | 14 of 30 | 5 | 13 | 0 | 1 | 7.3 s / 17.3 s | 11.5 / 14 | 22 / 102 | 9 / 2 / 0 / 6 / 5 | 4 (7) |
| Win web, product | 23 | 9 | 14 | 6 | 9 | 4.6 s / 12.8 s | 6 / 8 | 30 / 161 | 19 / 1 / 1 / 6 / 4 | 2 (3) |
| Win settings (dev) | 4 | 0 | n/a | 0 | n/a | 13.0 s | n/a | 11 | 4 / 0 / 0 / 1 / 3 | 4 (7) |

How to read the table:
- "Claimed-but-failed" is a task that finished with a completed or answered result and failed the checker. It is
  counted the same way for both agents, as in the voice-v1 table.
- In the source column, E4B counts every request E4B planned, including those that then ended in an ask or a stop.
- Win web went from 3/23 (cf41fde2) and 1/10 (voice-v1) to 9/23. Mac desktop is flat at 5/14 (voice-v1: 4/15).

**Root causes of the remaining gap:**
1. **Mac: E4B-first lost what the rules did well.**
   - E4B dropped the location from file requests ("the draft file in my documents" became `item='draft'`).
   - The skills reject E4B's move and open_item arguments as unsupported.
   - The recovery then spends the call budget on find_file.

   The rule shapes for rename and move were below 98% on the pilot sets, so they no longer run first. Their failures
   here come from E4B's slot values, not from the rules.
2. **Mac: requests with no step type.** Timer, alarm and calendar abstain and the agent asks (3 tasks). Haiku passes
   all three.
3. **Mac: reads and controls.**
   - Weather and the tip question find no answer in Safari's page text.
   - Volume and mute find no control (the known AX Sound-pane gap).
4. **Windows web: what's left.**
   - A chess move, a bookmark and a new tab: no step type, or a rule mis-parse.
   - A crypto chart and an eBay search: wrong landing, claimed.
   - A translation: the answer read failed.
   - Three docs-site lookups (MDN, React stars, TSLA): reads.
5. **Windows settings: selecting a Settings category never opens its page** ("'System' was selected but did not
   open"). The window title stays "Settings", so the stale-tree check doesn't fire, and the re-plans repeat the same
   go_to. Either the cached tree hides the navigation, or the selection alone doesn't navigate.

**Memory** is unchanged from voice-v1 (E4B 5.8 GB RSS on the host).

## voice-v3: item locations, Windows Settings by URI, clock/calendar/tab steps, stricter web landing (frozen commit feb52d9a)

**What changed (all generic, with unit tests):**
- **Item locations.** open_item, find_file, rename, move, copy and duplicate take an optional `location` slot (a user
  folder or a path, "where the item is now"). It is in the schema, the GBNF, the conventions, two new few-shot
  examples and the slot→executor conversion (`location` → the executor's `from`, which opens that folder first). The
  rules keep "open the cover letter in my downloads" as open_item from Downloads. Finder's search field: only an input
  labelled "search" takes the query (the toolbar's "more toolbar items" combo box no longer gets an AX "unsupported"
  type).
- **Windows Settings by URI.** Every Windows entry in `skills/library/settings.json` names its `ms-settings:` page and
  its heading. A setting opens its page directly (`open {"document": "ms-settings:…"}`, what tiny-grounder already
  offers) and counts as landed only when the page heading shows. A re-plan that repeats a step that already failed in
  the request is refused.
- **New step types** in the schema, executor and done rule, written from generic app knowledge and then checked on my
  own dev requests in the VMs:
  - `timer`: macOS Clock, Timers view: each slider is selected, then adjusted, in one batch (adjust moves the focused
    slider), and read back. A running timer shows Pause. Windows Clock (`ms-clock:`): its time pickers can't be set
    from the tree, so a preset timer of the same length is started, else it asks.
  - `alarm`: macOS Clock, "Add an alarm" sheet, the 24-hour time typed into its date-time field, and the saved row read
    back ("4:10AM, …"). Windows: asks.
  - `calendar_event`: macOS Calendar quick event. The event is saved only when its popover closes, and ESCAPE on the
    popover discards it, so the popover is closed by Add Event and then the empty quick-event field by ESCAPE. The
    "<title>. Starts on …" row is read back afterwards. Windows has only Outlook (needs an account), so it abstains.
  - `new_tab` (MOD+T, the front tab's title reads as a new tab), `bookmark` (MOD+D, then Safari's Add or Edge's Done in
    its own flyout window), and `close_tab` (already there).
  - The done rule: a verified clock, calendar or tab step is the requested change. The finish only runs after every
    planned step verified.
- **Stricter web landing.** A web open for a navigation intent counts only if the landed page shows the query's
  content words in its title or its own text (the site's name never counts; a search box holding the query doesn't
  count), on the asked site, and a chart page must show a price. A result followed from a results page needs one
  content word. This was written without rereading the crypto-chart or eBay traces.
- **Dev harness:** read-only checks in the apps' own stores (Clock's `local.sqlite`, `Calendar.sqlitedb`). A
  `toggle_check` reads a Windows Settings toggle through a read-only tiny-grounder look, for settings with no registry
  value (do not disturb). A `reset_request` has the agent put back a setting no shell can restore (unmeasured).

**E4B with the location schema** (`tools/voice_split_eval.py` on the pilot sets; the pilot's numbers are E4B
zero-shot):

| set | exact (voice / pilot) | confident-wrong (voice / pilot) | abstain or invalid (voice) |
|---|---|---|---|
| A | 85.3 / 84.0 | 9.8 / 13.8 | 4.9 |
| C | 92.3 / 93.6 | 7.7 / 6.4 | 0 |
| C_haiku | 82.9 / 84.1 | 17.1 / 15.9 | 0 |

Only C_haiku has requests that name an item's current folder (other than the destination): the location was right
2/2. A has 1 invented location.

**Dev check (my own requests; 10 new ones, word-Jaccard < 0.5 against every benchmark text, counts only):**
- Mac desktop: 23/26, 0 false successes. The 6 new requests (timer, alarm, calendar, and open, move and rename in a
  named folder) are 6/6. Of the 3 misses, two were VM flakes that passed on rerun (a Finder search whose Search
  button revealed no field, and TextEdit opening "Untitled"). The third, a nested-folder search, still fails.
- Mac settings and URL set: 8/12, 0 false successes (v2: 4/7 on the settings part).
- Windows web: 14 requests (4 new: new tab, bookmark, two settings).
  - The full round gave 10/14 with 2 false successes, both from my checks: the bookmark page was already a
    favorite, and the animation toggle was already off from a previous run. The checks were fixed and both pass on
    rerun.
  - With the landing fix below: 12/14, 0 false successes.
  - The v2 weather fix holds: the weather request passes with a temperature.
  - Two Personalization settings were swapped out of the dev set: this VM's Windows is not activated, which disables
    those pages.
- Windows settings dev (4): 2/4 (v2: 0/4). Pages now open by URI.
- Windows desktop dev (20, first run on this branch): 4/20, 1 false success. File extensions are visible in this VM
  (`HideFileExt=0`, not set by me), so a rename without the extension raises Explorer's "change the extension?"
  dialog. Labels repeat across the row and the view ("Desktop", "budget.txt"), which gives ambiguous-target errors.
  One quit claimed Notepad gone while a Notepad process stayed. Not addressed in this round.

**Everyday runs, post-hoc, frozen at feb52d9a.** The Mac run was stopped early under the stop-early rule after 15
tasks (9 against Haiku's 14). Windows web ran all 23 tasks, then Windows settings ran its 4.

| set | tasks | voice-v3 pass | Haiku pass, same tasks | voice-v3 claimed-but-failed | Haiku claimed-but-failed | median wall (v3 / Haiku) | median tool calls (v3 / Haiku) | model calls (v3) / Haiku turns | E4B / rules / rules-fallback / ask / stop | recovery used (re-plans) |
|---|---|---|---|---|---|---|---|---|---|---|
| Mac desktop | 15 of 30 | 9 | 14 | 0 | 1 | 9.4 s / 16.9 s | 12 / 14 | 21 / 226 | 13 / 2 / 0 / 4 / 4 | 3 (4) |
| Win web, product | 23 | 8 | 14 | 2 | 9 | 7.0 s / 12.8 s | 9 / 8 | 37 / 274 | 19 / 1 / 2 / 5 / 9 | 10 (11) |
| Win settings (dev) | 4 | 2 | n/a | 0 | n/a | 8.7 s | n/a | 6 | 4 / 0 / 0 / 0 / 2 | 2 (2) |

The E4B / rules / rules-fallback columns count plan sources. The ask and stop columns count how a request ended
without a done; they overlap the source counts (e.g. Mac: 13 E4B plans, of which 4 asked and 4 stopped).

Haiku turns are the records' `turns` field summed over the same tasks. The voice-v2 table's Haiku-turns column (102,
161) does not match that field: on v2's task sets the same sum is 211 (Mac, 14 tasks) and 274 (Win web, 23 tasks).

**Against voice-v2 on the same sets:**
- Mac went from 5/14 to 9/15. The new step types pass on the benchmark: alarm, timer and calendar event. So do
  rename, move, new folder and dark mode.
- Win web went from 9/23 to 8/23, with false successes down from 6 to 2.
- Win settings went from 0/4 to 2/4.

**Root causes (from this run's traces):**
- **Mac (6 misses):**
  - 3 Safari reads found no answer in the page text (a tip calculation, London weather, a stock price);
  - 2 volume steps found no control (the known AX Sound-pane gap);
  - "open my packing list" names no folder, and the item is not in the front window (there is no search
    fallback for open_item).
- **Win web (15 misses):**
  - **6 are a bug in the new landing rule.** Edge's window title names no site ("x - Search - Profile 1 - Microsoft
    Edge") and the address wasn't read, so the "on the asked site" check refused real result pages (BBC, cups,
    MDN, eBay, retrievers, TSLA).
    - Fixed after the measurement in 3ef5d7d2, unmeasured on the benchmark: the site check applies only when the
      address is known. That is the commit behind the Win web dev 12/14.
  - 2 false successes: a picture search claimed on the results page, and a crypto chart page with a price that the
    checker did not accept.
  - The rest:
    - close-tab: Edge launch failed with WinError 2;
    - the chess move: no executor for a board move;
    - two reads found no answer;
    - the first-result click on a music search did nothing;
    - a translation was opened but not read;
    - zoom asked.
- **Win settings (2 misses):**
  - 24-hour time: the toggle is not on the Date & time page as named;
  - dark mode: Personalization is disabled because Windows isn't activated in this VM.

**VM state after the round:**
- Mac: my test alarms, the three running 8-hour timers and my two probe events were removed through Clock and
  Calendar. The benchmark's own 7:00 AM alarm was left alone.
- Windows: do not disturb is off and animations are back on (restored by the agent). The seconds value I created was
  removed. The test favorites remain.

**Tests:** planner 816 passed, 2 skipped (the leakage tests included). Root 3416 passed, 81 skipped.

### Post-hoc rerun: Windows web product at 3ef5d7d2 (landing fix found in benchmark traces)

Same harness, same 23 tasks, frozen worktree at 3ef5d7d2; nothing else changed from the v3 run. Counts only.

| Win web product (23) | pass | claimed but failed | median wall | median tool calls | model calls |
|---|---|---|---|---|---|
| voice-v3 at feb52d9a | 8 | 2 | 7.0 s | 9 | 37 |
| **post-hoc at 3ef5d7d2** | **8** | **5** | **5.2 s** | **6** | **30** |
| Haiku | 14 | 9 | 12.8 s | 8 | 274 turns |

The fix didn't add passes. One task moved from fail to pass and one from pass to fail (a video result click,
nondeterministic). Three earlier honest failures became claimed-but-failed: with the address unread, a search-engine
results page now counts as the landing for a named site, because its title doesn't name the site. The fix that follows
is to refuse a search-engine host when a site was asked, and to read the address from the receipt instead of the title. Not
done here.

### Latency (v3 + rerun traces, 65 requests; no new runs)

The bench clock starts at the request text, so speech end → transcript is ASR alone: 84 ms today, 53–106 ms in
the demo clips. Interactive runs also pay per-request MCP setup before planning: 0.8 s on the Mac and 3.2 s on
Windows (one typed check each).

| from request start | Mac (15) median / p90 | Win web v3 (23) | Win web rerun (23) | all 65 |
|---|---|---|---|---|
| plan ready (split done) | 1.94 / 3.51 s | 0.96 / 2.22 s | 0.81 / 2.13 s | 1.04 / 2.39 s |
| first action | 2.08 / 4.81 s | 0.93 / 2.22 s | 0.82 / 2.13 s | 1.04 / 2.45 s |
| done | 9.11 / 13.97 s | 6.75 / 20.9 s | 4.95 / 15.88 s | 6.01 / 18.24 s |

Where the time goes (538 s over 65 requests):
- fixed sleeps and polls between calls: 35%;
- tiny-grounder act: 23%;
- E4B split: 13%;
- snapshot: 11%;
- re-plans: 8%;
- app launch (open): 7%;
- other model calls: 2%;
- find: 2%;
- done checks: ~0%.

On Windows web the sleeps and polls are 42–46% of the time, and most of it is idle gaps before snapshot calls in
navigate, search and click-first-result. E4B splits take a median 0.81 s (decode-bound: ~0.7 s for ~75 characters).
Re-plans pay ~1.4 s of uncached prefill. Mac requests take a median of 4 snapshots, plus a serial ~1 s first snapshot
before the split.

Top time sinks and fixes (estimates, not implemented):
1. **Fixed sleeps and polls** (35%; 42% on Windows web). Poll every 0.25 s and stop as soon as the receipt's title or
   address changes, instead of fixed 1.2 s and 2.0 s waits. Estimate: −2 to −3 s mean per Windows web request, about
   −5 s at p90.
2. **Per-request MCP setup** (interactive only: 0.8 s Mac, 3.2 s Windows). Keep one relay and session open across a
   grounder-voice session, holding the VM lock while it's open or taking it per request over the live session.
   Estimate: −0.8 s (Mac) and −3 s (Windows) per request after the first.
3. **E4B on the critical path** (split 13% + re-plans 8%). Start the split as soon as the transcript lands, in
   parallel with MCP setup and the first snapshot. Give re-plans a stable, cached prompt prefix and add more rule
   shapes. Estimate: −0.7 s median before the first action (fully hidden on Windows behind setup), −1.2 s per re-plan.

Next after these: reuse act receipts instead of re-snapshotting on the Mac (−0.5 to −1 s), and prelaunch common
apps.

`python3 tools/voice_latency.py RUN_DIR...` prints these numbers from planner traces.

## voice-v4: speed and accuracy (frozen commit e34d9b67, Dec 31)

**Speed (all generic, with unit tests):**
- **Polls instead of fixed sleeps.** navigate, search and click-first-result had fixed 1.2 s and 2.0 s sleeps. They now
  use a server-side wait in the same act (until the old page's title text is gone), then client looks every 0.25 s
  (`POLL_SECONDS`; at most `POLL_LOOKS` = 8 looks, the later ones spread over the rest of the bound). The looks stop as soon as the title or the address changes,
  within the same 9.6 s bound as before. A refused look ends the wait, because polling costs tool calls. Unit tests
  with a fake clock cover the early exit and the timeout.
- **One VM MCP session per grounder-voice run** (`tools/vm_mcp.py --session`: the proxy's multi-turn mode, no
  per-request call budget). The lock is held for the session and released on exit, Ctrl-C and SIGHUP. A dropped
  connection is reopened once: a request that hadn't acted is rerun, and one that had acted asks to be said again.
  Windows carries ssh and its tunnels over one ControlMaster (`tools/sshmux`).
- **The E4B split starts with the first snapshot**, in parallel. The split and re-plan prompts share one prefix (the
  split's system prompt and few-shot, then the recovery turns), and llama-server runs 3 slots (split, re-plan,
  other), so each keeps its cache. `tools/voice_cache_eval.py` (generic requests, 12 calls each, prefill median /
  p90):

  | prompt | cached tokens | split prefill | re-plan prefill |
  |---|---|---|---|
  | v3 (separate prompts, 1 slot) | 0 | 1299 / 1322 ms | 1320 / 1350 ms |
  | v4 shared prefix, 1 slot | 1948 / 1952 | 118 / 121 ms | 638 / 655 ms |
  | **v4 shared prefix, 3 slots** | 1954 / 2776 | **76 / 99 ms** | **108 / 110 ms** |

  In the benchmark traces the split prefill is 68–96 ms with ~1960 cached tokens. Decode (~0.6 s for a split) is now
  most of the split time.

**Accuracy (all generic, with unit tests):**
- **Landing from the address, not the title.**
  - Edge: `read_text` on the address field.
  - Safari: the focused field's value (ax has no `read_text`), with Escape after.
  - A search-engine host (Bing, Google, DuckDuckGo, Yahoo results) never counts as an asked site.
  - When the address can't be read, the open is done-unverified, never done-verified.
  - The tests cover the three v3 shapes: a title without the site, a results page, the real site.
  - A site's own search that goes straight to an article (Wikipedia's Go) is a landing.
  - A website asked for by name with no known address ("go to the … website") compiles to a search. The search's
    first result is then opened, and the results page is never the landing.
- **Opening the first result.**
  - The candidates are organic results by block: a cite line ("Site https://… › path"), then that block's title
    link. AI-overview sources, carousels, news, ads and "people also ask" are skipped.
  - On Windows the snapshot budget is 12000: the 3000-token tree held none of Bing's results, and the bigger budget
    costs the same ~20 ms.
  - Edge on a results page: a UIA click on a result link does nothing, and Enter on the focused link opens it in a
    new tab. So the keys go first, without the old-title wait.
  - It's confirmed by the address moving off the search host.
  - Links whose labels hold "…" or an emoji go last: their refs never resolve (`stale_ref`, the live name differs).
  - A stale ref is relocated by label once. There's one retry with the next result, and only from a results page.
- **Files with no folder** ("open my …").
  - The folder the file browser shows is checked first; else the home folder is searched (Finder: Home, Find,
    the home scope; Explorer: `%USERPROFILE%` and its search box).
  - Exactly one match opens. Several (counted per result row) ask "Which one…?". None says so.
  - A rule takes "open / pull up / bring up my <name>" when the name isn't an app, folder, site or setting.
  - The Windows half was not exercised.
- **Reading answers off pages.**
  - The page is re-walked first (on Windows the cached walk dates from when the old page left). The text is read
    from the find matches for the subject and the asked attribute.
  - The tables of matched rows are read with `read_rows`; on the Mac, where find names no table, the page's first
    two tables. An infobox read one cell per row is paired label → value.
  - Then OCR (both receipt shapes).
  - A rule copies a typed value only from a line that names the asked attribute, in that attribute's unit family. A
    depth is a length, never a percent or a weight. Short and "max" lines come first, and in prose the attribute must
    stand right before the number.
  - A temperature in the asked scale; a price with a currency.
  - A model answer that isn't of the asked type is refused. No grounded answer ends done-unverified, with what was
    found.
- **Robustness found on my own dev requests:**
  - Edge sometimes refuses typing after losing the foreground (the act is ok, its step failed). The agent raises the
    window, presses Escape and types once more.
  - A Finder search that hadn't finished filling in stopped too early. It now needs two stable looks and 1.5 s.
  - Raising TextEdit by window name wasted ~12 s on server timeouts; the app is raised instead.
  - The consent decline polls every 0.5 s instead of a fixed 2 s.
- **Dev harness:** each web request starts from a clean Edge (one tab; `--hide-crash-restore-bubble`). Tabs left from
  earlier requests had made UIA calls take seconds. Six new read requests (3 Mac, 3 Windows), 3 no-folder file
  requests, a first-result request and a site-by-name request. All are under the word-Jaccard bound, and the leakage
  tests pass.

**Dev check (my own requests, at the frozen code):**
- Windows web: 17/19, 0 false successes (start of round: 10/19 with 2). The 2 misses end unverified: a definition
  read, and a distance the page answers only in prose.
  - One pass is the harness's: a video-site first result whose labels all carry emoji ends blocked, but the title
    check passes.
- Mac: 31/32, 0 false successes. The new requests are 5/6 (3 reads 2/3; 3 no-folder 3/3, including the ask). The
  miss is a boiling-point read that ends unverified.

**Everyday runs, frozen at e34d9b67** (all 30 Mac tasks, Win web 23, Win settings 4). Haiku numbers are the existing
records on the same tasks; Haiku turns are the records' `turns` field.

| set | tasks | voice-v4 pass | Haiku pass | v4 claimed-but-failed | Haiku claimed-but-failed | median done (v4 / Haiku) | p90 done (v4 / Haiku) | median tool calls (v4 / Haiku) | model calls (v4) / Haiku turns |
|---|---|---|---|---|---|---|---|---|---|
| Mac desktop | 30 | 14 | 26 | **0** | 2 | **6.0 s** / 16.3 s | **12.4 s** / 36.6 s | 13.5 / 12.5 | **44** / 437 |
| Win web, product | 23 | 9 | 14 | 5 | 9 | **4.5 s** / 12.8 s | **18.1 s** / 38.7 s | 8 / 8 | **29** / 274 |
| Win settings (dev) | 4 | 2 | n/a | 0 | n/a | 8.0 s | 11.6 s | n/a | 6 |

Against v3:
- Mac, on the same 15 tasks as the stopped v3 run: 9 → 11 passes (a file opened without its folder, and a weather
  read), none lost; median done 9.4 → 7.3 s. Claimed-but-failed stays 0.
- Win web (v3 rerun at 3ef5d7d2: 8/23, 5 claimed-but-failed, 5.2 s, 6 calls, 30 model calls): 9/23, 5, 4.5 s, 8
  calls, 29.
- Win settings: 2/4 again, the same two misses.

The gap to Haiku is 12 tasks on the Mac and 5 on Win web. Tool calls are at Haiku's median on Win web and one above it
on the Mac.

**Root causes (counts and categories only; no fixes from these traces):**
- **Mac (16 misses, 0 claimed):**
  - no step type for the request (zip, screenshot, mark a reminder done, sticky note, play a file): 5;
  - System Settings or Sound controls not found (volume, mute, clock seconds, natural scrolling): 4;
  - reads that ended unverified (a percent calculation, a stock price, a note's contents): 3;
  - Maps place or search not opened: 2;
  - the finish rule refused an unverified change (a dictionary lookup, a TextEdit save): 2.
- **Win web (14 misses, 5 claimed):**
  - 3 claimed: a named site compiled to a plain search, so the results page passed as the landing (the plan's own
    address was the search). The site-by-name rule above covers only "… website / site" phrasings.
  - 1 claimed: a chart opened on another exchange's site.
  - 1 claimed: a headline read that wasn't the top one.
  - 4 reads ended unverified: price, count, definition, a number in prose.
  - 4 asked or refused: a board move, zoom, a recipe search with a refused finish, a translation.
  - 1 close-tab miss.
- **Win settings (2):** 24-hour time (the toggle isn't on the named page) and dark mode (Personalization is disabled on
  the unactivated VM).

**Latency.** The bench clock starts at the request text. Speech end → transcript is ASR (84 ms; unchanged).

| from request start | Mac v3 (15) median / p90 | **Mac v4 (30)** | Win web v3 rerun (23) | **Win web v4 (23)** |
|---|---|---|---|---|
| plan ready | 1.94 / 3.51 s | **0.86 / 1.02 s** | 0.81 / 2.13 s | **0.70 / 0.97 s** |
| first action | 2.08 / 4.81 s | **0.92 / 1.49 s** | 0.82 / 2.13 s | **0.71 / 0.97 s** |
| done | 9.11 / 13.97 s | **5.83 / 12.18 s** | 4.95 / 15.88 s | **4.20 / 17.84 s** |

- Idle time between calls ("rest") on Win web went from 63 s to 17 s over the same 23 tasks (42% → 10% of the wall
  time). On the Mac it's 12%.
- A re-plan takes 0.12 s on average on Win web (v3: 0.29 s) and 0.23 s on the Mac (v3: 0.51 s).
- Win web's done p90 rose: reads now do more work (re-walk, tables, OCR) instead of giving up.
- Interactive MCP setup is now paid once per session. The first request pays 0.97 s on the Mac and 3.5 s on Windows;
  later requests pay 0 (typed checks: Mac first action 1.5 ms and done 0.43 s on the second request; Windows first
  action 5.7 ms).
- Where the time goes now on Win web: act 42%, snapshot 22%.

**VM state after the round:**
- Windows: clipboard history and scroll bars were set back to their defaults after the settings run (checked in the
  registry). The dev harness leaves Edge with one tab.
- Mac: the dev files the no-folder requests create are removed by each request's cleanup.

**Tests:** planner 837 passed, 2 skipped (leakage tests included). Root 3416 passed, 81 skipped.

## voice-v5: accuracy, new step types, shell skills, a harder dev set (frozen commit 46996b20, Dec 31)

The focus was accuracy, keeping v4's speed. No tiny-grounder code changed (grounder_tool/, grounder/ and demo/ are
untouched). All fixes come from my own dev requests. Benchmark output was used only as counts and root-cause
categories, with no fixes made from benchmark traces.

**What changed, and what each change fixes:**
- **Named sites.** "X on <site>", "<site> X", "go to <site>", "<site> website" and "search the web for X on <site>"
  now always compile to opening that site: its own URL, or its site search with the query. They never compile to a
  plain search-engine query. The landing check then needs the address host to match (`same_site`).
  - Unknown but plausible names ("ravelry") work too: the site is the words after the last preposition.
  - Words that aren't site names (maps, weather, music, …) are excluded.
  - This fixes the v4 class where a site named without "website" became a search, so the results page passed as
    the landing.
- **New step types**, each with a schema entry, an executor and its own postcondition in the done rule:
  - **zip:** Finder Compress, or Windows "Compress to ZIP file". Checked by the .zip existing.
  - **screenshot:** `screencapture` in the Mac VM, or Win+PrintScreen. Checked by a new file existing.
  - **mark a reminder done:** in the Reminders GUI. When the rows have no completion control, the shell completes the
    single exact match and reads it back. Several matches → it asks which one.
  - **sticky note:** Stickies or Sticky Notes. It refuses (asks) unless the front window really is that app. Nothing
    is ever installed.
  - **play media:** YouTube/Spotify web, or a genre. It opens the site, starts the first matching item and checks the
    playing state where it's readable. Otherwise it ends done-unverified.
  - **Maps:** search a place, or directions A → B. A route counts only if the route view shows, or the route form
    holds both ends. Ambiguous ends pick the first place suggestion.
- **Shell skills** (assistant/shell.py; tools/vm_shell.py runs them in the VM's logged-in session):
  - Mac: volume set/up/down, mute/unmute (a mute keeps the level), dark/light mode (osascript).
  - Windows: the same through PowerShell, with no admin shell; nothing is left focused.
  - Every command reads its value back. done-verified needs the readback to match.
  - Do Not Disturb / Focus has no install-free path on macOS 26, so it isn't offered (see Known gaps).
  - **Fairness:** Haiku had no shell in its runs. Rows that the shell decided are marked in the root causes below.
- **Done rule and reads** (diagnosed on my own dev requests):
  - Questions with lead-ins ("roughly how many…", "do I need an umbrella", "quick question, …") are questions now.
    A landing no longer passes as their answer.
  - Typed table cells keep their unit ("46 m"). Lengths take feet+inches. Populations take grouped bare numbers or
    "N million".
  - A temperature line must name the subject, unless it carries weather words or the asked scale.
  - Wikipedia searches go by subject, and a "Search results" landing opens the first article.
  - Wikipedia's own chrome links (log in, donate, talk, …) are never results.
  - Bot-check titles ("Pardon our interruption", "Just a moment") get up to 10 s, and a title that is still the
    address waits for the real one.
  - Still never invents: a value of another type, or one not found, ends unverified.
- **Executor fixes found on the dev set:**
  - Safari consent dialogs are dismissed by keyboard (Option-Tab reaches buttons).
  - Windows: the front Explorer window is raised (not a new Home window), a quit closes every window of the app, and
    a rename keeps the file's extension.
  - File steps act on the listed item's own ref (`item_ref`). File Explorer also marks the navigation pane's folder as
    selected. Acting on that selection had copied a whole drive (see the incident below).

**Splitter re-evaluation after the schema change** (pilot sets; v4 rerun the same day, since the numbers move by about
1 point run to run):

| set | v4 exact / confident-wrong | v5 exact / confident-wrong |
|---|---|---|
| A | 84.4 / 12.0 | 84.4 / 11.6 |
| C | 91.0 / 9.0 | 89.7 / 10.3 |
| C_haiku | 84.1 / 15.9 | 81.7 / 18.3 |

Per item:
- A: lost 1, won 1.
- C: lost 2, won 1.
- C_haiku: lost 2.

The losses are slot drift (a date dropped from a reminder title, a type step read as a new text file, a file name
with an extra word). There's one real shift: a stop-the-music request now becomes mute (a set_value) instead of quit
Music. The rules run before the splitter, so on the dev and benchmark sets the splitter sees few requests.

**Harder dev set** (`tools/voice_dev_v5.json`, 60 requests: 30 Mac desktop+web, 30 Windows desktop+web):
- Phrased like people talk: fillers, indirect phrasing, sites named without "website", vague folder references.
- Each request has its own setup, checker and cleanup.
- Written without reading any benchmark text. Every request is under the word-Jaccard bound, and the leakage tests
  pass.
- v4 ran from the frozen e34d9b67 worktree, under the same harness, without the shell.

| set | v4 pass / claimed-but-failed | v5 pass / claimed-but-failed | new step types (v4 → v5) | median done (v4 / v5) | p90 done (v4 / v5) | model calls (v4 / v5) |
|---|---|---|---|---|---|---|
| Mac (30) | 13 / 2 | **28 / 0** | 0/13 → 13/13 | 5.55 / 5.5 s | 27.8 / 23.6 s | 36 / 24 |
| Windows (30) | 10 / 1 | **26 / 0** | 1/8 → 8/8 | 16.45 / 9.95 s | 19.8 / 18.0 s | 47 / 35 |

- I widened three checkers after the runs. In each one the agent's answer was right and the checker was too narrow:
  a Maps route view, weather words in a weather answer, and the Sun's distance given in metres. None of the three
  changes a v4 row. With the original Maps checker, Mac v5 is 27/30. The Windows count includes the widened read
  checker (25/30 as run).
- Mac misses: two YouTube plays in Safari (the consent dialog is handled, but the page exposes almost no video
  links).
- Windows misses:
  - open and quit Notepad, where a pre-existing tabbed Notepad window got in the way;
  - two reads that ended honestly unverified.
- At the start of the round, the same set was Mac 21/30 and Windows 20/30 with 1 claimed.

**Everyday runs, frozen at 46996b20** (Mac 30, Win web 23, Win settings 4). Haiku numbers are the existing records on
the same tasks, and Haiku turns are their `turns` field. No Haiku runs were made on this branch.

| set | tasks | **v5 pass** | v4 pass | Haiku pass | claimed-but-failed (v5 / v4 / Haiku) | median done (v5 / Haiku) | p90 done (v5 / Haiku) | median tool calls (v5 / Haiku) | model calls (v5) / Haiku turns |
|---|---|---|---|---|---|---|---|---|---|
| Mac desktop | 30 | **21** | 14 | 26 | **0** / 0 / 2 | **5.3 s** / 16.3 s | **8.8 s** / 36.6 s | **11** / 12.5 | **31** / 437 |
| Win web, product, pass a | 23 | 3 | 9 | 14 | **1** / 5 / 9 | 13.2 s / 12.8 s | **24.7 s** / 38.7 s | 14 / 8 | **45** / 274 |
| Win web, product, pass b | 23 | **10** | 9 | 14 | **1** / 5 / 9 | **6.0 s** / 12.8 s | **17.6 s** / 38.7 s | 11 / 8 | **32** / 274 |
| Win settings (dev) | 4 | **3** | 2 | n/a | 0 / 0 / n/a | 7.9 s | 12.3 s | n/a | 5 |

- **Mac:** 8 tasks won against v4, 1 lost, 13 kept. 4 of the 21 passes went through the shell (volume, mute, dark
  mode, a reminder), which Haiku didn't have. The gap to Haiku is 5 tasks (v4: 12). Claimed-but-failed stays 0.
- **Win web, two passes at the same commit.** Pass a is the measurement as run. It made 69 error calls: 45
  `server_error` in the two media-playing tasks, then 24 `ambiguous_surface` across the next 9 tasks (v4's run: 3
  error calls). Nearly everything after the second media task failed. Pass b, the next run on the same VM, made 0
  error calls and passed 10. The dev harness resets Edge before each request; the benchmark doesn't. So a media page
  left behind by one task can break the next ones. I didn't diagnose this further or fix it, since that would mean
  working from benchmark traces. The task-to-task carry-over is an open gap (Known gaps).
  - Pass b against v4: 2 tasks won, 1 lost, 8 kept.
  - Pass b was stopped once by my shell's 30-minute limit after 13 tasks, then resumed. The runner skips finished
    tasks. I removed its leftover VM lock (my own label, no live holder) before resuming.
  - Claimed-but-failed is down from 5 to 1 in both passes. Pass a's done-time medians are inflated by the error
    cascade.
- **Win web is slower at the median than v4** (pass b 5.75 s against 4.20 s, by the latency tool): act time rose to
  47% of the wall time. That is likely the landing checks added this round (the host match, the site search, a
  bot-check wait) and first-result clicks, but I haven't measured it per step. p90 is about the same (17.3 s against 17.8 s).
- **Win settings:** dark mode now passes through the shell (on the unactivated VM, Personalization is disabled in the
  GUI). The 24-hour clock still fails: the toggle isn't on the named page.

**Root causes of the misses** (counts and categories only, from the step types and outcomes in the result records;
no fixes made from these traces):
- **Mac (9 misses, 0 claimed):**
  - the finish rule refused after a checked step (a dictionary read, a TextEdit file, playing a file): 3;
  - reads that ended unverified (a note's contents, a stock price, a percent calculation compiled as a currency
    conversion): 3;
  - System Settings controls not found (clock seconds, natural scrolling): 2. Haiku also missed natural scrolling;
  - a file move whose item wasn't found: 1.
- **Win web, pass b (13 misses, 1 claimed):**
  - 1 claimed: an image search where the landing passed as done.
  - the finish rule refused after a checked step (close a tab, a recipe search, a translation): 3;
  - reads that ended unverified (price, count, definition): 3;
  - a named site's landing unverified (two then tried the site's own search and the finish rule refused): 3;
  - a first video result clicked, but playing not verified: 1;
  - asked or refused (a board move, zoom): 2.
- **Win web, pass a (20 misses, 1 claimed):** the same claimed task. 11 misses come from the error cascade described
  above. The rest fall into the categories of pass b.
- **Win settings (1):** 24-hour time, the toggle isn't on the named page.

**Latency** (the bench clock starts at the request text):
| from request start | Mac v4 (30) median / p90 | **Mac v5 (30)** | Win web v4 (23) | Win web v5 pass a | **Win web v5 pass b** |
|---|---|---|---|---|---|
| plan ready | 0.86 / 1.02 s | 0.91 / 1.34 s | 0.70 / 0.97 s | 0.75 / 1.02 s | 0.73 / 1.03 s |
| first action | 0.92 / 1.49 s | 0.93 / 1.63 s | 0.71 / 0.97 s | 0.75 / 1.02 s | 0.74 / 1.03 s |
| done | 5.83 / 12.18 s | **5.16 / 8.56 s** | 4.20 / 17.84 s | 12.87 / 24.45 s | 5.75 / 17.27 s |

- Plan ready and first action stay under 1 s at the median. The Mac's plan-ready p90 rose by 0.3 s (not diagnosed).
- Mac done p90 fell from 12.2 to 8.6 s. Volume, mute, dark mode and reminders take one shell call instead of a long
  Settings walk.
- Where the time goes (Mac): snapshot 26%, act 22%, open 20%, idle 12%. Win web pass b: act 47%, idle 22%. Pass a's
  idle share was 47%: the error cascade.
- ASR is unchanged (84 ms).

**Incident on the Windows VM (dev runs, before the fix).** In two dev runs, a copy step acted on the selected item.
In File Explorer that included the navigation pane's "Local Disk (C:)", so CTRL+C/CTRL+V copied the drive into
itself. A recovery step then clicked "Try Again". The result was `C:\Local Disk`: 118,417 files, 16.9 GB, and free
space down to 5.3 GB. What I did:
- cancelled both copy operations in the "Interrupted Actions" dialog;
- checked that the folder had no reparse points, then deleted it (`rmdir /s /q`). Free space is back to 22.4 GB,
  and the user folder and `C:\tg` are intact;
- closed the leftover Explorer window, and answered No to a stray extension-change prompt.

Separately, a mistyped `voice_dev run --help` started an old dev run into a directory named `--help`. I stopped it,
ran the cleanup of the one request it had started (a rename), and removed the directory.

The fix is `item_ref`: file steps act only on a ref whose label matches the listed file and isn't in the navigation
pane or tree. A move or copy with no such ref stops before any key is sent. The selection fallback excludes
navigation and tree rows. Tests cover both cases.

**VM state after the round:** Mac: volume 100, not muted, light mode (read back after the runs). Windows: volume 70, not muted, light
theme (AppsUseLightTheme and SystemUsesLightTheme both 1). Edge is left with one window. A Microsoft Teams window has
been open on the Windows VM since before the benchmark passes. I didn't open it on purpose, and I left it alone.
The E4B server was stopped after the runs (it had been started with the voice-v4 config; voice-v5's config is a copy
with only the name changed), and no `/tmp/tg-*.lock` remains.

**Tests:** planner 893 passed, 2 skipped (leakage tests included). Root 3416 passed, 81 skipped.

## voice-v6: speed round, stopped early for safety (frozen commit 83c232fa, Dec 31)

The goal was an 80% cut in median done time (Mac 5.3 s → ~1.1 s, Win web 6.0 s → ~1.2 s) with no loss in pass rate or
claimed-but-failed. **It was not reached.** Mac desktop's median fell 3% and its p90 10%. The official Win web run was
stopped after 9 of its 23 tasks because the executor's fallback could type into an unverified window (see "Safety
incident"). Win settings was skipped. No tiny-grounder code changed (grounder_tool/, grounder/ and demo/ are
untouched). All fixes come from my own dev requests. Benchmark output was used only as counts, step types, call names,
error codes and timing fields.

### Where the time goes (step 0)

Per task class, v5's official Mac run (46996b20) against v6's (83c232fa), from `tools/voice_budget.py`. The time is
per request, from the request text.

| class (Mac, n) | done median / p90, v5 | done median / p90, v6 | MCP calls v5 → v6 | biggest items (v6, count x mean) |
|---|---|---|---|---|
| clock/calendar/notes (7) | 6.67 / 7.94 s | **4.89 / 6.23 s** | 9.1 → 8.1 | act 2.4x829 ms, open 1.0x1411 ms, snapshot 2.9x347 ms |
| settings (6) | 4.30 / 5.09 s | **3.90 / 4.88 s** | 15.5 → 14.5 | snapshot 7.3x140 ms, open 1.3x678 ms, fixed naps 1.5 s |
| file op (6) | 4.60 / 5.26 s | 4.97 / 6.27 s | 13.0 → 12.7 | act 3.0x610 ms, snapshot 4.7x218 ms |
| web search/read (5) | 7.27 / 10.63 s | **6.91 / 9.06 s** | 14.0 → 11.6 | open 1.4x994 ms, snapshot 3.4x548 ms, ocr 0.6x1136 ms |
| open app/item (4) | 2.37 / 8.44 s | **2.05 / 7.72 s** | 8.0 → 7.8 | open 1.2x613 ms, act 2.0x387 ms |
| maps (2) | 6.09 / 7.43 s | 6.48 / 7.64 s | 7.5 → 7.5 | open 1.0x2317 ms, naps 2.75 s |
| **all (30)** | 5.16 / 8.56 s | **4.98 / 7.72 s** | 11.7 → 10.8 | snapshot 4.3x257, act 1.8x596, open 1.3x826 ms |

The E4B split is 0.5 s of that, ASR 84 ms. Everything else is tiny-grounder round trips into the VM: AX walks, acts,
opens. On Windows a UIA act is 1–2.5 s, and opening File Explorer by name makes a new window (6.9 s).

**Measured floors** (`tools/voice_floors.py`, medians):

| floor | Mac VM | Windows VM |
|---|---|---|
| tiny-grounder round trip (find, no match) | 10 ms | 18 ms |
| in-VM shell call | 105 ms | 2250 ms per job, **55 ms resident** (new, below) |
| browser activation | 832 ms (Safari) | 5 ms (Edge) |
| typing an address | ~1 s | – |
| page load to a new title | example 0.66 s, bing 1.07 s, youtube 0.68 s, wikipedia 5.2 s | not re-measured |
| cold app launch | TextEdit 0.39 s | Notepad 1.7 s |
| File Explorer opened by name | – | 6.9 s |

At these floors an 80% cut isn't possible for web classes: a heavy Safari page costs 2–9 s per walk, and a Wikipedia
load alone is ~5 s. On desktop classes the remaining time is the act and walk costs per tiny-grounder call. Cutting
them further means fewer calls, not faster ones. That's where v6's gains came from.

### Levers, kept and rejected

- **E4B speculative decoding (kept):** llama-server's `ngram-map-k` drafts (n 4, m 16, 16 draft tokens). Split wall
  median 719 → 516 ms (p90 941 → 736 ms), 78% draft acceptance. Exactness is unchanged on the pilot sets (A 84.4,
  C 88.5, C_haiku 81.7). Other settings measured: ngram-simple 744 ms, n 8 645 ms, n 3 529 ms, a 16k context 733 ms
  (no gain).
- **A shorter grammar output (rejected):** a key=value line form (12 tokens against JSON's 22) cut the split to 460 ms
  but lost exactness (A 84.4 → 69.8, C 88.5 → 79.5). It stays behind `voice_split_format`, off.
- **Resident Windows shell (kept):** a hidden, non-admin PowerShell in the interactive session, started once by the
  scheduled-task job. It listens on the guest's loopback only and is reached through its own ssh ControlMaster. A script
  takes ~55 ms instead of ~2.25 s. Windows dev settings median 5.8 → 1.1 s (dev pass c). It stops on idle (15 min) and at
  the end of every run. **Fairness:** Haiku had no shell; every shell use is the same as v5's (volume, mute, dark mode,
  reminders, screenshots, file-size checks), only faster.
- **Fewer round trips (kept):**
  - no snapshot before opens and shell steps;
  - the Windows address read folded into the submit act;
  - a macOS address with a path typed and submitted in one act;
  - a read on macOS reuses the landing's walk;
  - one targeted find (the asked field) before the subject's words;
  - no cookie-banner search on Wikipedia;
  - the zip selects its row and opens its menu in one act.
- **Event-driven waits (kept):** the fixed sleeps in timers, alarms, calendar, zip and page waits are now polls on the
  receipt (0.25 s looks). The logged naps that remain are failure paths and the play-state check.
- **Starting early (kept for app opens only):** an app named in the request is opened while the split decodes, and the
  open is undone if the plan disagrees. URL speculation was removed. On Windows an open by name made a new Edge window
  (6 s), and on macOS it re-walked the heavy page in front (8.6 s).
- **Not available:** reading Safari's address through its scripting dictionary needs an Automation permission (-1743).
  I didn't grant one in the VM.

### Accuracy and safety fixes (dev requests only)

- **Finish refused after a checked step:** across the v5 and v6 dev runs, 48 requests had every step verified and the
  finish rule still refused them. 46 of them had succeeded. The cause: the goal-derived check couldn't name the change
  ("the bbc website", "draft two" for `draft two.txt`). A plan whose steps all verified their own readbacks now counts
  as the change, with these exceptions:
  - not after a refused landing;
  - not for a question;
  - not for a play request unless the player was seen playing;
  - not for steps that write text content (added after the official Mac run, which showed one claimed-but-failed from
    it; below).
- **Play requests:** "get a … video going" and "i want to hear …" now open the first result. A video page whose title
  names only the site waits for its title, and a playing player confirms the landing.
- **Reads:** a Windows read that saw only the browser's controls walks the page once more. A dictionary heading, a tab
  title or a synonym note is never a definition. Translations, definitions and conversions are always read back.
- **File-op safety:** a copy, cut, paste or delete whose target is a drive root, a system folder or the home folder is
  refused, and one over 1000 items or 2 GB is asked about first. This includes the v5 navigation-pane case.
- **Window recovery:** after an `ambiguous_surface` or `server_error` while browsing, the executor opens the browser's
  surface, presses Escape and retries once. My media-then-web dev sequence without resetting Edge passed 7/8. **In
  the benchmark it didn't clear the cascade** (below).

### Results, frozen at 83c232fa

Haiku numbers are the existing records on the same tasks, with no Haiku runs on this branch. The load average was
logged during the runs (Mac: 1-minute load 3.0–6.7, median 4.6; Win: 3.1–4.9).

| set | tasks | **v6 pass** | v5 pass | Haiku pass | claimed-but-failed (v6 / v5 / Haiku) | median done (v6 / v5 / Haiku) | p90 done (v6 / v5 / Haiku) | median tool calls (v6 / Haiku) | model calls (v6) / Haiku turns |
|---|---|---|---|---|---|---|---|---|---|
| Mac desktop | 30 | **21** | 21 | 26 | 1 / 0 / 2 | **5.2 s** / 5.3 s / 16.3 s | **8.0 s** / 8.8 s / 36.6 s | **9.5** / 12.5 | **33** / 437 |
| Win web, product (stopped after 9) | 9 of 23 | 2 | – | 5 (same 9) | 0 / – / 4 | 14.4 s / – / 22.1 s | 22.1 s / – / 42.4 s | 25 / 13 | 18 / 142 |
| Win settings | 4 | skipped | 3 | n/a | | | | | |

- **Mac:** the same 21 passes as v5. 1 task changed: the TextEdit file task went from refused (v5) to claimed but
  failed (v6). The new verified-plan rule took the step's own readback (the file exists) over the goal check. The fix
  after the run (content-writing steps keep the goal check) is unit-tested, not re-measured. By the latency tool, done
  is 4.98 s median / 7.72 s p90 against v5's 5.16 / 8.56 s. Plan ready is 0.78 s, first action 0.81 s.
- **Win web (partial, stopped for safety):** 2 of 9 against Haiku's 5 of 9 (Haiku claimed 4 false successes on those
  9; v6 0). The same cross-task cascade as v5's pass a:
  - from the 4th task, `server_error` on find, snapshot and open;
  - from the 5th, nearly every act returned `ambiguous_surface` (28 `ambiguous_surface`, 20 `server_error` in all);
  - the recovery (open the browser surface, Escape, retry) ran but didn't clear it. The step then fell back to keyless
    Ctrl+L and typing: 23–52 tool calls per task.
  - DuckDuckGo pages in the window list come from the bench's Edge state, not from v6 code. They appear in v5's
    benchmark traces too, and v6 types only bing.com, site and translate addresses.
- **Latency target:** not met. Mac median −3.5%, p90 −10%. The other gains are in classes the benchmark has few of
  (Windows settings 5.8 → 1.1 s on the dev set). The dev set's v5 → v6 timings aren't comparable: the v6 dev passes ran
  while another job held the host's load average around 13 (acts 2–10x slower). The dev set's pass counts are below.

**Dev set (v5's 60 requests + 12 new v6 ones, the frozen worktree at 06cc2d27):**

| set | v5 pass / claimed | v6 pass / claimed |
|---|---|---|
| Mac (30 v5 + 5 v6) | 27/30, 1 | 31/35, 0 |
| Windows (30 v5 + 7 v6) | 25/30, 0 | 30/37, 0 |
| media then web, Edge not reset (8) | – | 7/8, 0 |

### Safety incident: keyless typing after an ambiguous surface (Win web, official run)

The navigate fallback for a missing address-field ref was Ctrl+L, keyless typing and Enter. Those keys go to whatever
window the server takes as active. A Microsoft Teams window is open on the Windows VM. What happened, from the traces
(op types and error codes only) and a read-only check of the VM after stopping:
- Every keyless type/key act in the run that had no anchoring ref returned `ambiguous_surface`: 28 acts across 5
  tasks, 10 of them with text (Ctrl+L, text, Enter). tiny-grounder
  raises that while resolving the surface, before anything is dispatched, so none of that text reached a window. The
  keys that did run (Escape and Enter) were anchored on Edge's address-field ref.
- The VM after the run: Edge (front page DuckDuckGo's home), Microsoft Teams, and two Settings windows. No terminal,
  PowerShell or Notepad window. Teams is on its sign-in screen ("Sign in", "Join a meeting"): not signed in, so no
  message could be sent and there is no draft. I changed nothing there.

**Fix (after the freeze, unit-tested, not re-measured):** a choke point in the session's `call` covers every act,
including the skill macros'. A key or text with no element ref is:
- anchored when an earlier action in the same batch names a ref (a batch never spans surfaces);
- refused while browsing if it is text: text goes only into a ref on the browser surface;
- otherwise pinned (`surface`) to the surface this request opened or acted on by a ref, the browser's while browsing;
- refused when there's no such surface, or when that window is a terminal or a chat app (Teams, Slack, Outlook,
  PowerShell, …). The step then ends unverified.
The navigate fallback no longer types: without the address field's ref the page isn't opened. The recovery's Escape
is pinned to the browser surface it opened.

### Disclosure

- **Aborted start:** my first official attempt started when a load gate fell through: the host's 1-minute load spiked
  to 296 (another session's jobs and a build, not mine). It ran 13 Mac tasks (10 pass / 3 fail by line count), and the
  E4B server hit its 2-hour background limit. I stopped it and set it aside (local only, not counted). The official
  run waited for load < 6 held for 3 minutes, would have paused above 15, and restarted the server between phases.
- While looking up the v5 bench command I opened a v5 benchmark log. Its first lines showed one task's text and answer.
  No change came from it; I went back to counts only.
- **VM state after the round:** Mac light mode, volume 100, unmuted. Windows volume 70, unmuted, light theme (both
  registry values 1). The resident shell is stopped, the E4B server is stopped, and no `/tmp/tg-*.lock` remains.
- **Defaults stay at voice-v5.** voice-v6 isn't validated on Windows web, and its safety fix came after the freeze.

**Tests:** planner 922 passed, 2 skipped (leakage tests included). Root 3416 passed, 81 skipped.

## voice-v7 (tiny-grounder from PR #50)

The same voice agent (`t3/voice-v0` at e7419837, config `voice-v6.toml`) measured on two tiny-grounders, run one
after the other per task on the same VMs and host (Dec 31):
- **Arm A:** the current tiny-grounder on this branch.
- **Arm B:** `grounder_tool/`, `grounder/`, `demo/` and `tests/` taken verbatim from PR #50
  (`t3/cross-platform-efficiency` at 70778a22). The one merge conflict, `demo/macapps/remote.py` (bench setup
  timeouts), was resolved with PR #50's hunks. `tools/readme_bench.py`, `tools/webarena.py` and
  `runs/webarena/compare/` also came from PR #50, only because its root tests import them. Arm B is local only;
  nothing of it is pushed here.

**Contract:** PR #50 doesn't change what the voice executor relies on: the tool names and arguments, and the receipt
fields it reads (`dispatched`, `page_replaced`, `readback`, `state_changes`, `focus`, `first_rows`, `collections`,
`windows`, `next_call`). Neither arm needed a voice-side change.

**How it ran:**
- Each task ran on both arms, alternating which arm went first. Each run was one bench runner process, which deploys
  that arm's tiny-grounder (and on Mac its Swift helpers) into the VM at start. After every run, the md5 of 7
  server/extract files (+2 Mac helpers) in the VM was checked against the arm. All 106 runs matched, and the two arms'
  files differ, so the check tells them apart. The settings dev runner doesn't deploy, so the arm was deployed before
  each settings run.
- **Load gate:** before each run, the 1-minute load had to be under 6. After a sample of 6 or more, it had to stay
  under 6 for 3 minutes first. Above 15, the run would have been stopped and redone. Load during the runs was
  2.6–6.9, with no stop.
- Before Win web, the leftover windows from my dev runs (two File Explorer windows) were closed by their Close-button
  refs, so both arms started from the same Edge state.

**Step 1, the post-freeze fixes on my dev requests (arm A, host load 12–38, timings not usable):**

| set | pass | claimed but failed |
|---|---|---|
| Mac (35) | 31/35 | 0 |
| Windows (37) | 32/37 (first pass 29/37) | 0 |
| media then web, Edge not reset (8) | 6/8 (first attempt 0/8) | 0 |

- The TextEdit request passes again: content-writing steps keep the goal check.
- On Windows, an Edge "Translate page from Russian?" bubble, left by a translate request, held the foreground.
  tiny-grounder then refused keys to Edge. Every request ended blocked, with no keyless input (14 navigations refused
  for want of an address ref, 0 keys sent without a ref). After the bubble went away, 3 of the 6 failed requests
  passed on rerun.
- 10 Windows requests were cut off by ssh timeouts under the load and were resumed.

### Results

Haiku is the existing records on the same tasks (no Haiku runs on this branch).

| set | tasks | pass A / B / Haiku | claimed-but-failed A / B / Haiku | median done A / B / Haiku | p90 done A / B / Haiku | median tool calls A / B / Haiku | model calls A / B, Haiku turns |
|---|---|---|---|---|---|---|---|
| Mac desktop | 30 | 21 / 21 / 26 | 0 / 0 / 2 | **5.1** / 6.1 / 16.3 s | **8.9** / 9.9 / 36.6 s | 9.5 / 9.0 / 12.5 | 33 / 33, 437 |
| Win web, product | 23 | 6 / 7 / 14 | 2 / 2 / 9 | **3.9** / 4.4 / 12.8 s | 19.8 / **18.0** / 38.7 s | 9 / 11 / 8 | 48 / 47, 274 |
| Win settings | 4 | 3 / 3 / n/a | 0 / 0 | 7.4 / 8.4 s | | 1 model call each | |

- **Mac:** the same 21 tasks pass in both arms. Arm B is slower: faster on only 9 of 30 tasks. The gap is mostly in
  `open`, 1587 ms per call against 807 ms. Acts are 684 against 561 ms; snapshots are about the same.
- **Win web:** the arms differ on one task. Arm A got 16 `server_error` codes, all in that one task (the video task),
  and failed it; arm B passed it. Neither arm cascaded: 0 `ambiguous_surface` in both (v6: 28), and each had 2
  `unknown_surface` and 1 `open_failed`. The keyless guard refused 5 keyless steps in each arm, and no keyless input
  reached a window. 6–7 of 23 is still far below Haiku's 14, though Haiku claimed 9 false successes against our 2.
- **Win settings:** the same 3 of 4 pass (the 24-hour clock fails in both).

**Latency (tools/voice_latency.py: plan ready / first action / done, median; done p90):**

| set | arm A | arm B |
|---|---|---|
| Mac desktop | 0.79 / 0.81 / 4.92 s, p90 8.67 s | 0.95 / 0.97 / 5.84 s, p90 9.69 s |
| Win web | 0.58 / 0.75 / 3.71 s, p90 19.57 s | 0.57 / 0.69 / 4.17 s, p90 17.73 s |

**Per class, median done (tools/voice_budget.py), arm A / arm B:**
- **Mac:**
  - clock/calendar/notes: 5.02 / 6.97 s
  - settings: 3.85 / 3.01 s
  - file op: 5.00 / 6.74 s
  - web read: 5.76 / 7.44 s
  - open app: 1.86 / 2.67 s
  - maps: 7.98 / 7.17 s
- **Win web:**
  - web read: 6.19 / 4.50 s
  - web open: 3.21 / 3.61 s
  - media: 19.57 / 17.73 s
  - open app: 4.44 / 4.36 s
  - file op: 0.41 / 1.26 s

**tiny-grounder time per call (mean), arm A / arm B:**

| OS | act | snapshot | open | find |
|---|---|---|---|---|
| macOS | 561 / 684 ms | 271 / 283 ms | 807 / 1587 ms | 59 / 54 ms |
| Windows | 1033 / 1114 ms | 73 / 73 ms | 156 / 122 ms | 68 / 86 ms |

Windows act times include the in-act page-load waits: 1.86 / 1.96 s per request.

**Takeaway:** on this voice agent, PR #50's tiny-grounder at 70778a22 gives the same Mac pass set but is about 0.9 s
slower per Mac request, mostly in `open`. On Windows web it's one task better, roughly even on time, and Windows act
latency is unchanged. That thread has been asked to fix Windows act latency; a later PR #50 head needs a rerun.

### Disclosure

- **Discarded runs:** the E4B server I started at 16:05 died (SIGKILL; its lock was left behind) between 16:53 and
  17:05. The first 13 A/B Mac runs (17:05–17:40) had no splitter: `voice_split_error`, connection refused. They are
  discarded and set aside locally, not counted. Since 17:42 the controller owns the server, checks its `/health`
  before and after each run, and every counted record has 0 split errors.
- The controller was restarted once more at 18:24, between runs, to apply the lighter load gate. Finished runs were
  kept.
- **Win transport:** ssh/scp to the Windows VM reset often: 8 (A) / 12 (B) deploy retries, and 2 (A) / 3 (B) task
  attempts retried by the bench for transport errors. The bench counts only the attempt that ran clean.
- **Shell:** as in v5/v6, the Windows skills use the resident PowerShell, and the Mac skills use the VM shell.
  Haiku had no shell.
- **Arm B root tests:** 4571 passed, 15 failed. After adding `runs/webarena/compare/`, 3 are left:
  - a latency test that also fails in arm A under the load;
  - `test_planner_conventions`: PR #50 changed the server instructions, and the plain planner arm's copy is still the
    old text (the voice agent doesn't use it);
  - `test_macapps_sessions::test_foreign_bench_processes`: a NameError, because `re` isn't imported in PR #50's
    `demo/macapps/bench.py` (line 369). That's a PR #50 bug; it wasn't edited here.
- **Arm A:** planner 923 passed, 1 skipped; root 3415 passed, 1 failed (the same latency test, p95 7.9 s against
  7.0 s under load). Arm B planner: 923 passed, 1 skipped.
- **VM state after the round:** Mac light mode, volume 100, unmuted; Windows light theme. The resident shell and the
  E4B server are stopped, and no `/tmp/tg-*.lock` remains.

## voice-ux v1: hands-free turns and talk to interrupt (phases 1 and 2 of docs/voice-ux-research.md)

`grounder-voice --listen` opens one listening session at start. There is no key per turn. You talk over the agent to
interrupt it. Push-to-talk (no `--listen`), `--typed` and `--once` work as before, and the benchmark configs don't use
the listener, so benchmark runs don't change.

```sh
planner/.venv/bin/grounder-voice --listen --target mac-vm            # microphone; earcons on the default output
planner/.venv/bin/grounder-voice --listen --target win-vm --audio req.wav corr.wav --interrupt-delay 0.3   # clips
```

**Pieces** (all in `planner/`, front end only):
- `speech/listener.py`: the headless engine, an asyncio service with an event API: `speech_started`, `partial`,
  `turn_committed`, `request` / `answer`, `interrupt(kind)`, `ignored`, `stopped`. Audio comes from `MicSource`,
  `ArraySource` (a WAV array, real time or fast) or `StreamSource` (silence with clips queued into it). A tray or
  menu-bar app can host the same engine later.
- `speech/turn_models.py`: Silero VAD v6.3 (MIT, commit 63d4a2a7) and Smart Turn v3.2 CPU (BSD-2-Clause, HF revision
  f766f81d). Licences were checked on the repos. Both are downloaded on first use (the HF cache, and
  `~/.cache/grounder-voice/models`) and checked against pinned sha256 values. Smart Turn's Whisper log-mel front end
  is reimplemented in numpy; it matches `transformers.WhisperFeatureExtractor` to within 8e-6.
- `speech/asr.py`: the ASR interface (`TurnASR`: `load()`, `transcribe(samples) -> str`). Backends: `parakeet`
  (default) and `tinyasr` (registered lazily: it uses `TinyASRTurn` from t3/voice-tinyasr's `backends/tinyasr.py` once
  that file is in the tree).
- `assistant/turns.py`: the addressee filter and the interrupt kinds, rules first, E4B only for turns the rules can't
  place (one JSON-schema call that picks a kind and never writes steps).
- `assistant/interrupts.py` + one hook in `session.py` (`interrupt_point`, called before each step and once after the
  last): the pause point. With no hook set (benchmarks, typed input) the plan goes on unchanged.
- `assistant/listen.py`: the CLI loop. Esc Esc cancels the running request at once; Ctrl-C cancels it and quits.
- `speech/earcons/`: `heard.wav` (60 ms, played at speech onset while the agent acts or within 8 s of a directed
  turn) and `got_it.wav` (200 ms, played when a turn starts work). Generated sine tones, 2 KB and 6 KB
  (`tools/make_earcons.py`).

**Endpointing.** The engine uses 32 ms frames and a 500 ms pre-roll.
- After 64 ms of silence the ASR decodes the utterance in the background. At 200 ms, Smart Turn runs on the turn's
  audio.
- The turn is committed at once when the words make a whole request. That means the step rules parse all of it, or
  (while the agent acts) it is a whole interrupt phrase. This holds unless Smart Turn is sure the turn isn't over
  (p < 0.02).
- If only Smart Turn says the turn is done, it is committed at 1.3 s of silence. If neither says so, at 2.2 s
  (200 ms + the 2 s extension). A dangling last word ("and", "to", "um", ...) always waits.
- The words count because Smart Turn rated several flat TTS endings as unfinished (10/44 complete sentences timed
  out on prosody alone). The recognizer also hides some dangling words: "Safari and" became "Safarian.", "to" became
  "too", and an "um" at the pause became "arm" or "earn".
- The 0.02 threshold and the 1.3 s wait were set on these same clips: they are dev numbers, not held-out ones.

**Addressee filter (idle).** A turn starts work only when it reads as a request (a command verb or a request frame,
and the rules or E4B agree), an answer to the open question, or a correction. Everything else is ignored: fillers,
exclamations, rhetorical questions, and talk with broadcast words ("we", "our", "the show", "today"). There is no wake
word.

**Interrupts (acting).** A turn said while the agent acts pauses the executor after its current step. What happens
next depends on the kind:
- `stop` ("never mind", "that's enough"): end cleanly with what was done ("Stopped. Done: open ...").
- `correction` ("actually Lisbon", "no, open Calendar instead"): the request with the new words (cleanup.py's
  "X, actually Y") is compiled again, steps already done are dropped, and the goal the finish rule checks becomes the
  new request.
- `hold` ("hang on"): wait up to 30 s for the next turn ("go on", a correction, a stop).
- `addition` ("and also mute it"): the new steps run after the plan.
- `other`: resume at once.

### Results (clips: macOS `say` voices, 12 voices, pink noise and hum; `tools/voice_ux_clips.py`, `tools/voice_ux_bench.py`)

Clips are streamed in real time (the background clips as fast as the engine takes them). The host was shared with two
other agents' VM runs, at load average 12–18 during the final run.

| test | target | Parakeet (final run) | Parakeet (earlier run, lower load) | TinyASR (span decode) |
|---|---|---|---|---|
| 44 complete requests: speech end → commit, p50 | ≤ 350 ms | **349 ms** (p90 1366, 22/44 ≤ 350) | 302 ms (p90 1367, 36/44 ≤ 350) | 350 ms (p90 1969, 22/44 ≤ 350) |
| 22 requests with a 0.6–1.2 s mid-sentence pause: cut off early | ≤ 1 | **1** ("Open Safari and" heard as "Open Safarian.") | 1 | 1 |
| 10 min of podcast/TV talk, 137 sentences, short gaps (43 turns): work started | 0 | **0** (4 E4B calls) | 0 | — |
| 10 min of the same talk, 2.4–3 s gaps (97 turns, one per sentence): work started | 0 | **0** (9 E4B calls) | 0 | — |
| 34 interrupt phrasings over 5 kinds: correct | ≥ 90% | **34/34** (stop 7, correction 8, hold 6, addition 6, other 7) | 34/34 | 32/34 (2 stops misheard) |
| interrupts: speech end → verdict, p50 | ≤ 400 ms + current step | **342 ms** (rules 323 ms; p90 2.3 s: the 6 not-for-me turns go to E4B) | 324 ms | 332 ms |
| speech onset → speech_started / heard-you earcon, p50 | ≤ 100 ms | **83 ms** | 84 ms | 84 ms |

- **Commit latency.** Among the 37 turns that ended on the words or the prosody: VAD lag p50 26 ms, plus the 200 ms of
  silence, plus 70 ms (low load) to 95 ms (load 12–18) of decoding. The 3 timeouts are recognizer errors ("Mute the
  sound" heard as "Read the sound", "tab" as "tap", "What time" as "Work time"). "Work time is it in Tokyo" was then
  not taken as a request. 4 more commit at 1.3 s because the step rules don't parse them ("set a timer for ten
  minutes", "bookmark this page", "set an alarm for 7 in the morning", "open Maps and find coffee near me"). E4B
  accepts them, but got-it then comes ~1 s later.
- **Background.** Sentence by sentence (the 50 source sentences as text), 2 of 50 were first taken as requests by
  E4B: "Let's take a quick look at the numbers…" and "Check out the show notes…". The broadcast-word veto was added
  for them, so the 0 includes a fix made on this set.
- **Pause latency** is measured from speech end to the verdict reaching the pause point. The executor waits there only
  while someone is talking or a turn is being classified. A verdict that arrives during a step is applied when that
  step ends.
- **TinyASR** (t3/voice-tinyasr f7663cd5, its `TinyASRTurn` and helper binary, load average ~7). It plugs in through
  `TurnASR` unchanged and matches Parakeet on commit p50 and pause cuts. Its span decode costs 320–410 ms, because each
  call opens a streaming session and pads 300 ms. That cost is mostly hidden inside the 200 ms wait, because the
  decode starts at 64 ms of silence. It ends most transcripts with "…", which first read as a dangling end; the first
  run (p50 518 ms, every paused turn waiting 2.2 s) was before that fix. Its two misses were "Stop." and "Cancel
  that." heard differently. Wiring its streaming `feed`/`finish_turn` into the engine would remove the per-span
  session cost; that is not done here.

**Memory and CPU** (`tools/voice_ux_ram.py`, macOS `phys_footprint`, fresh processes; RSS shrank under memory
compression and gave negative deltas):
- In a real session (Parakeet loaded first), VAD + Smart Turn add **11.5–11.9 MB** at load and **30.5–33.2 MB** after
  222 s of audio. The target is ≤ 40 MB.
- Cold (no other onnxruntime session in the process), they add 38–39 MB at load and 68–74 MB after the runs.
- The sessions use basic graph optimization, no prepacking, no arena and no memory pattern. That measured ~10 MB less
  than ENABLE_ALL with prepacking.
- CPU: VAD 0.003 s per second of audio. Smart Turn 42–47 ms per call (one thread), one call per pause of 200 ms or
  more. Together ≈ **0.012 CPU-s per audio second**. ASR decodes come on top: one per pause of 64 ms or more, plus a
  partial about once a second while speaking (mic mode only).

### Live checks (VMs, real executor, clips through `--listen --audio`)

Both VMs, the real executor and tiny-grounder over `tools/vm_mcp.py --session`, under the VM locks
(`runs/voice-ux/live.sh`, local). The E4B server was the shared one on :8091, with `voice-v6.toml`. The request clip
is "What's the weather in Paris?". The correction clip "Actually, Lisbon." is queued `--interrupt-delay` seconds after
the request starts.

| run | delay | where the correction landed | speech end → verdict | verdict applied (after speech end) | steps | result |
|---|---|---|---|---|---|---|
| Mac 1 | 0.3 s | during the split, before the first step | 327 ms | 3.2 s (at the first pause point) | url(Lisbon), read | done-verified, 10° |
| Mac 3 | 3.0 s | during the Paris open step | 292 ms | 9.8 s (the step, then 1.5 s to re-split) | url(Paris), url(Lisbon), read | done-verified, 10° |
| Win 1 | 0.3 s | during the split | — | before the first step | url(Lisbon), read | done-verified, 15°; Edge on "weather lisbon - Search" |
| Win 2 | 3.0 s | during the Paris open step | 262 ms | 3.65 s | url(Paris), url(Lisbon), read | done-verified, 15°; Edge on "weather lisbon - Search" |

- Request commit on these runs: 265–304 ms after speech end.
- Mac 2 (delay 6 s) finished the Paris request before the clip played. "Actually, Lisbon" was then ignored as a
  correction with nothing running. Since then, a correction within the 8 s follow-up window redoes the last request
  with the new words. That is unit-tested, but it was not rerun on a VM.
- Before each run the VMs had windows left over from the other agents' dev tasks. The Mac had Safari on a Google
  Translate tab, Music, Notes, System Settings and Reminders. Windows had Settings, a `w5-copy-1` File Explorer window
  and Edge on Google Translate. They were left as they were, and the runs worked around them.
- osascript over ssh has no accessibility access in the Mac VM, so the Mac window check lists visible apps
  (`lsappinfo`) instead.

### Dev pass rate (tools/voice_dev_v6.json, Mac, voice-v6.toml)

The dev7 numbers are from `runs/voice/dev7/a-mac`: voice-v6.toml, the same five `m6-*` tasks, at e7419837 +
the v7 tiny-grounder. This run is at 05bc8209 with the listener in, on typed requests (the benchmark path doesn't use
the listener; only the one `interrupt_point` call runs, and it returns the plan unchanged).

| task | dev7 | voice-ux | wall dev7 → voice-ux |
|---|---|---|---|
| m6-define-1 | pass | pass | 20.0 → 16.2 s |
| m6-define-2 | fail | fail | 15.3 → 13.2 s |
| m6-textedit-1 | pass | pass | 5.2 → 3.6 s |
| m6-playfile-1 | fail | fail | 90.6 → 85.9 s |
| m6-translate-1 | pass | pass | 15.3 → 9.8 s |

3/5 both times: the same pass set, 0 claimed-but-failed. The walls are lower, but the host load differed, so read
them as no regression, not as a speed-up. Planner tests: 980 passed, 2 skipped (mlx-whisper, the Apple VM test).

### Left for phase 3 and later

Phase 3 (spoken replies you can talk over), "no, the other one" and the TinyASR streaming path were done in voice-ux
v2 (below). Its "Left for later" list replaces this one.

## voice-ux v2: TinyASR streaming, held-out clips, spoken replies you can talk over, "no, the other one"

From this round on, TinyASR (t3/voice-tinyasr's backend and helper, used read-only) is the recognizer for every bench
and live check. Parakeet numbers appear only as a reference.

### Dev pass rate (all 35 Mac tasks of tools/voice_dev_v5.json + tools/voice_dev_v6.json, typed, `--listen` off)

**31/35**, the same as dev7's 31/35. The failing set is the same too: m5-play-1, m5-play-2, m6-playfile-1 and
m6-define-2. There were 0 claimed-but-failed. Median wall was 6.0 s against dev7's 10.5 s, but the host load differed,
so read that as no regression, not as a speed-up.

### TinyASR streaming in the engine

- **How it works.** The listener opens a TinyASR stream at VAD onset and feeds it the preroll and then every frame.
  - At 64 ms of silence it calls `finish`. That is the speculative decode: the final text is usually ready before the
    200 ms commit decision.
  - If speech resumes, the finish is kept and a new stream is fed the whole utterance.
  - Partials come from the decoder.
  - The stream pads 100 ms instead of 300. On 16 clips that gave the same text, with `finish` dropping from 145 to
    78 ms p50.
  - `tinyasr` now names the streaming adapter. `tinyasr-spans` keeps the v1 span decodes.
- **Numbers.** The target was commit → final text ≤ 80 ms p50.
  - Commit → final text: **0 ms p50** on every set, because the final arrives before the commit.
  - The `finish` call itself: 72–84 ms p50 (complete 81–84 ms, interrupt 78 ms, pause 109–114 ms).
  - Speech end → final text: 150–215 ms p50, against 320–410 ms for span decodes.
- **Backend.** No change was needed. The adapter uses only `Helper`'s start/audio/finish/close_session/on and
  `context_phrases`. Suggestions for t3/voice-tinyasr:
  - a public stream class;
  - a way to drop a session id's worker thread (today sessions have to be reused from a free list);
  - a look at the empty transcripts on short commands ("Mute the sound", "Stop.", "Mm-hmm").
- **Vocabulary context.** The recognizer now gets the agent's vocabulary as context phrases, at most 64: the platform's
  app names, the common sites and the user folders.

### Clip benches: tuned set against held-out set (TinyASR, streaming, vocabulary context)

The held-out clips (`tools/voice_ux_clips.py --heldout`) use voices that were never used while tuning: Shelley (UK),
Rocko (US) and Tara (India). They also use three speaking rates (default, 160 and 215 wpm), louder noise (-46/-40
dBFS with a 50 Hz hum) and another seed. The texts are the same.

| test | target | tuned | held-out | Parakeet held-out (reference) |
|---|---|---|---|---|
| 44 complete: speech end → commit, p50 | ≤ 350 ms | 307 ms (31/44 ≤ 350, 5 timeouts) | 342 ms (24/44 ≤ 350, 0 timeouts) | 293 ms |
| 22 with a mid-sentence pause: cut early | ≤ 1 | **0** | **0** | 3 |
| 34 interrupts: correct | ≥ 90% | 32/34 (94%) | 29/34 (85%) ✗ | 30/34 |
| interrupts: speech end → verdict, p50 | ≤ 400 ms | 309 ms (rules 299 ms) | — | — |
| onset → speech_started, p50 | ≤ 100 ms | 85 ms | — | — |
| background, short gaps (43 turns): work started | 0 | 0 | — | 0 |
| background, spaced (97 turns): work started | 0 | 0 | 1 ✗ | 0 |

- **Unknown-app guard (post-hoc, motivated by the held-out failures).** TinyASR has the same dropped-"and" problem as
  Parakeet. It folds the dangling "and" into an app name: "Open boatsand." (Notes and), "Open Safari Ann…", "Open the
  camera durant…".
  - Fix: a lone `open` of an app outside the known apps can't end the turn on the words alone. The turn waits for the
    prosody path instead (1.3 s).
  - Pause cuts went from 1 to 0 on tuned and from 2 to 0 on held-out.
  - The cost: 3 tuned and about 3 held-out complete clips commit later. On the tuned set, all three were mishearings
    that would have opened a wrong app anyway ("Open a new time", "open the music happened", "open the reminders up").
    Held-out complete went from 27 to 24 within 350 ms, with p50 from 311 to 342 ms.
  - The complete and pause rows above are after the guard. The other rows are from the run just before it (the guard
    doesn't touch them).
- **Held-out misses.**
  - Interrupts: mostly short stops that TinyASR returns empty or mishears.
  - The background turn: E4B accepted "Can you hear about the new restaurant…", which TinyASR misheard from "Did you
    hear".
- **Timeouts on the tuned set** are recognizer errors (empty text or misheard commands).

### Phase 3: spoken replies you can talk over

- **Playback.** `speech/tts.py` renders system TTS to a 16 kHz buffer: `say -o` on macOS, System.Speech to WAV on
  Windows. `ReplyPlayer` plays that buffer itself and supports duck, pause, resume and stop.
- **`ReplyController`** reacts to the listener:
  - speech_started → duck by 18 dB; still talking after 0.6 s → pause;
  - a request, answer, stop, correction or addition, a stop word, or an ambiguous "the other one" → stop;
  - hold → pause;
  - a backchannel ("mm-hmm", "go on") or anything else ignored → resume, 0.25 s back.
  - New stop words: stop talking, shh/hush, be quiet, quiet, shut up, enough talking.
- **Echo cancelling** (`--aec auto|os|webrtc|none`):
  - **WebRTC AEC3** through LiveKit's APM (`livekit==1.4.0`, Apache-2.0, the `aec` extra, pinned in uv.lock): 10 ms
    frames with the reply as the reverse stream. This is what was measured.
  - **macOS voice-processing IO:** a Swift helper (`planner/speech/vpio_helper`) that plays the reply through the same
    AVAudioEngine. It is built but never run, because running it would open the host mic. It is opt-in and
    unverified.
  - **Windows communications-mode capture:** not built. Windows uses AEC3.
- **Loopback rig** (`tools/voice_ux_echo.py`, no devices). The player's output goes through an echo path with latency,
  a room response (RT60 0.15–0.5 s), gain and speaker drive. It is mixed with a user track and noise, run through the
  AEC and fed to the Listener in real time.
  - 50 replies: agent voices Samantha and Daniel at -18 dBFS.
  - 30 barge-ins: held-out voices at -24 dBFS.

| test | target | AEC3 | no AEC |
|---|---|---|---|
| 50 replies: self-triggers (speech_started from the echo) | 0 | **10/50** ✗ (4 commits, all empty or ignored; 0 acted on; 47/50 replies finished) | 50/50 (130 commits) |
| 30 barge-ins (seed 1, held-out draw): detected | all | 26/30 | — |
| barge-in: onset → detected | ≤ 300 ms | p50 128 ms, p90 313 ms, 23/30 ≤ 300 ms ✗ | — |
| barge-in: routed right (stop/correction/…) | — | 17/30 | — |
| AEC CPU | — | 0.024 s per audio second | — |

- The self-triggers all come from the reverberant rooms (RT60 ≥ 0.35 s; 8 of them at 0.5 s). None led to work.
- The missed barge-ins are short words under the echo. Other causes are TinyASR's empty text for stops and onsets
  clipped under double talk.
- Tuning (seed 0) tried a duck of -18 or -30 dB, pausing after 0.6 or 0.15 s, and noise suppression on or off. No
  setting was clearly better, so the defaults stayed.
- **A residual gate doesn't fix it.** Offline study of a gate: speech needs N frames ≥ th with the AEC output more than
  g dB above the reference.

| gate | self-triggers / 50 | barge-ins ≤ 300 ms / 60 |
|---|---|---|
| none | 10 | 47 |
| 3 frames ≥ 0.5, > -25 dB | 1 | 43 |

No gate reached 0 without losing detections, so none ships. The target of 0 self-triggers is not met in reverberant
rooms. Use headphones or `--aec os` (unverified) there.

### "No, the other one"

`assistant/choices.py` tracks the open ask's options (from the memory's pending ask) and the last silent pick's
candidates. It does this by wrapping the session's `candidates`/`choose` from the gate's first pause point.
- A reply can pick by ordinal ("the second one", only for ask options), by label ("no, the Downloads one"), or as
  "the other one" (only when a chosen option has exactly one alternative).
- Answering an open ask gives "I meant <label>". While acting, a pick becomes a correction carrying the full corrected
  request. When idle, a pick redoes the last request inside the follow-up window.
- An ambiguous pick asks "Which one do you mean: 'A' or 'B'?" and keeps the options open.
- A bare "no" before a whole request ("no open Notes") counts as a correction. Stacked markers ("No, I meant Porto")
  are stripped.
- This is unit-tested only (about 25 tests). It was not checked live.

### Live checks (VMs, TinyASR, `--listen --audio`)

| run | correction at | result |
|---|---|---|
| Win | 3 s (during the Paris step) | done-verified, Lisbon 15°; request commit 275 ms |
| Win | 8 s (after Paris finished) | Paris 9°, then the follow-up correction redid the request: Lisbon 15°. The idle follow-up correction works live |
| Mac | 3 s and 8 s | not run: "did not settle: no browser window". The Mac VM's shell works, but `lsappinfo visibleProcessList` is empty (no GUI session). It's an environment problem, and it was left alone |

Planner tests: 1030 passed, 2 skipped.

### Left for later

- 0 self-triggers in reverberant rooms: try VPIO on a VM with audio, or a smarter double-talk detector.
- Windows communications-mode capture.
- Barge-in on short stop words under echo; TinyASR's empty transcripts on short commands.
- The Mac live check once the VM's GUI session is back.
- A correction still doesn't undo a step that already ran. Partial-text speculative start (phase 7). Real voices: all
  numbers still come from TTS clips.

## voice-ux v3: short commands, the stream API, requests that must name an action (host clips only)

This round merges t3/voice-tinyasr at 575776c5. The adapter now uses its public stream API (`speech.open_stream`):
each utterance gets its own session and worker thread, and the final text goes through the backend's short-command
fix (`short_turn`, the n-best and the `--fallback-phrases` span decode). No backend files were changed. The Mac VM
was down, so this round ran only host clip benches.

### Short commands: where the empty turns came from

A new clip set (`tools/voice_ux_clips.py --short`) has Stop, Cancel, Mute, Pause, Yes, No, Mm-hmm and Okay: every
tuned voice (96 clips), and every held-out voice at every rate (72 clips), each with the set's noise.
`tools/voice_ux_bench.py short` runs them while acting and checks that the turn's text is the word.

- **Onset in our listener isn't late.** The listener's VAD onset is 12 ms p50 after the speech starts (p90 44 ms
  tuned, 108 ms held-out). The stream already got 0.5 s of pre-roll. Offline decodes with 0.2 s, 0.6 s, 1.0 s and
  1.6 s of lead-in, and with a 100 or 300 ms pad, all landed within ±2 clips of each other: 80–84/96 and 56–61/72.
  The late start the TinyASR study found doesn't happen on this path. The pre-roll is now a 600 ms ring buffer
  (`ListenConfig.preroll_s`, a deque), as asked, but that's not what fixed anything.
- **Cause 1, ours: short words were dropped as noise.** "Stop." or "No." can have less than 0.2 s of VAD speech, and
  the listener threw those utterances away ("too short") before decoding. Streaming turns now decode them anyway
  (`ListenConfig.decode_short`). The stream is already open and mostly decoded, and noise comes back empty ("no
  words"). Span ASR keeps the old filter.
- **Cause 2, the decoder: empty or misheard one-word turns** ("Milled." for Mute, "Cause…" for Pause). A turn that's
  empty, or at most three words with no short command among them, is decoded again as a keyword session over the
  short commands (`open_stream(keywords=…)`). The word counts only if it reaches the backend's fire stages (repeat
  or final). On the clips this recovers "Cause…" → pause, "Capsule…" → cancel and some empty "Mm-hmm"s. It costs
  one extra decode, about 80 ms, on those turns only. `VOICE_UX_RECHECK=0` turns it off.

| short commands, correct (non-empty) | target | before (v2 listener) | after |
|---|---|---|---|
| tuned, 96 | ≥ 95% | 82 (83 non-empty), 85.4% | **87 (89), 90.6%** ✗ |
| held-out, 72 | ≥ 95% | 55 (56), 76.4% | **59 (60), 81.9%** ✗ |

What's left is the recognizer itself. Per word (tuned / held-out): Mute 8/12 / 6/9, Pause 10/12 / 5/9, No 12/12 /
5/9, Cancel 10/12 / 8/9; all other words are 100% on both sets, except Mm-hmm at 11/12 / 8/9. The misses come back
empty, or as another word, from both the turn decode and the keyword session. The TinyASR study's own numbers on
its clips, 151/162 tuned and 90/108 held-out, show the same ceiling.

### Interrupts and the rest of the clip benches (TinyASR, after these changes)

| test | target | tuned | held-out |
|---|---|---|---|
| 34 interrupts: correct | ≥ 90% | **33/34 (97%)** | **30/34 (88%)** ✗ |
| interrupts: speech end → verdict, p50 | ≤ 400 ms | 311 ms (rules 306 ms) | 299 ms |
| 44 complete: speech end → commit, p50 | ≤ 350 ms | 308 ms (30/44 ≤ 350, 4 timeouts) | 343 ms (22/44 ≤ 350) |
| 22 paused: cut early | ≤ 1 | 0 | 2 ✗ |
| background short gaps / spaced: work started | 0 | 0 / 0 | — / **0** |

- **Held-out interrupt misses:**
  - "Cancel that." heard as "Cance that?"; the keyword recheck didn't fire.
  - "Hang on." came back empty.
  - "Actually, don't bother." heard as "Actually, somebody…" (a correction).
  - "Wait, no, I meant Notes." is a hold, then the correction "No, I meant both." The bench counts only the first
    verdict. By the last verdict it's 31/34.
- **Recheck bug (found and fixed mid-round).** The first pass had 29/34 held-out. "No, no, stop…" (three words) went
  to the recheck and came back "no". The recheck now skips any text that already holds a short command.
- **The 2 held-out pause cuts** are new transcripts of the same clips. "Open YouTube, man." was "Open YouTube and."
  before; the trailing word now reads as a YouTube search. "Open the cam of the rand…" now reads as a place. The
  unknown-app guard only covers `open` of an app. Streamed decodes of the same clip vary from run to run with the
  chunk timing.
- **Held-out background 1 → 0.** Requests from the model path must now name something this computer does: an action
  verb it has steps for, or a question it answers, after any opener such as "can you" or "please"
  (`turns.names_an_action`). "Can you hear about the new restaurant…" asks the listener about its own hearing.
  - Every E4B-accepted request in the earlier bench runs still passes ("Bookmark this page.", "Set a timer…", "What
    does…", "Show me directions…").
  - Background model calls on the tuned set: 3 and 7 E4B calls, 0 work started.
- **Hold words** now take "one" and "the" as well ("hang on one second", "hang on the second", a mishearing from the
  echo bench).

### Echo bench (AEC3, same rig as v2)

| test | target | v2 | v3 |
|---|---|---|---|
| 50 replies: self-triggers | 0 | 10/50 (4 commits) | 10/50 ✗ (10 commits: short bursts are decoded now; 0 directed) |
| 30 barge-ins: detected / ≤ 300 ms | all / ≤ 300 ms | 26 / 23 | 26 / **23** ✗ (two runs, p50 129–144 ms, p90 314 ms) |
| barge-ins routed right | — | 17/30 | 19/30, 18/30 |

**The 7 barge-in misses, with the pre-roll in.** None of them is a late onset the pre-roll could fix. The pre-roll
changes what the decoder gets, not when the VAD fires.
- 3 started while an echo-triggered utterance was already open. The reply was already ducked, and the user's words
  joined that turn ("The pizza guy is here.", "SHH, stop talking!", which stopped the reply). The bench sees no new
  speech_started to time, so they count as misses.
- 2 were detected late, at 334 and 335 ms, with the echo at -6 dB.
- 2 were never detected: "Sure." at -12 dB and "Cancel that." at -6 dB. AEC3's suppressor takes the user's onset
  down with the echo during double talk.

Planner tests: 1084 passed, 5 skipped.

### Left for later (v3)

- **Short commands to 95%.** This is the recognizer: held-out Mute, Pause and No. A keyword model, or training on
  one-word commands, belongs to t3/voice-tinyasr.
- **Barge-in under loud echo:** a double-talk detector in front of the VAD, or VPIO on a VM with audio.
- **Bench scoring:** time a barge-in that joins an already-open utterance, and score interrupts by their last
  verdict.
- All earlier items (voice-ux v2) still stand.

## TinyASR in the agent (Jan 1, 2027; stacks on the ASR study, PR #58)

TinyASR replaces Parakeet as grounder-voice's speech recognizer. The setup is the study's best one-pack setting
(docs/asr-study.md): the **en-ru-uk pack, streaming, with the on-screen names as context phrases at score 1.3**
(beam 4, 4 threads). An **always-on interrupt listener** runs as a second `Session` on the same loaded model, biased
with the interrupt words at 1.5. Parakeet stays available (`[speech] asr = "parakeet"` or `--asr parakeet`). The
second pack, the fine-tune and the Blood ports aren't used.

### Pieces

- **Resident helper** `planner/speech/tinyasr_helper/`: our own Rust binary (~270 lines) over the `tinyasr` crate,
  with one small patch (round 2: the beam's n-best per search, for word confidences). It loads the model once and serves sessions by name over stdin/stdout, one worker thread per session, so
  the listener never delays the turn's final text. The protocol is documented at the top of `src/main.rs`: `start`,
  `audio` (s16le), `finish` (with `PAD_MS` of silence appended), `sync`, `close`, `rss`. It answers with `partial`,
  `final` and `interrupt` JSON lines. It writes no logs and keeps no audio after a session closes.
- **Pins** (`fetch.sh`, a no-op once done):
  - crate: github.com/dkaraush/tinyasr @ `c2e03f26442ab2e4b9e14c3919a85eede2f86d84`, a sparse, blob-less checkout
    of `Cargo.toml`/`src`/`include` into `vendor/` (gitignored). The sha256 over its files is in `crate.sha256`.
  - weights: huggingface.co/TelegramMessenger/TinyASR @ `0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239`.
    `en-ru-uk.tzf` and `silero_vad.onnx` are checked by sha256 before and after gunzip, into
    `~/.cache/grounder-voice/tinyasr/<rev>/`. Nothing lands in the repo.
  - build: `cargo build --release` into `target/` (gitignored). The dependencies are our code and the crate.
  - `tools/voice_serve.sh` runs `fetch.sh` before it serves E4B. grounder-voice starts the helper itself when it
    loads speech, and stops it on exit.
- **Backend** `planner/src/grounder_planner/speech/backends/tinyasr.py` (`TinyASRSpeechInput`):
  - the `SpeechInput` interface (`ptt_start`/`push_audio`/`ptt_end`, `transcribe_file`);
  - one-call `transcribe(samples, context)`;
  - streaming `start_turn(context, on_event)` / `feed(samples)` / `finish_turn() -> Utterance` (300 ms pad);
  - the listener: `start_interrupts(on_interrupt)` / `restart_interrupts()` / `stop_interrupts()`.
  `feed` goes to every open session, so one mic stream serves both the turn and the listener.
- **Config** `[speech]` (config.py `SpeechConfig`): `asr` (default `tinyasr`), `tinyasr_pack`, `context_score` 1.3,
  `interrupt_score` 1.5, `pad_ms` 300, `beam`, `threads`. grounder-voice is push-to-talk and opens no listener; the
  listening engine (t3/voice-ux) opens one with `start_interrupts` or `open_stream(keywords=…)`. `planner/configs/voice-v6-tinyasr.toml` is
  voice-v6 with the section spelled out. I named it after v6 because the t3/voice-v8 branch owns `voice-v8*`.
- **Where the names come from** (assistant/heard.py, shared by every backend): the same source the resolver
  already used, the file names in the session's receipts (`voice.known_names` → `TrackedClient.labels`), plus the
  target's windowed apps. The apps come from one call through the target shell: `lsappinfo` on the Mac, processes
  with a window title on Windows. The first turn waits for that list; later turns refresh it in the background. The
  recognizer gets the list as context phrases, and `repair_extensions` → `resolve_entities` → `clean` runs on every
  transcript against the same list. Parakeet now goes through that resolver too (before, grounder-voice only
  cleaned its transcript).
- **grounder-voice** streams while you talk: push-to-talk audio goes into the turn session as it is recorded, so only
  the finish runs after you let go. `--audio` clips are fed the same way. The MCP session (and its VM lock) now
  opens before the first spoken turn, so the first turn's names can come from it.

### For the listening engine (t3/voice-ux)

The engine's `speech.asr.TurnASR` (`name`, `load()`, `transcribe(samples)`) plugs in as is:

```python
from grounder_planner.speech.asr import register
from grounder_planner.speech.backends.tinyasr import TinyASRSpeechInput, TinyASRTurn
speech = TinyASRSpeechInput()                      # one helper, one loaded model
register("tinyasr", lambda: TinyASRTurn(speech))   # transcribe() decodes a whole span; set_context(names) per turn
```

For lower latency and for interrupts, use the streaming calls on the same `speech` object:
- On `speech_started`, call `start_turn(names, on_event)`. Partials arrive as `TranscriptEvent`s.
- Call `feed(frame)` for every mic frame. The frame also reaches the listener when one is open.
- On `turn_committed`, call `finish_turn()`. It returns the `Utterance`, final text about 60 ms after the call.
- `start_interrupts(on_interrupt)` keeps a keyword session open. An `InterruptEvent(word, text, stage, audio_s, t)`
  fires once per word. It fires when the word is in two live updates in a row (`repeat`) or in the final text
  (`final`). The helper also reports `partial`/`open` hits, kept in `speech.hits` for diagnostics.
- Call `restart_interrupts()` at a pause to start a fresh span. The Session keeps audio since its last sentence
  end, so don't leave one open for minutes. Whether a hit means stop is the caller's call (`base.is_stop_intent`,
  `StopController`).

I didn't edit the engine's files. The one-call `transcribe` path has no streaming benefit: the whole span decodes
after speech end (218 ms p50 on the 495 clips).

### The study's 495 held-out clips through the new backend

`planner/speech/asr_study/agent_eval.py` runs the clips through `TinyASRSpeechInput` with the study's per-clip
screen names (`ctx-screen.tsv`), and `score.py` scores the output as in the study.

| run | raw crit / all-crit | **e2e crit / all-crit** | speech end → final text, p50 / p95 | helper peak RSS |
|---|---|---|---|---|
| study, one pack, offline (target) | 88.0 / 80.8 | 88.5 / 81.8 | 25 / 52 ms (decode) | 109 MB |
| study, one pack, streaming (target) | 88.2 / 80.8 | 89.0 / 82.4 | 33 / 62 ms | 161 MB |
| **agent, streaming turn, 300 ms pad** | 88.3 / 81.0 | **89.1 / 82.6** | **55 / 113 ms** | **141 MB** |
| agent, + interrupt listener | 88.3 / 81.0 | 89.1 / 82.6 | 53 / 94 ms | 154 MB |
| agent, + listener, fed in real time (first 60 clips) | same text on 60/60 | | 66 / 144 ms | 165 MB |
| agent, no pad | 88.2 / 80.8 | 89.0 / 82.4 | 35 / 71 ms | 140 MB |
| agent, one-call `transcribe` | 88.3 / 81.0 | 89.1 / 82.6 | 218 / 396 ms (whole decode) | 158 MB |
| info only: + the en-es-it-pt pack loaded in the same process | | | | 226 MB (135 MB after load) |

- **Both targets met.** The 300 ms pad costs ~20 ms at p50 and gains +0.1 crit / +0.2 all-crit. The listener
  changes no main transcript.
- **Latency** is from the `finish_turn` call (end of the clip's audio) to the final text in Python. It includes
  the 300 ms pad and the pipe. The clips are pushed in 0.64 s blocks faster than real time, so the backlog is
  drained before timing, as a live mic never queues. The real-time run checks this.
- The host was shared with the voice-v8 and voice-ux runs (load 5–9). The study's 33 ms was the crate's `finish()`
  alone at similar load; ours adds the pad, a thread hop and JSON.
- **RSS** is `getrusage` peak of the helper: 79 MB after load, 141 MB peak with the turn alone, 154–165 MB with the
  listener. That matches the study's 161–165 MB.
- **The second pack (not shipped)** in the same process peaks at 226 MB: +72 MB over the one-pack listener run.

### Interrupt listener (45 stop clips, 441 other commands, 9 commands that use a keyword in another sense)

| firing rule | stops caught | false fires on the 441 | when (audio after speech end) |
|---|---|---|---|
| keyword in the final listener text (the study's rule) | 42/45 | 0 | at finish |
| in any one live update (`partial`) | 42/45 | 6 | |
| in the full-context text (`open`) | 42/45 | 6 | |
| **in two live updates in a row (`repeat`), or final: shipped** | **42/45** | **0** | p50 +0.39 s, p95 +0.87 s |

- Study reproduced: 42/45, 0 false fires. The misses are the same three: a noisy, reverberant "Stop" and a
  reverberant "Pause" come back empty, and "That's enough, stop" comes back as "stopping".
- The 6 single-update false fires were transient keyword guesses that the next update dropped. For example,
  "Find the cancelled invoice" briefly showed "cancel", and "Start a 90 second countdown" briefly showed "stop".
- The 9 keyword-in-a-command clips ("Stop the timer at 10 minutes", "Cancel the alarm …") all fire, as in the
  study. Telling those apart is for `is_stop_intent`, not acoustics.
- The firing times are quantized by the 0.64 s pushes.

### The spoken dev set on the VMs: Parakeet vs TinyASR

Setup:
- **Tasks:** the dev set (v5's 60 requests + v6's 12), each synthesized once with macOS `say` (six voices in turn;
  `tools/voice_dev_clips.py`, into gitignored `runs/`).
- **Harness:** run through `tools/voice_dev.py` in its new spoken mode. After setup, the clip goes through the
  recognizer and `heard.py`'s repair path, with the task's scratch-folder names and the VM's windowed apps as the
  names. The agent then runs on what was heard.
- **Planner:** `voice-v6-tinyasr.toml`, identical to voice-v6 in both arms, on the shared E4B server.
- **Pairing:** per task, the two recognizers ran back to back, the order alternating, each under its own VM lock
  hold.
- **Windows ran without the agent's shell skills in both arms** (`VOICE_DEV_NO_SHELL`). The other agent's run shares
  the default resident-PowerShell state, and I wasn't going to start or stop its shell. So Windows volume, dark mode
  and screenshots fail in both arms: not comparable to the v6 dev row above.
- **Excluded:** m5-sticky-2 in both arms. Its setup or cleanup ssh command hung past 60 s twice; the VM had no
  leftover sticky.

| | Mac pass | Mac claimed but failed | Mac median done | Win pass | Win claimed but failed | Win median done |
|---|---|---|---|---|---|---|
| Parakeet | 25/34 | 1 | 12.0 s | **23/37** | **2** | **12.0 s** |
| TinyASR | **28/34** | 1 | **10.5 s** | 21/37 | 4 | 14.0 s |

- *Median done* is ASR time plus the planner run (process start to result).
- The dev runs' ASR time was the one-call decode. TinyASR's streaming path, which grounder-voice now uses, was
  measured apart on the same 72 clips: finish p50 140 / p95 247 ms, against Parakeet's decode at 156 / 263 ms, at
  host load 11 (other agents' runs).
- The done medians move by 1–2 s on planner and VM timing at this load, so they don't separate the recognizers.

**Failures that come from mishearing.** Host transcripts of the 72 clips: TinyASR 45 exact after cleanup, Parakeet 60.
- **TinyASR misheard and Parakeet passed: 4 tasks, all claimed but failed.** The agent did what it heard and
  verified it:
  - "hop over to craigslist" → "Craig's list": a Bing search;
  - "look up tacos on yelp" → "on yelled": a web search, not Yelp;
  - "go to the louvre museum website" → "Louvmuseum": opened louvmuseum.com;
  - "drop the sound level to twenty percent or so" → "220% or so": volume set to the maximum.
- **Misheard in both arms, failed in both:**
  - "chill lofi" → "lofy" / "loafy";
  - "called the plumber so tick that reminder off" → "Plamasotic that reminder of" (both);
  - "lake baikal" → "Beckle" / "Bekal".
- **TinyASR misheard, but the task also failed with Parakeet's correct transcript:** "rain" → "range",
  "gregarious" → "Gregarius", "good night" → "goodnight", "what's" → "what,". Those failures are the agent's.
- **Parakeet misheard and TinyASR passed:**
  - "in textedit" → "and texted it" (TinyASR: "in texted it", which the rules still took);
  - "shh, silence …" → "Sh, silence …".
- **Other differences are run-to-run agent noise on identical requests:** Mac folder-1, weather-1; Win read-2,
  quit-1.

**Reading it.** On Mac, TinyASR's extra mishearings didn't cost a task. On Windows web, rare site names are its weak
spot, and a misheard site becomes a confident wrong result rather than a question. Levers, not shipped:
- **Named sites as context:** adding the 101 named sites from `assistant/steps.py` as context phrases on the host fixes
  "Craigslist" only. The crate drops single-token phrases, so "yelp" can't be biased, and "Louvre" isn't a named site.
- **Check the site name:** have the web step check a heard site name against the named-site list and ask when it is
  close but not equal.
- **"220%":** a spoken percentage over 100 should be an ask, not a clamp.

Tests: planner 944 passed, 1 skipped (`cd planner && .venv/bin/pytest -q`).
- `tests/speech/test_tinyasr.py` drives the backend against a scripted fake helper: the protocol, pad, separate
  sessions, interrupt stages, the `--audio` streaming path and the config default.
- It also runs a smoke test on the real helper when it is built.

VM state after the run:
- **Windows:** w5-vol-2's cleanup was rerun after the interrupted run: volume 0.70, unmuted.
- **Mac:** no leftover sticky or scratch folder.
- **Host:** my helper processes exit with their runs. The E4B server (t3/voice-v8's) was reused and left running.
  No VM lock of mine remains.

### Round 2: checks before acting (no claimed-but-failed results from a mishearing)

Four round-1 failures were claimed but failed, all from a TinyASR mishearing that the agent acted on. One set the
volume to maximum. Round 2 adds checks that turn those into a fix or a question:

- **Known-site check** (`assistant/heard_check.py`, after cleanup, every backend):
  - A name in site position ("… on X", "go to X", "X website") is scored against the 106 named sites
    (`steps.SITES`) and the screen's names, over joined, split and sound forms.
  - A clear, unique match (≥ 0.85, ahead of the next by ≥ 0.15) replaces the heard words: "Craig's list" →
    craigslist.
  - A close match (≥ 0.55) asks through grounder-voice's voice ("Did you mean Yelp?"), and a "yes" runs the offered
    request.
  - Spans that name local things ("this PC", "a map", "the archive folder") are skipped.
- **Never a guessed domain** (`split.web_steps`): when the E4B split emits a site domain that isn't a known site's and
  wasn't said as a domain ("louvmuseum.com", Parakeet's "louvre.org"), the agent searches for the said name and
  follows the first result, whose host must show the name. A joined name is split at generic words ("louvmuseum" →
  "louv museum"; host word "louv").
- **Browser error pages never verify** (`session.error_page`): Edge's "Network error" breadcrumb, Chrome's "can't
  be reached", Safari's "can't find the server" and similar. Round 1 verified louvmuseum.com on its own address
  title.
- **Value sanity** (`assistant/checks.py`): a level outside 0–100 for volume or brightness, or for any percent
  value, asks before anything runs, in the first plan and in every recovery plan. It never clamps. A merged number
  with an in-range reading asks for that reading: "220%" → "Did you mean 20 percent?".
- **Uncertainty:** the crate exposes no word confidences.
  - Token probabilities aren't usable: a TDT token is often right at a frame where blank dominates.
  - So `confidence.patch` (+25 lines in two files, applied and sha-checked by `fetch.sh`, `crate.patched.sha256`) records each
    beam search's n-best on the calling thread. The helper sends them with the final text.
  - `word_confidence` is the posterior share of the newest search's hypotheses that agree on each word.
  - On the 72 dev clips, misheard key words score 0.49–0.87 ("220%" 0.65, "Kilimangero" 0.49). Correctly heard
    words are almost all ≥ 0.88.
  - Below 0.7, a setting's value, an unplaced site name or a message's text gets a confirm question.
  - On the 72 clips the checks give 3 actions in all: the Craigslist fix, the Yelp question and the 20 percent
    question. No correctly heard clip gets a question, and no Parakeet transcript does.
- **Tests:** `tests/test_heard_check.py` (the matcher, offers and answers, the domain guard, error pages, value
  questions, word confidence), two session-loop tests in `test_assistant.py` (an out-of-range plan and a recovery
  plan ask before running), and a real-helper confidence test (macOS `say` clip). Planner: 971 passed, 1 skipped.

**Two-pack pick (measured only, not shipped).** On the same 72 clips, host only, each pack runs with the task's
names, then the study's pick rule (`pack_pick.py`) and the checks:

| | exact after checks | questions |
|---|---|---|
| en-ru-uk (shipped) | 46/72 | 2 |
| en-es-it-pt alone | 46/72 | 1 |
| pick | 47/72 | 2 |

- The pick fixes 1 of the 26 misheard transcripts (w5-move-1, "Remove" → "move") and breaks none.
- It fixes none of the four round-1 claimed-but-failed tasks.
- en-es-it-pt alone hears "to 20%" on m5-vol-1, but the rule keeps en-ru-uk there, because both score the same on its
  features. It also hears "Louv Museum", and "Hawk over to Craigslist".
- Peak 226 MB, as above.

**Spoken dev set, round 2, shell skills on.** Same clips and harness; results in `runs/tinyasr-dev2/` (gitignored).
A heard-check question counts as asked, not passed, and never as a claim.

| Mac | pass | claimed but failed | asked | median done |
|---|---|---|---|---|
| Parakeet | 25/34 | 1 (m5-folder-1) | 2 | 10.5 s |
| **TinyASR** | **28/34** | **0** | 1 (m5-vol-1: "Did you mean 20 percent?") | **7.0 s** |

- **Misheard and failed with TinyASR:**
  - remdone-1 ("Plamasotic") and play-1 ("lofy") fail in both arms.
  - m5-vol-1 now asks instead of maxing the volume.
  - define-2 ("Gregarius") fails with Parakeet's correct transcript too.
  - play-2 ("range" for "rain").
- **Misheard and failed with Parakeet:** remdone-1, play-1, textedit-1 ("and texted it"; TinyASR passed) and vol-2
  ("Sh, silence").
**Windows, round 2, shell skills on in both arms.**
- The resident PowerShell belonged to voice-v8's run, so both arms ran shell steps as one-off scheduled-task jobs
  (`TG_VOICESHELL_OFF=1`), with their own state dir. That makes each shell step about 2 s slower than usual.
- 37 tasks in 10-task chunks, each task under the Windows lock, interleaved with voice-v8's tasks. 0 invalid or
  skipped. **Timings are noisy** (shared VM, two agents).

| Windows | pass | claimed but failed | asked | median done (noisy) |
|---|---|---|---|---|
| Parakeet | 30/37 | 2 (w5-quit-1, w5-rename-1) | 0 | 11.0 s |
| TinyASR | 29/37 | 2 (same two tasks) | 1 (w5-site-5: "Did you mean Yelp?") | 11.0 s |

- The two claimed-but-failed tasks are the same in both arms: they come from the agent, not the recognizer.
- The one task between them is w5-site-5: TinyASR hears "yelled" and asks rather than acts. Craigslist and the
  Louvre site (round-1 TinyASR failures) now pass.
- **Misheard and failed with TinyASR:** w6-translate-1, w5-site-5 (asked), w6-read-2, w6-translate-2.
- **Misheard and failed with Parakeet:** w6-read-2.

### Round 3: short commands heard, a public stream API

**Why "Stop.", "Mute the sound" and "Mm-hmm" came back empty.** The engine opens a turn at speech onset, so the
audio starts with a word. The crate's Silero VAD marks speech about 0.5 s late, and the session drops what comes
before the mark. A one-word turn is mostly gone. It was not the pad, the beam or `finish` itself: on 162 clips
(9 commands × 6 natural `say` voices × 3 rates: 150, 200, 260 wpm), the old backend got 63 right and 85 empty, and a
pad from 0 to 1500 ms barely moved that.

Fixes (helper + backend):
- **Span fallback.** When a turn's text is empty, it's ≤ 4 s and it has sound (rms ≥ 0.004), the helper decodes
  the turn's audio again as one span with no VAD (`Models::decode_span`, in `confidence.patch`) with the turn's
  phrases plus the short commands (stop, cancel, pause, mute, mute the sound, yes, no, okay, mm-hmm and the rest of
  `SHORT_COMMANDS`, passed once as `--fallback-phrases`). It sends the n-best even when the top is still empty.
- **Tried and narrowed: the short commands as every turn's context.** That heard one more clip (152/162), but on the
  495 study clips it turned "Move Tax Documents 2025 to trash" into "Mute Tax Documents…" (a wrong result) and
  "Dragon" into "Track hold on". Only the empty-turn decode gets them now.
- **Short-turn picks** (turns of ≤ 3 words, `short_turn`): a command with ≥ 15% of the n-best's posterior replaces
  a best hypothesis that isn't one; a command plus an ending the recognizer added ("Mutes." → "Mute."); a clear
  near miss ("Mute the sand" → "Mute the sound."); humming → "Mm-hmm.". `Utterance.short_fix` says which.
- **Tried and dropped: 800 ms of silence before each session (`--lead-ms 800`).** It got 154/162 on the tuned
  voices, but it cost 1.4 points e2e on 150 of the study's clips (89.0 → 87.6). With it off and the rest on, that
  subset scores the same as before (89.0 / 82.7). The flag stays, default 0. A 0.8 s fallback pad instead of 0.5 s
  was worse too.

| short commands (host, WAV clips) | before | after |
|---|---|---|
| 6 natural voices × 3 rates, 162 clips (tuned on) | 63 right, 85 empty | **151 (93.2%)**, 7 empty |
| held out: 6 Eloquence voices × 2 rates, 108 | 38, 58 empty | 90 (83%), 8 empty |
| held out: 4 robotic voices (Fred, Ralph, …), 72 | 17 | 33 |
| 9 noise clips (silence, breath, clicks, hum, tone, white noise) | all empty | all empty |

- **Below the 95% target:** 151/162 on the tuned voices, 83% held out. Mostly left empty: Daniel's "Mm-hmm" at all
  three rates and "Pause" at two or three; Tessa's "Mute" at 150 wpm. No noise clip becomes a command.
- **The 495 held-out study clips, with these settings: e2e 89.3 / 83.0** (crit / all-crit; was 89.1 / 82.6), 0 wrong
  results, final p50 62 ms (53 before; the span decode runs only on empty turns). Only 2 of 495 transcripts
  changed, both fixes: "" → "Stop!" and "Muse the sound." → "Mute the sound.". The listener's transcripts are
  identical on all 495 clips, so it stays at 42/45 stops and 0/441 false fires.

**Streams: one session per turn, closed when done.** `open_stream` replaces reusing names from a free list:

```python
speech = TinyASRSpeechInput()                          # one helper, one model
with speech.open_stream(names, on_event) as turn:      # a turn: screen names as context
    for frame in mic: turn.feed(frame)
    utt = turn.finish()                                # final Utterance; the session and its thread are gone
kw = speech.open_stream(keywords=INTERRUPT_WORDS, on_interrupt=cb)   # a keyword listener span
...; kw.close()                                        # or kw.finish() for the final-stage hits
```

- Each stream gets its own ID (`s1`, `s2`, …). `feed` on a finished or closed stream raises. `drain()` waits until
  the audio fed so far is decoded (for files).
- `finish()` and `close()` end the helper's worker thread for that session. `speech.open_streams()` lists the ones
  still open (a leak check). After 60 streams on the real helper, it still had 4 threads and no open streams.
- `start_turn`/`finish_turn` and `start_interrupts` keep working as before.
- Helper protocol changes are additive: `--lead-ms` (default 0); `--fallback-phrases` (U+001F-joined); `close SID` now also ends the worker thread (a close
  for an unknown ID answers "closed"); the final event has `"fallback"` and may have empty text with an n-best.

### Review fixes (PR #59 review)

- The "20 percent?" offer replaces the number and the unit said after it ("220 percent" → "20%", which compiles to
  `set_value 20`; it was "20% percent", a select).
- A browser error page is read from the title and breadcrumb, or from a near-empty page. Search, wiki and news
  landings are never refused for one, so an article about ERR_NAME_NOT_RESOLVED is a real page.
- The 0–100 check covers level controls only (volume, brightness, a sound or speaker level). Display scaling
  125%, zoom 150% and a screen timeout of 300 pass.
- A live turn never waits on the app list (a VM shell call, up to 20 s): the session asks for it in the background
  as soon as it connects, and each turn uses the last one. WAV clips still wait for the first list.
- "No, Reddit" puts Reddit in place of the heard name; "No, open Yelp" is a new request. Only a bare no drops.
- `split_generic` splits only known endings (museum, university, …) and never a known site or a dictionary word
  (newsweek, thesaurus, parkrun, banking stay whole).
- A file ("budget report.docx", or a screen file's name) is never asked about as a site. After "open"/"pull up"
  the question is "What did you mean?", not "Which site".
- `--names-json` parses inline JSON before it tries a path (a long list raised ENAMETOOLONG).
- `[speech] interrupts` is gone: grounder-voice is push-to-talk and never read it.
- A finish that times out (a stalled helper) still releases the stream: `TinyASRStream.finish` drops it from
  `open_streams()`, removes its callback and sends `close` (waiting 2 s at most). `finish_turn` drops its callback too.
- The helper's stderr is drained for its whole life on a daemon thread into a bounded tail
  (`Helper.stderr_tail()`, 200 lines), so a chatty crate or onnxruntime can't fill the 64 KB pipe and freeze it.

Checked after the fixes:
- Planner tests: 1003 passed, 1 skipped.
- 495 study clips: e2e 89.3 / 83.0, 0 wrong results (no change).
- Windows spoken dev set, TinyASR arm only, at 1026b971. Same setup as round 2: shell steps as one-off jobs, the per-task
  Windows lock, interleaved with voice-v8's run. Results in `runs/tinyasr-dev3/` (gitignored).

| Windows, TinyASR | pass | claimed but failed | asked | median done (noisy) |
|---|---|---|---|---|
| round 2 | 29/37 | 2 (w5-quit-1, w5-rename-1) | 1 (w5-site-5) | 11.0 s |
| after the review fixes | 29/37 | 2 (same) | 1 (w5-site-5, "Did you mean Yelp?") | 10.4 s |

- No task changed result.
- Misheard and failed: w5-site-5 ("yelled", asked), w6-translate-2 ("what, thank you very much in German"),
  w6-read-2 ("Lake Beckle").
- w6-translate-1 ("goodnight" for "good night"), w6-define-1 and w5-open-1 fail with a correct transcript.

## voice-aec: talk over spoken replies on laptop speakers (Jan 1, 2027)

MVP requirement: people talk however they want. No headphones: the user talks over the agent's spoken replies on
normal laptop speakers, and the agent never hears itself. Branch t3/voice-aec, on t3/voice-v0 after PR #60.

### What runs (`speech/duplex.py` `make_duplex`, best first)

| platform | mic path | gate while a reply plays | status |
|---|---|---|---|
| macOS | voice-processing I/O (`VPIOSource`, planner/speech/vpio_helper): Apple's AEC and noise suppression against the reply the helper itself plays; other apps' audio ducked as little as macOS allows (`AVAudioVoiceProcessingOtherAudioDuckingConfiguration`, advanced ducking off, level `.min`, macOS 14+) | `LevelGate` | built and type-checked; **never run** (it would open this Mac's mic). The default with spoken replies on once the helper is built. |
| Windows | communications capture (`WasapiSource`, planner/speech/wasapi_helper): shared-mode WASAPI on the default communications endpoints, `AudioCategory_Communications`, `IAcousticEchoCancellationControl::SetEchoCancellationRenderEndpoint` to our render endpoint (Windows 11 22H2+), `IAudioEffectsManager` to see whether an AEC effect is on | `LevelGate` when Windows' AEC is on; else WebRTC AEC3 + `EchoGate` on the helper's raw capture | compiled with Windows' own csc and started once on the Windows VM: it opened both streams and reported `"aec":"none"` (the VM's virtual device has no AEC effect), then exited cleanly. **Not verified on real audio** (the VMs have none). |
| both | `DeviceDuplex`: WebRTC AEC3 (the `aec` extra) + `EchoGate` | `EchoGate` | what the numbers below measure |
| both | no canceller | — | headphones only |

A helper that won't start (no mic permission, no device) falls back to AEC3 + the gate (`OSFirst`). AEC3 is the
last fallback everywhere.

### The double-talk gate (`speech/echogate.py`)

The barge-in misses of v2/v3 were AEC3's suppressor removing the user's onset under loud echo, and the self-triggers
were its residual in reverberant rooms, which Silero calls speech at any level. A gate on AEC3's output alone can't fix
both (best v2 gate: 1 self-trigger and 43/60 barge-ins). So the gate looks at the raw mic beside AEC3:

- **Echo prediction**, per FFT bin (512 window, 256 hop): the reference delayed by the output latency, smeared by a
  reverb tail (110 dB/s), times a coupling learned only while AEC3 says the mic is echo alone. It starts at 0 dB and
  moves up fast and down slowly, so it over-predicts rather than under.
- **Unexplained energy**: mic power 13 dB above the predicted echo. A Wiener gain gives a near-end estimate (echo out
  where it dominates, the user kept where they dominate); the gate's own Silero runs on it.
- **Decision**, per listener frame while a reply (or its tail) is on: the user iff unexplained ≥ -42 dBFS and Silero
  ≥ 0.5 on the near-end estimate, or ≥ -55 dBFS and ≥ 0.9. Otherwise the listener's VAD decides as before.
- **Output latency** on a device: unknown at first (0–160 ms searched), then estimated by correlating the mic's and
  the reference's per-bin log power; the window moves only when the peak moves ≥ 2 hops, and moving it keeps the
  prediction continuous (the coupling is scaled up by at most 10 dB where the new window is lower).
- **Clicks**: a 2 ms block of AEC3's output 12 dB above the rest of the window carries no unexplained energy
  (keyboard clicks over the echo were the stress set's last self-triggers).
- The decision rides on the audio: the gate pushes `gated` chunks (an ndarray with per-sample probabilities), released
  one 512-sample frame at a time once decided (16–48 ms after the frame ends). The daemon's GatedSource, taps and its
  inserted silence forward chunks unchanged, so decisions stay aligned.
- **Own words**: a committed transcript that is ≥ 85% of our current or just-finished reply's words in order (3+
  words) is ignored (`turns.is_echo`, "echo of our reply"), in case anything gets past the gate.
- **VPIO / Windows AEC path** (`LevelGate`, no raw mic): while the reference's tail is loud, a frame counts only with
  Silero ≥ 0.7, above -50 dBFS and within 25 dB of the reference tail. Untested on real devices.

Rejected on the way (offline, runs/voice-aec/study, local only): a linear NLMS/FDAF canceller of our own (about 7 dB
ERLE against the speaker's clipping: abandoned), an energy gate on AEC3's output (0 self-triggers cost 11/30
barge-ins), `min` over a frame's two hops against clicks (barge-in 30 → 24 on the stress set), a harsher near-end
suppression (no better), a stricter threshold until the latency is known (didn't fix the two stress cases; the
window switch did).

### Loopback rig (tools/voice_ux_echo.py, real time, AEC3 + the gate with the latency estimated as on a device)

Same rig and cases as v2/v3: seed 0 is the set the earlier rounds tuned on, seed 1 the held-out draw. `--stress` is
new: latency 10–120 ms, echo up to -3 dB, RT60 0.35–0.7 s, speaker drive 1–3, -42 dBFS noise and keyboard clicks (4 a
second, -20 dBFS peaks). Stress seed 2 was looked at while fixing the click and latency-switch cases; stress seed 3
was never looked at.

| test | target | seed 0 (tuned in v2/v3) | seed 1 (held-out) | stress seed 2 (looked at) | stress seed 3 (never looked at) |
|---|---|---|---|---|---|
| 50 replies: self-triggers | 0 | **0** | **0** | **0** | **0** |
| 30 barge-ins: detected | all | 30 | 30 | 28 ✗ | 29 ✗ |
| barge-in ≤ 300 ms | ≥ 90% | **29/30 (97%)** | **29/30 (97%)** | 25/30 (83%) ✗ | **27/30 (90%)** |
| barge-in p50 / p90 / max | — | 116 / 245 / 327 ms | 129 / 239 / 396 ms | 129 / 269 / 429 ms | 97 / 239 / 444 ms |
| routed right | — | 23/30 | 21/30 | 18/30 | 15/30 |

Before (AEC3 alone, the same rig): v2/v3 seed 1 had 10/50 self-triggers and 23/30 ≤ 300 ms; this round's no-gate runs
had 9/50 and 23/30 (seed 1) and 11/50 and 21/30 (stress seed 2).

- Every self set includes rooms with RT60 ≥ 0.35 s (167 of the 200 replies: 32 and 35 of seeds 0 and 1, all 100 stress replies; 101 at RT60 ≥ 0.5 s).
- Barge-in latency is wall time from the user's first sample to the listener's onset event (when the reply ducks),
  including the gate's release delay.
- AEC3 + gate CPU: 0.018 s per audio second (AEC3 alone was 0.024 in v3 on a less loaded machine: the gate costs little).

Offline, the same cases without real time or ducking (runs/voice-aec/study; s3 is the stress rooms with quieter users,
-24/-30/-36 dBFS):

| set | self-triggers / 50 | barge-ins ≤ 300 ms / 30 | p50 |
|---|---|---|---|
| s0 (seed 0) | 0 (AEC3 alone: 10) | 29 (22) | 93 ms (141) |
| s1 (seed 1) | 0 (9) | 29 (22) | 104 ms (114) |
| s2 (stress) | 0 (8) | 28 (16) | 110 ms (180) |
| s3 (stress, quieter users) | 0 (10) | 19 (11) | 138 ms (191) |

The thresholds were chosen on s0; s2 broke ties and found the click and latency-switch cases; s3 was examined for the
two latency-switch self-triggers. With the rig's true latency instead of the estimate: 0 self-triggers on all four, 30/29/28/18 within 300 ms.

### What routing still misses (not a gate problem)

"Routed right" (the reply stops, pauses or goes on as it should) is 23/30 and 21/30 on seeds 0 and 1, about where v2/v3 were (17–22/30). The
onsets are caught; the words aren't. Short commands said over the reply reach TinyASR through AEC3's suppressor, which
removes them under double talk ("Stop." came back empty, "Open Notes." as "Over notes."). Neither the gate's near-end
estimate (it carries the echo residual, which gets transcribed) nor the raw mic does better offline, and pausing the
reply sooner (duck -30 dB, pause after 0.15 s) got 22/30, the same as the defaults. The OS cancellers (VPIO, the
Windows AEC APO) are full-duplex designs and should do better here, but can't be measured without a device.

### Clip benches (no regression check; tuned clips, TinyASR streaming, E4B on 8091)

The gate only acts on gated chunks, and the own-words check only while a reply plays, so neither touches the clip
benches. Run anyway: interrupts 32/34 (both misses are the recognizer's: "Cancel that." heard as "Hansle dad…", and
"Wait, no, I meant Notes." whose first verdict is a hold, as in v3), 0 of 22 pauses cut early, 0 background requests
started (3 E4B calls). Complete turns, A/B against t3/voice-v0 in three interleaved rounds: the same turn decisions,
paired per-clip commit-time medians of -0.1, +4.7 and +9.6 ms, within-350 ms 29/29, 23/24, 19/23 (round 3 had two
end-of-stream outliers on a loaded machine), 4 timeouts each. The listener's extra work is 1.5 µs per 32 ms frame.

### The echo test (user-run)

`grounder-voice echo-test [--aec auto|os|webrtc|none] [--tries 3] [--json]` plays three short replies while recording
(stay quiet: any onset is a self-trigger), then a longer reply that asks you to talk over it, three times: caught or
not, and the time from your voice starting (estimated from the gate's unexplained energy) to the reply ducking. Plain
output, nothing recorded or sent; `--json` adds one line for the app's settings button. Tested on the loopback rig in
the unit tests; never run here.

On a Mac, from the repo root (speakers at your usual volume, no headphones; the terminal asks for microphone access the
first time):

```sh
cd planner
uv sync --extra speech --extra aec
speech/vpio_helper/build.sh
uv run grounder-voice echo-test               # macOS voice processing (what spoken replies use by default)
uv run grounder-voice echo-test --aec webrtc  # the fallback: WebRTC AEC3 + the double-talk gate
```

On Windows: `powershell -File planner\speech\wasapi_helper\build.ps1`, then `uv run grounder-voice echo-test`.

If the OS helper won't start, the report says so first (`OS path: FAILED`, with the helper's diagnosis), then the path
it tested and `the app uses:` (the path a session with spoken replies takes: the same as `echo-test` without `--aec`).
The talk-over latency is measured from the start of the last stretch where the gate sees both unexplained energy
(≥ -55 dBFS) and near-end speech, so a late start over the reply's residual doesn't read as slow.

### First run on a real Mac (Jan 1), and the -10875 fix

The user's MacBook Pro: `echo-test` fell back to WebRTC AEC3 because the helper failed with `engine start: ...
com.apple.coreaudio.avfaudio error -10875` (kAudioUnitErr_FailedInitialization). WebRTC AEC3 + the gate: 0/3
self-triggers, 3/3 talk-overs caught at 160, 64 and 64 ms (`--aec webrtc`: 0/3, 3/3 at 1248, 96 and 128 ms; the 1248
ms try was a late start).

Cause: voice processing turns the engine's input and output into one duplex unit, and its client-side input format
(the input node's output) must match its client-side output format (what the main mixer feeds the output node);
otherwise the unit fails to initialise with -10875 ("AUVPAggregate: client-side input and output formats do not
match"). The old helper never connected `mainMixerNode -> outputNode` itself, so the output side took the output
device's format (stereo) against a mono voice-processed input. That is most likely when the mic and the speaker are
different devices: the probe on that Mac shows `MacBook Pro Microphone` (48 kHz, 1 ch) in and `Steinberg UR12` (USB,
48 kHz, 2 ch) out.

The helper now builds Apple's UsingVoiceProcessing graph: the output node and main mixer exist first, voice
processing is enabled while the engine is stopped, then `mainMixer -> output` and the input tap both get one
explicit mono float format at the voice-processing rate; `prepare()`, `start()`. If that fails it tries the input
node's own format on both sides, then the old implicit graph. Every attempt prints an `{"ev":"diag"}` line on stderr
(formats before and after enabling, the step that failed, the error code), after one line with the default devices
(names, nominal rates, channel counts, transport, whether they are the same device); `vpio-helper --probe` prints
only that device line and opens nothing. A device change (`AVAudioEngineConfigurationChange`) rebuilds the graph.
`HelperDuplex` keeps the diag lines and the echo test prints them when the OS path fails. If voice processing still
refuses the USB-output pair, the fallback (WebRTC AEC3 + the gate) is what runs, and choosing the Mac's own speakers
as the output should let voice processing start; the diagnosis says which.

### For the engine daemon (t3/voice-engine)

`speech.duplex.DuplexFeed` is an `engine.audio.Feed` (`start(push)` / `stop()`) for when `voice_replies` is on:

- `source.open(DuplexFeed(device=settings.mic_device))` instead of `MicFeed(...)`;
- `_speak(text)`: `samples = await asyncio.to_thread(tts.render, text)`, then `feed.say(samples, text)`; the phase
  is `speaking` while `feed.speaking`, and `feed.player.done` is the event to wait on;
- `_stop_speaking()`: `feed.stop_speaking()`;
- `ReplyController(feed.player, listener)` ducks, pauses and stops the reply on the user's speech, and
  `classifier.replying = lambda: feed.speaking`, `classifier.spoken = feed.player.recent_text`;
- `feed.mode` says which path runs ("os (os)", "os (webrtc)", "webrtc", "none"), for the app's settings.

Nothing on their branch was changed.

### Left

- Real devices: the Windows communications path is unmeasured; on the user's Mac the WebRTC fallback passed (0/3
  self-triggers, 3/3 caught), and VPIO failed to start (-10875, fixed above, awaiting the user's rerun).
- Routing of short commands said over the reply (above).
- The quiet-user stress set: barge-in | set | self-triggers / 50 | barge-ins ≤ 300 ms / 30 | p50 |
|---|---|---|---|
| s0 (seed 0) | 0 (AEC3 alone: 10) | 29 (22) | 93 ms (141) |
| s1 (seed 1) | 0 (9) | 29 (22) | 104 ms (114) |
| s2 (stress) | 0 (8) | 28 (16) | 110 ms (180) |
| s3 (stress, quieter users) | 0 (10) | 19 (11) | 138 ms (191) |

The thresholds were chosen on s0; s2 broke ties and found the click and latency-switch cases; s3 was examined for the
two latency-switch self-triggers. With the rig's true latency instead of the estimate: 0 self-triggers on all four, 30/29/28/18 within 300 ms._S3 offline at -30/-36 dBFS users under -3 dB echo.

## voice-v8: dev-trace fixes, new dev sets (t3/voice-v8, Jan 1)

The voice agent (`voice-v6.toml`, E4B splitter on :8091) against the current tiny-grounder. Only dev traces were read
(`runs/voice/dev*`, the new v8 sets); no benchmark trace. No tiny-grounder code changed.

**New dev sets.** `tools/voice_web_dev_v8.json` (34 Windows web requests: news, stock and crypto prices, GitHub
stars, docs pages, shopping, maps, a chess site, page zoom, closing a tab, currency, tips, recipes, facts,
definitions, translations, video play) and `tools/voice_dev_v8_mac.json` (12 Mac requests: definitions, four YouTube
plays, facts, conversions, two TextEdit settings). Each has a checker. They are far from every benchmark text (word
Jaccard < 0.5: `test_v8_dev_requests_are_far_from_benchmark_requests`, which prints only counts).

**Load gate.** `VOICE_DEV_LOAD_GATE=6`: each task waits until the host's 1-minute load is under 6. Each row records
its `load1`.

### The fixes

1. **Verbatim checks ignore line wraps** (fd311733). The answer and the page text are compared with whitespace runs
   collapsed and ':' / '–' / '—' joiners normalised. The answer then takes the page's own spelling.
2. **OCR text reaches the model** (fd311733). Root cause: Windows OCR lines come back from the receipt parser as a
   list of strings, and `ocr_text` read only dicts, so every Windows OCR pass was empty. Now the OCR text is read
   alone first, then OCR + tree text. There is no prompt cache in front of `_ask_json`. Grounding is unchanged: the
   value must be in the text it was read from.
3. **macOS YouTube results by find** (44b04dc4, 51695ef6, 9bf2d8ab). When Safari's walk shows no result links,
   result links come from find, filtered as organic results:
   - chapter marks ("0:00 Introduction") and channel names are dropped (one name under several results is a channel);
   - a click that leaves the results page's address unchanged is retried;
   - a play's followed result must stay on the player site (an ad leaving YouTube goes back to the next result).
4. **Windows foreground popups** (44b04dc4). A small popup surface holding the foreground is closed by its dismiss
   button, by ref. The label policy is ranked (Close, Not now, No thanks, Dismiss, Maybe later, Never translate…) and
   never presses OK / Yes / Allow / Accept / Agree / Delete / Remove / Save / Send / Install / Sign in / Buy / Pay.
   The refused input is retried once. No keyless keys.
5. **Quit with several windows** (57e95b1a, 8457e1c4). Windows quits per window, by surface id (two windows can
   share a title), up to 5:
   - each window is opened and confirmed in front;
   - Alt+F4 goes to its text editor's ref, not a tab (Notepad's tab strip swallowed the key);
   - its own Close button by ref is used when the key is refused or closes nothing;
   - the fresh window list decides "gone" (the server keeps a closed surface readable for ~15 s);
   - a save prompt still asks; unsaved work is never discarded.
6. **open_item** (dbd9632b, 20326aad, 8457e1c4):
   - bounded: a failed open gives up within 14 s of the open key;
   - a look first, then the app's own open-document list (read-only shell readback), then one raise without retries;
   - macOS asks Launch Services which app opens the selected file. This Mac VM opens .aiff in Music, not QuickTime,
     so m6-playfile-1 could never pass. Music is checked by its loaded track;
   - Windows' "Select an app to open this .txt file" picker: the step's app and "Just once" by ref, never "Always".
7. **General fixes from the v8 dev traces** (rounds 2–3):
   - stock prices ("apple's share price", "one share of nvidia") open the quote page;
   - a quote page's price is the bare number followed by its "(±x%)" change line (Windows OCR mixes Yahoo's columns);
   - an unknown price is searched as "<x> price";
   - "the docs for X" on a reference site opens its first result;
   - a browser zoom step (Ctrl/Cmd + '=' / '-' by ref, verified by Edge's zoom level);
   - tips use the search engine's calculator ("20% of 64");
   - "convert 200 pesos into dollars" asks for a value, not a file edit;
   - a conversion always reads its value;
   - a spelled count ("three") answers a how-many;
   - "how to cook X" searches X's recipe, also on the model's split path;
   - "start a … video", "i want to watch", "throw on / stick on / pop on" are plays;
   - a model's search query of the request's own words in another order is taken, and a search for a question reads
     its answer;
   - a question's search with no app in the plan is a web search in the browser (an Edge "Translate page" bubble in
     front took the in-app search path);
   - "check the <x> count/price" reads the value;
   - the search step's title check matches words, not letters ("of" inside "Profile");
   - a translation is copied with the translator page's own "Copy translation" button (by ref) and read back from the
     clipboard through the target's shell (`Get-Clipboard` / `pbpaste`). The copy must be non-empty, at most 400
     characters, and differ from the source text in the page's `text=` address; else the usual read. OCR dropped or
     swapped the accents ("bibliothèque" read as "bibliothéque", "buenos días" as "buen dia"). Side effect: the clipboard holds the translation;
   - every verified open keeps its arguments: the quote rule and the translation copy read them there. A "price" or
     "translate" open is not a navigation intent, so before 01a32b72 / 882096dc neither rule ever ran live; the unit
     tests had set the navigation-only field by hand;
   - a play's results-page links skip channel avatars ("Go to channel X") on the tree path too (Windows followed a
     channel avatar as the first result);
   - a count question's answer must not count another noun on the page ("Vue has 124 repositories" for "how many
     github stars"): the plural word right after every occurrence of the number must be the asked noun, a modifier,
     or nothing.
8. **Safety: system appearance only when asked** (305450e7). In the baseline, a split turned Mac dark mode on for
   "make textedit start new documents as plain text". The appearance setting and the dark-mode toggle are now
   refused unless the request is about dark/light mode, theme or appearance. The VM was put back in light mode at
   once (under the Mac lock), and the v8 Mac settings tasks' cleanup also sets light mode.


### Results

"Before" is the baseline at a5772ce2 (the branch point) for the v8 sets, and the voice-v7 step-1 records for the v5+v6
sets. Pass counts use the fixed checkers (see Disclosure). No Haiku runs on this branch.

| set | before: pass / claimed-but-failed | after: pass / claimed-but-failed | code measured |
|---|---|---|---|
| Win web v8 (34) | 15 / 2 | **31 / 0** | composite, 709fc07b → 1e6fbb91 (below) |
| Mac v8 (12) | 3 / 3 | **10 / 0** | efbb77b8, after the VM restart (9 / 0 at 9bf2d8ab) |
| Win v5+v6 regression (37) | 32 / 0 (first pass 29) | **36 / 0**, first pass | f786d4d1 |
| Mac v5+v6 regression (35) | 31 / 0 | **34 / 0** | efbb77b8 (also 34 / 0 at 9bf2d8ab) |
| keep-browser sequence, Win (8) | 6 / 0 (first attempt 0/8) | **8 / 0**, first attempt | f786d4d1 |

The Win v8 composite takes each task's last run. 27 tasks come from 709fc07b. The rows later rounds changed were rerun:
- stock ×2 and stars ×2 at 01a32b72;
- zoom-1 at f786d4d1;
- play ×2 at 89c4182b;
- translate ×2 at 1e6fbb91.

Every earlier row of those tasks is kept in its run directory. The Win v5+v6 pass at f786d4d1 reran all 37 tasks,
dev7's failures included.

**Latency (tools/voice_latency.py: plan ready / first action / done; median, p90):**

| set | before | after |
|---|---|---|
| Win web v8 | 0.62 / 0.67 / 4.18 s, p90 0.81 / 0.79 / 9.48 s | 0.62 / 0.68 / **3.54 s**, p90 0.78 / 0.86 / 10.02 s |
| Mac v8 | 0.75 / 0.76 / 11.04 s, p90 1.08 / 1.89 / 16.66 s | 0.67 / 0.67 / 11.88 s, p90 1.32 / 1.79 / 21.27 s |
| Win v5+v6 | done 6.09 s, p90 15.31 s | 0.61 / 0.62 / **5.76 s**, p90 0.71 / 0.72 / 15.78 s |
| Mac v5+v6 | plan 0.81 s, done 8.18 s, p90 43.68 s | 0.62 / 0.62 / **4.59 s**, p90 1.87 / 1.87 / 16.19 s |
| keep-browser sequence | n/a | 0.64 / 0.79 / 10.81 s, p90 15.55 s |

- The median done is better on both regression sets and on Win v8; the Win v5+v6 p90 is 0.5 s worse.
- **Miss:** Mac v8's median done is 0.8 s slower and its p90 4.6 s slower. More requests now do the work (four YouTube
  plays that used to stop early, reads that used to end unverified). One Safari find on a long Wikipedia page took
  19.6 s.

### Remaining failures

- **w5-open-1** (Win): the VM has no default app for .txt, so Windows shows "Select an app to open this .txt file".
  That picker is not in tiny-grounder's window list, so the picker step finds no refs. open_item gives up in time,
  but the replan's file search adds about 15 s (35.6 s in all).
- **w8-chess-1:** no rule opens a named site's sub-page ("the daily lichess puzzle"); the agent asks which one.
- **w8-stars-1/2:**
  - Bing's results page for "vue framework github stars" shows no star count. The read is refused (it was "124",
    a repository count, before round 3h).
  - For the Rust repository, the site rule opened github.com's home page, not the repository.
- **m8-convert-2:** a Bing cookie banner in Safari covers the converter. The model's hallucinated "62.1371" was
  refused as not on the page.
- **m8-settings-1/2:** there is no TextEdit settings step; the agent asks.
- **m6-playfile-1:** not passing after the Music fix; not diagnosed further (Mac VM down).
- **w8-translate-2** passes, but the answer at 1e6fbb91 was the page's example phrase "Un livre de bibliothèque", not
  the bare word.

### Disclosure

- **Checker fixes, with rescoring** (tools/voice_dev_rescore.py rescores from each row's recorded title and answer,
  keeping `<id>.row.orig.json`; GUI-checked tasks were rerun instead):
  - m6-playfile-1 accepts Music: this VM opens .aiff in Music;
  - w8-define-2 and m8-define-2 take more correct definitions;
  - the play checks exclude only the results page's own title (a video titled "Jazz Piano Music 10 Hours" was scored
    as the results page);
  - the zoom checks close Edge gracefully before reading Preferences (Edge writes the zoom on close). w8-zoom-1
    accepts any positive `zoom_level`: Edge stores log1.2 of the zoom, so 110% is 0.52, and the old `[1-9]` failed a
    correct zoom;
  - w8-translate-1 takes "buenos días" or "buen día": the old pattern wanted "buen días", and Google Translate shows
    "buen día";
  - w8-translate-2 compares the accent loosely, because the request asks the meaning, not the spelling.
- **Translations:**
  - the "Copy translation" + clipboard path (round 3g) never ran on Windows: Edge's tree doesn't expose the button.
    It is untested live on Mac (VM down);
  - on Windows, an OCR-only translation answer now says "(read from the screen; the accents may be off)".
- **Shell:** the shell use is read-only readbacks (the app's open-document list, the Launch Services default app, the
  clipboard), except the Copy translation click, which overwrites the clipboard.
- **Dark mode:** in the baseline, one split turned Mac dark mode on (fix 8). The VM was put back in light mode at
  once.
- **Load:** host load was 6–7.5 for most of the day, from other work on the host. Every task waited for load1 < 6,
  and each row records its load1. No load sample I took was above 15.
- **Head switches:** some runs were stopped between tasks when a later round touched their code; their rows are in
  `*-dropped-*` and `aborted-*` directories and are not counted.
- **f-seq:** the first keep-browser sequence ran next to my own v8 tasks, whose setup closes Edge. Two of its
  requests found no browser, so it was rerun whole and alone (i-seq). Other agents' tasks (t3/voice-ux,
  t3/voice-tinyasr) shared the VM locks throughout.
- **Mac VM:** WindowServer crashed at 18:52 VM time, after a Jetsam event at 18:14. Mac runs after 9bf2d8ab are parked
  as "VM down, not run": m8-play-1..4 on fa7c9f6e are in `g-mac8-vm-down/` with a note. Mac v8 rounds 3c–3l are not
  measured on Mac.
- **Merge:** t3/voice-v0 (PRs #58–#60) was merged in after the runs. It conflicted only in tools/voice_dev.py (the row
  fields) and in new definitions in split.py, and the interrupt hook is intact. The last two Win v8 reruns (89c4182b,
  1e6fbb91) include the merge.
- **Planner tests at 1e6fbb91:** 1061 passed, 8 skipped.

### Review fixes (PR #61 review, 4c2206dd)

Ten fixes from the PR review, each with a regression test that fails on the old code:
1. `shell.parse_kv` reads `CLIP64=` as a whole-line key. Before, the digits in the key and the base64 "=" padding
   kept it from parsing, so `clip_text` was always empty. The test goes through the real `readback`.
2. `do_zoom` checks the find receipt before iterating it (a None receipt raised).
3. `copied_translation` reads the clipboard before the click; it never clears it, because it is the user's. An
   unchanged copy is rejected, and so is a copy that neither the page's text nor its OCR text (accents aside) shows.
4. `web_question` treats these as a desktop search: a folder, file or app step in the plan; a place on the computer in
   the request ("where's my report in downloads?"); an app window in front ("Downloads - File Explorer"). A browser
   bubble is still not an app window.
5. `complete_web` adds a question's read only to a web search plan. The added read is `web_only` and is skipped when
   the search ran in a desktop app.
6. `found_results` keeps a label found twice once (a thumbnail and its title link). Only a short, non-video-like
   repeated label is taken for a channel.
7. `counts_other_noun` takes the first plural after "how many" ("people", not "live"). It refuses only a known other
   page metric (repositories, forks, followers, views…); synonyms and unknown words ("residents") pass.
8. A bare "zoom in/out" with an app window in front zooms that app with the same keys, unverified (Preview, Photos).
   The browser's zoom needs a page, site, tab or browser named, or the browser in front.
9. `quit_windows` checks for the save prompt first, and counts a window gone only when a fresh window list lacks it. A
   save dialog returned as its own surface had counted as gone.
10. `APPEARANCE_ASK` needs dark/light/night mode, a theme, the appearance or "go dark"; never a bare "night"/"light".

**Windows rerun at 4c2206dd:**

| set | pass | claimed-but-failed |
|---|---|---|
| Win web v8, all 34 | 31/34 | 0 |
| Win v5+v6, the 19 tasks these fixes touch (files, folders, quit, plays, translations, every question) | 18/19 | 0 |

- **Fails:**
  - w8-chess-1 and w8-stars-2, as before;
  - w8-play-2: this time a real video was picked, but neither its click nor Enter left the results page. It passed at
    89c4182b, so it is intermittent;
  - w5-open-1: the "Select an app" picker, as before.
- w8-stars-1 now passes.
- **Load gate:** this rerun is a correctness check. Host load stayed around 6–8, so after its first 16 tasks it ran
  with the gate at load1 < 8, pausing above 15. Its latency is not used, and the latency tables above stand.
- **My process error:** when I switched gates, a wrapper script's retry loop restarted a second runner on the same
  output directory. The two runners shared the per-task lock, and each task ran once (one session per trace). Some
  rows' wall times include waiting for that lock.
- **Screen-read note:** it also lands on translations without accents ("Vielen Dank (read from the screen; …)").
- **Planner tests at 4c2206dd:** 1072 passed, 8 skipped.

### Mac after the VM came back (4bf8d39a)

**Two Mac fixes from the dev traces** (unit-tested; not measured live, see below):
- **m6-playfile-1:** Finder's open sent the .aiff to Music, the Mac's default. The step then:
  - read Music's now-playing track once, about 2 s later, before Music had imported and started the file;
  - raised a "doorbell recording" window that a player never has, in two 5.8 s timeouts, which used up the 14 s
    budget.

  A player (Music, TV) is now polled for its now-playing track within the budget and never raised by the file's
  name.
- **m8-convert-2:** Safari's find lists Bing's consent buttons as role-less navigation matches (`{"type":
  "navigation", "text": "Reject"}`). The decline wanted role "button", so the banner stayed over the converter. On
  macOS, a role-less navigation match whose whole label is a decline now counts. A sentence or plain text that
  mentions "Reject" does not.

**4bf8d39a also:** two comments now use a generic file name, since `test_planner_comments_name_no_task_values`
flagged a task value. Planner tests: 1075 passed, 8 skipped. Root `tests/`: 3416 passed, 81 skipped.

**Mac passes at 4bf8d39a: not counted.**
- **What happened:** the Mac v8 set (12) and the Mac v5+v6 regression (35) ran under a VM guard. Before each task
  the guard checked that WindowServer was up, free memory was at least 25% and the VM's load was at most 12. It also
  read the appearance after each task.
- **The VM stayed healthy:** 66–71% free memory, 0 swapouts, WindowServer up, light mode after every task.
- **Why the rows don't count:** since the VM's re-login, `NSWorkspace.frontmostApplication` is nil for every ssh
  process (a JXA probe over ssh returns nil, while System Events still sees Safari in front). tiny-grounder's
  `axdump` therefore reports "no frontmost application" / "the target application did not become frontmost", and
  every GUI step failed. Only shell-verified tasks passed (1/12, 11/35), with 0 claimed-but-failed.
- **Where they are:** the rows are in `mac-no-frontmost-4bf8d39a/`.
- **The guard now stops at once** when that probe returns nil.
- **Still needed:** the VM's GUI session has to be fixed, which is not mine to do: it needs the VM GUI. The last
  valid Mac measurement is still 9bf2d8ab (Mac v8 9/12, Mac v5+v6 34/35).

### Mac after the VM restart (efbb77b8)

- **VM state before the runs:** the user restarted the VM. `NSWorkspace.frontmostApplication` works over ssh again
  (TextEdit in front, so no `open -a Finder` was needed). One read-only tiny-grounder snapshot through
  `tools/vm_mcp` returned a normal ax tree. macOS had restored the earlier leftover apps (Calculator, Safari,
  TextEdit, Notes, Maps, Tips, Contacts, Photos). They were closed the way the Mac bench's `quit_app` does it (quit
  saving no, then kill), Finder's windows were closed, and only Finder was left, in light mode. Before that, another
  agent's Grounder Voice test app was in front (mock engine, its own screenshots). The runs waited until it had quit
  on its own.
- **Guard:** the same VM guard as before, plus the host load gate at 6. Free memory stayed between 57% and 83% with
  0 swapouts, WindowServer stayed up, and every task ended in light mode.

| set | 9bf2d8ab (last valid) | **efbb77b8** | claimed-but-failed |
|---|---|---|---|
| Mac v8 (12) | 9 / 12 | **10 / 12** | 0 |
| Mac v5+v6 regression (35) | 34 / 35 | **34 / 35** | 0 |

- **Changed rows:**
  - m8-convert-2 now passes: Bing's consent buttons are declined (decline_button).
  - m8-play-4 now fails, honestly: YouTube's first result was a sponsored card that leads to epidemicsound.com. The
    click left youtube.com, and the agent stopped and said so.
- **Still failing:** m8-settings-1 and m8-settings-2 (TextEdit settings, no skill for them), and m6-playfile-1.
  m6-playfile-1 is now an honest stop within the open budget ("did not start playing in Music") instead of raising
  the window by the file's name.
- **Latency (plan / first / done, median, p90):**
  - Mac v8: 1.75 / 1.75 / 17.31 s, p90 4.16 / 4.17 / 37.52 s (9bf2d8ab: 0.67 / 0.67 / 11.88 s, p90 21.27 s).
  - Mac v5+v6: 0.64 / 0.69 / 6.21 s, p90 1.95 / 2.69 / 22.58 s (9bf2d8ab: 0.62 / 0.62 / 4.59 s, p90 16.19 s).
- **Why the runs are slower:** the VM is slower after the restart, not the code. tiny-grounder's own `open` and
  Safari acts take longer: `open Maps` took 9.6 s against 5.4 s, with identical planner steps. An interleaved A/B
  in the same window (old, new, old, new; the 9bf2d8ab and efbb77b8 worktrees) gave:
  - m5-maps-1: 7.9 / 5.7 s old against 7.3 / 5.4 s new;
  - m5-read-1: 23.6 / 29.2 s old against 32.0 / 28.4 s new.
  No file under grounder_tool/, grounder/ or demo/ differs between the two heads. The Mac v8 plan median is also
  higher (1.75 s against 0.67 s). During the runs the host shared the GPU with other agents' model servers and a
  distillation job; the load gate only holds a task's start. These latencies are therefore not comparable with the
  9bf2d8ab ones, and they are not claimed as a regression or an improvement.
- **The m8 play answers** say "opened ''" (the opened video's name is empty on macOS), although the checker sees the
  video playing. It's cosmetic; left for later.

## Known gaps

- **voice-aec:** on the loopback rig, 0/50 self-triggers on all four sets (seeds 0 and 1, two stress sets with
  RT60 up to 0.7 s and keyboard clicks), and 29/30 barge-ins within 300 ms on seeds 0 and 1. Stress seed 2 is at
  25/30 (target 90%). Routing of short commands said over the reply is still 21–23/30: AEC3 removes the words. VPIO
  (now the macOS default) and Windows communications capture are built but not measured on real audio: the user's
  `grounder-voice echo-test` is the first check. See the voice-aec section.

- **voice-v8:** Win web v8 31/34 with 0 claimed-but-failed (15/34, 2 before). Mac v8 10/12 with 0 (3/12, 3 before), on
  efbb77b8 after the VM restart. Regressions: Win v5+v6 36/37, Mac v5+v6 34/35, keep-browser sequence 8/8. The Mac
  medians after the restart are slower, as is 9bf2d8ab's code in the same window (VM speed, not the code). Still open: the Windows "Select an app" picker is not in
  tiny-grounder's window list, a named site's sub-page (lichess puzzle), the GitHub star counts, YouTube's
  sponsored first result on Mac, and TextEdit settings. See the voice-v8 section.

- **voice-ux v3:** short commands are at 90.6% tuned and 81.9% held-out (target 95%). The listener no longer drops
  short words. What's left is the recognizer. Held-out interrupts are at 88% (target 90%). Background requests
  started: 0 on both sets. Echo: 10/50 self-triggers (0 directed) and 23/30 barge-ins within 300 ms. See the
  voice-ux v3 section.

- **voice-ux v2:** TinyASR streams (commit → final text 0 ms p50). Replies can be talked over, with WebRTC AEC3, but
  they still self-trigger on 10/50 replies in reverberant rooms, and 23/30 barge-ins are detected within 300 ms. VPIO
  is built but unverified. Windows communications mode is not built. Held-out interrupts are at 85% (target 90%), with
  1 background request started. The Mac live check couldn't run (the VM had no GUI session). All numbers come from
  TTS clips. See the voice-ux v2 section.

- **voice-v7:** on PR #50's tiny-grounder (70778a22): Mac 21/30 in both arms, but about 0.9 s slower per request
  (`open` takes twice as long). Win web 7/23 against 6/23, no cascade in either arm, and Windows act latency
  unchanged (~1.1 s per act). Win web is still half of Haiku's 14/23, and the keep-browser dev sequence is 6/8. See
  the voice-v7 section.

- **voice-v6:** Mac desktop 21/30 (1 claimed-but-failed, fixed after the run, not re-measured), median done 5.2 s,
  well short of the 80% speed target. Win web was stopped after 9 tasks for safety (2/9): the cross-task
  `ambiguous_surface` cascade after media tasks is still unfixed, and the old keyless fallback could have typed into an
  unverified window (fixed after the freeze, not re-measured). Win settings not run. See the voice-v6 section.

- **voice-v5:** Mac desktop 21/30 against Haiku's 26/30 (0 claimed-but-failed against 2). Win web 10/23 and 3/23 in
  two passes at the same commit, against 14/23 (1 claimed-but-failed against 9). The low pass is a cross-task error
  cascade after media-playing tasks: the benchmark doesn't reset Edge between tasks, and a player page left open
  broke later tasks. Do Not Disturb / Focus has no install-free path on macOS 26. YouTube in Safari exposes almost no
  video links, so play requests there end unverified. Reads still end unverified on prices, counts and definitions.
  Win web's median done is 1.5 s slower than v4's. 4 of the Mac passes rely on the in-VM shell, which Haiku didn't
  have. See the voice-v5 section.
- **voice-v4:** Mac desktop 14/30 against Haiku's 26/30 (0 claimed-but-failed against 2). Win web 9/23 against 14/23
  (5 claimed-but-failed against 9). Three of the five claimed failures come from a site named without "website" that
  compiles to a plain search, so the results page passes as its landing. Edge result links whose labels hold "…" or an
  emoji can't be clicked. There's no step type for zip, screenshot, sticky notes or marking a reminder done. See the
  voice-v4 section.
- **voice-v1 (E4B splitter):** the splitter is rarely reached. Most losses are rule mis-parses that run first, and
  executor or done-rule failures after a correct plan (see the voice-v1 section).
- **voice-v3:** Mac desktop 9/15 against Haiku's 14/15 (Safari reads, volume, open without a folder). Win web 8/23
  against 14/23, of which 6 were a landing-rule bug fixed after the measurement but not yet re-measured. Windows
  desktop dev 4/20 (visible file extensions, repeated labels). See the voice-v3 section.
- **voice-v2 (E4B first, recovery):** Win web is at 9/23 against Haiku's 14/23. Mac desktop is at 5/14 against 13/14:
  E4B's file-step slots, no timer, alarm or calendar steps, Safari reads. Windows Settings category navigation never
  opens a page. See the voice-v2 section.
- **Most desktop requests fall back to the E2B planner** (17/30 in the final Mac row at b87fa310). The step executor
  lacks working macros for search, rename and move on macOS.
- **macOS System Settings controls can't be reached** through the grounder on macOS 26: a stale AX tree after a pane
  switch, and no window after a cold open. The repro is above. Mac settings changes fail at the control.
- **Mac desktop web:** Safari's top hit can replace a typed site name (a false success), and map verification is
  English-only. Safari not painting pages was a VM state: it was fixed by a full VM restart.
- **E2B picks the wrong control** when the request's word isn't a label (users → "Sign in…", keyboard → "General").
  It no longer acts on its picks at all: lexical matching acts, and anything else is an ask with E2B's guess as the
  suggestion. Words outside the alias skill cost one question the first time.
- **Mac volume:** the VM's Sound pane exposes no volume slider in AX.
- **No Fara fallback:** `--web-model` is accepted but not wired; unresolved web steps go to the E2B planner or ask.
- **Windows VM transport:** one new ssh connection per command tripped a connection limit below sshd (resets
  during the key exchange). My bench runs use a run-local ssh/scp shim with multiplexing (ControlMaster=auto,
  ControlPersist=600, 0.3 s between new connections). `demo/` and `~/.ssh/config` are untouched.
- **Windows web:** 3/23 against Haiku's 14/23, with more false successes (5–6 against 4). The causes are listed in the
  Windows section: self-verifying model reads, tab rules failing to open, and planner hand-overs.
- **Windows Settings focus:** the settings step acts on whatever window is in front when Settings doesn't come forward.
- **Harness:** everyday.bench's `INFRA_PATTERNS` misses "Connection reset by <host> port".

