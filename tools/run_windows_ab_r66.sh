#!/bin/bash
set -u
ROOT=/Users/nhestrompia/Projects/tiny-grounder
DRIVER=/Users/nhestrompia/Projects/tiny-grounder-wincost/tools/run_windows_ab_r66.py
BUSY="$ROOT/runs/windows/VM_BUSY.txt"
PINNED=/Users/nhestrompia/Projects/tiny-grounder-ab-r66
PYTHON="$PINNED/.venv/bin/python"
if [ -L "$PINNED/.venv" ] || [ ! -x "$PYTHON" ]; then
  echo "r66 requires a real independent .venv in $PINNED"
  exit 4
fi
if [ "$(tail -n 1 "$BUSY" 2>/dev/null)" != "idle" ]; then
  echo "VM_BUSY.txt must say idle before starting r66"
  exit 4
fi
printf '%s\n' 'busy: ab-r66' >> "$BUSY"
finish() { printf '%s\n' idle >> "$BUSY"; }
trap finish EXIT
trap 'exit 130' INT TERM
while true; do
  "$PYTHON" "$DRIVER"
  rc=$?
  if [ "$rc" -eq 0 ]; then exit 0; fi
  if [ "$rc" -eq 2 ]; then
    echo "quota abort; retrying the incomplete schedule after 20 minutes"
    sleep 1200
    continue
  fi
  echo "W/N driver stopped with rc=$rc"
  exit "$rc"
done
