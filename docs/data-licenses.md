# Data and model licences

The code and the released model weights are MIT. Every dataset used to **train** the released weights must allow
that (commercial use allowed, attribution at most). Datasets that do not are used for **evaluation** only: a score
measured on them is published, the data never reaches the weights and is never redistributed.

| Source | Licence | Used for | Credit |
|---|---|---|---|
| Our web crawl (`data/pages`) + Gemma 4 teacher outputs (via OpenRouter or self-hosted) | Gemma 4: Apache-2.0 | training, dev, test | — |
| Mind2Web (`osunlp/Mind2Web`) | CC-BY-4.0 | goal-mode training; test splits for evaluation | Deng et al. 2023, "Mind2Web" (NeurIPS) |
| Screen2AX-Tree (`macpaw-research/Screen2AX-Tree`) + teacher outputs | Apache-2.0 | macOS training | Muryn et al. 2025, arXiv:2507.16704 |
| Our macOS dumps (`data/pages_ax`) + teacher outputs | ours | macOS training | — |
| DeskForge-1M (`docling-project/DeskForge-1M`, a sample: `tools/deskforge.py`) | MIT | Linux desktop training (train, dev); `test_app` (held-out applications) for evaluation | Gurbuz et al. 2026, "DeskForge: Dense Supervision from Desktop Environments for Computer-Use Agents", arXiv:2610.02320 |
| AgentNet macOS (`xlangai/AgentNet`, `tools/agentnet.py`: OCR text lines as candidates, test apps removed) | MIT (README: research, educational and commercial use) | macOS training (train, dev by app) | Wang et al. 2025, "OpenCUA: Open Foundations for Computer-Use Agents", arXiv:2508.09123 — the authors ask for an explicit acknowledgement in the main text of any report |
| GroundCUA (`ServiceNow/GroundCUA`, VLC removed) | MIT | desktop training (element boxes, icon detector) | "GroundCUA: Grounding Computer Use Agents on Human Demonstrations" (ServiceNow, 2025), arXiv:2511.07332. Its apps are the 83 UI-Vision apps, so UI-Vision is a seen-apps score |
| GUIrilla-Task test (`macpaw-research/GUIrilla-Task`) | CC-BY-NC-4.0 | **evaluation only** (macOS benchmark) | Garkot et al. 2025, arXiv:2510.16051 |
| GUIrilla-Task train | CC-BY-NC-4.0 | **not used** for the release; only a separately labelled CC-BY-NC experiment, if ever | as above |
| WebArena admin site (`shopping_admin`) | Code Apache-2.0; the site content is Magento's own sample catalogue | web training (train, dev); the WebArena test split stays held out | Zhou et al. 2024, "WebArena: A Realistic Web Environment for Building Autonomous Agents" (ICLR) |
| WebArena shopping, forum, GitLab, map and Wikipedia sites | No data licence: shopping is Amazon-derived (via WebShop), the forum is scraped from Reddit, GitLab holds about 300 real repositories under mixed licences; map (OpenStreetMap, ODbL) and Wikipedia (CC BY-SA) are share-alike | **evaluation only** | as above |

DeskForge screenshots show third-party application interfaces, themes and icons that remain their owners' property; only the accessibility-tree text of a sample is converted, never a screenshot.
Mind2Web asks that the unzipped test files are not redistributed; the release ships none of them.
WebArena is cleared per site: a task that touches several sites takes the most restrictive one, and an unlisted site is not cleared. The share-alike map and Wikipedia sites stay evaluation only because training is limited to "attribution at most".
No dataset is redistributed in this repository; `data/` is gitignored and each converter downloads from the source.

### Public evaluation-only replay fixtures

`tests/fixtures/web_done_replay/pass_compare_wa-*.json` are public WebArena evaluation-only replay snapshots
(task ids, page URLs/titles and recorded final `done` payloads, including returned values) from the compare runs.
They stay unchanged solely so the offline `done`-check regression tests and the published scores reproduce; they
are not training data, are never used to train or promote a planner model, and must not be extended with held-out
answers. `planner/tests/fixtures/intent_replays.json` is not one of these: every recorded decision in it comes
from a dev-split family (checked against `configs/planner-splits.json`), and it contains no held-out task ids.

## Ettin relevance experiment

This experiment keeps its captures, query files, and weights out of git. The original licences apply to the sources.

| Source | Licence and credit | Split |
|---|---|---|
| The Rust Programming Language and Cargo Book | MIT or Apache-2.0. [Rust Project Developers, Rust Book](https://github.com/rust-lang/book/blob/main/COPYRIGHT) and [Cargo](https://github.com/rust-lang/cargo/tree/master/src/doc). | Train |
| The Go Programming Language documentation | CC BY 4.0 for text and BSD for code. [The Go Authors](https://go.dev/copyright). | Train |
| PostgreSQL documentation | [PostgreSQL Licence](https://www.postgresql.org/about/licence/). PostgreSQL Global Development Group and the Regents of the University of California. | Train |
| Kubernetes documentation | CC BY 4.0 for documentation. [Kubernetes website contributors](https://github.com/kubernetes/website/blob/main/LICENSE). | Train |
| Django and Sphinx documentation | [BSD-3-Clause, Django Software Foundation and contributors](https://github.com/django/django/blob/main/LICENSE), and [BSD-2-Clause, the Sphinx team](https://github.com/sphinx-doc/sphinx/blob/master/LICENSE.rst). | Validation |
| pandas and Flask documentation | [BSD-3-Clause, pandas contributors](https://github.com/pandas-dev/pandas/blob/main/LICENSE), and [BSD-3-Clause, Pallets](https://flask.palletsprojects.com/en/stable/license/). | Fresh evaluation |
| Frozen relevance probe | Wikipedia [CC BY-SA](https://en.wikipedia.org/wiki/Wikipedia:Copyrights), Python [PSF licence](https://docs.python.org/3/license.html), SQLite [public domain](https://sqlite.org/copyright.html), MDN [CC BY-SA](https://developer.mozilla.org/en-US/docs/MDN/Writing_guidelines/Attrib_copyright_license), and pre-existing repo fixtures. | Frozen evaluation |
| Ettin-17M pretrained encoder | [Apache-2.0, Johns Hopkins CLSP](https://huggingface.co/jhu-clsp/ettin-encoder-17m). | Encoder initialization |

The Git reference manuals use the [GPL](https://git-scm.com/site). They are outside the train, validation, and
evaluation sets. This experiment does not use Mind2Web, ESCI, or WebArena data.

### V2 source allowlist

These terms cover the named source material, not every asset on each site. The
collector keeps only local UI records. It excludes sign-in, submissions, third-party
subresources, and pages that the site's robots policy does not allow. It does not
redistribute the records. The run report lists the sources that passed collection.

| Source | License or reuse terms | Assigned split |
|---|---|---|
| Rust, Go, PostgreSQL, Kubernetes, Django, Sphinx, pandas, and Flask docs | See the V1 source entries. V2 assigns its own site splits and does not reuse the V1 fresh test set. | Train |
| NumPy, SciPy, Matplotlib, and DuckDB docs | [NumPy BSD-3-Clause](https://numpy.org/doc/stable/license.html), [SciPy BSD-3-Clause](https://github.com/scipy/scipy/blob/main/LICENSE.txt), [Matplotlib PSF-based license](https://matplotlib.org/stable/project/license.html), and [DuckDB MIT](https://github.com/duckdb/duckdb/blob/main/LICENSE). | Train |
| Selected crate docs on docs.rs | MIT or Apache-2.0 crate terms, for Serde, Tokio, Rayon, Clap, Anyhow, Regex, Thiserror, and Reqwest. See the license fields on the [crate listings](https://docs.rs/). | Train |
| Bootstrap docs and form examples | [CC BY 3.0 for docs and MIT for code](https://getbootstrap.com/docs/5.3/about/license/). | Train |
| U.S. Web Design System and Digital.gov | [USWDS public domain and CC0](https://designsystem.digital.gov/about/), and [Digital.gov content policy](https://digital.gov/terms/). | Train |
| U.S. Census, USGS, and NASA | U.S. government material, subject to third-party exceptions. [Census reuse](https://www.census.gov/about/policies/quality/standards/standardg1.html), [USGS copyright](https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits), and [NASA media terms](https://www.nasa.gov/nasa-brand-center/images-and-media/). | Train |
| GOV.UK | [Open Government Licence v3.0](https://www.gov.uk/help/terms-conditions) unless stated otherwise. Credit: UK Crown. | Train |
| CodeMirror and Mermaid Live | [CodeMirror MIT](https://github.com/codemirror/website/blob/main/LICENSE), and [Mermaid Live Editor MIT](https://github.com/mermaid-js/mermaid-live-editor/blob/develop/LICENSE). | Train |
| htmx, National Weather Service, and Astro docs | [htmx BSD-2-Clause](https://github.com/bigskysoftware/htmx/blob/master/LICENSE), [NWS disclaimer](https://www.weather.gov/disclaimer), and [Astro Docs MIT](https://github.com/withastro/docs/blob/main/LICENSE). | Validation |
| Wikipedia and MDN | See the V1 source entries for both CC BY-SA licenses. V2 uses separate annotations. | Evaluation only |
| GitHub issue, pull request, and release lists | [GitHub policies](https://docs.github.com/en/site-policy/github-terms/github-terms-of-service). Reuse rights can differ by contributor. No repository license is assumed for user-submitted text. | Evaluation only |
| Data.gov and OpenStreetMap | [Data.gov reuse](https://data.gov/privacy-policy/), and [OpenStreetMap ODbL and attribution](https://www.openstreetmap.org/copyright). | Evaluation only |
| Saved repo AX and UIA fixtures | The repository license covers fixture code and original fixture text. Application labels retain their owners' rights. The run does not open live apps or include the secure-field fixture. | By app |

## Planner public-grounding study

Checked on 2026-12-27 against the primary sources (the Hugging Face card and API licence tag, the paper, the code
repository). Only `train_ok` sets may reach a promoted planner model; `research_only` sets may be used in offline experiments only; the converter (`tools/public_grounding_convert.py`)
reads them from the converted pages listed above, renders them through tiny-grounder and writes nothing to git.
Details and results: [planner-public-grounding.md](planner-public-grounding.md).

| Dataset | Licence (card / repo) | Where the screens come from | Terms on training | SA / NC / ND | Decision |
|---|---|---|---|---|---|
| Screen2AX-Tree (`macpaw-research/Screen2AX-Tree`) | Apache-2.0 (card and HF tag); code repo `MacPaw/Screen2AX` MIT (with BLIP's BSD-3) | 1,127 macOS windows captured by MacPaw; the dataset names no apps | none | none | **train_ok**, converted (trees + our Gemma 4 teacher queries) |
| Screen2AX-Task (`macpaw-research/Screen2AX-Task`) | Apache-2.0 | macOS screenshots with a box and a command | none | none | train_ok, **not converted**: no accessibility tree |
| UiPad (`macpaw-research/UiPad`) | MIT (card, HF tag and `LICENSE`, MacPaw Way Ltd. 2024) | 352 screens of 63 macOS apps, ~68% with AX trees; built for the IASA Champ 2024 challenge | none | none | train_ok, **not converted** this round: 122 coordinate questions only |
| GroundCUA (`ServiceNow/GroundCUA`) | MIT (card, HF tag) | screenshots of 87 desktop applications with human-drawn element boxes | none ("broad academic and open source use"; MIT itself allows commercial use) | none | train_ok, **not converted**: boxes and labels, no tree, no state |
| AgentNet (`xlangai/AgentNet`) | MIT; README: "research, educational, and commercial purposes" | human computer-use trajectories (Windows, macOS, Ubuntu screenshots) | none; asks for an acknowledgement and no use of the name or logo as endorsement | none | train_ok, **not converted**: screenshots only, no tree |
| Mind2Web (`osunlp/Mind2Web`) | CC-BY-4.0 (card, HF tag); code `OSU-NLP-Group/Mind2Web` MIT | HTML snapshots of 137 real websites, crowdsourced tasks | none in the licence; the card's disclaimer says it was released "solely for research purposes" and the authors oppose harmful use; test splits must not be redistributed | BY only | **research_only**: allowed in offline planner experiments, never in a promoted or shipped planner model (`tools/planner_data_freeze.py` `PUBLIC_DATASET_RIGHTS`, `--check-promotable`). The page text belongs to the sites |
| DeskForge-1M (`docling-project/DeskForge-1M`) | MIT (card, HF tag) | 19 open-source Linux desktop applications in a synthetic desktop; instructions synthesized with Qwen3.6-27B | none | none | **train_ok** (`train` only; `test_app` stays an evaluation set), converted |
| OS-Atlas data (`OS-Copilot/OS-Atlas-data`) | card Apache-2.0, but the corpus aggregates Rico, SeeClick (Common Crawl pages), widget captioning and other sets under their own terms | mixed | upstream terms vary | upstream varies | **unclear, excluded** (and screenshots + boxes only) |
| GUIrilla-Task | CC-BY-NC-4.0 | macOS | non-commercial | NC | eval only (unchanged) |
