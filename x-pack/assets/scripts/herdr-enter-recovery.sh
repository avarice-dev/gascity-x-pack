#!/usr/bin/env sh
# Single-shot recovery for Gas City v1.5.1, triggered by session.woke.
# Fast-exit 0 when no herdr runtime markers exist so ACP wakes skip spawning.
set -eu
CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-${GC_STORE_ROOT:-.}}}"
found=0
for marker in "$CITY_DIR"/.gc/runtime/herdr*; do
  if [ -e "$marker" ]; then
    found=1
    break
  fi
done
[ "$found" -eq 1 ] || exit 0
PACK_ROOT=$(cd "$(dirname "$0")/../.." && pwd)
GC_HERDR_RECOVERY_ORDER=1 exec "$PACK_ROOT/commands/herdr-recover/run.sh" --apply
