# r65 snapshot budget replay

This is an offline analysis of N@0483488. It did not access the VM or alter the running r66 measurement.

## Probe correction

The probe treated `core.surfaces()` as a list, but it returns the standard envelope with the rows at `data.surfaces`. The probe now unwraps that envelope, and reads snapshot controls from either a JSON list or the compact text block used in r65. It dismisses VLC's first-run **Privacy and Network Access Policy** dialog by clicking the extracted Continue ref, keeping the displayed checkbox defaults unchanged, matching the benchmark transcript. It then opens Preferences with Ctrl+P as the benchmark does.

The r65 recorded envelope and its exact compact text block are checked in at `tests/fixtures/windows/r65_vlc_privacy_snapshot.json`. The focused fixture/helper tests pass. The probe's `--dry-run` also compiles the embedded guest script.

## r65 N result tokens by tool

Counts use `tiktoken` `cl100k_base` as a token proxy over each full logged result string, including all text blocks. The total is 276,518 tokens across 754 calls.

| Tool | Calls | Proxy tokens | Share |
|---|---:|---:|---:|
| snapshot | 189 | 161,667 | 58.5% |
| act | 342 | 71,792 | 26.0% |
| find | 67 | 15,976 | 5.8% |
| OCR | 20 | 12,407 | 4.5% |
| screenshot | 74 | 9,393 | 3.4% |
| read_rows | 19 | 4,485 | 1.6% |
| open | 1 | 588 | 0.2% |
| done | 42 | 210 | 0.1% |

The valid snapshot section counts below cover 188 snapshot envelopes; one of the 189 logged snapshot calls returned an error. Envelope tokens are measured from the first JSON block and the remaining sections from their plain-text blocks.

| Snapshot section | Proxy tokens | Share of section total |
|---|---:|---:|
| navigation | 70,187 | 43.5% |
| other_controls | 38,625 | 23.9% |
| collections | 12,094 | 7.5% |
| find matches | 692 | 0.4% |
| JSON envelope | 39,779 | 24.6% |
| **Section total** | **161,377** | **100%** |

Section tokens differ from the per-tool snapshot count by 290 tokens because sections and envelopes are tokenized separately, with boundaries that differ from tokenizing the complete result.

## Lower-budget replay

The replay rebuilds a synthetic page from the controls and collection cells present in each logged snapshot, then invokes the production `snapshot_data` packer and UIA text-block serializer with budgets 2400, 600, 1000 and 1500. A 2400 replay produces 153,863 proxy tokens over 188 snapshots. The lower-budget figures are compared with that same reconstructed 2400 replay for an apples-to-apples estimate.

| Budget | Replayed snapshot tokens | Saved vs replayed 2400 | Saved share of replayed snapshots | Saved share of all logged tool-result tokens |
|---:|---:|---:|---:|---:|
| 600 | 85,010 | 68,853 | 44.7% | 24.9% |
| 1000 | 120,630 | 33,233 | 21.6% | 12.0% |
| 1500 | 153,469 | 394 | 0.3% | 0.1% |

The 600 replay occasionally remains above the nominal budget because the production packer applies its estimate and envelope rules; the script records these cases. Eighteen of the 188 recorded snapshots already contain an `omitted` marker, and three report an estimate at or above the 2400 budget. The replay cannot reconstruct controls omitted before logging.

## Lost-ref audit

For each recorded snapshot, the audit unions refs used in subsequent tool arguments up to the next snapshot, then checks which of those refs would be missing in the simulated output. It counts ref occurrences in this task/repeat history, not distinct ref strings across the full run. `find-label` means a replayed find-style snapshot query using the cut control's label returns that ref; it does not mean the agent actually issued that query.

| Budget | Task | Later-used refs cut | Find by label can recover | Labels |
|---:|---|---:|---:|---|
| 600 | v2-paint-resize-canvas | 1 | 1 | `File name:` |
| 600 | v2-taskmgr-end-worker | 2 | 2 | `Search box` (one in each repeat) |
| 600 | All other tasks | 0 | 0 | — |
| 1000 | All tasks | 0 | 0 | — |
| 1500 | All tasks | 0 | 0 | — |

At replayed budget 2400, 440 of 442 later-used ref mentions matched refs in the replay; the two unmatched mentions are refs absent from the logged candidate set. This audit is therefore not evidence that all refs from the original full UIA tree survive.

## Limits

The server logs contain the emitted snapshot, not the complete pre-packing UIA tree. Replaying only the emitted candidate set cannot reveal which controls would have been newly admitted at a smaller budget, nor can it reproduce omitted candidate ranking. The savings are a lower-bound simulation over known controls, and the lost-ref counts are limited to refs visible in the recorded result. `cl100k_base` is a tokenizer proxy, not the benchmark model's billed-token count. These results support deciding whether to A/B a lower budget; they do not establish pass-rate safety.
