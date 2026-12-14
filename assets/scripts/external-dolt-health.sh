#!/usr/bin/env sh
set -eu
PACK_ROOT="${GC_PACK_DIR:-$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)}"
exec "$PACK_ROOT/commands/dolt-status/run.sh" --json
