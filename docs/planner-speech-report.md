# Planner speech groundwork (Step 3)

25 December 2026 · Branch `t3/planner-speech` · Measured on 150 synthesized clips of 50 commands

This covers the speech layer for Step 3 of the [implementation plan](skydive-implementation-plan.md): platform-neutral interfaces, a stop path that does not depend on planner generation, three recognizers with live streaming partials, a 50-command test set and a scorer. The voice-driven first demo, spoken-task completion compared with typed runs, and live push-to-talk on real hardware are still to do.

**Synthesized audio flatters accuracy.** Every clip is macOS `say` output: clean, evenly paced and perfectly articulated. One clip in three has white noise added at 20 dB SNR. Expect real recordings to score worse, and the ranking could change. The harness takes a folder of real recordings with the same manifest format, and the numbers below should be rerun on those before a final choice.

## Follow-up, 25 December 2026: names, live latency and false stops

Branch `t3/speech-tuning` · Same 150 clips · Apple in the macOS test VM, interleaved with another agent's GUI benchmark: every Apple run waited until that benchmark had stopped and the VM was idle. The host load average is recorded with each run, and was 5–20 (other sessions' work).

| Part | Before | After |
|---|---|---|
| 1. Apple critical words, live path | 93.3% (no context) | **95.0%** with contextual strings |
| 2. Critical words after name resolution | Apple 93.3%, Parakeet 97.2% | Apple **95.4%** (with context), Parakeet **98.2%**; 0 wrong resolutions, 0 on 381 planted near-miss decoys per run; p95 ≤ 20 ms warm for 500 candidates |
| 3. Apple live path: final latency p50 / helper peak memory | 0.14 s / 88 MiB | **0.04–0.06 s**, same as batch (the old gap did not reproduce, even with the old binary) / **20 MiB** (a per-utterance leak, fixed) |
| 4. False stops (Apple / Parakeet) | 3 / 2 | 3 / **0** with the default (immediate) stop; 0 / 0 with an opt-in 300 ms hold that breaks the 100 ms target |

### 1. Contextual vocabulary

- **API:** `SpeechInput.ptt_start(..., context=[...])` and `transcribe_file(..., context=[...])` take an optional list of names per utterance.
  - **Apple:** the names go to SpeechAnalyzer as `AnalysisContext.contextualStrings[.general]`. In the live helper this is a `C` frame sent before `B`, and it applies to that utterance only. In the batch helper it is `--context` (all files) or `--context-map FILE.json` (per file). The `SFSpeechRecognizer` fallback gets `contextualStrings` too.
  - **Parakeet: not supported by the runtime.** onnx-asr 0.13 decodes TDT greedily, with no hotword, boosting or beam-search option, so `context` is accepted and ignored (`supports_context = False`). The two ways to add it are sherpa-onnx's hotword beam search (rejected earlier for memory) or a token-trie boost inside the greedy loop. On this set it would not matter: name resolution (part 2) already repairs every Parakeet name error.
- **Context provider:** `grounder_planner.speech.context.ContextProvider` collects the visible entries of the given folders (newest first, no dotfiles) and the running foreground apps, from `lsappinfo list` on macOS and `tasklist` on Windows. Neither prompts for permissions. It caps the list at 100 strings and removes invisible marks and duplicates. Tests use `ContextProvider.fixed([...])`.
- **Context set for the benchmark** (`speech/context.json`): each utterance gets its command's relevant names plus the same 24 distractors, 24–26 strings in all. The distractors include near misses on purpose: "quarterly report draft.docx", "budget 2026 draft.xlsx", "invoice 4417.pdf", "meeting notes November.txt", Pages and Keynote. Only names that would already exist are listed. Names the user is creating (c03, c24, c26, c28) get distractors only, since a folder listing cannot know them.

**Apple, same helper build, live path, 150 clips:**

| | Without context | With context | Batch path, with context |
|---|---|---|---|
| Critical words | 93.3% (263/282) | **95.0%** (268/282) | 95.0% (268/282) |
| All critical words right | 88.7% | 92.0% | — |
| WER | 6.4% | 6.7% | — |
| Filenames (21 clips) | 75% | 83% | — |
| Final latency p50 / p95 | 0.053 / 0.167 s | 0.042 / 0.255 s | 0.070 / 0.431 s |
| Host load at start | 12.0 | 5.5 | 8.4 |

- **What context fixed:** all three "quarterly report final.docx" clips (previously "final dot docs", "final doc docs", "final dodo"), "Open TextEdit" (previously "Open text"), and "the cancelled invoice" twice (previously "cancel invoice").
- **What context costs:**
  - **Inserted words.** In 4 clips Apple wrote out the whole file name although the speaker did not say all of it: "hosting invoice copy.pdf" twice, and "Find the cancelled invoice 3021.pdf" twice, a number nobody said. Each points to the right real file, but the planner must treat a transcript name as a reference to a candidate, never as text to type. That is why WER rose slightly while critical words rose.
  - **Setup time.** Calling `setContext` on the already-prepared analyzer at `B` took 0.17 s p50 and 0.46 s p95 inside the helper. Audio buffers meanwhile, so nothing is lost, but the first partial and the stop path start that much later. See part 3 for setting the context while preparing instead.
- **Not fixed by context:** "Surely didn't find that" (Show it in Finder) and "Attaching is 4471.PDF via email". Context helps only when the acoustic guess is already close.

### 2. Post-recognition resolution

*Revised after review of PR #36: every word must now line up, new names are never resolved, and the resolver is about 100× faster. The tables below are the revised resolver's.*

`grounder_planner.speech.resolve.resolve_entities(transcript, candidates, *, exclude_spans=None, protect_new_names=True)` finds spans that are close to a candidate name and returns a `Resolution` with `text` (resolved spans replaced by the real name), a `matches` list and the `excluded` spans. Each match is `exact`, `resolved` or `ambiguous`. When two candidates are within the margin of each other on the same words, it returns `ambiguous` with both alternatives and changes nothing. `Resolution.needs_question` tells the planner to ask.

- **Every word must line up.** A span is scored only when each word of the candidate pairs, in order, with a word of the span, and no span word is left over. A pair is the same word, the same phonetic key, or a per-word spelling similarity of at least 0.6. A name's "dot" may go unspoken, spelled letters ("P D F") may collapse first, and one word may stand for two ("keynote" / "key note") when the joined spelling is at least 0.8 similar. **Why:** the first version scored whole spans, so one wrong word in a long name still cleared the threshold. The reviewer's repro, "rename the november hosting invoice dot pdf to november hosting expenses and open it in text edit", rewrote the new name "november hosting expenses" to the existing "november meeting expenses.docx". "hosting" and "meeting" are separate words that do not pair, so this can no longer happen even without the next rule.
- **New names are never resolved.** The text after "rename … to", "rename it", "save (it) as", "call it" and "name it", up to "and", "then", "but" or a clause break, names something that does not exist yet. It is left as spoken and reported in `Resolution.excluded`. `new_name_spans(text)` returns those spans, and callers can add their own with `exclude_spans=[(start, end), ...]`. `protect_new_names=False` turns the rule off (used below to test alignment alone).
- **Similarity, once aligned:** 0.7 × spelling similarity (edit distance over the normalised name, so "dot docs" compares with ".docx") plus 0.3 × sound similarity (a small phonetic key under which "price"/"prize" and "docs"/"docx" collide). It tries spans of the candidate's word count −1 to +3, and also each file name without its extension.
- **Thresholds, fixed before scoring:** 0.85 for names of 10+ characters, 0.92 for shorter ones, so "page" is not Pages and "note" is not Notes. The margin over any rival is 0.05.
- **Numbers, months and weekdays never fuzz.** A span and a candidate must contain the same ones. So "budget 2027 draft" never becomes the existing "budget 2026 draft.xlsx", and "invoice 4470" is left alone. **The month and weekday rule was added after the first pass**: that pass turned the new name "meeting notes December.txt" into the existing "meeting notes November.txt". Nothing else in the first version was changed after seeing the data. The review fixes came from the reviewer's repro and the word-swap rule, not from the scores.
- **Exact matches are not rewritten** when only the case differs ("notes" stays "notes", not the Notes app), or when they match a file name without its extension ("hosting invoice copy" stays as said).
- **`repair_extensions(text)`** joins a split extension into a known one ("draft.XLS X" → "draft.xlsx", "dot P D F" → ".pdf"). It never changes letters, so "docs" stays "docs" unless a real file name resolves it.

**Critical words before and after, with candidates = the clip's context set plus planted decoys:**

| Run | Before | + extensions | + names | Words fixed | Resolutions | Wrong | Ambiguous | Resolved to a decoy (of 381) |
|---|---|---|---|---|---|---|---|---|
| Apple live, no context | 263/282 (93.3%) | 264 | 266 (94.3%) | 3 | 2 | **0** | 0 | **0** |
| Apple live, with context | 268/282 (95.0%) | 269 | 269 (95.4%) | 1 | 0 | **0** | 0 | **0** |
| Apple batch, with context | 268/282 (95.0%) | 269 | 269 (95.4%) | 1 | 0 | **0** | 0 | **0** |
| Parakeet int8 (PR #33 run) | 274/282 (97.2%) | 274 | 277 (98.2%) | 3 | 3 | **0** | 0 | **0** |
| Whisper turbo (PR #33 run) | 276/282 (97.9%) | 276 | 279 (98.9%) | 3 | 3 | **0** | 0 | **0** |

- **One fix given up on purpose:** without context, Apple's "quarterly report final dodo" is no longer resolved (94.7% → 94.3%). "dodo" does not pair with "docx", and a rule loose enough to allow it would also pair whole different words.
- **Planted decoys (`bench.py resolve --decoys`).** Each clip's candidates gain near misses of its relevant names that differ in exactly one whole word, picked as the most similar word from a fixed pool that is still not a close pair ("hosting" → "meeting", "report" → "receipt", "final" → "terminal", "notes" → "minutes"), one decoy per word of each name. That is 381 decoys over 150 clips, and every resolution to one is wrong. The first version (3a998e5) resolved to a decoy 5, 5, 2 and 6 times (Apple without context, Apple with context, Parakeet, Whisper), for example "Rename it November hosting expenses.PDF" → "november meeting expenses.pdf" and "Save it as meeting notes December.txt" → "meeting minutes december". The revised resolver resolves to none, and still none with `--no-protect-new-names`, so alignment alone holds.
- **Share of the remaining error fixed:** without context, resolution fixes 3 of Apple's 19 missed critical words (16%) and 3 of Parakeet's 8 (38%). With context it fixes 1 of Apple's 14 (7%), because context already fixed the same names.
- **What is left is mostly not names:** "posting invoice", "Set the size", "Attached", "Has that into numbers", "display" for "Displays", "Call BV order number". No candidate list can repair those.
- **Unit tests** (`tests/speech/test_resolve.py`):
  - The near misses from this set.
  - Cases that must not resolve: new names with different numbers or months, "page" vs Pages, "note" vs Notes.
  - The reviewer's repro.
  - Whole-word swaps, with and without new-name protection: "budget review" vs "budget report", "team photo" vs "team notes", Pages vs Notes, and "hosting" vs "meeting expenses".
  - New-name spans: they are left untouched, and explicit `exclude_spans` are honoured.
  - The alignment rules.
  - An ambiguous pair ("meeting nodes" vs "notes"/"modes") that must ask, and a clear winner over a sibling ("finale" → "final", not "draft").
- **The ambiguous path was never triggered on the benchmark.** The distractors' near misses all differ in a number or month, and the decoys in a whole word, so none come within the margin. Its behaviour is covered only by the unit tests.

**Speed.** The first version took 156 ms at 50 candidates, 566 ms at 200 and 1351 ms at 504 (reviewer's numbers). The revised one:
- normalises each span once per call;
- skips a candidate unless its distinctive words were heard, as is or by sound key;
- tries a span only where its first word can pair with the name's first word, and only within a length window;
- gives up on an edit distance once it exceeds the allowance;
- caches per-word results across calls.

Timings use a 20-word transcript ("rename the november hosting invoice dot pdf to hosting expenses then open quarterly report finale dot docs in text edit"), 60 calls per cell, with the host's load average at 13–15. *Cold* clears every cache before each call. *Warm* reuses the per-word caches, as the planner does when it resolves against the same folder listing again.

| Candidates | Folder | Cold p50 / p95 | Warm p50 / p95 |
|---|---|---|---|
| 50 | names sharing words (`report final`, `budget draft` …) | 3.0 / 4.3 ms | 0.8 / 1.3 ms |
| 200 | names sharing words | 7.5 / 16.2 ms | 1.6 / 2.4 ms |
| 500 | names sharing words | 9.6–14.0 / 17.5–31.8 ms | 3.5–6.5 / 4.9–11.6 ms |
| 50 | 1248 distinct made-up words | 1.3 / 2.9 ms | 0.2 / 0.8 ms |
| 200 | 1248 distinct made-up words | 2.7 / 6.8 ms | 0.4 / 0.6 ms |
| 500 | 1248 distinct made-up words | 9.4–11.7 / 16.8–19.9 ms | 1.1–1.6 / 1.7–4.1 ms |

Ranges are three runs. **The 20 ms p95 target for 500 candidates is met warm in every run, and cold for distinct names. Cold with 500 names that all share words is 18–32 ms p95**: the p50 stays at 10–14 ms, and the tail moves with host load. `test_resolve_is_fast_with_500_candidates` guards against regressions in CI, with a bound of 100 ms on the median.

### 3. Apple live-path latency and memory

**The 0.1 s gap is gone, and it was not the prewarm.** I ran each variant on the first 50 clips (one clip in three noisy), interleaved, on a VM freshly rebooted since the PR #33 runs. Times are host-clock seconds from push-to-talk release to the final, warm clips only. "Helper finalize" is the helper's own time from `E` to the final.

| Apple path (50 clips) | Final p50 / p95 | Helper finalize p50 | First partial p50 | Stop delay p50 | Helper peak RSS | Host load at start |
|---|---|---|---|---|---|---|
| Live, prepare after final (default), run 1 | 0.050 / 0.110 s | 0.048 s | 1.13 s | 0.08 s | 19.3 MiB | 19.2 |
| Live, prepare after final, run 2 | 0.043 / 0.070 s | 0.042 s | 1.13 s | 0.07 s | 19.2 MiB | 12.9 |
| Live, prepare at begin, run 1 | 0.049 / 0.131 s | 0.046 s | 1.13 s | 0.07 s | 19.4 MiB | 9.8 |
| Live, prepare at begin, run 2 | 0.063 / 0.175 s | 0.061 s | 1.14 s | 0.13 s | 19.4 MiB | 11.4 |
| Live, after final + `modelRetention: .processLifetime` | 0.045 / 0.091 s | 0.043 s | 1.12 s | 0.06 s | 19.4 MiB | 14.9 |
| Live, at begin + `.processLifetime` | 0.045 / 0.095 s | 0.044 s | 1.13 s | 0.07 s | 19.4 MiB | 18.2 |
| Live, **PR #33 helper binary**, run 1 | 0.053 / 0.148 s | — | 1.13 s | 0.10 s | 39.4 MiB | 12.2 |
| Live, PR #33 helper binary, run 2 | 0.057 / 0.080 s | — | 1.14 s | 0.09 s | 39.3 MiB | 6.3 |
| Batch (`transcribe --realtime`) | 0.050 / 0.185 s | — | 1.13 s | 0.12 s | 20.1 MiB | 20.0 |

On all 150 clips: live without context 0.053 / 0.167 s (this branch's helper), and the PR #33 helper 0.065 / 0.131 s, against 0.143 / 0.371 s in the PR #33 report.

- **The hypothesis does not hold.** Preparing at `B` instead of after the previous final, and keeping the model for the process lifetime, both land within the run-to-run spread of the default (0.043–0.063 s p50). Preparing at `B` cost 0.06–0.13 s inside the helper, hidden behind buffered audio.
- **The PR #33 helper binary is also fast now.** Under the same Python client it measured 0.053–0.065 s p50 on this VM boot, against 0.14 s when PR #33 was measured. That run was already 0.14 s over its first 25 clips, so it was not a slowdown building up over the session. The 0.1 s gap was a property of the VM's state that night (it has been rebooted since), not of the live code path. I cannot reproduce it, so I cannot name it more precisely. The live and batch paths now give the same final latency (0.04–0.06 s p50).
- **Change kept:** the default stays "prepare after final". `--prepare at-begin` and `--retention` remain as helper options for measuring on real hardware.
- **Context cost:** with context, setting it on an already-prepared analyzer at `B` added 0.17 s p50 inside the helper (part 1). With `--prepare at-begin` the strings go in before `prepareToAnalyze` instead. I did not measure that combination on all 150 clips; it is the first thing to try if context makes the first partial late on real hardware.

**Memory: found and fixed.** The streaming helper leaked every utterance:

- **The leaked session:** each `LiveSession`'s results task captured the session strongly, and the session held the task, so the analyzer, the transcriber and the session's buffers were never freed.
- **The stdin buffers:** the stdin reader thread, a detached `Thread` without a run loop, never drained Foundation's autoreleased read buffers.

The fix captures the session weakly, releases the analyzer, input and task after each final (`LiveSession.release()`), and wraps each stdin read in `autoreleasepool`.

| Helper | Peak RSS after 50 utterances | After 150 | Growth |
|---|---|---|---|
| PR #33 binary | 39.4 MiB | **87.5 MiB** (reproduces the 88 MiB) | about 0.45 MiB per utterance |
| This branch | 19.4 MiB | **19.9 MiB** | flat: current RSS 17.9 MiB after the first utterance, 19.5 MiB from the 75th on |
| Batch helper, for reference | 20.1 MiB | 20.9 MiB | — |

I did not separate how much of the leak each of the two causes contributed; both fixes ship together. The system speech service is unchanged at 0.4 GiB peak, and it, not the helper, dominates Apple's memory.

### 4. False stops

"Stop the timer at 10 minutes" stopped falsely because an early partial read "Stop." (Apple) or "Stop the" (Parakeet). Two changes were measured by replaying the stored partials of each run through the stop logic (`bench.py stops`), so no audio was re-run. Push-to-talk release is the clip end, which is 0.37 s after speech ends on clean clips and at speech end on noisy ones. "Added from intent" is the time from the first partial that read as a stop to the moment it fires: 0 for the immediate stop.

- **Matcher fix (on by default):** a partial ending in "the" is no longer a stop ("Stop the" is the start of "Stop the timer"). It costs nothing, since no stop request ends in "the", and it removes Parakeet's two false stops. It cannot help Apple, whose early partial is a bare "Stop".
- **Hold (opt-in, `StopController(speech_hold_s=N)`):** a first spoken stop waits up to N for the next partial. It fires at once on a repeat ("Stop" → "Stop, stop"), a final, or push-to-talk release (`ptt_released()`), and is dropped if the partial grows into a command. `hold_bare_only=True` holds only a lone "Stop."/"Cancel"; phrases like "wait, stop" fire at once. The stop key is always immediate. `ack_latency_s` counts the hold.

| Backend (run) | Hold | Stops caught | False stops | Stop delay from speech end p50 / p95 | Added from intent p50 / p95 | Stops over 100 ms from intent |
|---|---|---|---|---|---|---|
| Apple live (PR #33 run) | none (default) | 21/21 | 3/129 | 0.23 / 0.58 s | 0 / 0 ms | 0 |
| | 150 ms | 21/21 | 2/129 | 0.29 / 0.63 s | 127 / 150 ms | 11 |
| | 300 ms | 21/21 | **0/129** | 0.33 / 0.63 s | 127 / 300 ms | 11 |
| | 150 ms, bare "stop" only | 21/21 | 2/129 | 0.23 / 0.61 s | 0 / 150 ms | 6 |
| | 300 ms, bare "stop" only | 21/21 | **0/129** | 0.23 / 0.61 s | 0 / 300 ms | 6 |
| Apple live, with context (this branch) | none (default) | 21/21 | 3/129 | 0.08 / 0.49 s | 0 / 0 ms | 0 |
| | 300 ms, bare "stop" only | 21/21 | 0/129 | 0.08 / 0.49 s | 0 / 300 ms | 6 |
| Parakeet int8 (PR #33 run) | none (default) | 21/21 | **0/129** (2 before the matcher fix) | −0.05 / 0.39 s | 0 / 0 ms | 0 |
| | 150 ms | 21/21 | 0/129 | 0.00 / 0.54 s | 150 / 150 ms | 19 |
| | 300 ms | 21/21 | 0/129 | 0.00 / 0.54 s | 300 / 300 ms | 19 |
| | 300 ms, bare "stop" only | 21/21 | 0/129 | 0.00 / 0.54 s | 0 / 300 ms | 9 |

- **Why 150 ms is not enough for Apple:** its partials arrive about 200 ms apart ("Stop" at 1.15 s, "Stop the" at 1.35 s, "Stop the timer" at 1.67 s). A 150 ms hold expires before the next word, while 300 ms lets "Stop the" arrive and drop the stop (with the matcher fix).
- **Decision: keep the immediate stop as the default.** Every hold that removes Apple's false stops delays 6 of 21 real stops (bare-only) or 11 of 21 (all) past the 100 ms acknowledgement target, by up to the full hold. The data do not clearly favour a setting within the target.
- **The trade-off:** with a 300 ms bare-only hold, a user who says just "Stop" waits up to 0.3 s longer, unless they release push-to-talk first, which fires it at once. In return, a command that starts with "Stop" no longer halts the task. A false stop only halts work and writes nothing, so the default favours the fast stop. If false stops turn out to annoy users, `StopController(speech_hold_s=0.3, hold_bare_only=True)` is the measured option.

### Not measured in this follow-up

- **Parakeet was not re-run.** Its runtime ignores context, so its rows come from replaying the PR #33 transcripts and partials (resolution, stop hold, and the trailing-"the" matcher fix).
- **Context with `--prepare at-begin` on all 150 clips:** only the default (setting context at `B` on a prepared analyzer) was measured with context.
- **Real recordings and real hardware:** everything is still synthesized `say` audio in the VM. SpeechTranscriber is unavailable there.
- **The ambiguous path on benchmark data:** it never triggered (see part 2) and is tested only by unit tests.

## Summary (PR #33)

| Backend | Where measured | WER | Critical words | All critical words right | Final latency p50 / p95 | First partial p50 | Stop detected | Stop delay p50 / p95 | False stops | Peak memory |
|---|---|---|---|---|---|---|---|---|---|---|
| Apple DictationTranscriber (SpeechAnalyzer), live stream | macOS 26.6 test VM | 6.4% | 93.3% | 88.7% | 0.14 s / 0.37 s | 1.17 s | 21/21 | 0.23 s / 0.58 s | 3/129 | 0.40 GiB in the system speech service + 0.09 GiB helper |
| Parakeet TDT 0.6B v2 int8 (onnxruntime CPU) | M5 host | 1.0% | 97.2% | 94.7% | 0.14 s / 0.41 s | 0.48 s | 21/21 | −0.05 s / 0.39 s | 2/129 | 0.86–1.11 GiB process peak |
| Whisper large-v3-turbo (MLX), reference only | M5 host | 0.9% | 97.9% | 96.7% | 0.98 s / 1.76 s | 1.73 s | 21/21 | 0.69 s / 1.03 s | 0/129 | 1.71 GiB RSS, 2.04 GiB MLX GPU peak |

What the columns mean:

- **Final latency** runs from push-to-talk release (the end of the clip) to the final transcript. Audio is fed at real-time speed. Each clip ends with 0.35 s of silence after the speech, so time from the end of *speech* to the final transcript is about 0.35–0.45 s longer: p50 0.49 s for Apple, 0.50 s for Parakeet and 1.25 s for Whisper.
- **Stop delay** runs from the end of the spoken stop to the first transcript event (partial or final) that the stop matcher accepts. It is negative when a partial caught "stop" before the waveform went quiet.
- **False stops** count non-stop clips that triggered a stop. Every one is command c49, "Stop the timer at 10 minutes": an early partial reads just "Stop." See [The stop path](#the-stop-path).
- **Apple's row is the live path**, measured as a user would see it. Audio is pushed over stdin to one persistent `speechcli stream` process in the VM, and events are timed on the host clock as each line arrives. See [Live streaming](#live-streaming-apple). The earlier batch measurement is kept there for comparison.
- **Peak memory** is measured. For in-process backends it is the worker's kernel peak RSS from `wait4`. For Apple it is the speech service's sampled peak RSS during the run, plus the helper's own peak.

Raw results (gitignored): `runs/speech/results/*.jsonl`, with every partial and its timestamp.

### Critical-word accuracy by category

| Category | Clips | Apple (VM) | Parakeet int8 | Whisper turbo |
|---|---|---|---|---|
| app names | 24 | 89% | 97% | 94% |
| browser | 12 | 97% | 90% | 97% |
| corrections | 21 | 100% | 100% | 100% |
| dates | 18 | 100% | 100% | 100% |
| file requests | 6 | 89% | 100% | 100% |
| filenames | 21 | 75% | 89% | 92% |
| near-stop commands | 9 | 87% | 100% | 100% |
| numbers | 18 | 98% | 100% | 100% |
| stop requests | 21 | 100% | 100% | 100% |
| noisy clips (20 dB SNR) | 50 | 90% | 96% | 99% |

Filenames are the weak spot for every backend:

- **All three backends** heard "final dot docx" as "final.docs".
- **Apple** also produced "XLS X", "dodo" and "Savage is meeting notes to send.tXT". On app names it dropped "Edit" from TextEdit and turned "Show it in Finder" into "Surely didn't find that".
- **Parakeet** heard "price" as "prize" and turned "December" into "decender" in one noisy clip.

### Cold and warm

- **Apple:** a cold start kills the `localspeechrecognition` service, then starts a fresh helper. From spawn to the first `ready` took 0.73–1.18 s (3 runs). That includes the ssh connection and 0.30–0.71 s of recognizer preparation inside the helper. The first clip's final latency was then 0.16–0.82 s.
  - **Warm:** a persistent helper prepares the next recognizer right after each final (p50 0.13 s). That is off the critical path unless push-to-talk starts again within 0.13 s.
- **Parakeet:** a fresh process loads the model in 0.53–1.78 s (3 runs). The first clip's final latency was then 0.12–0.52 s, against a warm p50 of 0.14 s.
- **Whisper:** a fresh process loads in 1.03–1.98 s, and the first clip's final latency was 0.42–1.05 s.
- **Page cache:** the operating system's file cache stayed warm in every case, so "cold" here means a cold process, not a cold disk.

## Memory against the 4 GB budget

The Q4 Gemma planner is about 2.84 GB (2.64 GiB), which leaves about 1.2 GB for speech, Tiny Grounder and the planner's own process.

- **Apple adds little to our process.** Recognition runs in Apple's `localspeechrecognition` service.
  - **Helper:** the persistent streaming helper peaked at 88 MiB, against 20 MiB for the batch helper. The difference was a per-utterance leak, fixed on 25 December; see [part 3 of the follow-up](#3-apple-live-path-latency-and-memory).
  - **Service:** in the VM, the service and its neighbours (`corespeechd`, `siriinferenced`) peaked at 409 MiB during the streaming run (104 MiB at the start, already warm from the cold runs) and 343 MiB during the batch run. That memory still counts against the machine, but it belongs to the system. It is the only measured backend that leaves the budget workable.
- **Parakeet int8 uses about 0.9–1.1 GiB**, which is roughly the whole remainder. Peak RSS across three 15-clip runs was 0.86–0.92 GiB, but 0.92 and 1.11 GiB over two full 150-clip runs, so memory grows over a long session. Watch it.
  - **Why not sherpa-onnx:** the same int8 model under sherpa-onnx peaked at 1.6–1.7 GiB, because it keeps the model bytes in memory beside the session. That is why the backend uses `onnx-asr` with onnxruntime.
  - **Prepacking:** onnxruntime weight prepacking is turned off. Turning it back on (`PARAKEET_PREPACK=1`) adds about 0.15 GiB and makes decoding about 35% faster.
  - **The model** is 0.66 GB on disk.
- **Whisper large-v3-turbo does not fit.** It took 1.71 GiB RSS and allocated 2.04 GiB at the MLX GPU peak. It is an accuracy reference only, as the plan says.

## Recommendation

**Make Apple's on-device SpeechAnalyzer the default speech path on macOS, and keep Parakeet int8 as the measured fallback and the Windows candidate.**

- **Memory:** Apple is the only path that leaves room for the 2.84 GB planner plus Tiny Grounder inside 4 GB.
- **Latency:** through the live path its final transcript matches Parakeet's (p50 0.14 s after release; Parakeet ran on the faster host CPU), and it needs no model download inside our package.
- **Accuracy:** it is less accurate than Parakeet on these clips (93.3% vs 97.2% critical words). The gap is almost all filenames and app names, which the planner can repair:
  1. Pass the visible filenames and app names to the analyzer as contextual strings (wired up on 25 December: 93.3% → 95.0% critical words; see the follow-up).
  2. Match spoken filenames against the actual directory listing before acting. The planner must do that anyway for safety.
  3. Map spoken extensions ("dot docs", "XLS X") to the real extension.
- **Slow partials:** Apple's first partial comes late (p50 1.14 s, against 0.48 s for Parakeet). That limits how early partial text can prepare an observation. It does not slow the final transcript. Spoken stops are caught at p50 0.23 s after the end of speech, from partials delivered while push-to-talk is still held.
- **Parakeet** is the more accurate local option, and the same ONNX artifact and runtime run on Windows. But at about 1 GiB it only fits if the planner gets smaller or the budget grows. On Windows, measure it against Windows' own recognizer within the same budget.
- **Test the stronger recognizer on real hardware:** SpeechTranscriber, Apple's newer and more accurate module, reports `isAvailable == false` in the UTM VM. That is probably because the virtual machine has no Neural Engine. Every Apple number here is therefore from DictationTranscriber. Running SpeechTranscriber on real hardware should be the first follow-up. It needs a Speech permission decision on a real machine, which was out of scope here, because nothing in this work drove the host Mac or asked for permissions on it.

## The stop path

`StopController` (`planner/src/grounder_planner/speech/base.py`) does not depend on the planner:

1. **Triggers:** a key event, or a partial transcript that the matcher reads as a stop.
2. **Order:** in the calling thread, the trigger sets the `stopped` flag first (the dispatcher checks it before every action), then runs the cancel listeners (generation, spoken output), then the acknowledgement callback. A slow earcon or TTS call therefore never delays cancellation (tested with a 200 ms acknowledgement). `ack_latency_s` is still measured from the trigger to the start of the acknowledgement, and `cancel_latency_s` is recorded beside it.
3. **Errors:** a listener or acknowledgement that raises does not stop the others. Its error is kept in `StopController.listener_errors`.
4. **Once only:** it fires exactly once until `reset()`, even when the key and speech threads race.
5. **Tested** with a generation thread blocked on a lock: the acknowledgement never waits for it.

The matcher is conservative:

- **Accepted:** an utterance made only of stop words and filler ("wait, stop", "no, cancel that", "hold on, stop it now"), or a stop phrase at the end of a partial ("open mail, no wait, stop").
- **Rejected:** "Find the cancelled invoice", "Open the bus stop photo", "cancel that meeting on Friday", "stop it from syncing".

**False stops on partials.** Apple and Parakeet both stopped falsely on "Stop the timer at 10 minutes", because an early partial was just "Stop." Whisper did not, only because its partials are spaced a second apart. That is inherent to acting on partials. A false stop only halts work and nothing gets written, so I kept the immediate stop and did not add a wait for more words. If this turns out to annoy users, one fix is to hold a sentence-initial bare "stop" for one more partial (about 0.4 s). Measured on 25 December: see [part 4 of the follow-up](#4-false-stops).

### Acknowledgement latency (`bench.py stop-ack`)

The stop event arrives on a pipe. A listener thread wakes and calls the controller while pure-Python threads keep the interpreter busy. Each line is 300 trials per path.

| Busy Python threads | GIL switch interval | Key: ack p50 / p95 / max | Speech: ack max |
|---|---|---|---|
| 1 | 5 ms (default) | 6.3 / 12.6 / 18.5 ms | 18.8 ms |
| 3 | 5 ms (default) | 17.5 / 36.3 / 55.9 ms | 131.7 ms |
| 1 | 1 ms | 1.4 / 2.9 / 6.1 ms | 16.6 ms |
| 3 | 1 ms | 3.1 / 10.9 / 35.8 ms | 21.6 ms |

- **One busy thread:** the ≤100 ms target holds comfortably.
- **Three busy threads, default interval:** the worst case (131.7 ms) breaks the target.
- **Fix:** with a 1 ms switch interval it holds in every case measured.
- **Real conditions should be easier:** llama.cpp and onnxruntime release the interpreter lock (the GIL) while they compute, so these numbers are a worst case. The interactive entry point should still call `grounder_planner.speech.configure_realtime()`, which sets `sys.setswitchinterval(0.001)`, and the stop key listener should never share a thread with generation.
- **Recognition delay is separate.** These figures cover acknowledgement only. Recognition delay appears in the Stop delay column of the main table.

## Live streaming (Apple)

`speechcli stream` reads live audio from stdin and feeds it to the analyzer as it arrives. It prints the same JSON lines (`start`, `partial`, `end_audio`, `final`), each flushed as it happens.

- **Audio format:** 16 kHz mono signed 16-bit little-endian PCM. In the VM this is also the analyzer's preferred format, so no conversion runs.
- **Framed mode (the default):** keeps one process across utterances. Each message is a type byte, a little-endian u32 length and a payload. `B` begins an utterance (payload: its id), `A` carries audio, `E` is push-to-talk end, and EOF on stdin ends the session.
- **Raw mode (`stream --raw`):** takes bare PCM for one utterance, and EOF is push-to-talk end.

On the Python side, `AppleSpeechInput`:

- **`ptt_start(on_event)`** starts the helper on first use, then reuses it.
- **`push_audio`** writes frames to the helper's stdin.
- **A reader thread** parses each line and calls `on_event` immediately, so a spoken "stop" reaches `StopController` while the key is still held.
- **`ptt_end`** returns the `Utterance`, with `end_audio_t` on the Python clock.
- **`transcribe_file(realtime=True)`** goes through this live path. `realtime=False` keeps the batch `transcribe` command.

A unit test drives a fake helper that delays its final by 0.3 s. It asserts that `on_event` and the stop fire before `ptt_end` returns, and that the process persists across two utterances. The VM integration test asserts that partials arrive before release.

**Live vs batch on the same 150 clips:**

| Apple path | Final p50 / p95 | End of speech to final p50 | First partial p50 | Stop delay p50 / p95 | Critical words |
|---|---|---|---|---|---|
| Batch (`transcribe --realtime`, helper reads the file, events replayed after exit) | 0.06 / 0.22 s | 0.43 s | 1.14 s | 0.09 / 0.50 s | 93.3% |
| Live (`stream` over ssh stdin, host clock) | 0.14 / 0.37 s | 0.49 s | 1.17 s | 0.23 / 0.58 s | 93.3% |

- **Accuracy:** unchanged; one transcript out of 150 differed.
- **Latency:** the final transcript and stop detection are about 0.08–0.14 s slower through the live path.
- **Not transport:** the ssh pipe round trip is 1.3 ms p50 and 7.3 ms p95. On 21 clips, the helper's own clock put final-after-end at 0.107 s p50, against 0.110 s on the host clock.
- **Cause not found:** the extra time is spent inside the recognizer finishing the utterance. One candidate is the prewarmed analyzer: it sits started but idle between utterances, where the batch path prepares it immediately before feeding. Try preparing at `B` instead and compare.
- **Update, 25 December:** preparing at `B` made no difference, and the gap did not reproduce on a rebooted VM, even with this helper binary. See [part 3 of the follow-up](#3-apple-live-path-latency-and-memory).

## How to run

All commands run from `planner/`:

```sh
uv sync --extra speech --extra speech-reference     # onnx-asr + onnxruntime; mlx-whisper for the reference
uv run python speech/synth.py --out ../runs/speech/synth          # 150 clips + manifest.jsonl (gitignored)

# Host backends: each run is a fresh worker process; 3 extra one-clip processes measure cold start
uv run --extra speech python speech/bench.py run --backend parakeet --manifest ../runs/speech/synth/manifest.jsonl
uv run --extra speech --extra speech-reference python speech/bench.py run --backend whisper --manifest ../runs/speech/synth/manifest.jsonl

# Apple: builds planner/speech/apple in the VM, streams each clip to a persistent speechcli over ssh
# (add --no-realtime for the batch path); never on the host
MACVM_HOST=... MACVM_KEY=... MACVM_KNOWN_HOSTS=... \
  uv run python speech/bench.py run --backend apple --apple-vm --manifest ../runs/speech/synth/manifest.jsonl

uv run python speech/bench.py table ../runs/speech/results/*.jsonl     # markdown table
uv run python speech/bench.py rescore ../runs/speech/results/*.jsonl   # re-score stored transcripts
uv run python speech/bench.py stop-ack --busy-threads 3                # stop acknowledgement latency
# 25 December follow-up
uv run python speech/bench.py run --backend apple --apple-vm --manifest ... --context-set speech/context.json   # contextual strings
uv run python speech/bench.py run --backend apple --apple-vm --manifest ... --apple-prepare at-begin --apple-retention processLifetime --limit 50
uv run python speech/bench.py resolve ../runs/speech/results/*.jsonl     # extension + name repair, wrong resolutions
uv run python speech/bench.py resolve --decoys ../runs/speech/results/*.jsonl   # + planted one-word-off decoys
uv run python speech/bench.py resolve --decoys --no-protect-new-names ...    # alignment alone, new names not excluded
uv run python speech/bench.py stops ../runs/speech/results/*.jsonl --hold-ms 0,150,300,150b,300b   # replay the stop hold
uv run pytest tests/speech                                             # unit + integration (skips absent backends)
```

**Real recordings:** put the WAV files (16 kHz, 16-bit) in a folder with a `manifest.jsonl` of `{"clip": "take1.wav", "id": "c03"}` rows, then pass `--manifest` that file. A row can override `text` and `critical` for commands outside the set. The Parakeet weights download once with `hf download istupakov/parakeet-tdt-0.6b-v2-onnx`. The Whisper reference uses `mlx-community/whisper-large-v3-turbo`.

## What is in the branch

| Path | What it is |
|---|---|
| `src/grounder_planner/speech/base.py`, `__init__.py` | `SpeechInput` (push-to-talk start/push/end, file input with real-time feeding, partial and final `TranscriptEvent`s), `SpeechOutput`/`SpeakHandle` (cancellable), `StopController` (with `listener_errors`), `is_stop_intent`, `configure_realtime()` |
| `src/grounder_planner/speech/backends/` | `apple.py` (live streaming through a persistent `speechcli stream`, plus a batch path; locally or through the VM ssh wrapper), `parakeet.py`, `whisper.py`, and `chunked.py`, which re-decodes the growing buffer every 0.4 s (Parakeet) or 1.0 s (Whisper) on its own thread to make partials from offline models |
| `src/grounder_planner/speech/output.py` | `SayOutput`: macOS `say` in its own process, so cancelling never waits on the planner |
| `src/grounder_planner/speech/scoring.py`, `manifest.py`, `audio.py` | Normalisation, WER and critical words; manifest parsing; WAV reading, real-time feeding and speech-end detection |
| `speech/apple/` | `speechcli`, a Swift helper. It uses SpeechAnalyzer with SpeechTranscriber, then falls back to DictationTranscriber, then to `SFSpeechRecognizer` with `requiresOnDeviceRecognition`. `transcribe` reads files; `stream` reads live PCM from stdin. Both print JSON lines. |
| `speech/commands.jsonl`, `speech/synth.py`, `speech/bench.py` | The 50 commands with critical words; the `say` generator (6 voices, 150–220 words per minute, mild noise); the benchmark |
| `src/grounder_planner/speech/context.py`, `resolve.py` (25 Dec) | `ContextProvider` (folder entries, running apps), `resolve_entities`, `repair_extensions` |
| `speech/context.json` (25 Dec) | Per-command relevant names plus 24 distractors for the context benchmark |
| `tests/speech/` | 121 tests since 25 December (74 in PR #33): stop controller (ordering, recorded errors), scorer, manifests, the chunked streaming wrapper and its overlap guard, the Apple live path against a fake helper, plus one integration test per backend that skips when its runtime is absent. The Apple test runs only against the VM, with `SPEECH_APPLE_VM=1`. |

## Method notes and caveats

- **The scorer changed after the first results.** After the first runs I read the misses and found that most were the scorer rejecting equivalent written forms, not recognition errors:
  - "$250" for "250 dollars"
  - "March 3" for "March 3rd"
  - "3.30" for "3:30"
  - "invoice4471.pdf"
  - "canceled" for "cancelled"
  - "November 14, 2026" was wrongly merged into one number

  I fixed the normaliser and re-scored the stored transcripts with `bench.py rescore`; no audio was re-run. Before the fix, critical-word accuracy was 88.7% for Apple, 91.5% for Parakeet and 92.2% for Whisper. These rules apply equally to every backend, and each one has a unit test.
- **Parakeet ran twice.** The first full run overlapped a pytest run on the same CPU (p95 0.80 s, one 2.4 s outlier). The summary uses the clean second run. Accuracy was identical in both.
- **One flaky run.** The Parakeet integration test failed once, while other sessions' benchmarks started on the same host, and passed in 4 later runs. Its latency and partial assertions are timing-sensitive under heavy load.
- **Different machines.** Apple ran in the VM, which has 4 virtual CPUs and 8 GB, and probably no Neural Engine. Parakeet and Whisper ran on the M5 host, so the latencies are not a like-for-like hardware comparison.
- **Gemma audio input** was not tested. The planner runtime lives on the core branch and is not on this one.
- **Packaging:** `planner/pyproject.toml` and `planner/uv.lock` are minimal files created on this branch, holding only the `speech` and `speech-reference` extras and the pytest settings. Merge them with the core branch's `pyproject.toml` by keeping the core fields and adding these extras.
