# grounder-voice engine: protocol v1 and the sidecar

The desktop app (Tauri: tray or menu-bar icon, hotkey, the island panel) is a thin client. Everything else runs in
one local daemon, `grounder-voice serve` (the packaged sidecar is `grounder-engine serve`). The daemon owns the whole
stack and speaks **protocol v1** to the app over a loopback WebSocket. Code: `planner/src/grounder_planner/engine/`.

```
app ──ws://127.0.0.1:<port>/ (token)──▶ engine daemon
                                          ├─ llama-server (Gemma 4 E4B, or E2B under 16 GB of RAM)
                                          ├─ tinyasr-helper (TinyASR, one resident process)
                                          ├─ listening engine (Silero VAD, Smart Turn, turn classifier)
                                          └─ tiny-grounder MCP server (this computer) ─▶ the desktop
```

Nothing leaves the machine: no cloud model, and no audio is written to disk.

## Starting the daemon

```sh
grounder-engine serve --parent-pid <app pid>        # the product: drives this computer (--target local)
```

| flag | meaning |
|---|---|
| `--parent-pid PID` | exit when the app process is gone (pass the app's own pid) |
| `--target local\|mac-vm\|win-vm` | the computer to drive for this run; default: the saved setting (`local` the first time) |
| `--no-download` | never download models; a missing one is a `setup` failure |
| `--model KEY` | a model from the engine config (`e4b`, `e2b`, or one added in `engine.toml`): skip the RAM-based choice |
| `--engine-config PATH` | an `engine.toml` in place of the per-user one (see "Engine config") |
| `--llm-url URL` | use the llama-server at this URL (e.g. another computer): none is started here, no GGUF is downloaded |
| `--reuse-llama URL` | reuse a running llama-server when it serves the same GGUF (development; never stopped by the daemon) |
| `--llama-server PATH`, `--tinyasr-helper PATH` | explicit binaries (default: the bundle layout below, then PATH) |
| `--audio a.wav ...` | 16 kHz mono WAV clips instead of the microphone (tests and VM checks) |
| `--no-local` | refuse the local target (development machines) |
| `--state-dir DIR`, `--data-dir DIR` | override the per-user folders |
| `--check-bins` | print the resolved binaries, configs and folders as JSON and exit (exit 1 if one is missing) |

On start it prints one JSON line to stdout, `{"listening": "ws://127.0.0.1:<port>/", "engine_file": "<path>"}`, and
writes the **engine file**. It refuses to start (exit 3) when another live engine owns the engine file. `SIGTERM`,
`SIGINT`, a `shutdown{}` command or the parent's exit stop everything it started (llama-server, the helper, the MCP
server and its VM lock) and remove the engine file.

### The engine file

| OS | state (engine.json, preferences.json) | data (models, logs) |
|---|---|---|
| macOS | `~/Library/Application Support/GrounderVoice/` | the same folder |
| Windows | `%APPDATA%\GrounderVoice\` | `%LOCALAPPDATA%\GrounderVoice\` (not roamed) |

`engine.json` is created with mode 0600 (the folder 0700); on Windows the per-user profile ACL protects it.

```json
{"port": 53117, "host": "127.0.0.1", "token": "<43 random url-safe chars>", "pid": 4242, "protocol": 1,
 "engine_version": "0.1.0", "url": "ws://127.0.0.1:53117/", "started": 1798813628.9}
```

### Connecting

- Connect to `ws://127.0.0.1:<port>/` with `Authorization: Bearer <token>` (preferred; the Rust side can set it), or
  `ws://127.0.0.1:<port>/?token=<token>` (a webview `WebSocket` can't set headers).
- Refused before the upgrade: a non-loopback peer (403), a wrong or missing token (401), an `Origin` header other than
  `tauri://localhost`, `http://tauri.localhost` or `https://tauri.localhost` (403). The socket is bound to 127.0.0.1
  only.
- Several connections may be open; every connection gets every event. Keep one.

## Framing

Each WebSocket text message is **one JSON object** (one line of JSON) with a string `type`. Unknown fields must be
ignored by both sides: v1 may add fields, never remove or rename them. A breaking change bumps `protocol`.

The first message on every connection is `hello`, then the current `state`, the latest `setup` event of every item
seen so far, and the open `ask` if there is one. So an app that reconnects (or starts after the daemon) is in sync
without asking.

## Engine → app events

| type | fields | when |
|---|---|---|
| `hello` | `protocol: 1`, `engine_version`, `settings` (as in `settings`), `model` (`"e4b"`, `"e2b"`, null while starting) | first message |
| `state` | `phase`, `detail` | on every phase change, and when a running request's `detail` changes ("Still loading YouTube…": show it) |
| `partial` | `text` | the transcript so far while the user speaks (about once a second) |
| `turn` | `text` | the final transcript of a turn (before it is classified) |
| `plan` | `steps: [{id, label, status}]`, `rid` | a request's plan; sent again whole after a re-plan (correction, addition, recovery) |
| `step` | `id`, `status: running\|done\|failed\|skipped`, `label`, `evidence`, `rid`, `verified?`, `path?` | a step starts or ends |
| `ask` | `id`, `question`, `options: [label]`, `rid?` | the agent needs an answer (`options` empty: free text) |
| `done` | `summary`, `evidence`, `verified: bool`, `answer?`, `outcome`, `rid`, `ms`, `paths` | a request ended |
| `error` | `code`, `message`, `command?`, `rid?` | a command was refused or something failed |
| `level` | `rms` (0..1) | microphone level for the waveform, at most 15 a second, only while the mic is open |
| `setup` | `item`, `status`, `progress` (0..1 or null), `detail?`, `guide?`, `bytes?`, `total?`, `path?`, ... | first-run checks and downloads, service status |
| `settings` | `values`, `options` | the reply to every `settings` command |
| `report` | `path`, `bytes` | the reply to `report{}`: a local zip of the last sessions' logs for the user to send |

### `state.phase`

| phase | meaning | typical panel |
|---|---|---|
| `starting` | setup and services; `detail` is `setup`, `model`, `speech` or `target` | spinner + setup list |
| `idle` | ready, the mic is closed | collapsed |
| `listening` | the mic is open (hands-free or push-to-talk held), nobody is talking | waveform (`level`) |
| `hearing` | speech detected; `partial` events follow | live transcript |
| `thinking` | a request was taken (`detail`: the request), the plan is being made | the request text |
| `acting` | steps are running (`plan` / `step` events) | the step list |
| `asking` | an `ask` is open (`detail`: the question) | question + option buttons |
| `speaking` | a spoken reply is playing (voice replies on) | — |
| `error` | the engine could not start (`detail`: why); see the `error` and `setup` events | error + guidance |

After a request the phase returns to `listening` (hands-free on), `asking` (a question is open) or `idle`.
`error` is only for a failed start; a failed request is a `done` (and an `error` with code `request_failed` if it
crashed), and the engine stays usable.

### `done`

- `outcome`: `done-verified` (every step confirmed on screen), `done-unverified` (it did it but could not check),
  `blocked` (it could not do it; `summary` says why), `stopped` (`stop{}` or "stop" said while acting), `error`.
- `verified` is true only for `done-verified`. `answer` is set for questions ("what's the weather in Lisbon" → `"15°"`).
- `summary` is one short sentence for the user, built from what the steps did, the answer or the reason it stopped
  (`engine/summary.py`). It is what the app shows and what is spoken. Examples: "Opened Notepad.", "Turned on clipboard
  history.", "Opened Notepad and typed 'buy milk'.", "It's 14°C in Lisbon.", "Couldn't find the search box.",
  "Opened Notepad, but I couldn't confirm it worked.", "Stopped.". It never contains a ref or a surface id
  (`uia-…`, `ax-…:r3:n12`, `web-1:r2:n5`).
- `evidence` is the runner's raw outcome line, for logs and diagnostics only (e.g.
  `front window 'Untitled - Notepad' (uia-1050430)`). Don't show it to the user. The same goes for `step.evidence`.
- `answer` has refs stripped too. `ask.question` and `plan`/`step` labels are user-facing and never carry refs.
- `ms` is the request's wall time; `paths` is how each step ran (`rule`, `skill`, `url`, `shell`, `planner`, ...),
  for diagnostics.

### `setup` items and statuses

| item | statuses |
|---|---|
| `permission.microphone`, `permission.accessibility`, `permission.screen_recording` (macOS) | `granted`, `denied`, `not_determined`, `restricted`, `unknown` |
| `permission.windows_microphone` (Windows: Settings > Privacy > Microphone, incl. desktop apps) | `granted`, `denied`, `unknown` |
| `config` | `ok`, with `model` (the chosen key), `llm` (`"local"` or the remote URL), `planner_config`, `sources` (the engine config files read) |
| `ram` | `ok`, `warning` (`detail` says which model is used), with `ram_gb` and `model` |
| `model.e4b` / `model.e2b`, `model.tinyasr`, `model.silero`, `model.smart-turn` | `verifying`, `downloading` (with `progress`, `bytes`, `total`), `ok`, `missing`, `failed` |
| `llm` | `starting`, `ok` (`shared: true` when reused; `remote: true` and `served` with `llm_url`), `failed`, `restarted` |
| `speech` | `loading`, `ok`, `restarted` |
| `target` | `connecting`, `ok` (`ms`), `failed` (`detail`), `busy` (VM targets: another session has the test VM, `detail`) |

Permissions are **reported, never requested**: the daemon reads the current state only (`AXIsProcessTrusted`,
`CGPreflightScreenCaptureAccess`, `AVCaptureDevice authorizationStatusForMediaType:`, the Windows
`CapabilityAccessManager\ConsentStore\microphone` values). A non-granted item carries `guide` (the settings path to
show). macOS attributes the permissions to the app that launched the sidecar, so the app must carry the usage strings
(`NSMicrophoneUsageDescription`) and is what the user adds under Accessibility and Screen Recording. The daemon checks
again at every start; the app can restart it after the user changes a setting.

## App → engine commands

| type | fields | effect |
|---|---|---|
| `listen` | `on: bool` | hands-free listening on/off (the hotkey). On opens the mic; off closes it |
| `ptt` | `down: bool` | push to talk: down opens the mic, up ends the turn at once. A push-to-talk turn is always for the agent |
| `text` | `request` | a typed request |
| `answer` | `id`, `option` **or** `text` | answers the open `ask` (`option` is one of its `options`) |
| `stop` | — | Esc Esc: cancels the running request at once (`done` with `outcome: "stopped"`), or stops a spoken reply, or drops the open question |
| `undo` | — | best effort: the last request's reverse when it was only toggles ("turn off dark mode" after "turn it on"); else `error{code: "unsupported"}` |
| `settings` | `get: true` **or** `set: {...}` | replies `settings{values, options}` |
| `report` | — | "Report a problem": zips the last two sessions' debug logs, engine.log, the llama-server log tail, preferences.json and engine.toml (never engine.json) into `<data>/reports/`; replies `report{path}`. Nothing is uploaded: the app shows the file for the user to send |
| `shutdown` | — | stops everything and exits |

Every command is answered by the events it causes; a refused one gets `error` with `command` set to its type. While
a request runs, speech (hands-free or push-to-talk) goes to the interrupt gate: "stop", "wait" (hold), "actually ..."
(a correction), "and also ..." (an addition) act on the running request between steps, exactly as in
`grounder-voice --listen`; a new `text` is refused with `busy`.

### Settings

| key | values | notes |
|---|---|---|
| `target` | `local`, `mac-vm`, `win-vm` | `local` is the product; the VMs are for development. Changing it reconnects |
| `mic_device` | null, a device name or index from `options.mic_device` | null: the OS default input |
| `voice_replies` | bool | speak `done` summaries and questions (macOS `say`, Windows SAPI) |
| `learn` | bool | learned recipes (per-user, in the state dir) |

The hotkey is app-side. Settings persist in `preferences.json` next to the engine file.

### Error codes

`bad_command` (not JSON, no `type`, unknown type, empty request), `bad_setting`, `busy`, `not_ready`, `unavailable`
(speech failed to start), `unknown_ask`, `unsupported` (undo), `target_refused` (`local` with `--no-local`),
`startup_failed`, `request_failed`, `llm_down`, `listener`, `health`, `internal`.

## A session

```
← hello{protocol:1, engine_version:"0.1.0", settings:{target:"local",...}, model:null}
← state{phase:"starting", detail:"setup"}
← setup{item:"permission.microphone", status:"granted"} ... setup{item:"model.e4b", status:"ok", progress:1}
← setup{item:"llm", status:"ok"}  setup{item:"speech", status:"ok"}  setup{item:"target", status:"ok"}
← state{phase:"idle"}
→ listen{on:true}
← state{phase:"listening"}          ← level{rms:0.01} ...
← state{phase:"hearing"}            ← partial{text:"What's the"}   ← turn{text:"What's the weather in Lisbon?"}
← state{phase:"thinking", detail:"what's the weather in Lisbon"}
← plan{rid:1, steps:[{id:"s1", label:"Open bing.com/search?q=weather+lisbon", status:"pending"},
                      {id:"s2", label:"Read temperature → weather", status:"pending"}]}
← state{phase:"acting"}
← step{rid:1, id:"s1", status:"running"}  ← step{id:"s1", status:"done", evidence:"front window title is now ..."}
← step{rid:1, id:"s2", status:"running"}  ← step{id:"s2", status:"done", evidence:"15°"}
← done{rid:1, summary:"15°", answer:"15°", verified:true, outcome:"done-verified", ms:5840}
← state{phase:"listening"}
```

A question: `← ask{id:"a1", question:"I can't find 'alerts' here. Did you mean 'Notifications'?", options:["Yes","No"]}`,
`→ answer{id:"a1", option:"Yes"}`, then a new request runs (`plan`, `step`, `done`).

## The processes

- **llama-server**: **one per machine**. First `--reuse-llama URL`, then any llama-server already running on this
  machine with the same GGUF (another app instance, a developer's server: found from the process list, checked on
  `/v1/models`) is reused and never stopped. Only when there is none, one is started from the bundle on a free
  loopback port with the verified GGUF, the voice config's arguments and the engine config's `[llama]`: for the app
  **1 slot, ctx 8192, `--cache-ram 0`, `-fa on`, q8_0 KV, `--lazy-mode on`** (the t3/voice-model-size numbers: the
  default 8 GiB host prompt cache is what grew a server to ~8 GB; lazy mode reads the per-layer-embedding rows from
  disk on demand, outputs identical. E4B on the bundled b13368: 3.2 GB RSS, 4.9 GB without lazy mode).
  A server with the same model that is there but not answering is never doubled when free memory is short
  (`setup{item:"llm", status:"failed"}`). Health-checked every 15 s, restarted at most 3 times in 10 minutes, stopped
  on shutdown. `[llama] reuse_running = false` turns the reuse off; `[llama] never_reuse_ports` lists servers that
  are never reused though they run the model (the catalog has 8092, a benchmark's candidate server).
- **tinyasr-helper**: one resident process owned by the recognizer; restarted when it dies while idle.
- **Listening engine**: always loaded; the mic is open only while `listen` is on or push-to-talk is held. A
  push-to-talk turn is always a request, however long the turn classifier takes.
- **VM targets** (development only; the local target never reads or takes a VM lock): the VM lock is held for one
  request. It is taken at turn commit (the relay, `tools/vm_mcp.py --session`, is opened then and holds the lock for
  its life) and let go at `done`, stop or error, so other sessions' VM runs get their turn between requests. When
  another session holds it, the request says so (`state{thinking, "The test VM is busy"}`), waits up to 30 s
  (`vm_lock_wait_s`) and then ends as `done{outcome:"blocked", summary:"The test VM is busy, so I couldn't do that.
  Try again in a moment."}`, `evidence` naming the holder. A lock whose holder process is dead counts as free. At
  start the engine checks the connection once and lets the lock go (`setup{item:"target", status:"busy"}` when
  another session has it). Each request pays the relay's start, ~3.5 s on the Windows VM.
- **tiny-grounder**: one MCP session for the daemon's life, opened at start; a dropped connection is reopened once
  per request (a request that had not acted yet reruns). For `--target local` it is launched as any MCP client
  launches it: `$TINY_GROUNDER`, else a `tiny-grounder` executable (bundle folder or PATH), else
  `uvx tiny-grounder@0.2.0` (Windows: `uvx --from "tiny-grounder[windows]==0.2.0" tiny-grounder`), with
  `--desktop-only --allow-actions --allow-desktop-click-at`, as the benchmarks run it. The VM targets relay to
  tiny-grounder in the VM (`tools/vm_mcp.py --session`, under the VM lock).
- **Shell skills** (volume, appearance, screenshots): `GROUNDER_VOICE_SHELL=local` for the local target (bash or
  PowerShell in the user's session), the VM shell for the VM targets.

### Slow requests

A request whose steps make no verified progress (a plan, or a step done) for **8 s** gets a `state` detail in the
user's words: "Still loading YouTube…", "Still opening Notepad…", "Still looking for the search box…", "Still
working out the steps…". At **20 s** without progress it is stopped and ends as `done{outcome:"blocked"}` with a
`summary` saying what blocked it ("YouTube didn't load within 20 seconds, so I stopped."), `evidence` naming the
step. A request with steady progress runs up to `--max-seconds`.

### Apps across macOS and Windows

A request for an app the target doesn't have maps to its equivalent, and `done.summary` says so in one line:
Safari → Microsoft Edge, Notes → Notepad, TextEdit → Notepad, Finder → File Explorer (and the reverse on macOS:
Edge → Safari, Notepad → TextEdit, Paint → Preview, ...): "Safari isn't on Windows, so I opened Microsoft Edge.".
A known app with no equivalent (FaceTime, Messages, Shortcuts on Windows) ends the request at once: "FaceTime isn't
on Windows." The table is `EQUIVALENTS` / `UNAVAILABLE` in `assistant/steps.py`. On Windows a browser opens
through the web path (an open browser window, else its desktop shortcut), never tiny-grounder's open by name. An
open that leaves the same window in front is a failure ("not found"), not a success: an open by name for an app
that isn't there searches ~7 s and returns the window in front with `status: "partial"`. That 7 s is inside
tiny-grounder; names in the tables above skip it.

Replay of the user's Jan 1 requests, typed, on the Windows VM (`--once`, shared E4B, wall includes ~3.5 s connect):

| request | before | after |
|---|---|---|
| open Safari | 14.6 s, "verified" on the wrong window (an open by name for Edge) | 6 s, Edge opened, "Safari isn't on Windows, so I opened Microsoft Edge." |
| open YouTube and search for almost a research machine | 10.1 s | 9.0 s (address-bar act 4.7 s, page load) |
| open religious | 12.9 s, a false success on the Edge window | 11.8 s, "not found" |

In the app the same three took 25–31 s and were stopped by hand: a second llama-server (ctx 33024 over 3 slots, started
without `--reuse-llama`) next to the shared one, and the Safari open retrying through the browser shortcut before
re-planning. Both are fixed above (one model server, the Edge path).

### The debug log

`<data>/logs/sessions/session-<start>-<pid>.jsonl`, one JSON line per record, local only, never uploaded; files
older than 7 days are deleted at start, a session rotates at 5 MB (5 parts). It has what the engine heard and
decided, so a missed request can be explained: speech start/end (stream seconds), partials, the final ASR text, the
turn model's probability and why the turn ended, the classifier's verdict, every utterance that didn't become a
request with its `reason` (`too short`, `no words`, `not a request`, `background`, `filler`, `not listening`,
`busy`, `classifier error`, ...), the app's commands, state changes and events (not `level`), each request with
its steps, the current step every 2 s while acting, timeouts and the outcome. It holds the user's words: the app
should say so next to "Report a problem".

## Engine config

The model choice and the llama-server arguments come from files, not code, so a new model or quantization drops in
without a build:

- `configs/engine/models.toml`, shipped in the bundle (`planner/configs/engine/models.toml`): the catalog of
  `[models.<key>]` and the RAM rule (`default`, `low_ram_model`, `low_ram_gb`);
- the per-user `engine.toml` in the state folder (or `--engine-config PATH`, or `$GROUNDER_VOICE_ENGINE_CONFIG`),
  optional, overriding the catalog key by key. Flags (`--model`, `--config`, `--llm-url`, `--reuse-llama`,
  `--llama-server`) override both. Unknown keys are an error (`startup_failed`), so typos don't pass silently.

```toml
model = "e4b-q3"                 # a catalog key; "" or "auto": the RAM rule
low_ram_gb = 16                  # under this, low_ram_model (only when the model runs on this computer)
config = ""                      # a planner config in place of the model's (a bare name: a shipped config)
llm_url = ""                     # a llama-server elsewhere, e.g. "http://127.0.0.1:18091": nothing started here,
                                 # no GGUF downloaded, no RAM rule; health-checked, never restarted or stopped

[llama]                          # llama-server arguments, over the planner config's [runtime]
ctx = 16384
slots = 3
gpu_layers = 99
# extra_args = [...]             # replaces the config's extra_args (speculative decoding, ...)
add_args = ["--cache-type-k", "q8_0", "--cache-type-v", "q8_0"]   # appended after them
binary = ""                      # a llama-server binary in place of the bundled one

[models.e4b-q3]                  # a new model: downloaded (url + sha256 required) ...
label = "Gemma 4 E4B (Q3_K_M)"
url = "https://huggingface.co/<repo>/resolve/<revision>/<file>.gguf"
file = "<file>.gguf"
sha256 = "<64 hex>"
size = 0
config = "voice-v6-tinyasr.toml" # the planner config it runs with (default voice-v6-tinyasr.toml)
overrides = { "planner.max_elements" = 40 }   # optional planner-config overrides for this model

[models.mine]                    # ... or a GGUF already on disk (path relative to this file), sha256 optional
path = "models/my-model.gguf"
```

The chosen model's `file` and `sha256` go into the planner config the runner uses (`model.file`, `model.sha256`),
so traces record the GGUF that actually ran. `grounder-engine serve --check-bins` prints the resolved engine config.

## Models (first run)

Downloaded into `<data>/models/`, pinned by URL revision and sha256, resumed with HTTP Range from a `.part` file,
checked before use (hashes cached by path, size and mtime in `verified.json`). A good copy already on disk in the
Hugging Face cache or `~/.cache/grounder-voice` is used in place.

| item | source | size | sha256 |
|---|---|---|---|
| E4B | `unsloth/gemma-4-E4B-it-GGUF` @ `bfc15c38`, `gemma-4-E4B-it-Q4_K_M.gguf` | 4.98 GB | `85a896a0…` |
| E2B (under 16 GB) | `ggml-org/gemma-4-E2B-it-GGUF` @ `2a8538c2`, `gemma-4-E2B-it-Q4_0.gguf` | 2.84 GB | `8e30dff3…` |
| TinyASR en-ru-uk | `TelegramMessenger/TinyASR` @ `0b8ad96c`, `models/en-ru-uk.tzf.gz` (checked before and after gunzip) | 38 MB | `78ab8bfd…` |
| Silero VAD v6.3 | `snakers4/silero-vad` @ `63d4a2a7` | 2 MB | `f6f4407b…` |
| Smart Turn v3.2 CPU | `pipecat-ai/smart-turn-v3` @ `f766f81d` | 8 MB | `2bb02631…` |

Full hashes: `planner/configs/engine/models.toml` (speech models: `engine/setup.py`). Nothing is bundled in the installer and nothing is committed.

### Low-RAM model

Under 16 GB of RAM the daemon emits `setup{item:"ram", status:"warning"}` and uses Gemma 4 E2B
(`planner/configs/voice-v6-e2b.toml`: voice-v6-tinyasr with only the model changed). Its cost, measured once on the
Windows VM dev set (typed, `tools/voice_dev_v5.json` + `voice_dev_v6.json`, 37 Windows requests):

| model | pass | claimed but failed | median wall (passes) |
|---|---|---|---|
| **E2B** (voice-v6-e2b), all 37 | **18/37 (49%)** | 1 (w5-quit-1) | 11.4 s |
| E4B (voice-v6-tinyasr), the 19 E2B failures, same afternoon | 14/19 | 1 (the same w5-quit-1) | 20.2 s (host under load, not comparable) |
| E4B voice-v6, all 37, an earlier day (docs/voice-v0.md, v6 dev set) | 30/37 | 0 | — |

So on this set E4B passes about 32/37 (18 + 14, assuming it keeps E2B's passes) against E2B's 18/37: **E2B costs
about 14 of 37 requests (38 points)**, with the same false-success count. Of the 14 that only E4B passed, 10 read an answer off a
page (weather, a conversion, maps, a recipe, six page reads), 2 play media, 1 sets the volume and 1 copies a file;
E2B's file, zip, screenshot, settings and open requests mostly pass. The translations and the definition failed with
both models. The model file is 2.84 GB against
4.98 GB. Treat E2B as a fallback that keeps the agent usable on 8 GB machines for actions, not for questions; the app
should say so when `setup{item:"ram", status:"warning"}` arrives. (One pass each, interleaved with other agents' VM
use; single Windows runs swing by several tasks. The E4B rerun ran its first 4 tasks on the shared server and the
other 15 on its own E4B on a spare port after the shared one went down; E2B ran on its own server on a spare port.)

## Sidecar layout (for the app)

`planner/packaging/build_engine.py` builds, per target triple, into `planner/dist/tauri/`:

```
binaries/llama-server-<triple>[.exe]      llama.cpp b13368 (7b923e60a), static; macOS: Metal embedded, system libs only
binaries/tinyasr-helper-<triple>[.exe]    planner/speech/tinyasr_helper (pinned crate, sha256-checked)
resources/engine/                         PyInstaller onedir: grounder-engine[.exe] + _internal/ (incl. configs/)
manifest.json                             versions + sha256 of the three executables
tauri.engine.json                         the entries below
```

In `tauri.conf.json` (v2):

```json
{"bundle": {"externalBin": ["binaries/llama-server", "binaries/tinyasr-helper"],
            "resources": {"resources/engine/": "engine/"}}}
```

Tauri copies `externalBin` next to the app executable without the triple suffix (`Contents/MacOS/llama-server` on
macOS, beside the `.exe` on Windows) and the engine folder into the resources (`Contents/Resources/engine/` on macOS,
`<install dir>\engine\` on Windows). The app spawns `<resource dir>/engine/grounder-engine[.exe] serve --parent-pid
<pid>` (a plain `Command` with the resolved resource path; the onedir can't be an `externalBin`), reads the first
stdout line or the engine file, and connects. The engine finds the two binaries by itself: `--llama-server` /
`--tinyasr-helper`, then `$GROUNDER_VOICE_BIN_DIR`, then its own folder, then the app executable's folder up the
tree (`Contents/MacOS`), with or without the triple suffix, then PATH. `grounder-engine serve --check-bins` prints
what it resolved.

Builds: macOS arm64 here (`cd planner && uv run --extra speech --extra engine python packaging/build_engine.py`; needs
cargo and git; cmake comes from `uvx` when it isn't installed). Windows x64 in CI:
`.github/workflows/voice-engine.yml` (windows-latest) runs the engine tests, builds the sidecar (llama-server CPU,
AVX2 baseline), checks `serve --help` and `--check-bins` from the layout, and uploads the
`grounder-engine-x86_64-pc-windows-msvc` artifact (66 MB zipped). No signing, no release. On macOS the app's signing step must sign
the sidecar's binaries too (`_internal/*.dylib`, `*.so`).

Open items for the product: tiny-grounder is not in the bundle yet (the local target needs `uv`/`uvx` or a
`tiny-grounder` on PATH, or a future `tiny-grounder` sidecar next to the others, which the engine already looks for);
the Windows llama-server is CPU-only.

## Development

- `tools/voice_engine_check.py --target mac-vm|win-vm --say "<request>"`: a fake app client for one whole spoken
  session through the daemon on a VM (clip from `say -o`, nothing played, no mic; `--no-local` always). It checks
  hello → idle → listen → listening → partial → turn → plan → step → done → shutdown and prints timings.
- `planner/tests/test_engine.py`: the protocol, auth, setup and downloads, progress events, push to talk, settings,
  undo, stop, with fake models and a fake target (no mic, no model server, no computer driven).
- Never run `--target local` on a development Mac: it drives that Mac's desktop.

### Live checks (Jan 1, through the daemon, `tools/voice_engine_check.py`)

Clip audio from `say -o` into `serve --audio`, the VM as the target, the shared E4B on 8091 reused unless noted. Every
protocol check passed in each row below (engine file 0600, hello first, started, target connected, listening,
partial, turn, plan, steps, done, order, level events, clean shutdown with exit 0).

| target | engine | heard | outcome | turn → first step | turn → done |
|---|---|---|---|---|---|
| Windows VM | venv | "What's the weather in Lisbon?" | done-verified, answer `15°` | 1.0 s | 5.8 s |
| Windows VM | **packaged sidecar** from a Tauri-style `.app` layout, its own bundled llama-server (E4B) and tinyasr-helper | "Turn on clipboard history." | done-verified ("'Clipboard history' reads back checked") | 5.5 s | 7.6 s |
| Mac VM | venv | "Could you please open the calculator application for me?" | done-verified ("front window 'Calculator'") | 0.8 s | 0.8 s |

Earlier Mac attempts that afternoon ran the protocol through too but the requests ended `blocked` because of the VM's
state, not the daemon: Notes refused New Note (menu not found, button disabled, ⌘N unsupported), and Finder was
`unavailable` for "open my documents folder". The plain CLI (`grounder-voice --once`) failed the same way at the
same time. A 1-second clip ("Open the calculator.") passes but gets no `partial` (partials come about once per
second of speech).

Startup with every model verified and the shared server reused: 0.6–1.0 s to `idle` (the first start hashes the
GGUF once, ~5 s); with its own llama-server (packaged run): 12.8 s.

### `--target local` inside the VMs (Jan 1, `tools/voice_engine_vm_local.py`)

The real local target: our packaged sidecar copied into the VM and run there with `serve --target local`, so the
engine launches the VM's own tiny-grounder as an MCP subprocess (as any MCP client does, through `$TINY_GROUNDER`)
and drives the VM's desktop. The test drives it from the host as the app would, over an `ssh -L` forward to the
VM's loopback. It never runs on the host.

**Installed in the VM**, all under one scratch folder (`~/gv-test` on the Mac VM, `C:\tg-scratch\gv-test` on
Windows): the engine onedir, tinyasr-helper (plus llama-server and the E2B GGUF for the in-VM-model row), the
speech models (TinyASR en-ru-uk, Silero VAD, Smart Turn), the request clips and the engine's state and data folders.
Windows also gets one scheduled task and job folder per request (`tg-winbench-gv-test-*`), to run in the desktop
session. Everything is removed afterwards (checked: nothing left, no `GrounderVoice` folders, no processes). No
apps were installed.

Mac VM (macOS 26.6, 8 GB, 4 vCPUs, no Metal device), the mac arm64 build:

| model | request | outcome | turn → first step | turn → done | engine tree peak RSS | VM free (min) |
|---|---|---|---|---|---|---|
| E4B **on the host** (engine config `llm_url`, through `ssh -R`) | "Could you please open the calculator application for me?" | done-verified | 4.6 s | 4.7 s | 334 MB | 5.4 GB of 8 |
| same | "Please quit the calculator." | done-verified | 1.3 s | 3.2 s | 330 MB | 5.4 GB |
| **E2B in the VM** (bundled llama-server, CPU: `engine.toml` `[llama] gpu_layers = 0`) | "Could you please open the calculator application for me?" | done-verified | 19.2 s | 19.4 s | 3.5 GB | 3.7 GB |
| same | "Please quit the calculator." | done-verified | 9.2 s | 11.7 s | 3.9 GB | 3.7 GB |

Engine tree RSS breakdown with the remote model: engine 150–170 MB, tinyasr-helper 70–85 MB, tiny-grounder
(python) 60–65 MB, axdump 12–19 MB. E2B's llama-server adds 3.2–3.6 GB (ctx 32768, 3 slots, as in
voice-v6-e2b). No swap was used in any run. So **on an 8 GB Mac the local agent fits with the model remote (about
0.35 GB) or with E2B on the CPU (about 3.9 GB, leaving about 3.7 GB)**, but E2B on 4 CPU cores takes 10–20 s per
request. That is a VM limit (no GPU). On a real 8 GB Apple-silicon Mac, Metal would run it. Startup to `idle`:
5.7 s the first time and 1.3 s after that with the remote model; with E2B, 64 s the first time (hashing the
2.8 GB GGUF and loading on CPU) and 18 s after that.
