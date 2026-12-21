# r74/r75 middle-cost content replay

## Selection and breakdown

For each arm, I selected valid N attempts with cost in that run's inclusive 35th–65th percentile band. Each set has 13 of 42 attempts. The replay script is `tools/winapps/replay_r76_middle_content.py`; it reads full agent transcripts, not truncated server logs.

| Run | Cost band | Median attempt cost | Median result chars in selected attempts | Median calls |
|---|---:|---:|---:|---:|
| r74 N | $0.00404–$0.00631 | $0.00479 | 11,398 | 14 |
| r75 N | $0.00487–$0.00701 | $0.00588 | 14,056 | 17 |

Selected attempt IDs, each attempt's per-tool character totals, and its five largest receipt sections are printed by the replay script. Aggregate section averages for the selected attempts are:

| Section | r74 avg chars | r75 avg chars | Later-used refs (r74 / r75) |
|---|---:|---:|---:|
| OCR lines | 994 | 1,639 | no refs; text is used for visual reading/click targets |
| Snapshot other_controls | 992 | 1,068 | 28/318 (8.8%) / 30/360 (8.3%) |
| Find matches | 942 | 1,229 | 13/66 (19.7%) / 24/84 (28.6%) |
| Act steps | 932 | 1,135 | actions/readbacks are evidence, not ref lists |
| Snapshot navigation | 817 | 1,041 | 9/235 (3.8%) / 7/265 (2.6%) |
| Act state_changes | 541 | 630 | 10/101 (9.9%) / 11/98 (11.2%) |
| Snapshot collections | 493 | 430 | refs in 6/138 and 0/5 rows/entries later used |

Tool result text averages per selected attempt:

| Tool | r74 chars | r75 chars |
|---|---:|---:|
| snapshot | 4,144 | 4,571 |
| act | 4,049 | 4,981 |
| OCR | 1,279 | 2,131 |
| find | 1,225 | 1,681 |
| screenshot | 699 | 718 |

Large receipt sections without later-used refs include `post_state.collections[*]` (0 used refs in 20 r74 and 92 r75 row refs), and most refs in `other_controls` and `navigation`. Those labels and states can still inform reasoning, and future-use deletion would be unsafe. I did not cap controls or remove those lists.

## Implemented content reduction

UIA surface metadata carries both the title and a synthetic URL of the form `uia://<URL-escaped same title>`. The URL is derivable from the title and the envelope already carries the surface ID. UIA compaction now drops only that exact duplicate; custom/nonmatching URLs stay intact. The change removes no control, operation, label, value, or ref.

| Replay | Total chars saved in selected attempts | Median saved per attempt | Saved tool |
|---|---:|---:|---|
| r74 N | 1,604 | 106 | snapshot |
| r75 N | 1,756 | 139 | snapshot |

The lost-used-ref count is **0**: the only removed field is the synthetic URL and no ref appears in it. The regression test also pins preservation of a nonmatching URL.

## Snapshot budget and listing calls

The 600-token budget can hide collection summaries as well as many controls. In r69, Explorer Count TXT's snapshots exposed the `Items View` collection (460 rows) and its Name/Size schema, and the agent used `read_rows` twice per attempt. In r70/r71/r74/r75, snapshots commonly report `omitted.collections` and show no collection; several attempts instead go through Search UI, `find`, OCR, and screenshots. This is evidence that the smaller budget contributed to extra listing work in Count TXT. The count task averaged 4.5 calls in r67–r69 and 8.75 in r70–r75 (including successful runs).

Copy/Create Two is different: its 62-row list and fields remain visible at 600. Its calls rose 7.5→14.75 on average, but the transcripts show repeated copy/paste/navigation and stale file-row refs, not missing listing rows. I do not attribute its increase to the budget.

To keep the 600 default and improve the count path, UIA snapshot packing now gives a small priority boost to the collection summary, its column schema, and one sample row. Focused/current controls remain ahead; the boosted collection metadata then precedes generic navigation/control inventory. Full traversal still uses `read_rows`; snapshots do not copy all rows. A 600-token fake-tree test verifies collection row count, fields, and sample survive while generic controls are omitted and focused/selected controls remain visible. The existing r74/r75 replay via `replay_snapshot_budgets.py` reports zero cut later-used refs at the 600 budget for both Explorer listing tasks; the synthetic priority regression covers the missing-summary case not reconstructable from already-truncated transcript snapshots.

## Verification

- `tests/test_uia_serialization.py`: exact synthetic URL omission and custom URL preservation.
- `tests/test_snapshot_budget.py`: collection schema, count and sample row survive a crowded 600-token UIA snapshot.
- Replay commands:
  - `python tools/winapps/replay_r76_middle_content.py`
  - `python tools/winapps/replay_snapshot_budgets.py --logs .../ab-r74/N-a467854/logs`
  - `python tools/winapps/replay_snapshot_budgets.py --logs .../ab-r75/N-9d065e8/logs`

No VM was used.
