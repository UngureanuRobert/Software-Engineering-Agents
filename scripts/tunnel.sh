#!/usr/bin/env bash
# The SSH tunnel from the laptop to the model server on the pod, reopened whenever it drops (a dead tunnel in the
# middle of a benchmark fails the model calls while the pod is still billed). Model calls retry for about a minute,
# which covers a reconnect.
#
#   bash scripts/tunnel.sh <pod ip> <ssh port> [local port, default 11435]
#
# The pod's model server listens on 127.0.0.1:11434; ENGINEERING_AGENTS_OPENAI_BASE_URL=http://localhost:<local port>/v1.
set -uo pipefail

host="${1:?usage: tunnel.sh <pod ip> <ssh port> [local port]}"
port="${2:?usage: tunnel.sh <pod ip> <ssh port> [local port]}"
local_port="${3:-11435}"
key="${SSH_KEY:-$HOME/.ssh/id_ed25519}"

while true; do
  ssh -N \
    -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o ExitOnForwardFailure=yes \
    -o StrictHostKeyChecking=accept-new -o BatchMode=yes \
    -L "${local_port}:127.0.0.1:11434" "root@${host}" -p "$port" -i "$key"
  status=$?
  echo "$(date +%H:%M:%S) tunnel closed (exit $status); reconnecting in 5 s" >&2
  sleep 5
done
