# explore128 results

Outcomes are joined exclusively from `scores.jsonl` (`score >= 1`); harness completion bits are not inputs.
The paired unit is task x agent. Intervals are percentile 95% family-cluster bootstrap intervals (10,000 replicates unless noted), resampling all cells of a family with replacement.

## Primary endpoints

| endpoint | estimate | CI low | CI high | families | notes |
|---|---:|---:|---:|---:|---|
| official success difference, grounder − pw-mcp | -2.000 pp | -14.583 pp | 8.333 pp | 24 | |
| token ratio R (input/official win, grounder ÷ pw-mcp) | 1.459 | 0.874 | 2.248 | 24 | |

Positive success differences favor grounder. R < 1 favors grounder on total input per official success; failed attempts remain in each input numerator.

## Secondary endpoints

| metric | grounder total | grounder mean | pw-mcp total | pw-mcp mean | paired mean difference | CI low | CI high |
|---|---:|---:|---:|---:|---:|---:|---:|
| tool calls | 871.0 | 17.42 | 734.0 | 14.68 | 2.740 | -1.692 | 7.771 |
| tool errors | 141.0 | 2.82 | 32.0 | 0.64 | 2.180 | 0.904 | 3.854 |
| wall seconds | 4,330.4 | 86.61 | 3,268.0 | 65.36 | 21.248 | 1.930 | 49.325 |

## Token composition

| arm | total input | uncached input | cache read | cache creation | output |
|---|---:|---:|---:|---:|---:|
| grounder | 34,013,481 | 1,410,675 | 31,707,940 | 894,866 | 145,213 |
| pw-mcp | 24,023,105 | 1,301,140 | 21,930,971 | 790,994 | 109,528 |

## Coverage and official statuses

- attempts: 100 in 50 complete task x agent cells
- tasks: 25; families: 24; agents: 2
- grounder official statuses: failure: 17, success: 33
- pw-mcp official statuses: failure: 16, success: 34
