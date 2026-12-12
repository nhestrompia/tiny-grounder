#!/usr/bin/env bash
# Shared helpers for the UTM Windows guest scripts. This file is not executable on its own.

set -euo pipefail
IFS=$'\n\t'

TG_UTM_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
TG_REPO_ROOT="$(cd -- "$TG_UTM_ROOT/../../.." && pwd -P)"
export TG_REPO_ROOT
TG_SHARED_UTM_ROOT="${TG_UTM_SHARED_ROOT:-$HOME/Projects/tiny-grounder/runs/windows/utm}"
TG_KEY_ROOT="$TG_UTM_ROOT"
if [[ -f "$TG_SHARED_UTM_ROOT/ssh/id_ed25519" ]]; then
  TG_KEY_ROOT="$TG_SHARED_UTM_ROOT"
fi
TG_KEY="$TG_KEY_ROOT/ssh/id_ed25519"
TG_PUBLIC_KEY="$TG_KEY_ROOT/ssh/id_ed25519.pub"
TG_KNOWN_HOSTS="$TG_KEY_ROOT/ssh/known_hosts"
TG_CONFIG="${TG_UTM_CONFIG:-$TG_UTM_ROOT/vm.env}"
if [[ ! -f "$TG_CONFIG" && -f "$TG_SHARED_UTM_ROOT/vm.env" ]]; then
  TG_CONFIG="$TG_SHARED_UTM_ROOT/vm.env"
fi

tg_generate_key() {
  mkdir -p "$TG_KEY_ROOT/ssh"
  chmod 700 "$TG_KEY_ROOT/ssh"
  if [[ ! -f "$TG_KEY" ]]; then
    if [[ -f "$TG_PUBLIC_KEY" ]]; then
      printf 'incomplete SSH key pair: %s exists but %s is missing\n' "$TG_PUBLIC_KEY" "$TG_KEY" >&2
      printf 'move the orphan public key away, then rerun this script\n' >&2
      return 1
    fi
    printf '[utm] generating a dedicated ed25519 SSH key in %s\n' "$TG_UTM_ROOT/ssh"
    (umask 077 && ssh-keygen -q -t ed25519 -N '' -C 'tiny-grounder-utm' -f "$TG_KEY")
  fi
  if [[ ! -f "$TG_PUBLIC_KEY" ]]; then
    ssh-keygen -y -f "$TG_KEY" > "$TG_PUBLIC_KEY"
  fi
  chmod 600 "$TG_KEY"
  chmod 644 "$TG_PUBLIC_KEY"
}

tg_load_config() {
  VM_NAME="${VM_NAME:-}"
  VM_IP="${VM_IP:-}"
  VM_USER="${VM_USER:-}"
  VM_PORT="${VM_PORT-}"
  [[ -f "$TG_CONFIG" ]] || return 0
  local line key value
  while IFS= read -r line || [[ -n "$line" ]]; do
    case "$line" in
      ''|'#'*) continue ;;
    esac
    [[ "$line" == *=* ]] || continue
    key="${line%%=*}"
    value="${line#*=}"
    case "$key" in
      VM_NAME) [[ -n "$VM_NAME" ]] || VM_NAME="$value" ;;
      VM_IP) [[ -n "$VM_IP" ]] || VM_IP="$value" ;;
      VM_USER) [[ -n "$VM_USER" ]] || VM_USER="$value" ;;
      VM_PORT) [[ -n "$VM_PORT" ]] || VM_PORT="$value" ;;
    esac
  done < "$TG_CONFIG"
  VM_PORT="${VM_PORT:-22}"
}

tg_find_vm_ip() {
  tg_load_config
  if [[ -n "$VM_IP" ]]; then
    printf '%s\n' "$VM_IP"
    return 0
  fi
  local utmctl=""
  if command -v utmctl >/dev/null 2>&1; then
    utmctl="$(command -v utmctl)"
  elif [[ -x /Applications/UTM.app/Contents/MacOS/utmctl ]]; then
    utmctl="/Applications/UTM.app/Contents/MacOS/utmctl"
  fi
  if [[ -n "$utmctl" && -n "$VM_NAME" ]]; then
    local output ip
    output="$("$utmctl" ip-address "$VM_NAME" 2>/dev/null || true)"
    ip="$(printf '%s\n' "$output" | awk '/^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$/ {print; exit}')"
    if [[ -n "$ip" ]]; then
      printf '%s\n' "$ip"
      return 0
    fi
  fi
  cat >&2 <<EOF2
Could not determine the Windows VM IP address.
Copy runs/windows/utm/vm.env.example to runs/windows/utm/vm.env and fill VM_IP and VM_USER
from the bootstrap summary, or fill VM_NAME exactly as it appears in UTM.
EOF2
  return 1
}

tg_resolve_connection() {
  tg_load_config
  VM_IP_VALUE="$(tg_find_vm_ip)"
  if [[ -z "$VM_USER" ]]; then
    printf 'VM_USER is empty; fill it in %s from the bootstrap summary\n' "$TG_CONFIG" >&2
    return 1
  fi
  if [[ ! "$VM_PORT" =~ ^[0-9]+$ ]] || (( VM_PORT < 1 || VM_PORT > 65535 )); then
    printf 'VM_PORT must be an integer from 1 to 65535, got %s\n' "$VM_PORT" >&2
    return 1
  fi
}

tg_ssh() {
  ssh \
    -i "$TG_KEY" \
    -p "$VM_PORT" \
    -o IdentitiesOnly=yes \
    -o ConnectTimeout=8 \
    -o StrictHostKeyChecking=accept-new \
    -o UserKnownHostsFile="$TG_KNOWN_HOSTS" \
    "$VM_USER@$VM_IP_VALUE" \
    "$@"
}

tg_scp() {
  scp \
    -i "$TG_KEY" \
    -P "$VM_PORT" \
    -o IdentitiesOnly=yes \
    -o ConnectTimeout=8 \
    -o StrictHostKeyChecking=accept-new \
    -o UserKnownHostsFile="$TG_KNOWN_HOSTS" \
    "$@"
}

tg_remote_powershell() {
  local script="$1"
  local encoded
  encoded="$(printf '%s' "$script" | python3 -c 'import base64,sys; print(base64.b64encode(sys.stdin.read().encode("utf-16le")).decode("ascii"))')"
  tg_ssh powershell -NoProfile -ExecutionPolicy Bypass -EncodedCommand "$encoded"
}
