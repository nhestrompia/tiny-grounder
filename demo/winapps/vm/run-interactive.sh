#!/usr/bin/env bash
set -euo pipefail
IFS=$'\n\t'

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
# shellcheck source=runs/windows/utm/_common.sh
source "$SCRIPT_DIR/_common.sh"

usage() {
  cat >&2 <<EOF2
Usage: $0 [--name NAME] [--timeout SECONDS]

Run C:\\tg\\tools\\uia_live_check.py through a scheduled task in the signed-in interactive
Windows session, wait for completion, and copy live.out.txt/live.err.txt/live.exit.txt into
runs/windows/results/. SSH sessions themselves cannot drive UI Automation.
EOF2
}

NAME="uia-live-check"
TIMEOUT=480
SCRIPT="C:\\tg\\tools\\uia_live_check.py"
UPLOAD=""
while (( $# > 0 )); do
  case "$1" in
    --name)
      (( $# >= 2 )) || { usage; exit 2; }
      NAME="$2"; shift 2
      ;;
    --timeout)
      (( $# >= 2 )) || { usage; exit 2; }
      TIMEOUT="$2"; shift 2
      ;;
    --script)
      (( $# >= 2 )) || { usage; exit 2; }
      SCRIPT="$2"; shift 2
      ;;
    --upload)
      (( $# >= 2 )) || { usage; exit 2; }
      UPLOAD="$2"; shift 2
      ;;
    -h|--help)
      usage; exit 0
      ;;
    *) usage; exit 2 ;;
  esac
done
[[ "$TIMEOUT" =~ ^[0-9]+$ ]] || { usage; exit 2; }

tg_generate_key
tg_resolve_connection

results_dir="$TG_REPO_ROOT/runs/windows/results"
mkdir -p "$results_dir"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
safe_name="$(printf '%s' "$NAME" | tr -c 'A-Za-z0-9_.-' '-')"
base="$results_dir/${stamp}-${safe_name}"

workdir="$(mktemp -d "${TMPDIR:-/tmp}/tg-uia-live.XXXXXX")"
trap 'rm -rf "$workdir"' EXIT
if [[ -n "$UPLOAD" ]]; then
  SCRIPT="C:\\tg-scratch\\probe.py"
fi
cat >"$workdir/live-run.cmd" <<CMD
@echo off
setlocal
set PYTHONPATH=C:\tg
set PY=C:\Program Files\Python312-arm64\python.exe
if not exist "%PY%" set PY=C:\Program Files\Python312\python.exe
if exist C:\tg-scratch\live.done.txt del /f /q C:\tg-scratch\live.done.txt
if exist C:\tg-scratch\live.exit.txt del /f /q C:\tg-scratch\live.exit.txt
"%PY%" $SCRIPT > C:\tg-scratch\live.out.txt 2> C:\tg-scratch\live.err.txt
echo %ERRORLEVEL% > C:\tg-scratch\live.exit.txt
echo done > C:\tg-scratch\live.done.txt
CMD

printf '[utm] uploading interactive-session launcher\n'
tg_remote_powershell "New-Item -ItemType Directory -Force -Path 'C:\tg-scratch' | Out-Null; if (Test-Path 'C:\tg-scratch\live.done.txt') { Remove-Item 'C:\tg-scratch\live.done.txt' -Force }"
tg_scp "$workdir/live-run.cmd" "$VM_USER@$VM_IP_VALUE:C:/tg-scratch/live-run.cmd"
if [[ -n "$UPLOAD" ]]; then
  tg_scp "$UPLOAD" "$VM_USER@$VM_IP_VALUE:C:/tg-scratch/probe.py"
fi

printf '[utm] starting uia_live_check in the interactive console session\n'
remote_ps='& schtasks.exe /create /tn tg-live-check /tr C:\tg-scratch\live-run.cmd /sc once /st 23:59 /it /f | Out-Null; & schtasks.exe /run /tn tg-live-check | Out-Null'
tg_remote_powershell "$remote_ps"

printf '[utm] waiting for live.done.txt\n'
wait_ps="\$deadline=(Get-Date).AddSeconds($TIMEOUT); while ((Get-Date) -lt \$deadline) { if (Test-Path 'C:\tg-scratch\live.done.txt') { exit 0 }; Start-Sleep -Milliseconds 500 }; exit 3"
set +e
tg_remote_powershell "$wait_ps"
wait_status=$?
set -e
if (( wait_status != 0 )); then
  printf '[utm] timed out waiting for interactive checker\n' >&2
  exit 4
fi

set +e
tg_scp "$VM_USER@$VM_IP_VALUE:C:/tg-scratch/live.out.txt" "$base.stdout.txt"
out_status=$?
tg_scp "$VM_USER@$VM_IP_VALUE:C:/tg-scratch/live.err.txt" "$base.stderr.txt"
err_status=$?
tg_scp "$VM_USER@$VM_IP_VALUE:C:/tg-scratch/live.exit.txt" "$base.exit.txt"
exit_copy_status=$?
set -e
(( out_status == 0 && err_status == 0 && exit_copy_status == 0 )) || { printf '[utm] failed to copy checker output\n' >&2; exit 5; }

status="$(tr -d '\r\n ' <"$base.exit.txt")"
printf '[utm] checker exit status: %s\n' "$status"
printf '[utm] stdout: %s\n' "$base.stdout.txt"
printf '[utm] stderr: %s\n' "$base.stderr.txt"
exit "$status"
