#!/usr/bin/env bash
# notify-mayor-on-workflow-close — nudge mayor when a workflow root bead
# closes (pass or fail) or a workflow drain/finalize step closes with fail.
# Uses a persisted gc events --after <seq> cursor + bounded retry queue.
# Uses `gc session nudge` (zero `gc mail` dependency).
set -euo pipefail

if ! command -v jq >/dev/null 2>&1; then
    echo "notify-mayor-on-workflow-close: jq is required but not found in PATH" >&2
    exit 1
fi

CITY="${GC_CITY_PATH:-${GC_CITY:-${GC_STORE_ROOT:-.}}}"
GC_BIN="${GC_BIN:-gc}"
# shellcheck disable=SC2034
LOOKBACK="${GC_NOTIFY_WF_LOOKBACK:-5m}"
RETENTION="${GC_NOTIFY_WF_RETENTION:-2h}"
MAX_SEND_RETRIES="${GC_NOTIFY_WF_MAX_SEND_RETRIES:-3}"
MAX_EMPTY_RETRIES="${GC_NOTIFY_WF_MAX_EMPTY_RETRIES:-3}"
RETRY_TTL_SECONDS="${GC_NOTIFY_WF_RETRY_TTL_SECONDS:-7200}"
RECIPIENT="${GC_NOTIFY_WF_RECIPIENT:-}"
# shellcheck source=lib-session-aliases.sh
. "$(dirname "$0")/lib-session-aliases.sh"

STATE_DIR="${GC_PACK_STATE_DIR:-${GC_CITY_RUNTIME_DIR:-$CITY/.gc/runtime}/packs/${GC_PACK_NAME:-x-pack}}"
STATE_FILE="$STATE_DIR/notify-mayor-on-workflow-close-state.json"
mkdir -p "$STATE_DIR"

LOCK_FILE="$STATE_DIR/notify-mayor-on-workflow-close.lock"
if [ -z "${_GC_NOTIFY_WF_LOCKED:-}" ] && command -v flock >/dev/null 2>&1; then
    exec env _GC_NOTIFY_WF_LOCKED=1 flock -w "${GC_NOTIFY_WF_LOCK_WAIT:-30}" -o -E 0 "$LOCK_FILE" bash "$0" "$@"
fi

duration_to_seconds() {
    case "$1" in
        *h) echo $(( ${1%h} * 3600 )) ;;
        *m) echo $(( ${1%m} * 60 )) ;;
        *s) echo "${1%s}" ;;
        *)  echo "$1" ;;
    esac
}

# Load or migrate state: {last_seq, sent: {id: iso}, pending: [id], retries: {id: int}, first_seen: {id: epoch}}
RAW_STATE=""
if [ -f "$STATE_FILE" ]; then
    RAW_STATE="$(cat "$STATE_FILE")"
fi
if [ -z "$RAW_STATE" ]; then
    STATE='{"last_seq":null,"sent":{},"pending":[],"retries":{},"first_seen":{}}'
else
    STATE="$(printf '%s' "$RAW_STATE" | jq -c '
        if type != "object" then
            {"last_seq":null,"sent":{},"pending":[],"retries":{},"first_seen":{}}
        elif has("sent") and has("last_seq") then
            . + {pending: (.pending // []), retries: (.retries // {}), first_seen: (.first_seen // {})}
        else
            {"last_seq":null,"sent":.,"pending":[],"retries":{},"first_seen":{}}
        end
    ' 2>/dev/null || printf '{"last_seq":null,"sent":{},"pending":[],"retries":{},"first_seen":{}}')"
fi

LAST_SEQ="$(printf '%s' "$STATE" | jq -r '.last_seq // empty')"

# shellcheck source=lib-notification-events.sh
. "$(dirname "$0")/lib-notification-events.sh"
load_notification_events bead.closed || {
    echo "notify-mayor-on-workflow-close: event replay failed" >&2
    exit 1
}

if ! RIGS_JSON="$("$GC_BIN" --city "$CITY" rig list --json)"; then
    echo "notify-mayor-on-workflow-close: gc rig list failed" >&2
    exit 1
fi

set_rig_args() {
    RIG_ARG1=""
    RIG_ARG2=""
    [ -n "$RIGS_JSON" ] || return 0
    _prefix="${1%%-*}"
    [ -n "$_prefix" ] && [ "$_prefix" != "$1" ] || return 0
    _rig="$(printf '%s' "$RIGS_JSON" \
        | jq -r --arg p "$_prefix" '(.rigs // [])[] | select(.prefix == $p and (.hq != true)) | .name' 2>/dev/null \
        | head -1)"
    if [ -n "$_rig" ]; then
        RIG_ARG1="--rig"
        RIG_ARG2="$_rig"
    fi
}

NEW_IDS=""
if [ -n "$EVENTS" ]; then
    if ! NEW_IDS="$(printf '%s\n' "$EVENTS" \
        | jq -r --argjson last_seq "${LAST_SEQ:-0}" '
                 select(.type == "bead.closed" and (.seq // 0) > $last_seq)
                 | (.payload.bead // .payload) as $b
                 | select(($b.labels // [] | index("order-tracking")) == null)
                 | (($b.metadata."gc.kind" // "") | ascii_downcase) as $kind
                 | (($b.metadata."gc.outcome" // "") | ascii_downcase) as $outcome
                 | ($b.metadata."gc.formula_name" // $b.title // "") as $fname
                 | ($b.metadata."gc.step_id" // "") as $step
                 | select(
                     ($kind == "workflow" and (
                         $outcome == "fail"
                         or ($fname != "compound-work" and $fname != "compound-work-item" and $fname != "docs-sweep-edit" and $fname != "simplify-sweep-item")
                     ))
                     or ($outcome == "fail" and (
                         $kind == "drain"
                         or $kind == "workflow-finalize"
                         or $kind == "scope-check"
                         or ($step | test("^(drain|finalize|implement|implement-same-session|apply-edits|integrate-implementation|integrate-items)$"))
                     ))
                   )
                 | $b.id // empty' \
        | sort -u)"; then
        echo "notify-mayor-on-workflow-close: jq filter failed on events JSONL" >&2
        exit 1
    fi
fi

PENDING_IDS="$(printf '%s' "$STATE" | jq -r '.pending[]? // empty')"
CANDIDATE_IDS="$(printf '%s\n%s\n' "$PENDING_IDS" "$NEW_IDS" | awk 'NF' | sort -u)"

NOW="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
NOW_EPOCH="$(date -u +%s)"
NOTIFIED=0
FAILED=0
NEW_PENDING='[]'
NEW_RETRIES='{}'
NEW_FIRST_SEEN='{}'

queue_retry() {
    local bid="$1"
    local max_retries="$2"
    local reason="$3"
    local prev_retries next_retries first_seen age
    prev_retries="$(printf '%s' "$STATE" | jq -r --arg k "$bid" '.retries[$k] // 0')"
    first_seen="$(printf '%s' "$STATE" | jq -r --arg k "$bid" '.first_seen[$k] // empty')"
    [ -n "$first_seen" ] || first_seen="$NOW_EPOCH"
    age=$((NOW_EPOCH - first_seen))
    next_retries=$((prev_retries + 1))
    if [ "$next_retries" -lt "$max_retries" ] && [ "$age" -lt "$RETRY_TTL_SECONDS" ]; then
        echo "notify-mayor-on-workflow-close: ${reason} for $bid (attempt $next_retries/$max_retries); queuing retry" >&2
        NEW_PENDING="$(printf '%s' "$NEW_PENDING" | jq -c --arg k "$bid" '. + [$k] | unique')"
        NEW_RETRIES="$(printf '%s' "$NEW_RETRIES" | jq -c --arg k "$bid" --argjson n "$next_retries" '.[$k] = $n')"
        NEW_FIRST_SEEN="$(printf '%s' "$NEW_FIRST_SEEN" | jq -c --arg k "$bid" --argjson t "$first_seen" '.[$k] = $t')"
        FAILED=$((FAILED + 1))
    else
        echo "notify-mayor-on-workflow-close: dropping $bid after $next_retries attempts (age ${age}s): ${reason}" >&2
    fi
}

MAX_NUDGE_BYTES=15360

truncate_nudge() {
    local msg="$1"
    local suffix=$'\n[truncated]'
    local byte_len
    byte_len="$(LC_ALL=C printf '%s' "$msg" | wc -c)"
    if [ "$byte_len" -le "$MAX_NUDGE_BYTES" ]; then
        printf '%s' "$msg"
        return 0
    fi
    local keep=$((MAX_NUDGE_BYTES - ${#suffix}))
    printf '%s' "$msg" | python3 -c 'import sys; data = sys.stdin.buffer.read(); keep = int(sys.argv[1]); suffix = sys.argv[2].encode("utf-8"); sys.stdout.buffer.write(data[:keep].decode("utf-8", "ignore").encode("utf-8") + suffix)' "$keep" "$suffix"
}

if [ -n "$CANDIDATE_IDS" ]; then
    while IFS= read -r bead_id; do
        [ -n "$bead_id" ] || continue

        if printf '%s' "$STATE" | jq -e --arg k "$bead_id" '.sent | has($k)' >/dev/null 2>&1; then
            STATE="$(printf '%s' "$STATE" | jq -c --arg k "$bead_id" --arg now "$NOW" '.sent[$k] = $now')"
            continue
        fi

        set_rig_args "$bead_id"
        # Two-step capture: check bd show exit code explicitly before jq parsing.
        if ! RAW_BEAD="$("$GC_BIN" --city "$CITY" bd ${RIG_ARG1:+"$RIG_ARG1" "$RIG_ARG2"} show "$bead_id" --json 2>/dev/null)"; then
            queue_retry "$bead_id" "$MAX_EMPTY_RETRIES" "failed to read bead"
            continue
        fi
        if ! BEAD_JSON="$(printf '%s' "$RAW_BEAD" | jq -ce 'if type == "array" then .[0] else . end' 2>/dev/null)"; then
            queue_retry "$bead_id" "$MAX_EMPTY_RETRIES" "invalid bead JSON"
            continue
        fi
        if [ -z "$BEAD_JSON" ] || [ "$BEAD_JSON" = "null" ]; then
            queue_retry "$bead_id" "$MAX_EMPTY_RETRIES" "empty bead read"
            continue
        fi

        KIND="$(printf '%s' "$BEAD_JSON" | jq -r '.metadata."gc.kind" // ""')"
        OUTCOME="$(printf '%s' "$BEAD_JSON" | jq -r '.metadata."gc.outcome" // "unknown"')"
        FORMULA="$(printf '%s' "$BEAD_JSON" | jq -r '.metadata."gc.formula_name" // .title // ""')"
        STEP_ID="$(printf '%s' "$BEAD_JSON" | jq -r '.metadata."gc.step_id" // ""')"
        ROOT_ID="$(printf '%s' "$BEAD_JSON" | jq -r '.metadata."gc.root_bead_id" // ""')"
        # Fall back to gc.var.artifact_root only when a workflow closes before prepare writes gc.context.artifact_root.
        ARTIFACT_ROOT="$(printf '%s' "$BEAD_JSON" | jq -r '.metadata."gc.context.artifact_root" // .metadata."gc.var.artifact_root" // ""')"
        FINAL_REPORT=""
        if [ -n "$ARTIFACT_ROOT" ] && [ -f "${ARTIFACT_ROOT%/}/factory-run.md" ]; then
            FINAL_REPORT="${ARTIFACT_ROOT%/}/factory-run.md"
        fi
        REASON="$(printf '%s' "$BEAD_JSON" | jq -r '.close_reason // .metadata.close_reason // ""')"

        if [ "$KIND" = "workflow" ]; then
            HEADER="WORKFLOW CLOSED [$OUTCOME]: $bead_id ($FORMULA)"
        else
            HEADER="WORKFLOW STEP FAILED: $bead_id ($STEP_ID)"
        fi

        MSG="$HEADER
Kind: ${KIND:-step}
Outcome: $OUTCOME"
        [ -n "$ROOT_ID" ] && MSG="$MSG
Workflow root: $ROOT_ID"
        [ -n "$STEP_ID" ] && MSG="$MSG
Step: $STEP_ID"
        [ -n "$ARTIFACT_ROOT" ] && MSG="$MSG
Artifact root: $ARTIFACT_ROOT"
        [ -n "$FINAL_REPORT" ] && MSG="$MSG
Final report: $FINAL_REPORT"
        [ -n "$REASON" ] && MSG="$MSG
Close reason: $REASON"

        MSG="$(truncate_nudge "$MSG")"
        if ensure_mayor_recipient && "$GC_BIN" --city "$CITY" session nudge "$RECIPIENT" "$MSG" >/dev/null; then
            STATE="$(printf '%s' "$STATE" | jq -c --arg k "$bead_id" --arg now "$NOW" '.sent[$k] = $now')"
            NOTIFIED=$((NOTIFIED + 1))
        else
            queue_retry "$bead_id" "$MAX_SEND_RETRIES" "failed to nudge ${RECIPIENT:-mayor (unresolved)}"
        fi
    done <<EOF
$CANDIDATE_IDS
EOF
fi

RETENTION_S="$(duration_to_seconds "$RETENTION")"
STATE="$(printf '%s' "$STATE" | jq -c \
    --argjson keep "$RETENTION_S" \
    --argjson seq "$MAX_SEEN_SEQ" \
    --argjson pending "$NEW_PENDING" \
    --argjson retries "$NEW_RETRIES" \
    --argjson first_seen "$NEW_FIRST_SEEN" '
    .last_seq = $seq
    | .pending = $pending
    | .retries = $retries
    | .first_seen = $first_seen
    | .sent = ((.sent // {}) | with_entries(select((now - (.value | fromdateiso8601)) <= $keep)))
')"

TMP="$(mktemp "$STATE_DIR/.notify-mayor-on-workflow-close-state.XXXXXX")"
printf '%s\n' "$STATE" > "$TMP"
mv -f "$TMP" "$STATE_FILE"

if [ "$NOTIFIED" -gt 0 ]; then
    echo "notify-mayor-on-workflow-close: nudged $RECIPIENT for $NOTIFIED bead(s)"
fi

if [ "$FAILED" -gt 0 ]; then
    echo "notify-mayor-on-workflow-close: $FAILED notification(s) failed (queued for retry)" >&2
    exit 1
fi
