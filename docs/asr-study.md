# ASR study: which local speech-to-text for the voice agent (Dec 31, 2026)

Question: which local STT model should the voice agent ship, and can Telegram's TinyASR (66 M params, int4,
~36 MB) match Parakeet (v2 shipped, v3 the stronger reference) if we give it the on-screen names and/or fine-tune it? Command words
matter most; size, RAM and speed come next. Everything ran on the M5 host's CPU. There was no GPU and no cloud,
and none of it drove the GUI or the microphone.

Code: `planner/speech/asr_study/`. Runs, audio and weights are in `runs/asr-study/` (gitignored) or a scratch
folder, and are not committed.

## Summary

The target changed during the study: memory comes first, about 50–150 MB in total, so **TinyASR is the model**
and Parakeet v3 is the reference to beat. All numbers are on the 495 held-out command clips. e2e is after
`repair_extensions` → resolver → cleanup, with the fixed resolver. Latencies come from the re-timing in §4.1,
at load 5–8.

| setup | e2e crit | e2e all-crit | raw crit | LibriSpeech WER | decode p50 / p95 | peak RSS |
|---|---|---|---|---|---|---|
| Parakeet v3 int8 (reference) | **92.2** | **87.5** | 91.2 | 2.05 | 116 / 163 ms | 1.13 GB (1.54 GB with 30 s clips) |
| TinyASR en-ru-uk, no biasing | 85.3* | 76.6* | 84.5 | 4.67 | 25 ms* | ~0.11 GB |
| + on-screen names 1.3 | 88.5 | 81.8 | 88.0 | 4.76 | 25 / 52 ms | 109 MB |
| + n-best rescoring (names + grammar) | 89.0 | 82.4 | 88.5 | – | +~10 ms | 109 MB |
| streaming, names 1.3 (+ interrupt listener) | 89.0 | 82.4 | 88.2 | – | final 33 / 62 ms (62 / 130 with listener) | 161 (163) MB |
| **two packs, pick by names/grammar** | **90.0** | **84.2** | 89.4 | – | 25 / 53 ms (parallel) | ~150–170 MB (est.) |
| fine-tune pilot B, averaged (en-ru-uk) | 89.5 | 83.4 | 89.5 | 4.63 | 36 / 46 ms | 114 MB |

\* measured before the resolver fix, on a loaded host.

What each step gained, starting from TinyASR with no biasing:

* On-screen names as context: +3.0 e2e critical.
* Resolver joined-name fix: +0.2 (Parakeet +0.3 to +0.8).
* N-best rescoring or streaming: +0.5.
* Second pack with the pick rule: +1.5 over names alone.
* Fine-tuning: +0.3 overall, but it comes only from the commands that resemble the training templates and
  is negative on new wording.

**The gap to Parakeet v3 shrinks from 6.9 to 2.2 e2e critical (3.3 all-critical), at about 1/7 of the
memory and 1/4 of the latency.** No step closed it. The remaining misses are acoustic: TinyASR returns nothing
for lone "Stop"/"Pause", and it confuses short names like Finder or Notes, which the resolver blocks on
purpose.

Details: §5b (decoding), §6 (fine-tune), §7 (interrupt listener), §7b (Blood ports), §8 (recommendation).

## 1. Test set

The old 150-clip set used `say` voices only. The new set has **495 command clips plus 300 real-human clips**:

| part | what | clips |
|---|---|---|
| core50 | our `speech/commands.jsonl` (50 commands, critical words and on-screen names as before) | 150 |
| everyday115 | 115 new requests in my own wording (`asr_study/test_commands.jsonl`, ids t001–t115): open/quit apps, files with names and extensions, web sites, settings, timers, stop/abort/pause, edits, messages, media, numbers. None of it is taken from the everyday benchmark | 345 |
| libri | 300 LibriSpeech test-clean utterances from 40 speakers (CC-BY-4.0), 28 min, for general English | 300 |

* **Voices**: each command is spoken by 3 voices drawn from 16 English macOS `say` voices and 13 Kokoro-82M voices
  (Apache-2.0 open TTS, CPU ONNX), US and UK accents, male and female. Both engines are used about equally
  (248 `say`, 247 Kokoro), and the novelty `say` voices are excluded.
* **Conditions** cycle through clean, pink or babble noise at 10–20 dB SNR, synthetic room reverb (RT60
  0.25–0.6 s), a natural pause of 350–700 ms (at a comma or after the first words), clean again, and
  noise + reverb. Each clip also gets 0.15–0.4 s of lead silence and 0.25–0.5 s of tail silence.
* **On-screen names per clip** (`context`): the command's own names plus about 40 distractor apps, files and
  sites (speech/context.json distractors plus 20 more). This is what the resolver and the biasing see.
* **Strict split.** Fine-tuning used 13 other `say` voices and 14 other Kokoro voices, with 330 template
  sentences (`train_commands.py`) in deliberately different phrasing. `build_sets.py` asserts that no training
  sentence appears in the test set. The babble noise in the training set comes from training voices only.
  Replay used LibriSpeech dev-clean, not test-clean.

## 2. Scoring

`asr_study/score.py` reports two views of every run:

* **Raw ASR.** WER, *critical words* (the share of critical words or names found in the transcript) and
  *all-critical* (the share of utterances with every critical word right). Text is normalised with our
  `scoring.normalize`, plus a small compound list ("wi fi" = "wifi", "face time" = "facetime", …), so
  spacing variants don't count as misses.
* **End to end (e2e).** The path the agent actually runs: `repair_extensions` → `resolve_entities(context,
  protect_new_names=True)` → `assistant.cleanup.clean`, then critical words are counted on the result. Only
  critical words that survive `clean(reference)` count. Resolutions to the wrong on-screen name are counted
  separately (*wrongres*).
* **Latency.** *dec24* is the decode time for the 2–4 s commands after release (offline: the whole clip goes
  in at once). *final* is the streaming time from end of audio to final text. Load averages are noted because
  the host was shared with the voice-v6 benchmarks.

## 3. TinyASR without training

Sweep on the 495 command clips. Unless noted: en-ru-uk pack, beam 4, no padding, 4 threads.

| config | crit | all-crit | WER | e2e crit | e2e all | dec24 p50 |
|---|---|---|---|---|---|---|
| no biasing | 84.5 | 75.2 | 12.04 | 85.3 | 76.6 | 25 ms |
| on-screen names, score 1.0 | 87.9 | 80.2 | 10.07 | 88.2 | 80.8 | 31 ms |
| **on-screen names, score 1.3** | **88.0** | **80.8** | **9.92** | **88.3** | **81.4** | 33 ms |
| on-screen names, score 2.0 | 87.5 | 79.8 | 10.31 | 87.7 | 80.4 | 30 ms |
| on-screen names, score 3.0 | 85.3 | 76.6 | 13.18 | 85.5 | 77.2 | 32 ms |
| names + aliases.json words (~113 phrases, upstream cap of 64 kept) | 88.0 | 80.8 | 9.92 | 88.3 | 81.4 | 36 ms |
| names + aliases, cap lifted to 300, single-token phrases allowed, 1.3 | 87.6 | 80.2 | 10.11 | 88.1 | 81.2 | 34 ms |
| … same, score 2.0 / 3.0 | 86.9 / 83.0 | | | | | |
| names 1.3, single-token phrases allowed (patched) | 88.0 | 80.8 | 9.92 | 88.3 | 81.4 | 29 ms |
| names 1.3, beam 1 | 83.3 | 71.9 | 12.55 | 84.3 | 73.7 | 26 ms |
| names 1.3, beam 8 | 87.8 | 80.6 | 10.43 | 88.1 | 81.2 | 55 ms |
| names 1.3, + 300 ms silence padding | 86.7 | 78.8 | 11.37 | 86.8 | 79.2 | (load 22) |
| names 1.3, + tinypar punctuation model | 88.0 | 80.8 | 9.92 | 88.3 | 81.4 | 26 ms |
| names 1.3, **streaming** (0.64 s pushes) | 88.2 | 80.8 | 9.80 | 88.6 | 81.8 | final p50 41 ms / p95 93 ms |
| no biasing, streaming | 85.2 | 76.0 | 11.57 | 85.8 | 77.2 | final p50 48 ms |
| en-es-it-pt pack, names 1.3 | 86.3 | 79.4 | 11.37 | 86.8 | 80.4 | 31 ms |
| en-es-it-pt, no biasing | 82.8 | 73.9 | 12.95 | 83.7 | 75.6 | 22 ms |
| en-es-it-pt, names 1.3, beam 8 | 86.2 | 78.6 | 11.18 | 86.4 | 79.2 | 22 ms |

LibriSpeech test-clean WER: en-ru-uk 4.67, en-es-it-pt 5.11. Parakeet v2 gets 1.95.

**Best config: en-ru-uk, beam 4, the clip's on-screen names as context phrases at score 1.3, no padding.** It
can run streaming at no accuracy cost.

* **Biasing gives +3.5 critical words and +5.6 all-critical.** This is TinyASR's only real lever.
* **Adding words from aliases.json does nothing.** The graph keeps the first 64 phrases, and the screen
  names come first. Lifting the cap and adding single-token phrases makes it slightly worse: more paths
  compete.
* **Score 1.3 (the upstream default) is the best.** At 2.0 and above, the biasing starts rewriting ordinary
  words into names.
* **Padding hurts on this set.** The new clips already carry 0.25–0.5 s of tail silence. Beam 8 is no
  better than beam 4, and beam 1 is clearly worse.
* **en-ru-uk beats en-es-it-pt** on commands (+1.7) and on Libri.
* **TinyASR returns empty text for single short words.** These clips come back as "": "Stop" (3 of 6
  clips), "Stop that", "Stop, stop, stop", "Abort", "Pause". This happens with or without padding (tried
  300, 800 and 1500 ms) and in streaming mode too. My PyTorch re-implementation of the same checkpoint also
  returns "", so the cause is the model, not the VAD. Stop words reach only 77.8% critical, against 84.4%
  for Parakeet. Parakeet's misses are mishearings: "Stop" → "Snow", "Abort" → "Aboard", "Pause" → "Boss".
  Either way, interrupt words should not depend on the full ASR (see §7).
* **Remaining TinyASR misses** are phonetic near-misses that the resolver blocks on purpose (it doesn't
  rewrite short names): "find her" for Finder, "nodes" for Notes, "slang" for Slack, "fund" for font. Other
  misses are filenames run together ("grocerylist.txt").

## 4. Model survey

All models below ran on the same 495 command clips plus 300 LibriSpeech clips, with the same scorer, 4 CPU
threads, `nice 15`, and offline decoding after release unless marked. **The latencies are from a shared
host** (load averages 5–70 while these ran, from the voice-v6/v7 benchmarks). Use them only for rough
ranking; §4.1 has quiet-host re-timings of the finalists. RSS is the process's peak, including the
LibriSpeech clips of up to ~30 s. Commands alone peak lower.

| model | params | disk | crit | all-crit | WER | e2e crit / all | Libri WER | dec24 p50 / p95 (loaded host) | RSS load / peak | biasing | streaming | licence |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **Parakeet TDT 0.6B v3** int8 (onnx-asr) | 600M | 0.63 GB | **91.2** | **85.7** | **6.38** | **92.2 / 87.5** | 2.05 | 141 / 301 ms | 0.89 / 1.54 GB | no (onnx-asr) | no (offline TDT) | CC-BY-4.0 |
| Parakeet TDT 0.6B v2 int8 (current) | 600M | 0.62 GB | 89.3 | 82.6 | 7.48 | 91.4 / 86.5 | **1.95** | 232 / 538 ms | 0.85 / 1.15 GB | no | no | CC-BY-4.0 |
| TinyASR en-ru-uk + screen names 1.3 | 66M | 36 MB | 88.0 | 80.8 | 9.92 | 88.5 / 81.8 | 4.76 | 33 / 64 ms | ~0.11 GB peak | **yes** (context phrases) | **yes** (final p50 41 ms) | Apache-2.0 |
| Whisper small int8 (onnx-asr) | 244M | 0.24 GB | 87.0 | 79.8 | 10.31 | 88.6 / 82.2 | 4.06 | 791 / 1000 ms | 1.49 GB | prompt only | no | MIT |
| Canary 180M flash int8 (onnx-asr) | 180M | 0.21 GB | 84.2 | 75.3 | 14.01 | 86.6 / 79.6 | 1.97 | 146 / 258 ms | 0.45 / 0.97 GB | no | no | CC-BY-4.0 |
| Moonshine streaming small (transformers) | 140M | 0.54 GB | 83.2 | 73.5 | 17.55 | 84.2 / 75.3 | 3.04 | 125 / 230 ms | 0.91 / 0.99 GB | no | yes (model) | MIT |
| Parakeet TDT-CTC 110M int8 | 110M | 0.26 GB | 81.5 | 69.9 | 14.44 | 82.9 / 72.7 | 3.18 | 40 / 85 ms | 0.28 / 0.71 GB | no | no | CC-BY-4.0 |
| Moonshine base (transformers) | 61M | 0.24 GB | 81.0 | 71.1 | 18.54 | 81.6 / 72.3 | 4.11 | 86 / 143 ms | 0.68 / 0.74 GB | no | no | MIT |
| Whisper base int8 (onnx-asr) | 74M | 0.10 GB | 80.5 | 70.3 | 46.9* | 81.9 / 72.7 | 6.12 | 338 / 415 ms | 0.57 / 0.71 GB | prompt only | no | MIT |
| Moonshine streaming tiny | 44M | 0.17 GB | 72.2 | 60.0 | 28.26 | 73.4 / 62.4 | 5.41 | 62 / 125 ms | 0.49 / 0.54 GB | no | yes | MIT |
| sherpa-onnx streaming zipformer 20M | 20M | 0.13 GB | (23.9) | | | | (28.7) | | 0.18 GB | yes (hotwords) | yes | Apache-2.0 |
| Cohere Transcribe 2 Nano (transformers, int8 dyn.), 105-clip subset | 456M | 0.91 GB | 93.2 (Parakeet v3 on the same clips: 93.2) | 89.5 (v3: 88.6) | 5.25 (v3: 6.52) | 94.3 / 91.4 (v3: 94.3 / 90.5) | – | 6.6 s (load ~100) | **5.4 GB** | no | no | Apache-2.0 |
| Qwen3-ASR 0.6B (transformers, bf16) | 782M | 1.56 GB | 91.6 | 86.7 | 5.82 | 92.8 / 88.9 | 2.16 (first 99) | 2484 / 3548 ms | **1.7 GB** after load | yes (system-prompt context, not run) | no (this runtime) | Apache-2.0 |

The e2e columns use the fixed resolver (joined names, see the end of this report).

\* Whisper base gets stuck in repetition loops on short clips ("Stop Stop Stop …", "B B B …"), which inflates
its WER. Its critical-word score is unaffected.

Notes on the survey:

* **Parakeet v3 beats v2 on commands.** It gains +1.9 critical words and +3.1 all-critical on the same
  clips, with LibriSpeech essentially equal (2.05 vs 1.95). The gain holds for both TTS engines (say 86.2 → 88.8,
  Kokoro 92.4 → 93.8) and on the new everyday115 requests (87.9 → 89.7). Its decode was also faster in these runs.

  Its peak RSS of 1.54 GB comes from the long LibriSpeech utterances. On 2–4 s commands it should stay near
  v2's footprint; §4.1 checks this. Both are drop-in models for onnx-asr (`nemo-parakeet-tdt-0.6b-v3`).
* **Nothing small comes close.** Every model under 250M params is 4–16 points behind Parakeet v3 on
  critical words. TinyASR with names biasing is the best of them by a wide margin, and it is the only one
  with phrase biasing that works.
* **Cohere Transcribe 2 Nano is as accurate as Parakeet v3** on the 105 clips it finished, slightly better
  on WER, and has no hotwords or streaming. But its only CPU runtime (transformers) takes seconds per
  clip, at 5.4 GB RSS with torch dynamic int8. It is not usable without an ONNX/GGUF port, and I did not
  build one. I cut its run to save time.
* **Qwen3-ASR-0.6B** is the most accurate model that finished the whole set: 91.6 critical, 86.7 all-critical
  and 5.82 WER, slightly ahead of Parakeet v3. It is also the only one with a context input (the system
  prompt). The run with on-screen names as context was stopped after 3 clips (≈4 s per clip). The transformers
  bf16 runtime is 1.7 GB RSS and ~2.5 s per clip on this CPU, so it is out of budget as tested. GGUF and
  CoreML ports exist (ggml-org, FluidInference) but were not evaluated.
* **The sherpa-onnx 20M streaming zipformer** drops the start of every utterance under sherpa-onnx 2.0.4
  (only the last few tokens survive, with or without int8 and with greedy or beam search). That is an
  integration bug, not the model's accuracy, so its row is not comparable. It is also the same family as
  TinyASR, which already covers this niche, so I did not pursue it.
* **Not tested:**
  * Whisper large-v3-turbo: 809M params, above the RAM budget in fp32, and the task said not to touch its
    HF cache entry.
  * NVIDIA Nemotron speech streaming 0.6B: NVIDIA Open Model License, NeMo/GGUF only.
  * VoxNexus-ASR-en-24M: gated, with a custom licence.
  * Parakeet realtime-EOU 120M: onnx-asr rejects its vocab file.


### 4.1 Re-timing the finalists

Commands only (495 clips), one job at a time, 4 threads, `nice 15`. Load 5–8 the whole time, from other
users' jobs on the host; none of mine ran alongside.

| | load | decode p50 / p95 | peak RSS | after load |
|---|---|---|---|---|
| Parakeet v3 int8 | 0.73 s | 116 / 163 ms | 1.13 GB | 0.88 GB |
| TinyASR en-ru-uk, names 1.3, offline | 0.12 s | 25 / 52 ms | 109 MB | 63 MB |
| TinyASR en-es-it-pt, names 1.3, offline | 0.11 s | 19 / 40 ms | 120 MB | 64 MB |
| two-pack pick (slower of the two per clip) | | 25 / 53 ms | | |
| TinyASR streaming, names 1.3 | 0.11 s | final 33 / 62 ms | 161 MB | 63 MB |
| TinyASR streaming + interrupt listener (same Models) | 0.11 s | final 62 / 130 ms (both on one thread) | 163 MB | 63 MB |
| pilot B averaged, offline | 0.11 s | 36 / 46 ms | 114 MB | 62 MB |

On commands, Parakeet v3 peaks at 1.13 GB, not 1.54 GB: the higher figure came from the 30 s LibriSpeech clips.

## 5. Combining two recognizers

`asr_study/combine.py` keeps Parakeet's transcript but takes TinyASR's (biased) words wherever TinyASR wrote an
on-screen name that Parakeet did not. Spans are aligned word by word with difflib. Both models run on the same
audio side by side, so the added latency is TinyASR's ~30 ms, in parallel.

| | crit | all-crit | WER | e2e crit | e2e all | wrongres |
|---|---|---|---|---|---|---|
| Parakeet v2 | 89.3 | 82.6 | 7.48 | 91.4 | 86.5 | 3 |
| Parakeet v2 + TinyASR names | 92.1 | 87.7 | 6.14 | 92.6 | 88.7 | 0 |
| Parakeet v3 | 91.2 | 85.7 | 6.38 | 92.2 | 87.5 | 3 |
| **Parakeet v3 + TinyASR names** | **92.6** | **88.1** | **5.82** | **93.2** | **89.3** | **0** |

Typical fixes from the merge:

* Notes ("nodes"), Slack ("slang"), Disk Utility ("disc"), Notion ("motion"), Night Shift ("light shift").
* "Go to Figma" (Parakeet: "Go Ephigma").
* Filenames: "Car Insurance.pdf" (Parakeet: "carinsurance.pdf"), "Resume Final.pdf", "Wedding Playlist.m3u".

The merge also made 6 things worse:

* A wrong year taken from a distractor filename: "2027" → "2026".
* "email inbox" → "mail in box".
* "Turn on mixing" → "Terminal motion".
* "Proposal Dutch pages".
* "Print" → "Brand".
* "updates" → "update".

## 5b. TinyASR decoding-side gains (no extra model memory)

The memory budget (about 50–150 MB in total) rules Parakeet out, so the rest of the work aims at TinyASR alone.
Parakeet v3 (e2e 92.2 / 87.5) stays as the reference to beat.

**N-best rescoring** (`asr_study/nbest_rescore.py`, crate patch `tinyasr_run/nbest.patch`). The TDT beam search
keeps its 8 best finished hypotheses. Each one is scored `logp − logp_best + A·names + B·grammar`, where
*names* is the share of words the resolver maps to an on-screen name, and *grammar* is 1 when
`assistant.steps.compile_request` accepts the cleaned text. A and B were picked on the **training** split
(660 clips, training voices and phrasings), not on the test set: A = 8, B = 4.

| beam 4, names 1.3 | crit | all-crit | WER | e2e crit | e2e all |
|---|---|---|---|---|---|
| plain | 88.0 | 80.8 | 9.92 | 88.5 | 81.8 |
| **rescored** | **88.5** | **81.4** | **9.68** | **89.0** | **82.4** |
| beam 8 plain / rescored | 87.8 / 88.3 | 80.6 / 81.4 | | 88.3 / 88.7 | 81.6 / 82.4 |

That is +0.5 e2e for about 10 ms of resolver work per hypothesis. Streaming decoding (which has no n-best)
reaches the same 89.0 / 82.4 by itself.

**Two packs** (`asr_study/pack_pick.py`). The en-ru-uk and en-es-it-pt packs are different models with
different errors. A fixed rule (not tuned) keeps the en-ru-uk text unless the en-es-it-pt text covers more
on-screen names, or only it passes the step grammar while covering as many names. An empty primary takes the
other text.

| | crit | all-crit | WER | e2e crit | e2e all | model memory |
|---|---|---|---|---|---|---|
| en-ru-uk alone | 88.0 | 80.8 | 9.92 | 88.5 | 81.8 | 36 MB file |
| en-es-it-pt alone | 86.3 | 79.4 | 11.37 | 87.0 | 80.6 | 36 MB file |
| **pick (offline, both beam 4)** | **89.4** | **83.0** | **8.89** | **90.0** | **84.2** | second model loaded: about +40–60 MB (estimate; the two packs peaked at 109 and 120 MB as separate processes) |
| pick with the rescored en-ru-uk | 89.4 | 83.0 | 8.89 | 90.0 | 84.2 | |
| pick on streaming outputs | 88.7 | 82.0 | 9.48 | 89.6 | 83.8 | |

The pick gives +1.5 e2e critical and +2.4 all-critical, the largest decoding-side gain. Stop words go 78 → 84.
The second pack decodes in parallel on its own threads, so latency is the slower of the two. A full ROVER
vote needs three systems; with two, an agreement-weighted pick is what is left, and this rule is that pick.

**Per-category biasing** (app names always on, then files, then sites, under the 64-phrase cap) was not run.
The test contexts have about 45 names each, all inside the cap, so it cannot move this set. It matters only on
screens with more than 64 names, and then the on-screen order decides what is kept.

## 6. TinyASR fine-tuning on the Mac (no GPU)

**Verdict: it works on the M5's CPU, with about half a day of porting.** The model's code is plain PyTorch.
The CUDA and k2 parts are all on the loss and data side, and the recipe ships the pieces that replace them.
The code is in `asr_study/tinyasr_ft.py`, which runs the topt, train, decode and export steps.

What in `train/` (HF TelegramMessenger/TinyASR, en-ru-uk is `zipformer_v9a`) needs CUDA or k2, and what
replaced it:

| upstream piece | needs | on the Mac |
|---|---|---|
| `scaling.py` SwooshL/SwooshR (`k2.swoosh_*`) | k2 | pure-PyTorch formulas (forward and derivative) in a stub `k2` module |
| `model.py` labels as `k2.RaggedTensor`, the "simple" RNN-T regulariser (`k2.rnnt_loss_smoothed`) | k2 | padded label tensors; the simple loss is dropped (the TDT recipe weights it 0.2) |
| pruned RNN-T (`k2.get_rnnt_prune_ranges`, `rnnt_loss_pruned`) | k2 | not needed: the TDT packs use the TDT loss |
| `support/tdt/tdt_loss.py` NeMo TDT kernel (numba-CUDA), `pruned_tdt.py` | CUDA | the same file's pure-PyTorch TDT recursion, which upstream uses when the kernel is missing. It is float64, so on MPS the loss runs on the CPU |
| `asr_datamodule.py` / lhotse Fbank, cuts, samplers, SpecAugment | lhotse | `torchaudio.compliance.kaldi.fbank` with lhotse's defaults; a simple random sampler; SpecAugment stub (off) |
| `train.py` DDP, CUDA AMP, icefall checkpoint/env/dist | CUDA, icefall | single-process loop, fp32, AdamW (not ScaledAdam), warmup + cosine |
| `support/export_tzf2.py`, `fake_quant.py` | none | used as is (`all=4g64,join=8,dec=8,embed=8`, the packs' scheme). Upstream `export_tzf.py` lacks `import os`; worked around without editing it |

Checks before training:

* **Front end and decode.** The PyTorch model with my fbank and greedy TDT decode reproduces the shipped
  .tzf's transcripts on the same clips.
* **Export path.** Re-exporting the shipped float32 checkpoint to int4 gives 404 of 495 transcripts
  identical to the shipped pack, and accuracy at parity:

  | | crit | all-crit | e2e | LibriSpeech WER |
  |---|---|---|---|---|
  | shipped pack | 88.0 | 80.8 | 88.3 | 4.76 |
  | my re-export | 88.4 | 81.2 | 88.8 | 4.69 |

  Both use on-screen names at 1.3.

**Speed.** A training step at batch 8 (about 8 clips of 2–12 s) takes about 2.4 s on 4 CPU threads with the
host quiet, and 7–10 s at load 15–25. A few hundred steps therefore take 15–50 min. Peak RSS is about 4.5 GB.

**Pitfall.** Zipformer's regularisers (dropout, layer skip, bypass, balancers, whiteners) are
`ScheduledFloat`s driven by a `batch_count` that the upstream trainer sets. My first pilot left it at 0, so
the converged model was trained with its start-of-training regularisation (dropout 0.3, heavy layer skip).
After 200 steps, LibriSpeech WER went 4.7 → 13.5, critical words 88.4 → 83.5, and stop words 80 → 58. The
toolkit now sets `batch_count` to the end-of-schedule value (`--batch-count 200000`).

**What the successful community fine-tunes did.** I read both threads in full.

* **Persian Lombalo** (tinyasr issue #20, GPL-3.0, from en-fa via Shenava-Rizeh):
  * Data: 89.8 h of Neyshekar read speech, speaker-disjoint splits.
  * Training: 5 epochs, 36.5k steps, peak LR 5e-6 with 300 warmup steps, 48 s duration batches, BF16, QAT
    on, knowledge distillation (`kd=1`; the README does not say against what). It ran on one RTX 4060 Ti 8 GB in 2 h 39 min.
  * Selection: export every epoch, keep the best by validation WER, then try weight mixtures.
  * Result: Neyshekar test WER 10.96 → 4.99. The upstream author replied that it *"improves WER on specific
    test set, very same you trained on. On FLEURS/CV I see no difference."*
* **Tanglish** (discussion #117, from ta-te-kn-ml):
  * Data: continued training on many corpora (IndicVoices, Kathbath, Shrutilipi, Vaani, SPRING-INX,
    IISc-MILE, Common Voice) with rewritten labels.
  * Method: label filtering, noise/echo/codec augmentation, and a weight average of two runs.
  * Result: big in-domain gains (IndicVoices 61.5 → 29.4) and a small loss on formal read speech (FLEURS
    25.7 → 27.8, CV 30.5 → 32.4). The author also found beam 4 ≈ beam 8, while greedy decoding cost 2–3 WER
    points.

The lesson for us: both used tens to hundreds of hours of real speech and very low LRs, and both kept
general speech in the mix. Upstream's "distillation" is an encoder-output MSE to the frozen starting model on
replay utterances, which works against forgetting. Even then, gains stay in-domain. Our pilots use 660 TTS
clips.

**Pilots** (en-ru-uk float32 checkpoint, int4 re-export, beam 4, names 1.3). The gate: command accuracy up AND
LibriSpeech WER not worse than the re-exported baseline.

| run | what | crit | all-crit | e2e crit / all | core50 e2e | everyday115 e2e | LibriSpeech WER |
|---|---|---|---|---|---|---|---|
| re-export baseline | no training | 88.4 | 81.2 | 89.2 / 82.8 | 89.4 / 82.7 | 89.1 / 82.9 | 4.69 |
| pilot 0 | lr 1e-4, all weights, `batch_count` 0 (the bug) | 83.5 | | | | | 13.5 |
| pilot A, step 150 | lr 5e-5, all weights, 660 clips, replay 0.5 (TinyASR labels) | 86.5 | | | | | 6.39 |
| pilot B, step 300 | see below | 89.6 | 83.4 | 89.7 / 83.6 | 91.8 / 86.0 | 88.8 / 82.6 | 4.78 |
| pilot B, step 600 | | 89.3 | 82.8 | 89.3 / 83.0 | 91.8 / 86.0 | 88.1 / 81.7 | 4.59 |
| **pilot B, average of 400/500/600** | | **89.5** | **83.2** | **89.5 / 83.4** | **92.6 / 87.3** | 88.1 / 81.7 | **4.63** |

Pilot B followed the community lessons:

* **Data.** 1,980 training clips (660 + 1,320 more from the training voices; `--per-command 4`).
* **Replay.** 70% of each batch is 1,200 LibriSpeech dev-clean clips, relabelled by Parakeet v3. Those labels
  have 2.1% WER against the references, versus 4.6% for TinyASR's own labels.
* **Freezing.** Only the decoder, the joiner, the last two encoder stacks and the output downsample train:
  21.7 M of 66.2 M parameters.
* **Distillation.** Encoder-output MSE to the frozen start model on the replay clips (weight 1.0, the
  upstream "v5-distill" form). It is also KD toward Parakeet in effect, because the replay targets are
  Parakeet's text.
* **Schedule.** lr 1e-5 with warmup and cosine, 600 steps at batch 8, 43 min at load 6–10. The checkpoints
  were averaged uniformly.

**Verdict.** It formally passes the gate (+1.1 raw critical, +0.6 e2e all-critical, LibriSpeech 4.69 → 4.63).
But the whole gain is on core50, the 50 older commands whose apps and phrasings are closest to the training
templates (e2e 89.4 → 92.6). On everyday115, the new requests in wording the training never saw, it is
*worse* (89.1 → 88.1). That matches the upstream author's warning about Lombalo: gains stay in-domain. With
660–2,000 TTS clips it learns our templates, not English commands. **I would not ship it** as the default
pack. The memory cost is zero (same size), so it is worth redoing with real recorded commands and a broader
template set; that needs the data, not more compute. QAT int4 export was not tried: the post-training int4
export already matches float on the baseline (88.4 vs 88.0 shipped).

## 7. Always-on interrupt words

Both full models miss short interrupts: Parakeet hears "Snow", "Aboard" and "Boss", and TinyASR often returns
nothing. So I tested a dedicated listener for **stop, cancel, abort, pause, wait, never mind, hold on**
(`asr_study/kws_eval.py`).

* **Positives:** the 45 `stop`-category clips ("Stop", "Wait, stop", "No, cancel that", "Never mind",
  "Abort", "Pause", "Hold on, wait a second", …).
* **Negatives:** the other 450 command clips and 300 LibriSpeech clips (28 min of read speech, about 33 min
  with silences). 9 of the command clips use a keyword in a non-interrupt sense ("Stop the timer at 10
  minutes", "Open the bus stop photo", "Cancel the alarm for tomorrow"). They are counted apart, because
  telling them from interrupts takes intent, not acoustics.

| listener | recall (45) | false fires, 441 other commands | false fires, LibriSpeech | RAM | when it fires |
|---|---|---|---|---|---|
| keyword match on Parakeet v2/v3 text | 88.9% | 0 | 0 | (full model) | after end of speech + decode (~140–230 ms) |
| keyword match on TinyASR text (screen names) | 77.8% | 0 | 0 | | |
| sherpa-onnx KWS zipformer 3.3M, threshold 0.25 | 86.7% | 18 | 11 (≈24/h) | 100 MB | p50 0.22 s *before* the clip ends |
| … threshold 0.45 / 0.55 | 64.4% / 48.9% | 6 / 3 | 5 / 2 | | |
| **TinyASR streaming, keywords as context phrases, score 1.5** | **93.3%** | **0** | **2** (≈4/h) | 140–310 MB | final p50 60 ms after audio end |
| … score 3.0 | 95.6% | 9 (hallucinated "wait, wait, wait…" in trailing silence) | 2 | | |
| sherpa KWS 0.25, with TinyASR-keyword text as a second chance | 95.6% (pauses) | 18 pauses | 11 pauses | | |

The two TinyASR false fires on LibriSpeech were "weight" heard as "wait" and "counsel" heard as "cancel". A
third clip really says "stop their laughing", and it fires. Keyword biasing leaves general English unchanged:
LibriSpeech WER is 4.65 with it and 4.67 without.

The off-the-shelf KWS model (gigaspeech, 3.3M params) fires early, which is nice, but it confuses
"Desktop", "Notes" and "playlist" with *stop*, "cancelled" with *cancel*, and "waiter" with *wait*. No
threshold gives both good recall and few false fires.

**Main + listener in one process.** `tinyasr::Session` borrows the loaded `Models`, so the listener is a second
Session over the same weights. The runner's `KW=` mode runs both on every clip: the main Session gets the
screen names, the listener gets the seven phrases at 1.5 and beam 4.

| | peak RSS (495 commands) | main e2e crit / all | listener recall | listener false fires (441) | final p50 / p95 |
|---|---|---|---|---|---|
| main streaming Session alone | 165 MB | 89.0 / 82.4 | – | – | 44 / 91 ms |
| main + listener, listener beam 1 | 162 MB | 89.0 / 82.4 | 37 / 45 | 0 | 70 / 157 ms |
| **main + listener, listener beam 4** | **165 MB** | **89.0 / 82.4** | **42 / 45 (93.3%)** | **0** | 78 / 153 ms |

The listener adds no measurable memory (its state is a few audio buffers), and the main transcripts are
identical. The extra final latency is only because the runner steps both Sessions on one thread; in the agent
they run on separate threads. The three misses are "Stop" and "Pause" alone (the model's empty output on
single short words) and "That's enough, stop" heard as "stopping".

**Recommendation for interrupts.** Keep one TinyASR session always running on the mic while the agent acts
or speaks. Give it the seven interrupt phrases at context score 1.5, not the screen names. It is the same
36 MB model, at 140–310 MB peak RSS (long LibriSpeech clips set the high end). In streaming mode it
runs at RTF ≈ 0.10–0.18 on 4 threads with the host loaded (load 10–40). That is about 8× its offline RTF of 0.013
(cause not profiled). A long-running listener needs a quiet-host measurement
and probably a larger push size.

* On a keyword in a short utterance (≤ 4 words, or the keyword first or last), stop the action right away.
* Otherwise, hand the utterance to the normal turn path (Parakeet final + intent), which handles "Stop the
  timer at 10 minutes".
* Only feed it VAD-gated speech. At higher scores the biasing hallucinates keywords into trailing silence.

## 7b. Community Blood-language ports

I read the code of each port before doing anything with it. Each one went in its own empty folder, with no
network access from its code. The Blood toolchain was v0.0.28 macos-arm64, checksum verified.

| repo | licence | what it is | status here |
|---|---|---|---|
| forktheseguys/blood-stt | Apache-2.0 | Several engines in pure Blood (TinyASR zipformer, Parakeet, Canary, Cohere, Whisper), Metal and CPU kernels, one-file models. Its FFI covers Metal, mmap and file open; only `install.sh` downloads | **built** (`blood build ears.main.main`, 3.5 s). Not run: see below |
| mahimairaja/tinyasr.blood | Apache-2.0 | TinyASR on a Metal GPU engine, AVFoundation audio input. Its own notes give ~0.2 s GPU start-up per utterance | not built (targets Blood 0.0.26) |
| Vassity/voxblu | MIT | Wraps the Rust `tinyasr` crate we already use. Also does mic capture, keystroke injection, IPC and a model downloader | not run (drives input devices) |
| grigio/tinyasr-blood | MIT | Linux GUI (pulse audio, curl), vendors `libtinyasr` | skipped (Linux) |
| al-faheem/ha-tinyasr | GPL-3.0 | Home Assistant Python wrapper around the same engine | skipped (licence; no new engine) |

**Not measured.** Running the freshly built blood-stt binary on our clips was refused by this session's
safety check (it is an untrusted third-party binary). So I have no RSS, load-time, latency or accuracy
numbers of my own for the ports. blood-stt's README gives these resident sizes: Parakeet v3 1,404 MB,
Parakeet "Ultra" 4-bit 993 MB, Cohere Nano 4-bit 776 MB and TinyASR 142 MB. Those match our own
measurements of Parakeet v3 (1.54 GB peak) and TinyASR (~0.11–0.17 GB), so a Blood port does not change the
memory picture. Even 4-bit Parakeet is about 6× TinyASR. Measuring blood-stt needs an explicit go-ahead to run the built binary
offline on our clips.

## 8. Recommendation

**Ship TinyASR en-ru-uk as the voice agent's recognizer, configured like this:**

1. Beam 4, with the current screen's names as context phrases at score 1.3. Put apps first on screens with
   more than 64 names; that ordering was not tested here.
2. Streaming Session for the live turn: final text ~33 ms after release, 161 MB.
3. The fixed resolver and cleanup (already on this branch).
4. One always-on listener Session on the same loaded model for the interrupt words. It costs no extra memory,
   catches 93% of stop clips, and gave 0 false fires on commands.

That is 89.0 / 82.4 e2e at ~165 MB in total, against Parakeet v3's 92.2 / 87.5 at 1.1–1.5 GB.

**If the budget allows ~60 MB more, add the en-es-it-pt pack and the pick rule.** It brings e2e to 90.0 / 84.2
at no latency cost, the largest gain of anything tried. The pick needs the offline final pass, which only
adds the 25 ms decode after release. Add n-best rescoring to the en-ru-uk final pass when the agent already
runs the resolver: it is free, but it overlaps with what streaming already gains.

**Do not ship the fine-tune yet.** Pilot B passes the gate on paper, but it drops on new wording. Redo it
with recorded human commands (even an hour of the user's own voice, with consent) and a much broader template
set, using the same freeze + distill + replay + average recipe. That is the most likely route to close the
last 2–3 points. Compute is not the limit: 600 steps took 43 minutes on this CPU.

Not recommended:

* Parakeet v3, which is 1.1–1.5 GB.
* Qwen3-ASR and Cohere Nano: as accurate as Parakeet, but seconds per clip and 1.7–5.4 GB on CPU.
* The Blood ports: blood-stt's own figures put even 4-bit Parakeet at 993 MB.
* Every other small model in the survey, which are 4–16 points behind.

## Smaller findings (both fixed on this branch, with tests)

* **Resolver: joined names.** ASR often writes a multi-word name without spaces ("carinsurance.pdf",
  "grocerylist.txt", "boardingpass.pdf"). `resolve.py` now resolves a word that exactly equals an on-screen
  name with its spaces removed (at least 2 words and 6 letters, case-insensitive). The spoken extension is
  kept, and when several on-screen names share the joined stem, the spoken extension decides; with no
  extension it asks. Tests: `tests/speech/test_resolve.py::test_joined_name_*`. It raised e2e critical /
  all-critical with no new wrong resolutions:

  | model | before | after |
  |---|---|---|
  | Parakeet v2 | 90.6 / 85.2 | 91.4 / 86.5 |
  | Parakeet v3 | 91.9 / 86.9 | 92.2 / 87.5 |
  | TinyASR (names 1.3) | 88.3 / 81.4 | 88.5 / 81.8 |
  | Parakeet v3 + TinyASR merge | 93.0 / 88.9 | 93.2 / 89.3 |

  All e2e numbers above §8 that were measured before the fix are kept as measured; the summary tables use the
  fixed resolver.
* **Cleanup: number stutters.** `assistant.cleanup.clean` collapsed repeated words, so years spoken as words
  broke ("twenty twenty five" became "twenty five"). Number words and digits are now exempt from the stutter
  collapse. Tests: `tests/test_assistant.py` ("twenty twenty five", "four four seven", "50 50").
