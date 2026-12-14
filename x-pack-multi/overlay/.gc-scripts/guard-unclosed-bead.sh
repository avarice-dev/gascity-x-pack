#!/usr/bin/env sh
# Dual-provider Stop hook (Claude Stop / Antigravity Stop):
# auto-nudge/continue when a turn ends while this session holds an open step bead.
set -eu

SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
# shellcheck source=lib-worker-env.sh
. "$SCRIPT_DIR/lib-worker-env.sh"

INPUT=$(cat || true)
PROVIDER="claude"
if [ -n "$INPUT" ]; then
  PROVIDER=$(printf '%s' "$INPUT" | jq -r '
    if (.hookEventName != null or .terminationReason != null) then "antigravity" else "claude" end
  ' 2>/dev/null || echo "claude")
fi

allow_stop() {
  if [ "$PROVIDER" = "antigravity" ]; then
    printf '{"decision":"allow"}\n'
  fi
  exit 0
}

if [ "$PROVIDER" = "antigravity" ]; then
  TERM_REASON=$(printf '%s' "$INPUT" | jq -r '.terminationReason // ""' 2>/dev/null || true)
  case "$TERM_REASON" in
    USER_CANCELED|ERROR|MAX_TOKEN_BUDGET_EXCEEDED)
      allow_stop
      ;;
  esac
fi

_step_rc=0
ROW=$(find_active_step_bead) || _step_rc=$?

# Bounded consecutive-stop counter (reset on PostToolUse by reset-stop-counter.sh)
MAX_STOPS="${GC_STOP_HOOK_MAX:-1}"
SESS_KEY=$(printf '%s' "${GC_SESSION_ID:-${GC_SESSION_NAME:-default}}" | tr -c 'A-Za-z0-9_-' '_')
COUNTER_DIR="${XDG_RUNTIME_DIR:-${GC_CITY:-/tmp}}/gc-stop-counters"
mkdir -p "$COUNTER_DIR"
chmod 700 "$COUNTER_DIR" 2>/dev/null || true

if [ "$PROVIDER" = "antigravity" ]; then
  DECISION="continue"
else
  DECISION="block"
fi

if [ "$_step_rc" -eq 2 ]; then
  COUNTER="${COUNTER_DIR}/gc-stop-nudge-${SESS_KEY}-ambiguous"
  COUNT=0
  [ -f "$COUNTER" ] && COUNT=$(cat "$COUNTER" 2>/dev/null || echo 0)
  case "$COUNT" in ''|*[!0-9]*) COUNT=0 ;; esac
  if [ "$COUNT" -ge "$MAX_STOPS" ]; then
    rm -f "$COUNTER"
    allow_stop
  fi
  printf '%s\n' $((COUNT + 1)) > "$COUNTER"
  jq -cn --arg dec "$DECISION" \
    '{decision: $dec, reason: "Multiple in_progress step beads are assigned to this session (ambiguous active step). Inspect your assigned beads and resolve or close the completed step before stopping."}'
  exit 0
fi

[ "$_step_rc" -eq 0 ] || allow_stop

BEAD_ID=$(printf '%s' "$ROW" | jq -r '.id // empty')
BEAD_TITLE=$(printf '%s' "$ROW" | jq -r '.title // ""')

# No open step bead -> allow stop cleanly (always-on coordinators pass here)
[ -n "$BEAD_ID" ] || allow_stop

BEAD_KEY=$(printf '%s' "$BEAD_ID" | tr -c 'A-Za-z0-9_-' '_')
COUNTER="${COUNTER_DIR}/gc-stop-nudge-${SESS_KEY}-${BEAD_KEY}"

# block-work marked this claim: let this turn end. The marker is consumed so a
# resumed turn is guarded again unless it reports the blocker again.
BLOCKED_BY=$(printf '%s' "$ROW" | jq -r --arg key "$BLOCKED_CLAIM_KEY" '.metadata[$key] // ""')
if [ -n "$BLOCKED_BY" ] && [ "$BLOCKED_BY" = "$(claim_token)" ]; then
  gc_bd update "$BEAD_ID" --unset-metadata "$BLOCKED_CLAIM_KEY" >/dev/null \
    || echo "guard-unclosed-bead: could not clear blocker marker on $BEAD_ID" >&2
  rm -f "$COUNTER"
  allow_stop
fi

COUNT=0
[ -f "$COUNTER" ] && COUNT=$(cat "$COUNTER" 2>/dev/null || echo 0)
case "$COUNT" in ''|*[!0-9]*) COUNT=0 ;; esac

if [ "$COUNT" -ge "$MAX_STOPS" ]; then
  rm -f "$COUNTER"
  allow_stop
fi
printf '%s\n' $((COUNT + 1)) > "$COUNTER"

jq -cn --arg dec "$DECISION" --arg id "$BEAD_ID" --arg title "$BEAD_TITLE" \
  '{decision: $dec, reason: ("Continue working on in_progress bead " + $id + " (" + $title + "). Do not stop until the work is complete and you have run \"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work\" --outcome pass|fail|skipped \"<summary (>= 15 chars)>\", or \"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/block-work\" \"<reason (>= 10 chars)>\" if blocked.")}'
exit 0
