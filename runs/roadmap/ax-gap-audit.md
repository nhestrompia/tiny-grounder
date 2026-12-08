# Real-app AX-gap prevalence audit

## Pre-registered corpus and method

Registered on 2026-12-08 before measuring any application UI. The corpus is stored in
`runs/roadmap/preregistered-ax-corpus.json`. Application inclusion used bundle presence only. Slack, Discord,
Obsidian, Notion, Figma, Zoom, LibreOffice, GIMP, Inkscape, and Microsoft Office apps were not installed and are
not in the corpus. Mail is measured only when already configured; no message is opened. No application receives
clicks, typing, navigation, or document edits.

Corpus: Finder, TextEdit, System Settings, Calculator, Notes, Preview, Safari, Mail, Music, Podcasts,
Visual Studio Code, and Spotify. Visual Studio Code is the Electron case and is measured once in the default
accessibility state and once after setting the documented Electron `AXManualAccessibility` attribute. Spotify is
Chromium-based but not Electron, so it has only the default measurement.

An actionable control is an extracted AX element whose raw role is a control role (`AXButton`, `AXMenuButton`,
`AXPopUpButton`, `AXCheckBox`, `AXRadioButton`, `AXLink`, text/search/combo boxes, sliders, steppers,
disclosure triangles, segmented controls) or an actionable row/cell/group/menu item emitted by axdump. Static
text and passive images are not controls. A control is unnamed when the text surviving axdump's normal fallback
chain (`AXTitle`, `AXDescription`, non-secret value, `AXHelp`, placeholder, associated static label) is empty or
generic (`button`, `axbutton`, `image`, `icon`). AXHelp therefore counts as a real accessible name and does not
inflate the unnamed numerator.

Absent controls are estimated visually, not by reading private content. For each front window a temporary window
screenshot is reduced to logical points, OCR line boxes are obtained with the on-device `ocrlines` binary, and
small high-contrast connected components are extracted after masking OCR boxes. Candidates are limited to the
pre-registered toolbar/sidebar zones in the corpus. A candidate is absent when its centre is outside every
actionable AX frame expanded by 2 px. Overlapping or immediately adjacent icon/text candidates are merged and
counted once. Screenshots stay in a temporary directory and are deleted. OCR strings are never written to the
report or git.

This absent estimate is directional, roughly ±50% at app level. Static labels and decorative glyphs can be false
positives; controls outside toolbar/sidebar zones, visually merged hit regions, and low-contrast icons can be
false negatives. `p_absent` is `absent_estimate / (actionable_controls + absent_estimate)`. Unavailable apps are
excluded from pooled denominators.

## Complete rerun (2026-12-08, unlocked, not partial)

A second full pass completed without a console lock (`partial: false`). Preview and Mail again had no accessible
window and are excluded. Counts only; no UI text was recorded.

| App | Variant | Actionable | Unnamed | p_unnamed | Absent est. | Nodes |
|---|---|---:|---:|---:|---:|---:|
| Finder | default | 111 | 4 | 3.6% | 1 | 223 |
| TextEdit | default | 19 | 2 | 10.5% | 5 | 23 |
| System Settings | default | 48 | 5 | 10.4% | 0 | 68 |
| Calculator | default | 25 | 3 | 12.0% | 0 | 27 |
| Notes | default | 45 | 4 | 8.9% | 1 | 73 |
| Safari | default | 61 | 9 | 14.8% | 1 | 99 |
| Music | default | 31 | 2 | 6.5% | 1 | 43 |
| Podcasts | default | 8 | 6 | 75.0% | 0 | 12 |
| Visual Studio Code | default | 3 | 2 | 66.7% | 0 | 3 |
| Visual Studio Code | AXManualAccessibility | 167 | 110 | 65.9% | 0 | 223 |
| Spotify | default | 3 | 2 | 66.7% | 40 | 3 |

Pre-registered pooled result (default variants, as registered): **39/354 = 11.0%** unnamed; **8.5%** (29/340)
excluding apps with fewer than 15 actionable controls. `p_absent_real` = 12.2%, dominated by Spotify, whose
Chromium tree is nearly empty without `AXManualAccessibility` (40 of 49 absent candidates).

Electron follow-up (post-hoc, not pre-registered). axdump now enables `AXManualAccessibility` by default, so the
product sees the VS Code manual-accessibility tree. Of its 167 counted controls, 103 are generic `AXGroup`
containers with no specific role (93 unnamed); these are Chromium layout groups rather than verified controls. The
remaining 64 role-bearing controls (groups exposed as buttons, `AXButton`, tabs, pop-ups, checkboxes) have
**17 unnamed (26.6%)**. Substituting that row for the 3-control default row gives a pooled **54/415 = 13.0%**
(11.4% excluding small denominators). Spotify was not measured with manual accessibility.

Verdict for sub-gate 1: **not passed** for the native macOS corpus (8.5-13.0% under every reading, below the
15% threshold). Unnamed controls concentrate in Electron/Chromium apps (VS Code role-bearing controls 26.6%,
Spotify near-empty by default), so any future icon-labeller should be scoped and re-audited on Electron/Chromium
apps with manual accessibility enabled, plus real-app failure attribution, before sub-gate 2 is worth running.

## Measurements (first pass)

Status: **partial, locked out before completion**. The first full pass completed while the console was unlocked and produced the valid pooled counts below. The console then became locked (`IOConsoleLocked=true`). A post-lock rerun could not see any application window, and the run was stopped as required. The detailed first-run JSON was overwritten by that post-lock rerun before the lock was discovered, so AX walk times, node counts, absent-candidate breakdowns, and pooled unnamed-kind counts are not recoverable. They are marked `n/p` (not preserved), not estimated.

The audit tool now refuses live measurement while the console is locked, checks the lock again before each application and marks the result partial if the console locks mid-run. It strips an inherited `ELECTRON_RUN_AS_NODE=1` before launching Electron apps. `--out` is a base name for a new timestamped results file; existing result files are never overwritten. AX walk time is measured as Python wall time around the axdump process, not emitted in axdump's normal JSON. Rerun after unlocking with:

```sh
uv run python -m tools.ax_gap_audit --corpus runs/roadmap/preregistered-ax-corpus.json --timeout 8
```

### Per-app table

| App | Variant | Actionable | Unnamed | p_unnamed | Absent est. | p_absent | AX walk ms | Nodes | Status |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| Finder | default | 43 | 4 | 9.3% | 6 | 12.2% | n/p | n/p | measured |
| TextEdit | default | 19 | 2 | 10.5% | 5 | 20.8% | n/p | n/p | measured; first-run/opening state |
| System Settings | default | 48 | 5 | 10.4% | 0 | 0.0% | n/p | n/p | measured |
| Calculator | default | 25 | 3 | 12.0% | 0 | 0.0% | n/p | n/p | measured |
| Notes | default | 45 | 4 | 8.9% | 1 | 2.2% | n/p | n/p | measured in existing front window |
| Preview | default | — | — | — | — | — | — | — | unavailable: already running with no accessible on-screen window |
| Safari | default | 61 | 9 | 14.8% | 1 | 1.6% | n/p | n/p | measured in existing front window |
| Mail | default | — | — | — | — | — | — | — | unavailable: account-count probe timed out; later probe had no accessible window |
| Music | default | 34 | 2 | 5.9% | 1 | 2.9% | n/p | n/p | measured; first-run/opening state |
| Podcasts | default | 8 | 6 | 75.0% | 0 | 0.0% | n/p | n/p | measured; first-run/opening state, very small denominator |
| Visual Studio Code | default | — | — | — | — | — | — | — | unavailable: process launched but exposed no accessible window after 20 s |
| Visual Studio Code | manual accessibility | — | — | — | — | — | — | — | unavailable for the same reason; no manual-accessibility comparison possible |
| Spotify | default | — | — | — | — | — | — | — | unavailable: already running with no accessible on-screen window |

Unavailable rows are excluded from every denominator. `n/p` means the valid first pass measured the row but the detailed value was not preserved; it does not mean zero.

### Pooled results over the eight measured applications

| Metric | Value |
|---|---:|
| Actionable controls | 283 |
| Unnamed controls | 35 |
| **p_unnamed_real, all measured apps** | **12.37%** (35/283) |
| **p_unnamed_real, excluding small denominators (<15 controls)** | **10.55%** (29/275) |
| Small-denominator apps excluded only in sensitivity row | Podcasts (8 controls) |
| Visual absent-control estimate | 14 |
| **p_absent_real** | **4.71%** |
| App-level p_unnamed min / median / mean / max | 5.9% / 10.5% / 18.3% / 75.0% |
| App-level p_absent min / median / mean / max | 0.0% / 1.9% / 5.0% / 20.8% |

The denominator issue is plain: Podcasts exposed only **8 actionable controls** in its first-run state, so its 6 unnamed controls produce a 75.0% app-level rate from very little evidence. Both pooled numbers are therefore shown above: **12.37%** with every measured app, as pre-registered, and **10.55%** after excluding apps with fewer than 15 actionable controls. The exclusion is sensitivity analysis only; it does not replace the pre-registered pooled number.

Top unnamed control kinds for the pooled corpus are not recoverable for the reason above. A separate warm-up Finder sample, not used in the pooled table, had unnamed toolbar icon buttons and sidebar buttons. That sample is not evidence about the whole corpus.

### Heuristic limits

The absent estimate is much weaker than the unnamed measurement. OCR text lines in sidebars can be ordinary labels rather than controls; icon blobs can be decorative; hit regions outside the toolbar/sidebar zones are invisible to the heuristic; and a represented static text node can hide an absent clickable control from detection when its geometry does not look control-like. Treat app-level absent counts as directional within roughly ±50%, not exact semantic control counts. First-run states in TextEdit, Music, and Podcasts are not necessarily representative of daily-use states.

### Conclusion against sub-gate 1

Under the explicit operational threshold in the task (`p_unnamed_real >= 15%`), the measured corpus **does not pass**: pooled unnamed prevalence is **12.37%** with all measured apps and **10.55%** without small-denominator apps. The spread is mostly 6–15% apart from the small Podcasts first-run denominator. The result is materially nonzero in the looser language of the validation-branch `docs/canary.md`, but this audit does not supply the required real-app failure attribution, and Visual Studio Code/Spotify/Preview/Mail were unavailable. Therefore sub-gate 1 is **not passed / inconclusive**: prevalence evidence is directional but incomplete, and the combined canary sub-gate remains inconclusive until an unlocked rerun preserves complete per-app metadata and failure attribution is measured separately.

No screenshot, OCR string, document title, message text, file name, or other user content was written to the report or git. Temporary screenshots were deleted by the audit driver.
