#!/bin/bash
set -u
ROOT=/Users/nhestrompia/Projects/tiny-grounder
DRIVER=/Users/nhestrompia/Projects/tiny-grounder-wincost/tools/run_windows_ab_r59.py
BUSY="$ROOT/runs/windows/VM_BUSY.txt"
finish() { printf '%s\n' idle > "$BUSY"; }
trap finish EXIT INT TERM
while true; do
  python3 "$DRIVER"
  rc=$?
  if [ "$rc" -eq 0 ]; then exit 0; fi
  if [ "$rc" -eq 2 ]; then
    echo "quota abort; retrying the incomplete schedule after 20 minutes"
    sleep 1200
    continue
  fi
  echo "A/B driver stopped with rc=$rc"
  exit "$rc"
done
