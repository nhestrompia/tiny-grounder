#!/bin/bash
set -euo pipefail
: "${MACVM_KEY:?set MACVM_KEY to the VM SSH private key path}"
: "${MACVM_HOST:?set MACVM_HOST to the VM host address}"
: "${MACVM_KNOWN_HOSTS:?set MACVM_KNOWN_HOSTS to the VM known_hosts file}"
USER_NAME=${MACVM_USER:-testtt}
SSH_OPTS=(-o "UserKnownHostsFile=$MACVM_KNOWN_HOSTS" -o BatchMode=yes -o ConnectTimeout=8 -i "$MACVM_KEY")
mode=exec
if [[ $# -gt 0 && ( "$1" == exec || "$1" == put || "$1" == get ) ]]; then
  mode=$1
  shift
fi
case "$mode" in
  exec)
    [[ $# -gt 0 ]] || { echo "vmssh exec needs a remote command" >&2; exit 2; }
    remote=""
    printf -v remote '%q ' "$@"
    exec ssh "${SSH_OPTS[@]}" "$USER_NAME@$MACVM_HOST" "$remote"
    ;;
  put)
    [[ $# -eq 2 ]] || { echo "vmssh put LOCAL REMOTE" >&2; exit 2; }
    exec scp "${SSH_OPTS[@]}" -- "$1" "$USER_NAME@$MACVM_HOST:$2"
    ;;
  get)
    [[ $# -eq 2 ]] || { echo "vmssh get REMOTE LOCAL" >&2; exit 2; }
    exec scp "${SSH_OPTS[@]}" -- "$USER_NAME@$MACVM_HOST:$1" "$2"
    ;;
esac
