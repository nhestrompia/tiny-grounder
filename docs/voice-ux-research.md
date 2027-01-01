# Voice UX research: making grounder-voice feel natural

Date: 2026-12-31. Research only; no code was changed.

## Where we are today

From `docs/voice-v0.md`, `assistant/cli.py` and `speech/base.py`:

- **Turn start.** Press Enter, speak, press Enter again (`input("[Enter] to talk ")`). There is no other way to talk.
- **Endpointing.** The second Enter. No VAD decides when the user is done.
- **Stop.** A spoken stop must contain a stop word (`_STOP_HEADS = stop, cancel, halt, abort`) or a fixed phrase
  ("wait stop", "cancel that"). "No, the other one" or "wait" alone do nothing while the agent acts.
- **Feedback.** A printed `heard:` line, then one status line at the end. With `--say`, macOS `say` speaks one line
  ("Done. ..."). Nothing tells the user that the agent heard them, is thinking, or is acting.
- **Asks.** The agent can ask ("Did you mean Notifications?"), and `reply_to_ask` takes the answer. The user still
  needs Enter twice to answer.
- **Good pieces to keep.** Spoken corrections in `cleanup.py` ("open notepad, actually open file explorer"),
  conservative stop detection, cancellable speech output, honest `done-unverified`, and asks instead of guesses.

The gap is not accuracy. It is that every turn needs two keypresses, interrupting needs magic words, and the
agent is silent while it works.

## Comparison table

"Unverified" means I found no primary source; it comes from general knowledge or a single secondary report.

| Product | Turn start | Endpointing | Interruption | Feedback while acting | Risky actions | Runs locally |
|---|---|---|---|---|---|---|
| **OpenAI Skydive** (Dec 2026, ChatGPT Mac app) | Panel hotkey (Ctrl+Space), then always listening. The model "can automatically tell when you're talking to it" [1] | None needed: audio streams into the model, which starts acting before you finish [1][2] | Just talk: "give new instructions while Skydive works". Mouse move pauses or overrides it. Stop button, or Esc twice within 1 s [1][2] | Own cursor, on-screen overlay with pointers, drawings and notes; text replies "faster to iterate on than turn-by-turn voice" [2] | Pauses a few seconds and asks for review before sending messages or deleting files [1][2] | No (cloud GPT-6.1 Terra) |
| **Skyfall** (open source, Gemma 4 E2B, Mac) | User picks: always, after "Hey Skyfall", or hold ⌥Space. ⌃Space opens a text field [3] | Silero VAD v5, 300 ms of quiet ends the sentence. Plans from the text made at the pause, before the 300 ms. "Show me…" waits 700 ms more [3] | "stop" ends a request; "yes"/"no" answer an open question. WebRTC AEC3 removes the Mac's own sound. Through speakers only stop/yes/no count while it speaks; on headphones you can talk over it [3] | Menu-bar bar that unfolds when it hears you; a card shows each step, with Stop and Undo. Never takes focus [3] | Asks before acting in an app; irreversible actions always confirm; irreversible requests wait for the final transcript [3] | Yes (Parakeet v3 + Silero + Gemma E2B) |
| **Skydive-Neo** (research, arXiv) | Full duplex: always listening | Native audio model, no ASR cascade; argues cascades "wait until the user finishes speaking, drop stress and pause cues" [4] | Mid-task voice steering [4] | Not covered | Not covered | Open weights, but 27B-class; not laptop CPU |
| **ChatGPT Advanced Voice** | Tap to open, then hands-free | Server VAD or semantic VAD. API: `silence_duration_ms` default 500 ms; `semantic_vad` with `eagerness` low/medium/high [5] | Talk over it (`interrupt_response`) [5]. Users report it cuts them off and hears itself on Mac [6] | Voice only, with an animated orb (unverified) | n/a | No |
| **Gemini Live / Live API** | Tap or "Hey Google" (unverified for Live) | Automatic activity detection on the stream; or manual `activityStart`/`activityEnd` [7] | Interruption cancels and discards the ongoing generation [7]. "Proactive audio" lets the model ignore speech not meant for it and background chatter [8] | Voice; camera/screen share | n/a | No |
| **Project Mariner / Gemini Agent / Gemini in Chrome** | Typed task | n/a | Pause button; "Take over" hands control to the user [9] | Live view of the browser [9] | Asks before purchases, terms of service, account creation; hands over for passwords and payment [9][10] | No |
| **Claude voice mode** | Hands-free by default ("just start talking"); push-to-talk option for noisy places [11] | Responds to natural pauses [11] | "If Claude is going in the wrong direction, just start talking" [11] | Voice + transcript | n/a | No |
| **Microsoft Copilot Voice / Vision** | Opt-in "Hey Copilot" wake word, spotted on device with a 10 s RAM buffer; off by default; not when the screen is locked or other audio plays [12] | Cloud (unverified details) | Talk over it (unverified) | Vision "Highlights": "show me how" marks where to click in the shared window [13] | Guides, does not act (Highlights) [13] | Wake word only |
| **Apple Siri + App Intents** | "Siri"/"Hey Siri", side button, type to Siri (unverified details) | On device + server (unverified details) | Limited (unverified) | Screen-edge glow (unverified). On-screen awareness: apps annotate views with app entities [14]; works much better from Spotlight than from the Siri app, app support uneven [15] | Intent-level confirmations (unverified) | Partly |
| **Talon Voice** | Always listening; "wake up"/"go to sleep"; noises (pop, hiss) as triggers [16][17] | Command grammar, very short | Command words | Command HUD (unverified) | n/a | Yes |
| **macOS Voice Control** | Always listening; "wake up"/"go to sleep" [18] | Grammar-based | Command words | "Show numbers"/"show grid" overlays to target items [18] | n/a | Yes |
| **Wispr Flow** | Hold Fn to talk, release to insert; double-tap Fn or Fn+Space for hands-free [19] | Key release | n/a | Small "Flow Bar" | n/a | No (cloud ASR, unverified) |
| **Superwhisper** | Hotkey, modes switchable during dictation [20] | Key release / silence (unverified) | n/a | Small window | n/a | Optional local |
| **Rabbit r1 / Humane AI Pin** | Hardware push-to-talk button / touch to talk [21] | Button release | Press again | Screen / laser projection | Mixed reviews; slow [21][22] | No |
| **Pipecat** (framework) | App choice; VAD | Silero VAD + Smart Turn v3 model [23] | Interruption strategies, e.g. "only interrupt after 3 words"; mute strategies while the bot must finish [24] | App choice | App choice | Can be local |
| **LiveKit Agents** (framework) | App choice; VAD; LiveKit WakeWord [25] | Turn detector; with it, endpointing waits 0.3–2.5 s instead of 0.5–3.0 s [26] | "Adaptive" interruption tells real interruptions from backchannels ("uh-huh") and resumes playback after a false one [27] | App choice | App choice | v1-mini runs locally, ~310–340 MB RAM [26] |

## Patterns that make interaction feel natural

1. **No turn ceremony.** Every leader except the dictation tools avoids a keypress per turn. Skydive, Claude and
   ChatGPT listen continuously once a session is open. Skyfall offers always, wake phrase, or hold-key, and the
   user chooses. A hold-key stays as the fallback for noisy rooms (Claude says so explicitly [11]).
2. **A session, not a turn.** The hotkey or wake word opens a session. Inside it, follow-ups need no wake word.
   Skydive keeps listening for the whole session [2].
3. **Decide "is this for me?" instead of asking for a wake word each time.** Skydive does it in the model [1].
   Gemini's proactive audio ignores irrelevant speech [8]. Skyfall drops fillers and only acts on text that reads
   as a request, an answer or a stop [3]. Copilot refuses to wake while other audio plays [12].
4. **Two-stage endpointing.** A fast VAD finds silence. A small model or rule then asks "is the sentence done?".
   This lets short silences end complete turns and long pauses survive mid-sentence thinking [23][26].
   A plain 500 ms VAD cuts people off; that is the top ChatGPT voice complaint [6].
5. **Start work before the user finishes.** Skydive acts on the first step while you speak [1]. Skyfall reads the
   screen when speech starts and plans from the text at the pause, committing only if the final text matches [3].
6. **Interrupt by talking, not by vocabulary.** Skydive, Claude, ChatGPT and Gemini all treat new speech as the
   interruption. Command words are only for the hard stop. Physical input (mouse, Esc Esc) always wins [2].
7. **Pause first, then understand.** Interrupt handling is cheap if the agent pauses on any directed speech and
   then classifies it. LiveKit even resumes speech after a false interruption [27].
8. **Echo cancellation decides whether barge-in works.** Without it, the agent hears itself (ChatGPT on Mac [6]).
   Skyfall limits barge-in to stop/yes/no on speakers and allows full barge-in on headphones [3].
9. **Show, don't narrate.** Skydive uses an overlay and on-screen text because it is faster than voice [2].
   Skyfall uses a small non-focus-stealing card with each step, Stop and Undo [3]. Speech is for short results and
   questions.
10. **Immediate acknowledgement.** Humans leave gaps of about 0–200 ms between turns across languages [28].
    Studies of voice agents find that fillers and intermediate feedback improve perceived speed and trust, and that
    silent delays become hard to bear after about 4 s [29] (secondary summary; I did not read the full papers).
11. **Confirm only what cannot be undone.** Skydive pauses before send and delete [1]. Mariner and Gemini in Chrome
    confirm purchases, terms and account creation, and hand over for passwords and payment [9][10]. Skyfall
    confirms irreversible actions and offers Undo for the rest [3]. Confirming everything trains users to say yes.
12. **Clarify with choices.** Ask with the real options on screen. Our asks already do this; they need to be
    answerable without a keypress.

## Recommended UX for grounder-voice

### Turn start

- **Default: session mode.** One hotkey (suggest ⌃⌥Space on Mac, Ctrl+Win+Space on Windows) or the CLI start opens a
  listening session. Inside it the mic stays open. No key per turn.
- **Hold-to-talk stays** on the same key (hold = push-to-talk, tap = toggle session), as in Wispr Flow [19].
  It is the fallback for noise and for privacy.
- **Optional wake phrase** for idle mode ("Hey Grounder", name to choose). Off by default, like Copilot [12].
  After any reply, a **follow-up window** of ~8 s needs no wake phrase (Alexa-style follow-up mode; unverified
  as a source, it is a well-known pattern).
- **Addressee filter instead of a wake word inside a session.** An utterance counts only if, after `cleanup.py`,
  it is one of: a request (the step grammar or a URL intent parses it, or the E4B split returns steps), an answer
  to the open question, a correction, or a stop. Everything else (fillers, "hmm", talk to someone else) is shown
  greyed out in the HUD and ignored. This reuses our grammar; it is cheap and local.
- **Do not wake** while another app plays audio unless AEC is on (Copilot's rule [12]).

### Endpointing

- **Stage 1: Silero VAD** (MIT, ~2 MB, <1 ms per 30 ms chunk on one thread [30]). 20 ms frames. Keep 500 ms of
  pre-roll so the first word is not lost (Skyfall [3]).
- **Stage 2: Smart Turn v3.2** (BSD-2-Clause, 8 MB int8, ~8M params on a Whisper Tiny encoder, 23 languages, up to
  8 s of audio, ~7–12 ms CPU per call [23][31]). Run it when VAD sees 200 ms of silence.
  - Complete (p ≥ 0.5): end the turn now.
  - Incomplete: keep listening; end anyway at 1.5 s of silence (2.5 s if the user said "um" or the text ends in a
    dangling word like "and", "the", "to").
- **Stage 3: text guard**, already half there (`_DANGLING`). If the partial ends in a preposition or conjunction,
  wait. If an ask is open and the reply is a short answer ("yes", "the second one"), end at once.
- **Speculative start** (Skyfall [3]). At the 200 ms VAD pause, run cleanup and the step grammar on the partial.
  If it parses, start read-only work (screen read, `find`) and prefetch. Commit actions only after the final
  transcript matches. Irreversible steps always wait for the final transcript.
- Expected: speech end → turn committed ≈ 200–350 ms for complete sentences (VAD 200 ms + Smart Turn ~10 ms +
  ASR final). Skyfall measured a 398 ms median endpoint at a 300 ms threshold [3].

### Interruption ("no, the other one", "wait")

- **Any directed speech pauses the agent.** When VAD sees speech during an action, finish the current atomic step
  (never stop half-way through typing), then hold the next step. HUD shows "listening…". Target: pause within
  300 ms of speech onset.
- **Classify the utterance when it ends** (rules first, E4B grammar second):
  - *stop* ("stop", "never mind", "forget it", "that's enough"): cancel, say "Stopped." Keep `is_stop_intent`,
    widen its list.
  - *correction* ("no, the other one", "not that, Sounds", "actually Lisbon"): undo the last step if it can be
    undone, then re-plan with the correction. "The other one" resolves against the last ask's options or the
    other candidates of the last pick.
  - *hold* ("wait", "hang on", "one sec"): stay paused; resume on "ok go", "continue", or a new request.
    Auto-resume is off: a held agent waits up to 30 s, then asks "Should I carry on?".
  - *addition* ("and also mute it"): append steps after the current plan.
  - *not for me* (addressee filter fails): resume at once. The pause cost ~1 s.
- **Hard stops that always work:** Esc twice within 1 s (Skydive [2]), the HUD Stop button, and Ctrl-C in the CLI.
  On the real desktop (not the VM), any user mouse or key input pauses the agent.
- **While TTS speaks:** duck the voice by ~12 dB at speech onset, stop it if speech lasts > 300 ms or Smart Turn
  says it is a real turn. If the speech was a backchannel ("uh-huh", "ok") resume the sentence (LiveKit [27]).
  Without AEC (speakers, no voice processing) only stop/yes/no count while speaking, as Skyfall does [3].

### Feedback

Three channels. Each has a job.

- **Earcons** (short local sounds, ~0 MB):
  - *heard you*: soft tick at VAD onset of a directed utterance (< 100 ms);
  - *got it*: rising two-note at end of turn (< 300 ms after speech end);
  - *done*: short chime only for `done-verified`;
  - *need you*: a distinct tone before a question or confirmation;
  - *failed / stopped*: low tone.
  No looping "thinking" sound; it gets annoying (unverified opinion, common in voice UX guidance).
- **HUD** (a small always-on-top, non-focus-stealing panel, like Skyfall's card [3]; the CLI gets a one-line live
  status first). It shows the live transcript, then the plan as a checklist ("1 Open Notes ✓ 2 New note … 3 Type
  'buy milk'"), the current step, and Stop/Undo. Before a click, flash the target's box on screen (Copilot
  Highlights [13], Voice Control numbers [18]). Our receipts already give bounds.
- **Voice** (short, only when needed): the result of a question ("It's 14 degrees in Lisbon"), asks,
  confirmations, and failures in one sentence. For actions, the chime is enough; add speech only if the screen is
  not visible. If a task runs over 4 s, say one progress line ("Still on it, step 3 of 5"), never more than one
  every 5 s.

Latency budget (speech end →): earcon ≤ 300 ms; HUD shows the plan ≤ 500 ms; first action ≤ 1 s (rules path is
already 0.8 s on Mac); spoken answer starts ≤ 300 ms after the result is known.

### Confirmation for risky actions

- **Three tiers**, set per step type by `assistant/safety.py` and the skills:
  - *reversible* (open, navigate, toggle, type in a draft, new folder): act, no confirmation, offer Undo for ~5 s.
  - *consequential but recoverable* (send a message, move or rename many files, close unsaved work): stop, show the
    exact action ("Send to Ana: 'running late'"), say it in one short line, then a **3 s countdown** that any speech
    or Esc cancels. Silence lets it proceed. This matches Skydive's few-second pause [1][2]. Users can turn the
    countdown into "always ask".
  - *irreversible* (delete permanently, purchase, payment, account changes, sharing outside, typing a password):
    require an explicit yes from the **final** transcript ("yes", "do it", "go ahead", "send it"). No timeout
    approval. Passwords and payment are always handed to the user (Mariner [9]).
- Never accept a yes from a partial, and never accept a yes that arrived while TTS was playing without AEC.
- A confirmation remembers the decision for the session per action and target ("always send to Ana" is not saved
  across sessions by default).

### Error recovery and clarifying questions

- Keep "ask instead of guess". Make the question answerable by voice with no key: open the follow-up window.
- Ask with options, max three, from the screen ("I see Notifications and Sounds. Which one?"). Accept the label,
  an ordinal ("the second"), or "neither". Our `reply_to_ask` already learns aliases from the answer.
- For `done-unverified`, say what was not checked ("I typed it, but I couldn't confirm the note saved").
- For `blocked`, say why and offer one next step ("I can't find Wi-Fi here. Open Network settings instead?").
- After two failed tries on the same step, stop and hand over, don't loop.

### Follow-ups that keep context

- Keep a small **session context** for ~2 minutes after the last turn: last app and window, last object acted on
  (file, note, message draft, tab), last named person, last answer value, last ask options.
- Resolve "it / that / there / this one" to the last object, "him/her/them" to the last person, "the other one"
  to the other options. "Now send it to Ana" = target the draft just made + recipient Ana.
- Resolution runs in rules first (pronoun slots in the step grammar), E4B only to pick between named candidates,
  the same "model chooses, never plans freely" rule we use today.
- A request that names a new app or object starts fresh context. "Start over" clears it.

## Local components, licences, sizes, latency

Budget: ~200 MB extra RAM on top of ASR and the planner. onnxruntime is already loaded for Parakeet/TinyASR, so
small ONNX models share it.

| Job | Pick | Licence | Size | CPU cost | Notes |
|---|---|---|---|---|---|
| VAD | **Silero VAD v6** | MIT (GitHub + PyPI classifier checked) | ~2 MB | < 1 ms per 30 ms chunk [30] | v6 is more robust to noise than v5 (vendor numbers via a reviewer) [30] |
| End of turn | **Smart Turn v3.2** (CPU int8) | BSD-2-Clause | 8 MB | ~7–12 ms per call; 65 ms on a small cloud box [23][31] | Audio only, 23 languages, ≤ 8 s window |
| End of turn (not chosen) | LiveKit turn detector v1-mini | LiveKit Model License (custom) | ~310–340 MB RAM [26] | 50–160 ms (text detector) [26] | Over budget; licence needs a read |
| Wake word | **LiveKit WakeWord** | Apache-2.0 (code; model weights' licence unverified) | ~7 MB | 16.5 ms CPU per s of audio; 89% caught at 0.5 false alarms/h (vendor benchmark) [25] | Train a custom phrase in ~11 min on a GPU [25] |
| Wake word (alt) | openWakeWord | Code Apache-2.0; pre-trained models CC BY-NC-SA 4.0 [32] | small | 15–20 models on one Pi 3 core [32] | Non-commercial models; train our own phrase to avoid that |
| Wake word (avoid) | Picovoice Porcupine | Proprietary; custom words non-commercial on free plan; free tier reportedly ended 2026-06-30 (secondhand) [33] | small | very low | Key-based licence; not fully local in spirit |
| Echo cancel, Mac | **macOS voice processing** (`AVAudioEngine` `setVoiceProcessingEnabled`, VPIO) | System | 0 MB | system | Needs a short convergence time; enable on input and output; quirks with mismatched devices and channel counts [34] |
| Echo cancel, Windows | Communications-mode capture AEC (APO) | System | 0 MB | system | Driver dependent; may not work with USB/Bluetooth output [35] |
| Echo cancel, both (portable) | **WebRTC AEC3** via `livekit` Python `rtc.AudioProcessingModule` | Apache-2.0 | small (unverified) | low (unverified) | We play our own TTS, so we have the reference signal; 10 ms frames [36] |
| TTS, default | **System voices** (`say` / AVSpeechSynthesizer, Windows SAPI/OneCore) | System | 0 MB | fast start (unverified figure) | Render to a buffer and play it ourselves so AEC gets the reference and we can duck or stop it |
| TTS, better voice | Kokoro-82M ONNX int8 | Apache-2.0 | ~92 MB file [37] | RTF ~0.64 on one unspecified CPU (one benchmark) [38] | RAM and first-chunk CPU latency unverified; measure before adopting |
| TTS (not chosen) | Piper | rhasspy/piper MIT (archived); active fork piper1-gpl is GPL-3.0 | ~63 MB per voice [37] | fast (unverified) | GPL fork is a distribution problem |
| TTS (not chosen) | KittenTTS | Apache-2.0 | 25–80 MB | no streaming; ~10.5 s to first speech in Picovoice's test [39] | Too slow to start |
| Earcons | Small WAV files | ours | < 100 KB | 0 | Play through the same output path |

Total for the recommended set: Silero 2 MB + Smart Turn 8 MB + wake word 7 MB + AEC (system or a small WebRTC lib)
+ system TTS ≈ **20–40 MB RAM** (unverified until measured). Kokoro would add ~100–300 MB (unverified) and is
optional.

Expected latencies (to measure, using the timers that `voice.py` already has):

| Moment | Target | Basis |
|---|---|---|
| Speech onset → "heard you" tick | ≤ 100 ms | VAD frame 20–30 ms |
| Speech end → turn committed | 200–350 ms | VAD 200 ms + Smart Turn ~10 ms; Skyfall 398 ms median at 300 ms [3] |
| Speech end → "got it" sound + plan on HUD | ≤ 300 / ≤ 500 ms | rules path, no model call |
| Speech end → first action | ≤ 1 s | rules 0.8 s today (voice-v0.md) |
| User speech during action → agent paused | ≤ 300 ms after onset + current atomic step | VAD |
| User speech during TTS → TTS ducked / stopped | ≤ 150 / ≤ 400 ms | VAD + AEC |

## Phased plan, ordered by user-felt impact

Each phase keeps the benchmark configs on typed or WAV input, so the 82%/no-regression rule is untouched. Each phase
ends with WAV-clip tests through `voice.py` (no host GUI, VM only).

1. **Hands-free turns (biggest win: no more Enter).**
   Silero VAD + Smart Turn v3.2 + 500 ms pre-roll; session mode with tap/hold hotkey; addressee filter from the
   step grammar; earcons for heard / got it / done / need you / failed; a one-line live status in the terminal.
   Acceptance: 30 recorded requests with natural mid-sentence pauses, no early cut-offs, median speech end →
   commit ≤ 350 ms, zero turns started by background speech in a 10-minute TV-noise clip.
2. **Talk-to-interrupt (no command words).**
   Pause on directed speech; classify stop / correction / hold / addition / not-for-me; "the other one" against
   ask options and pick candidates; Esc Esc hard stop. Acceptance: clip set of "wait", "no, the other one",
   "actually Sounds", "never mind", plus chatter; correct class ≥ 95%, pause ≤ 300 ms after onset.
3. **Speak back with barge-in.**
   Replace the `say` subprocess with buffered system TTS we play ourselves; AEC (macOS VPIO, Windows comms AEC, or
   WebRTC AEC3); ducking; resume after backchannel; speakers vs headphones rule. Acceptance: agent never reacts to
   its own voice on laptop speakers; "stop" during a reply cuts it within 400 ms.
4. **Follow-ups and voice answers to asks.**
   Session context and pronoun slots; 8 s follow-up window; answer asks by label, ordinal or "neither".
   Acceptance: scripted pairs ("make a note that says buy milk" → "now add eggs to it"; "open Downloads" → "open
   the newest one") pass on the Mac and Windows VMs.
5. **HUD and on-screen highlights.**
   Small non-focus panel with transcript, plan checklist, current step, Stop and Undo; flash the target box before
   a click. Acceptance: panel never takes focus (check with the front-app receipt), never appears in the agent's own
   screen reads.
6. **Risk-tier confirmations.**
   Tag steps reversible / consequential / irreversible in `safety.py`; 3 s cancellable countdown for consequential;
   explicit final-transcript yes for irreversible; Undo window for reversible. Acceptance: a test matrix where no
   irreversible step runs without a final "yes", and no reversible step asks.
7. **Speculative start and idle wake word (polish).**
   Read the screen at speech onset, plan at the VAD pause, commit on the final transcript; optional custom wake
   phrase trained with LiveKit WakeWord. Acceptance: first action 200–300 ms earlier on rule-path requests; wake
   word ≤ 0.5 false alarms per hour on our own 1-hour noise recording.

Phases 3 and 5 can swap if the target users mostly look at the screen. Phase 6 must land before any build talks to a
real (non-VM) desktop with send or delete skills enabled.

## Open questions and unverified items

- Skydive's exact addressee detection is not public. Our rule-based filter is a guess at a local equivalent.
- Whether Skydive's pre-send pause auto-proceeds or waits for a click is unclear: sources say it "asks for your
  review and pauses for a few seconds" [2]. Our 3 s countdown is a design choice.
- Kokoro RAM and CPU first-chunk latency on our laptops: not measured.
- System TTS start latency on macOS and Windows: not measured.
- LiveKit WakeWord's pre-trained weights licence: not checked; we would train our own phrase anyway.
- Smart Turn on our ASR's 16 kHz stream with the TinyASR front end: not tested.
- macOS VPIO quirks (gain change, 5-channel input) need a device test [34].

## Sources

1. VentureBeat, "OpenAI unveils Skydive…" — https://venturebeat.com/orchestration/openai-unveils-skydive-a-persistent-audio-visual-agent-that-controls-your-entire-computer-by-voice-in-near-realtime
2. DataCamp, "What Is OpenAI Skydive?" — https://www.datacamp.com/blog/openai-skydive
3. Skyfall README (PycKamil/skyfall) — https://github.com/PycKamil/skyfall
4. Skydive-Neo, arXiv 2612.36607 — https://arxiv.org/html/2612.36607
5. OpenAI Realtime VAD guide — https://developers.openai.com/api/docs/guides/realtime-vad
6. OpenAI community: "Advanced Voice Mode keeps interrupting me" — https://community.openai.com/t/feature-request-advanced-voice-mode-keeps-interrupting-me/962909 ; "Voice Mode not working in Mac App - Cutting Off" — https://community.openai.com/t/voice-mode-not-working-in-mac-app-cutting-off/1245791 ; TechCrunch on fewer interruptions — https://techcrunch.com/2025/03/24/openai-says-its-ai-voice-assistant-is-now-better-to-chat-with
7. Gemini Live API overview — https://docs.cloud.google.com/vertex-ai/generative-ai/docs/live-api
8. Gemini Live API proactive audio — https://cloud.google.com/vertex-ai/generative-ai/docs/live-api/proactive-audio ; capabilities guide — https://ai.google.dev/gemini-api/docs/live-guide
9. How to use Project Mariner — https://support.google.com/labs/answer/16270604
10. Gemini in Chrome auto browse — https://support.google.com/chrome/answer/16821166 ; Gemini Agent — https://support.google.com/gemini/answer/16596215
11. Claude voice mode — https://support.claude.com/en/articles/11101966-use-voice-mode
12. Microsoft, Copilot wake word — https://support.microsoft.com/en-us/microsoft-copilot/copilot-wake-word-hey-copilot
13. Windows blog, Copilot Vision with Highlights — https://blogs.windows.com/windowsexperience/2025/06/12/copilot-vision-on-windows-with-highlights-now-available-in-us/
14. Apple, Apple Intelligence and Siri in App Intents — https://developer.apple.com/documentation/appintents/apple-intelligence-and-siri-ai.md ; WWDC26 session 343 — https://developer.apple.com/videos/play/wwdc2026/343/
15. MacStories macOS 27 review — https://www.macstories.net/stories/macos-27-the-macstories-review/6/
16. Talon docs — https://talonvoice.com/docs/ ; Talon 1.0 changelog — https://talonvoice.com/dl/latest/changelog.html
17. Talon wiki basic usage — https://talon.wiki/Basic%20Usage/basic_usage
18. Apple, Voice Control commands — https://support.apple.com/guide/mac-help/use-voice-control-commands-mh40719/26/mac ; number and grid overlays — https://support.apple.com/en-asia/guide/mac-help/mchl26854b08/12.0/mac
19. Wispr Flow, hands-free — https://docs.wisprflow.ai/articles/6391241694-Use-Flow-hands-free
20. Superwhisper settings and shortcuts — https://superwhisper.com/docs/get-started/settings-shortcuts.md
21. Engadget, Rabbit r1 review — https://www.engadget.com/rabbit-r1-review-a-199-ai-toy-that-fails-at-almost-everything-161043050.html ; Tom's Guide first day — https://www.tomsguide.com/ai/i-just-spent-my-first-day-with-the-rabbit-r1-heres-the-pros-and-cons
22. TechCrunch, r1 vs AI Pin — https://techcrunch.com/2024/04/26/techcrunch-minute-rabbits-r1-vs-humanes-ai-pin-which-had-the-best-launch
23. Smart Turn README — https://github.com/pipecat-ai/smart-turn ; model card — https://huggingface.co/pipecat-ai/smart-turn-v3
24. Pipecat interruption strategies — https://docs.pipecat.ai/server/utilities/interruption-strategies ; user turn strategies — https://docs.pipecat.ai/server/utilities/turn-management/user-turn-strategies
25. LiveKit WakeWord — https://github.com/livekit/livekit-wakeword
26. LiveKit turn detector docs — https://docs.livekit.io/agents/logic/turns/turn-detector.md ; model licence — https://huggingface.co/livekit/turn-detector/blob/main/LICENSE
27. LiveKit adaptive interruption handling — https://docs.livekit.io/agents/logic/turns/adaptive-interruption-handling/
28. Stivers et al. 2009, PNAS — https://pubmed.ncbi.nlm.nih.gov/19553212/
29. Latency and filler studies (search summaries, not read in full): https://www.eecs.ucf.edu/isuelab/publications/pubs/maslychmCUI25.pdf ; https://trid.trb.org/View/2754236 ; https://arxiv.org/pdf/2611.19118
30. Silero VAD — https://github.com/snakers4/silero-vad ; PyPI — https://pypi.org/project/silero-vad/ ; review — https://www.cekura.ai/blogs/what-is-silero-vad
31. Daily, Smart Turn v3 — https://www.daily.co/blog/announcing-smart-turn-v3-with-cpu-inference-in-just-12ms/ ; v3.1 — https://www.daily.co/blog/improved-accuracy-in-smart-turn-v3-1/
32. openWakeWord models card — https://huggingface.co/davidscripka/openwakeword ; repo — https://github.com/dscripka/openWakeWord
33. Porcupine repo — https://github.com/Picovoice/porcupine ; Home Assistant thread on free tier end — https://community.home-assistant.io/t/fyi-picovoice-confirmed-free-tier-accesskeys-will-stop-working-after-june-30-2026/1012744
34. WWDC19 session 510 (voice processing) — https://developer.apple.com/videos/play/wwdc2019/510/ ; forum threads — https://developer.apple.com/forums/thread/733733 , https://developer.apple.com/forums/thread/771530 , https://developer.apple.com/forums/thread/810129
35. Microsoft, audio signal processing modes — https://learn.microsoft.com/windows-hardware/drivers/audio/audio-signal-processing-modes ; IAcousticEchoCancellationControl — https://learn.microsoft.com/en-us/windows/win32/api/audioclient/nn-audioclient-iacousticechocancellationcontrol
36. LiveKit Python `rtc.apm` — https://docs.livekit.io/reference/python/livekit/rtc/apm.html
37. Local TTS guide (sizes, licences) — https://localaimaster.com/blog/best-tts-without-gpu ; Kokoro — https://github.com/hexgrad/kokoro ; Piper GPL fork — https://github.com/OHF-Voice/piper1-gpl
38. Kokoro vs Supertonic CPU benchmark — https://raw.githubusercontent.com/gauravvij/kokoro-tts-vs-supertonic-3-tts/main/results/benchmark_report.md
39. Picovoice on-device TTS benchmark — https://picovoice.ai/blog/on-device-tts/ ; KittenTTS — https://github.com/KittenML/KittenTTS
