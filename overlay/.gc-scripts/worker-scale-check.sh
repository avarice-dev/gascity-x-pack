#!/usr/bin/env sh
# Paired scale_check for worker pools.
# Usage: worker-scale-check.sh <qualified-pool-target>
# Must NOT swallow bd errors as 0; let non-zero exit surface to reconciler.
set -eu

SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
# shellcheck source=lib-worker-env.sh
. "$SCRIPT_DIR/lib-worker-env.sh"

target="${1:?usage: worker-scale-check.sh <qualified-pool-target>}"

FILTER="
  [ .[]
    | $RUNNABLE_STEP_JQ
    | select(([(.labels // [])[] | ascii_downcase
              | select(. == \"hold:mayor\" or . == \"hold:external\")] | length) == 0)
  ] | length
"

OUT=$(gc_bd ready --include-ephemeral \
  --metadata-field "gc.routed_to=$target" \
  --unassigned --exclude-type=epic --json --limit=0) || exit $?
if [ -z "$OUT" ]; then
  echo "worker-scale-check: empty output from gc_bd ready for $target" >&2
  exit 1
fi
printf '%s\n' "$OUT" | jq -r "$FILTER"
