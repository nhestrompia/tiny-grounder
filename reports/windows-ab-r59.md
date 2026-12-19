# Windows A/B r59

## Setup and source verification

- Fixed shuffled task order (seed 59); 21 dev tasks × 2 repeats per arm. For each task, ran one arm twice, then the other twice; first arm alternated across tasks.
- A: `ef91b7500cde841bf276de6131ffe14684109a25`; B: `addc84564a1bd37d0f29ce55b5fefe0a8ebcc68e`.
- Each arm used its own checkout and `.venv`. Per-attempt deployment records contain local and remote SHA-256 hashes for `core.py`, `mcp_app.py` and `uia_serialization.py`; all hashes match. The harness ran with `--no-deploy` after that verification.
- Driver completed all 84 attempts, exited its detached session and set `runs/windows/VM_BUSY.txt` to `idle`.

## Aggregate results

| Arm | Pass | Median cost | Cost / windows-mcp | Median turns | Turns / windows-mcp | Median tool tokens | Images | Image bytes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A (r56) | 40/42 | $0.00587 | 0.913x | 14 | 0.737x | 5,452 | 80 | 3.88 MB |
| B (r58) | 39/42 | $0.00592 | 0.920x | 15 | 0.789x | 5,168 | 57 | 1.86 MB |

windows-mcp reference (`dev-r28-merge-3x3`, 37 records): 30/37 pass, median cost $0.00643, median turns 19, median estimated tool tokens 8,507.

Aggregate difference B − A: −1 pass, +$0.00004 median cost (+0.8%), +1 median turn (+7.1%), −284 median tool tokens (−5.2%), and −2.02 MB image payload (−52%). Cost and turn medians are close; the overall comparison does not support a large arm-wide cost regression, while the paired task tail below shows meaningful task-level variance.

## Paired task results

Per-arm costs and turns are medians over the two repeats. `wmcp cost ratio` divides each arm task median by the windows-mcp median for that task. The windows-mcp baseline has only one repeat for four tasks and two repeats for the rest.

| Task | A pass | A cost | A turns | B pass | B cost | B turns | wmcp cost | A / wmcp | B / wmcp |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| dev-regedit-create-dword | 2/2 | $0.01805 | 47 | 0/2 | $0.01975 | 53 | $0.01289 | 1.40x | 1.53x |
| dev-services-startup-type | 2/2 | $0.00660 | 16 | 2/2 | $0.00537 | 15 | $0.00711 | 0.93x | 0.76x |
| dev-services-status-report | 2/2 | $0.00460 | 9.5 | 2/2 | $0.00333 | 8.5 | $0.00491 | 0.94x | 0.68x |
| dev-vlc-playlist-tree | 2/2 | $0.00540 | 15 | 2/2 | $0.00614 | 17 | $0.00311 | 1.73x | 1.97x |
| v2-7zip-extract-nested | 2/2 | $0.01107 | 29.5 | 2/2 | $0.00916 | 21 | $0.00519 | 2.13x | 1.77x |
| v2-calc-to-notepad | 2/2 | $0.00571 | 11.5 | 2/2 | $0.00575 | 13 | $0.00935 | 0.61x | 0.61x |
| v2-count-write-note | 2/2 | $0.00480 | 11.5 | 2/2 | $0.00425 | 10 | $0.00844 | 0.57x | 0.50x |
| v2-eventviewer-event-id | 2/2 | $0.00544 | 13 | 2/2 | $0.00980 | 20 | $0.00507 | 1.07x | 1.93x |
| v2-explorer-copy-create-two | 2/2 | $0.00289 | 7 | 2/2 | $0.00407 | 9.5 | $0.00667 | 0.43x | 0.61x |
| v2-explorer-copy-two | 2/2 | $0.00327 | 8 | 2/2 | $0.00264 | 5.5 | $0.00378 | 0.86x | 0.70x |
| v2-explorer-count-txt | 2/2 | $0.00239 | 4.5 | 2/2 | $0.00257 | 5 | $0.00434 | 0.55x | 0.59x |
| v2-explorer-deep-rename | 2/2 | $0.00277 | 7 | 2/2 | $0.00233 | 5.5 | $0.00286 | 0.97x | 0.81x |
| v2-explorer-move-three | 2/2 | $0.00267 | 6.5 | 2/2 | $0.00344 | 9.5 | $0.00875 | 0.30x | 0.39x |
| v2-libreoffice-calc-sum | 2/2 | $0.01606 | 34.5 | 2/2 | $0.01796 | 45.5 | $0.00685 | 2.34x | 2.62x |
| v2-notepad-code-rename | 2/2 | $0.00332 | 7.5 | 2/2 | $0.00317 | 7.5 | $0.00520 | 0.64x | 0.61x |
| v2-notepad-merge-lines | 2/2 | $0.01702 | 37 | 2/2 | $0.00708 | 17.5 | $0.01483 | 1.15x | 0.48x |
| v2-notepad-saveas-nested | 2/2 | $0.00661 | 15 | 2/2 | $0.00585 | 13.5 | $0.00576 | 1.15x | 1.02x |
| v2-paint-resize-canvas | 2/2 | $0.00910 | 23 | 2/2 | $0.00944 | 21.5 | $0.00904 | 1.01x | 1.04x |
| v2-regedit-create-value | 0/2 | $0.01720 | 53.5 | 1/2 | $0.02457 | 51.5 | $0.01916 | 0.90x | 1.28x |
| v2-taskmgr-end-worker | 2/2 | $0.00775 | 22 | 2/2 | $0.00858 | 24.5 | $0.00881 | 0.88x | 0.97x |
| v2-vlc-two-prefs | 2/2 | $0.00997 | 22 | 2/2 | $0.01167 | 28 | $0.00423 | 2.36x | 2.76x |

## Transcript differences where B used at least 3 more turns

- **`dev-regedit-create-dword` (+6 median turns; +3 and +9 by repeat):** A passed both repeats at 50/44 turns. B failed both at 53 turns (52 tool calls each), with registry value mismatch/missing. B used more find/act churn and hit `disabled`, `stale_revision` and `stale_ref`; repeat 0 searched the same key and value labels repeatedly. This consumed the call budget before reliable completion. This is a task-level performance and pass-rate regression in B.
- **`v2-eventviewer-event-id` (+7 median turns; +4 and +10):** B added selection/find/wait/context-menu actions in repeat 0. In repeat 1 B made repeated searches and snapshots, then OCR/screenshot checks and extra clicks after non-actionable/internal errors; A also had coordinate checks, but B repeated navigation more. Both arms passed both repeats.
- **`v2-explorer-move-three` (+3 median turns; repeat 0 was 1 turn faster in B, repeat 1 was 7 turns slower):** In the slower repeat B searched for “New folder,” clicked through the toolbar/menu, snapshotted, waited and typed the folder name. A used the `new_folder` action directly. The move itself passed in both.
- **`v2-libreoffice-calc-sum` (+11 median turns; +5 and +17):** B used repeated screenshot → `click_at` loops while entering the calculation and checking the sheet. In repeat 1 it made 21 screenshots and 31 act calls (A: 15 screenshots, 19 acts), with `invalid_ref`, `invalid_argument`, `disabled` and `stale_ref` errors; A had an `unavailable` error too but fewer repeated checks. Both arms passed, but B’s second repeat took 117 seconds versus A’s 74.6 seconds.
- **`v2-vlc-two-prefs` (+6 median turns; repeat 0 was 1 turn faster in B, repeat 1 was 13 turns slower):** Both arms encountered `action_failed` because the combo still read “Ask.” In the slower B repeat, the receipt showed the desired option as `selected=false`; the agent then repeated focus/read_text/screenshot/OCR and navigation across the preferences panes before selecting and saving. A recovered with fewer verification calls. Both passed both repeats.

## Artifacts

- `runs/windows/ab-r59/A-ef91b75/results.jsonl` and `runs/windows/ab-r59/B-addc845/results.jsonl`: all 42 benchmark records per arm.
- `runs/windows/ab-r59/deployment.jsonl`: per-attempt source SHA and deployed file hashes.
- `runs/windows/ab-r59/driver.log`: interleaved schedule and completion log.
- Full agent transcripts remain in the main checkout under `runs/windows/ab-r59/{A-ef91b75,B-addc845}/logs/`; this report summarizes the task-level differences above.
