#!/usr/bin/env sh
# Paired work_query for worker pools.
# Usage: worker-work-query.sh <qualified-pool-target>
# Uses identical filter predicates to worker-scale-check.sh.
set -eu

SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
# shellcheck source=lib-worker-env.sh
. "$SCRIPT_DIR/lib-worker-env.sh"

target="${1:?usage: worker-work-query.sh <qualified-pool-target>}"

# Drop non-runnable types/control kinds (shared with lib-worker-env.sh) and dispatch holds.
FILTER="
  [ .[]
    | $RUNNABLE_STEP_JQ
    | select(([(.labels // [])[] | ascii_downcase
              | select(. == \"hold:mayor\" or . == \"hold:external\")] | length) == 0)
  ]
"

# Tier 1: crash recovery (in_progress assigned to this session)
for id in $(worker_identities); do
  if ! out=$(gc_bd list --include-ephemeral --status=in_progress --assignee="$id" --json --limit=0 2>/dev/null); then
    echo "worker-work-query: gc_bd list (in_progress) failed for $id" >&2
    exit 1
  fi
  if ! r=$(printf '%s\n' "$out" | jq -c "$FILTER | .[:1]" 2>/dev/null); then
    echo "worker-work-query: jq parse (in_progress) failed for $id" >&2
    exit 1
  fi
  if [ -n "$r" ] && [ "$r" != "[]" ]; then
    printf '%s\n' "$r"
    exit 0
  fi
done

# Tier 2: pre-assigned ready work
for id in $(worker_identities); do
  if ! out=$(gc_bd ready --include-ephemeral --assignee="$id" --json --limit=0 2>/dev/null); then
    echo "worker-work-query: gc_bd ready (assigned) failed for $id" >&2
    exit 1
  fi
  if ! r=$(printf '%s\n' "$out" | jq -c "$FILTER | .[:1]" 2>/dev/null); then
    echo "worker-work-query: jq parse (assigned) failed for $id" >&2
    exit 1
  fi
  if [ -n "$r" ] && [ "$r" != "[]" ]; then
    printf '%s\n' "$r"
    exit 0
  fi
done

# Tier 3: unassigned ready work routed to this pool/template
if ! out=$(gc_bd ready --include-ephemeral \
      --metadata-field "gc.routed_to=$target" \
      --unassigned --exclude-type=epic --json --limit=0 2>/dev/null); then
  echo "worker-work-query: gc_bd ready (routed) failed for $target" >&2
  exit 1
fi
if ! r=$(printf '%s\n' "$out" | jq -c "$FILTER" 2>/dev/null); then
  echo "worker-work-query: jq parse (routed) failed for $target" >&2
  exit 1
fi
if [ -n "$r" ] && [ "$r" != "[]" ]; then
  printf '%s\n' "$r"
  exit 0
fi

printf '[]\n'
