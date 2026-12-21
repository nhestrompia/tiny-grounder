#!/usr/bin/env bash
set -euo pipefail
IFS=$'\n\t'

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
# shellcheck source=runs/windows/utm/_common.sh
source "$SCRIPT_DIR/_common.sh"

BUILD_FIXTURE=0
case "${1:-}" in
  --build-fixture)
    BUILD_FIXTURE=1
    shift
    ;;
  '') ;;
  *)
    printf 'Usage: %s [--build-fixture]\n' "$0" >&2
    exit 2
    ;;
esac
if (( $# != 0 )); then
  printf 'Usage: %s [--build-fixture]\n' "$0" >&2
  exit 2
fi

tg_generate_key
tg_resolve_connection

printf '[utm] staging grounder, grounder_tool, tools and the Windows fixture\n'
workdir="$(mktemp -d "${TMPDIR:-/tmp}/tg-utm-sync.XXXXXX")"
trap 'rm -rf "$workdir"' EXIT
stage="$workdir/stage"
archive="$workdir/tg-upload.tar.gz"
mkdir -p "$stage/tools"

python3 - "$TG_REPO_ROOT" "$stage" <<'PY'
from __future__ import annotations

import shutil
import sys
from pathlib import Path

repo = Path(sys.argv[1]).resolve()
stage = Path(sys.argv[2]).resolve()
ignored_names = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".build", ".venv", "bin", "obj"}


def ignore(_directory: str, names: list[str]) -> set[str]:
    return {
        name
        for name in names
        if name in ignored_names or name.endswith((".pyc", ".pyo", ".DS_Store"))
    }


for package in ("grounder", "grounder_tool"):
    shutil.copytree(repo / package, stage / package, ignore=ignore)
for filename in ("pyproject.toml", "LICENSE"):
    shutil.copy2(repo / filename, stage / filename)
shutil.copy2(repo / "tools" / "uia_live_check.py", stage / "tools" / "uia_live_check.py")
PY

COPYFILE_DISABLE=1 tar -C "$stage" -czf "$archive" grounder grounder_tool tools pyproject.toml LICENSE

printf '[utm] preparing C:\\tg-scratch on the guest\n'
tg_remote_powershell "New-Item -ItemType Directory -Force -Path 'C:\tg-scratch' | Out-Null"

printf '[utm] uploading sync archive and receiver\n'
tg_scp "$archive" "$VM_USER@$VM_IP_VALUE:C:/tg-scratch/tg-upload.tar.gz"
tg_scp "$SCRIPT_DIR/sync-guest.ps1" "$VM_USER@$VM_IP_VALUE:C:/tg-scratch/sync-guest.ps1"

printf '[utm] extracting into C:\\tg and verifying required files\n'
tg_remote_powershell "& 'C:\tg-scratch\sync-guest.ps1' -ArchivePath 'C:\tg-scratch\tg-upload.tar.gz' -TargetRoot 'C:\tg'"

printf '[utm] refreshing pinned Python runtime dependencies\n'
tg_scp "$SCRIPT_DIR/bootstrap.ps1" "$VM_USER@$VM_IP_VALUE:C:/tg-bootstrap/bootstrap.ps1"
tg_remote_powershell "& 'C:\tg-bootstrap\bootstrap.ps1' -PythonDepsOnly"

if (( BUILD_FIXTURE )); then
  printf '[utm] building the WinForms fixture with the pinned Microsoft .NET SDK\n'
  tg_remote_powershell "& 'C:\tg-bootstrap\bootstrap.ps1' -BuildFixture"
fi

printf '[utm] sync complete\n'
