# Planner speech groundwork (Step 3)

25 December 2026 · Branch `t3/planner-speech` · Measured on 150 synthesized clips of 50 commands

This covers the speech layer for Step 3 of the [implementation plan](skydive-implementation-plan.md): platform-neutral interfaces, a stop path that does not depend on planner generation, three recognizers with live streaming partials, a 50-command test set and a scorer. The voice-driven first demo, spoken-task completion compared with typed runs, and live push-to-talk on real hardware are still to do.

**Synthesized audio flatters accuracy.** Every clip is macOS `say` output: clean, evenly paced and perfectly articulated. One clip in three has white noise added at 20 dB SNR. Expect real recordings to score worse, and the ranking could change. The harness takes a folder of real recordings with the same manifest format, and the numbers below should be rerun on those before a final choice.

## Summary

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
  - **Helper:** the persistent streaming helper peaked at 88 MiB, against 20 MiB for the batch helper. I haven't found where the difference comes from.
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
  1. Pass the visible filenames and app names to the analyzer as contextual strings (SpeechAnalyzer supports this; not wired up yet).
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

**False stops on partials.** Apple and Parakeet both stopped falsely on "Stop the timer at 10 minutes", because an early partial was just "Stop." Whisper did not, only because its partials are spaced a second apart. That is inherent to acting on partials. A false stop only halts work and nothing gets written, so I kept the immediate stop and did not add a wait for more words. If this turns out to annoy users, one fix is to hold a sentence-initial bare "stop" for one more partial (about 0.4 s).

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
| `tests/speech/` | 74 tests: stop controller (ordering, recorded errors), scorer, manifests, the chunked streaming wrapper and its overlap guard, the Apple live path against a fake helper, plus one integration test per backend that skips when its runtime is absent. The Apple test runs only against the VM, with `SPEECH_APPLE_VM=1`. |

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
