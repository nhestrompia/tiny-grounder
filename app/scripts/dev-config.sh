#!/usr/bin/env bash
# Make this Mac's Grounder Voice a developer build: write app-dev.json next to the engine's files
# (~/Library/Application Support/GrounderVoice/). With it the app starts the engine on a VM
# (`--target win-vm --no-local`) and only drives this computer after you pick "This computer" in Settings and confirm.
#
#   app/scripts/dev-config.sh /path/to/checkout [win-vm|mac-vm]
#
# The checkout must hold tools/vm_mcp.py and a root .venv (the VM relay). The VM's ssh settings come from your
# WINVM_* / MACVM_* environment when set, else the benchmark defaults under <checkout>/runs/... are used.
# Only paths and host names are written; no keys or passwords. Delete the file to go back to a normal build.
set -euo pipefail
REPO="$(cd "${1:?usage: dev-config.sh <checkout with tools/vm_mcp.py> [win-vm|mac-vm]}" && pwd)"
TARGET_VM="${2:-win-vm}"
[ -f "$REPO/tools/vm_mcp.py" ] && [ -x "$REPO/.venv/bin/python" ] || { echo "$REPO needs tools/vm_mcp.py and .venv/bin/python" >&2; exit 1; }
STATE="${GROUNDER_VOICE_STATE_DIR:-$HOME/Library/Application Support/GrounderVoice}"
mkdir -p "$STATE" && chmod 700 "$STATE"
MAIN="$(git -C "$REPO" worktree list --porcelain | awk 'NR==1{print $2}')"
win_key="${WINVM_KEY:-$MAIN/runs/windows/utm/ssh/id_ed25519}"
mac_key="${MACVM_KEY:-$MAIN/runs/macvm/ssh/id_ed25519}"
python3 - "$STATE/app-dev.json" "$TARGET_VM" "$REPO" \
  "${WINVM_HOST:-192.168.64.2}" "$win_key" "${WINVM_KNOWN_HOSTS:-$(dirname "$win_key")/known_hosts}" \
  "${MACVM_HOST:-192.168.65.2}" "$mac_key" "${MACVM_KNOWN_HOSTS:-$(dirname "$mac_key")/known_hosts}" <<'PY'
import json, os, sys
out, target, repo, wh, wk, wkh, mh, mk, mkh = sys.argv[1:]
cfg = {
    "default_target": target,
    "env": {"GROUNDER_VOICE_REPO": repo, "WINVM_HOST": wh, "WINVM_KEY": wk, "WINVM_KNOWN_HOSTS": wkh,
            "MACVM_HOST": mh, "MACVM_KEY": mk, "MACVM_KNOWN_HOSTS": mkh},
    "args": [],
    "engine": [],
}
for k in ("WINVM_KEY", "MACVM_KEY"):
    if not os.path.exists(cfg["env"][k]):
        print(f"warning: {k} {cfg['env'][k]} does not exist", file=sys.stderr)
with open(out, "w") as f:
    json.dump(cfg, f, indent=2)
os.chmod(out, 0o600)
print(f"wrote {out} (default target {target})")
PY
