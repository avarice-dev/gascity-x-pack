#!/usr/bin/env sh
# Single-shot recovery for Gas City v1.5.1, triggered by session.woke.
set -eu
PACK_ROOT=$(cd "$(dirname "$0")/../.." && pwd)
GC_HERDR_RECOVERY_ORDER=1 exec "$PACK_ROOT/commands/herdr-recover/run.sh" --apply
