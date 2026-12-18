#!/bin/bash
# One invocation runs all four models in two slots. Set MODEL for a subset.
# OUT=runs/multimodel/web-2026-12-18 TASKS="wa-300 wa-387" bash runs/multimodel/run_web.sh
set -euo pipefail
cd "$(dirname "$0")/../.."
: "${OUT:?set OUT}" "${TASKS:?set TASKS}"
export MCP_TIMEOUT=180000
export PATH="$PWD/.venv/bin:$PATH"
exec .venv/bin/python -u -m tools.multimodel_web
