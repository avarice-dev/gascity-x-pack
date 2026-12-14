#!/usr/bin/env bash
set -euo pipefail

# Drive the bd pack's `gc dolt compact` (history flatten + bare GC) against
# the external Dolt SQL server named by city.toml [dolt].
#
# The bd command classifies a loopback host as a gc-managed local runtime and
# skips when no managed runtime state is found. GC_DOLT_MANAGED_LOCAL=0 with an
# explicit host/port is its documented escape hatch for an external server on a
# local address; this wrapper supplies both from city.toml so the full
# threshold-gated flatten and shared-history-guarded bare GC run unchanged.

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-${GC_STORE_ROOT:-$(cd "$(dirname "$0")/../../.." && pwd)}}}"
PACK_DIR="${GC_PACK_DIR:-$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)}"

read -r DOLT_HOST DOLT_PORT < <(PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PACK_DIR/assets" uv run --no-project python - "$CITY_DIR" <<'PY'
import sys
from pathlib import Path

from city_dolt import endpoint

print(" ".join(endpoint(Path(sys.argv[1]))))
PY
)

export GC_CITY_PATH="$CITY_DIR"
export GC_DOLT_MANAGED_LOCAL=0
export GC_DOLT_HOST="$DOLT_HOST"
export GC_DOLT_PORT="$DOLT_PORT"

exec gc dolt compact "$@"
