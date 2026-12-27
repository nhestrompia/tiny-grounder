#!/bin/zsh
# Rebuild cascade labels and apply the split guard. Run from the repo root.
#   CASCADE_SOURCE=<checkout holding runs/planner-data and runs/planner-ft> planner/cascade/build_labels.sh [OUT]
set -e
FT=${CASCADE_SOURCE:?set CASCADE_SOURCE to the checkout whose runs/ hold the native Haiku data}
OUT=${1:-runs/planner-cascade/labels}
(cd planner && uv run python -m grounder_planner.cascade_labels build --ft-root $FT --out ../$OUT > /dev/null)
uv run python -m tools.split_guard $OUT/guard-input.jsonl --inventory $FT/runs/planner-data/inventory --report $OUT/guard-report.jsonl || true
(cd planner && uv run python -m grounder_planner.cascade_labels guard --out ../$OUT --report ../$OUT/guard-report.jsonl)
