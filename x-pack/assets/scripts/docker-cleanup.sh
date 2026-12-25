#!/usr/bin/env bash
set -euo pipefail

# Scheduled safety-net cleanup for rootless Docker in Gas City.
# Never kills active/running containers. By default, prunes ONLY resources
# labeled gc.managed=true (stopped/exited/dead containers and unused networks).
# Set GC_DOCKER_PRUNE_UNLABELED=1 to opt into pruning unlabeled stopped
# containers, networks, dangling images, and build cache older than 24h.

# Derive Docker endpoint from XDG_RUNTIME_DIR, falling back to this user's rootless socket.
if [ -z "${DOCKER_HOST:-}" ]; then
  _sock="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/docker.sock"
  if [ -S "$_sock" ]; then
    export DOCKER_HOST="unix://${_sock}"
  fi
  unset _sock
fi
PRUNE_UNLABELED="${GC_DOCKER_PRUNE_UNLABELED:-0}"

if ! command -v docker >/dev/null 2>&1; then
  echo "docker-cleanup: docker binary not found; skipping"
  exit 0
fi

if ! docker info >/dev/null 2>&1; then
  echo "docker-cleanup: docker daemon unreachable (${DOCKER_HOST:-default context}); skipping"
  exit 0
fi

# 1. Remove stopped/exited/dead containers and unused networks labeled gc.managed=true
rc=0
if ! docker container prune -f --filter "label=gc.managed=true" >/dev/null; then
  echo "docker-cleanup: container prune (gc.managed=true) failed" >&2
  rc=1
fi
if ! docker network prune -f --filter "label=gc.managed=true" >/dev/null; then
  echo "docker-cleanup: network prune (gc.managed=true) failed" >&2
  rc=1
fi

# 2. Optional host-wide unlabeled pruning (explicit opt-in only)
if [ "$PRUNE_UNLABELED" = "1" ] || [ "$PRUNE_UNLABELED" = "true" ]; then
  docker container prune -f --filter "until=24h" >/dev/null || { echo "docker-cleanup: unlabeled container prune failed" >&2; rc=1; }
  docker network prune -f --filter "until=24h" >/dev/null || { echo "docker-cleanup: unlabeled network prune failed" >&2; rc=1; }
  docker image prune -f --filter "until=24h" >/dev/null || { echo "docker-cleanup: unlabeled image prune failed" >&2; rc=1; }
  docker builder prune -f --filter "until=24h" >/dev/null || { echo "docker-cleanup: unlabeled builder prune failed" >&2; rc=1; }
fi

if [ "$rc" -ne 0 ]; then
  exit "$rc"
fi
echo "docker-cleanup: completed at $(date -u +%Y-%m-%dT%H:%M:%SZ) (unlabeled=$PRUNE_UNLABELED)"
