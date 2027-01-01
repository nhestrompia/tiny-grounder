# Try Grounder Voice on your Mac (developer build)

This is the real app: the menu-bar icon, the island that grows out of the MacBook notch, the shortcut, Settings and
First-run.
The engine (speech, the planner model, tiny-grounder) is bundled inside it and runs locally.

**The developer build drives the Windows VM, not this Mac.** You talk to your Mac and watch the agent act in the
Windows VM's window in UTM. It can only drive this Mac after you pick **This computer** in Settings and confirm a
warning (see "Let it drive this Mac" below). The Mac VM is kept for benchmark runs.

## What you need

- An Apple-silicon Mac with about 6 GB of free memory (the planner model, Gemma 4 E4B, takes about 5 GB).
- The Windows VM running in UTM (it answers on `192.168.64.2`) and not in use by a benchmark run. The app takes the
  same VM lock as the benches (`/tmp/tg-winvm.lock`).
- The engine checkout (branch `t3/voice-engine`, with its root `.venv`). The app uses it only to reach the VM:
  `/Users/nhestrompia/.t3/worktrees/tiny-grounder/t3-07c1c04d-fc1c8db3fdd3e22d`.
- The models, which are already in your Hugging Face cache. The engine finds them there; otherwise the first start
  downloads about 5 GB into `~/Library/Application Support/GrounderVoice/models/`.

## Install

```sh
DMG="/Users/nhestrompia/.t3/worktrees/tiny-grounder/t3-22de1c4c-727834da33186702/app/src-tauri/target/aarch64-apple-darwin/release/bundle/dmg/Grounder-Voice_0.1.0_aarch64_dev-win-vm.dmg"
hdiutil attach -nobrowse -quiet "$DMG"
ditto "/Volumes/Grounder Voice/Grounder Voice.app" "/Applications/Grounder Voice.app"
hdiutil detach -quiet "/Volumes/Grounder Voice"
```

Or open the DMG and drag the app to Applications.

The build is unsigned: it's ad-hoc signed and built on this Mac. It carries no quarantine flag, so it opens without
a Gatekeeper prompt. If you copy it to another Mac, run `xattr -dr com.apple.quarantine "/Applications/Grounder Voice.app"`
there first.

The developer config is already written at `~/Library/Application Support/GrounderVoice/app-dev.json`. It holds the
VM target, the checkout path and the VM's ssh settings (paths only, no keys). To write it again:

```sh
/Users/nhestrompia/.t3/worktrees/tiny-grounder/t3-22de1c4c-727834da33186702/app/scripts/dev-config.sh \
  /Users/nhestrompia/.t3/worktrees/tiny-grounder/t3-07c1c04d-fc1c8db3fdd3e22d win-vm
```

Before the first start, you can check how the app will start the engine. This opens no window:

```sh
"/Applications/Grounder Voice.app/Contents/MacOS/grounder-voice-app" --print-engine-command
# expect: "developer_build": true, serve_args ... "--target", "win-vm", "--no-local"
```

## Start it

```sh
open -a "Grounder Voice"
```

- The **menu-bar icon** (a small pill with a dot) appears. The app has no Dock icon.
- The **island** is invisible at rest. On a MacBook with a notch it is a black shape exactly the size of the
  notch. On a screen without a notch it hides until you use it, then hangs from the top centre of the menu bar.
  The engine takes 5–15 s to start the first time: it checks the model, starts the model server and connects to
  the VM. If you press the shortcut before it is ready, the island says so.
- **First-run** opens, one step per screen:
  1. **Allow access.** **Microphone** is the one permission you need; macOS asks the first time you listen.
     **Accessibility** and **Screen Recording** are only needed for "This computer". On the VM target, skip them.
  2. **Getting the models.** One progress bar, with a row per model. It reads "Models ready" once they are on
     this Mac.
  3. **Try it.** Shows your shortcut. Press it and say something; the window shows "Heard: …".
  Click **Done**. **Later** brings First-run back at the next start.

## Use it

| Do | What happens |
|---|---|
| Press **⌥Space** | Listening starts at once. The black widens beside the notch: a small waveform on the left, an orange dot (mic on) on the right. Press again to stop. |
| Say a request, in your own words | The shape drops into a small black card: your words, then the current step ("· on the Windows VM") and a thin progress line. A square Stop button sits on the right. |
| **Esc Esc** (twice within 1 s) | Stops the running request. |
| Click a pill on the island | Answers a question (e.g. "Which folder?"). |
| While it acts, say "stop", "wait", "actually …" or "and also …" | Interrupts or changes the running request. |

- The result shows as one line for about 3 s (a green dot means verified), then the island draws back into the
  notch. Errors show a red dot with Retry and Dismiss.
- Prefer push to talk? Settings → When pressed → **Hold to talk**. Then hold ⌥Space while you talk and let go.
- The island never takes focus from the app you are in, and clicks pass through it except on the black shape.
- Watch the Windows VM's UTM window to see the actions.

**Spoken replies are off** in this build: answers show as text in the island. Without headphones, the microphone
would hear the reply; echo cancellation is being built (`t3/voice-aec`). You can turn them on in Settings → Spoken
replies if you wear headphones.

### What to try (Windows VM)

- "Open Notepad." (checked end to end through this build: done and verified in about 4 s)
- "What's the weather in Lisbon?" (the answer shows big in the island)
- "Turn on clipboard history." Then "turn it off again."
- "Open the calculator." Then, while it opens, say "actually, open Notepad".
- "Open Settings and turn on dark mode." Then press Esc Esc halfway through.
- Something vague, like "open my notes", to get a question with options.
- Settings (menu-bar icon → Settings…), a small window:
  - **Shortcut:** click the keys, then press a new combination. System shortcuts (⌘Space, ⌃Space, screenshots,
    …) are refused with the reason. **Reset** goes back to ⌥Space.
  - **When pressed:** Toggle or Hold to talk.
  - **Microphone**, **Spoken replies**, **Start at login**.
  - **Advanced** (collapsed): which computer the agent controls.

## Let it drive this Mac (only if you mean it)

Settings → **Advanced** → Controls → **This computer**. Nothing switches yet. A warning box explains that the agent will
open apps, click and type on this Mac. Click **Use this computer** to confirm, or **Cancel**.

Confirming restarts the engine without `--no-local`, so it can drive this Mac. You then also need:
- System Settings → Privacy & Security → **Accessibility** and **Screen Recording** → turn on Grounder Voice
  (First-run has buttons that open both panes). Restart the app after changing them.
- `uv` installed (`~/.local/bin/uvx`). The engine runs `uvx tiny-grounder@0.2.0` as its local tiny-grounder.

To go back: pick **Windows VM (developer)** in the same menu. From the next start the engine again refuses this Mac
until you confirm.

## Stop it

- Stop a request: **Esc Esc**.
- Quit: menu-bar icon → **Quit Grounder Voice**. This stops the engine, the model server and the VM connection.
- From a terminal:

```sh
osascript -e 'quit app "Grounder Voice"'
# if it hangs:
pkill -f "Grounder Voice.app/Contents/MacOS/grounder-voice-app"
pgrep -fl "grounder-engine|llama-server|tinyasr-helper"   # should print nothing a few seconds later
```

The engine also exits by itself when the app is gone (`--parent-pid`).

## Logs

| What | Where |
|---|---|
| Engine: startup, model server, VM connection, requests | `~/Library/Application Support/GrounderVoice/logs/engine.log` |
| Request traces and learned recipes | `~/Library/Application Support/GrounderVoice/session/` |
| Engine settings (target, mic, voice replies) | `~/Library/Application Support/GrounderVoice/preferences.json` |
| App settings (shortcut, toggle or hold, the "This computer" confirmation) | `~/Library/Application Support/dev.tinygrounder.voice/app-settings.json` |
| App messages (hotkey, panel, engine start) | run it from a terminal: `"/Applications/Grounder Voice.app/Contents/MacOS/grounder-voice-app"` |

```sh
tail -f ~/Library/Application\ Support/GrounderVoice/logs/engine.log
```

## If something is off

- **The island says the engine isn't running, or shows an error.** Look at the end of `engine.log`. After 3 crashes
  the app stops restarting the engine; quit and start the app again.
- **"Computer connection" fails, or the request hangs at the start.** Check that the Windows VM is running and that
  no benchmark holds it (`cat /tmp/tg-winvm.lock`).
- **Nothing happens when you talk.** Check System Settings → Privacy & Security → Microphone → Grounder Voice, and
  the input device in Settings → Microphone.
- **The hotkey does nothing.** Another app may own ⌥Space (Raycast, Alfred, Spotlight settings). Set another one in
  Settings → Shortcut.
- **Test the UI without the engine:** `open -a "Grounder Voice" --args --mock-engine` replays a recorded session.

## Uninstall

```sh
osascript -e 'quit app "Grounder Voice"'
rm -rf "/Applications/Grounder Voice.app"
rm -rf ~/Library/Application\ Support/GrounderVoice          # engine state, logs, traces, app-dev.json
rm -rf ~/Library/Application\ Support/dev.tinygrounder.voice \
       ~/Library/Caches/dev.tinygrounder.voice \
       ~/Library/WebKit/dev.tinygrounder.voice \
       ~/Library/LaunchAgents/"Grounder Voice.plist"          # the last one only exists if "Start at login" was on
tccutil reset Microphone dev.tinygrounder.voice
tccutil reset Accessibility dev.tinygrounder.voice
tccutil reset ScreenCapture dev.tinygrounder.voice
```

The models stay in the Hugging Face cache (`~/.cache/huggingface/hub/`) and in `~/.cache/grounder-voice/`, where
the benches and the CLI use them too. The menu-bar list in System Settings → Menu Bar may keep a Grounder Voice
entry until the next login.

## Rebuild

```sh
cd /Users/nhestrompia/.t3/worktrees/tiny-grounder/t3-22de1c4c-727834da33186702/app
scripts/fetch-engine.sh /Users/nhestrompia/.t3/worktrees/tiny-grounder/t3-07c1c04d-fc1c8db3fdd3e22d/planner/dist/tauri
GROUNDER_VOICE_DEV_TARGET=win-vm scripts/build-macos-dev.sh
```

`GROUNDER_VOICE_DEV_TARGET` is baked into the binary: such a build never drives this Mac without the confirmation,
even if `app-dev.json` is missing. Without it you get a normal build, which drives this computer by default.
