#!/usr/bin/env bash
# notify-mayor-on-workflow-close — mail + nudge mayor when a workflow root bead
# closes (pass or fail) or a workflow drain/finalize step closes with fail.
# Uses a persisted gc events --after <seq> cursor + retry queue for failed deliveries.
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
# Empty means "resolve this pack's mayor session when there is something to send".
RECIPIENT="${GC_NOTIFY_WF_RECIPIENT:-}"
# shellcheck source=lib-session-aliases.sh
. "$(dirname "$0")/lib-session-aliases.sh"

STATE_DIR="${GC_PACK_STATE_DIR:-${GC_CITY_RUNTIME_DIR:-$CITY/.gc/runtime}/packs/${GC_PACK_NAME:-x-pack}}"
STATE_FILE="$STATE_DIR/notify-mayor-on-workflow-close-state.json"
mkdir -p "$STATE_DIR"

duration_to_seconds() {
    case "$1" in
        *h) echo $(( ${1%h} * 3600 )) ;;
        *m) echo $(( ${1%m} * 60 )) ;;
        *s) echo "${1%s}" ;;
        *)  echo "$1" ;;
    esac
}

# Load or migrate state: {last_seq: int|null, sent: {id: iso}, pending: [id, ...], retries: {id: int}}
RAW_STATE=""
if [ -f "$STATE_FILE" ]; then
    RAW_STATE="$(cat "$STATE_FILE")"
fi
if [ -z "$RAW_STATE" ]; then
    STATE='{"last_seq":null,"sent":{},"pending":[],"retries":{}}'
else
    STATE="$(printf '%s' "$RAW_STATE" | jq -c '
        if type != "object" then
            {"last_seq":null,"sent":{},"pending":[],"retries":{}}
        elif has("sent") and has("last_seq") then
            . + {pending: (.pending // []), retries: (.retries // {})}
        else
            {"last_seq":null,"sent":.,"pending":[],"retries":{}}
        end
    ' 2>/dev/null || printf '{"last_seq":null,"sent":{},"pending":[],"retries":{}}')"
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
                         or ($fname != "compound-work" and $fname != "compound-work-item" and $fname != "docs-sweep-edit")
                     ))
                     or ($outcome == "fail" and (
                         $kind == "drain"
                         or $kind == "workflow-finalize"
                         or $kind == "scope-check"
                         or ($step | test("^(drain|finalize|implement|implement-same-session|apply-edits|integrate-implementation)$"))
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
NOTIFIED=0
FAILED=0
NEW_PENDING='[]'
NEW_RETRIES='{}'
MAX_EMPTY_RETRIES="${GC_NOTIFY_WF_MAX_EMPTY_RETRIES:-3}"

if [ -n "$CANDIDATE_IDS" ]; then
    while IFS= read -r bead_id; do
        [ -n "$bead_id" ] || continue

        if printf '%s' "$STATE" | jq -e --arg k "$bead_id" '.sent | has($k)' >/dev/null 2>&1; then
            STATE="$(printf '%s' "$STATE" | jq -c --arg k "$bead_id" --arg now "$NOW" '.sent[$k] = $now')"
            continue
        fi

        set_rig_args "$bead_id"
        if ! BEAD_JSON="$("$GC_BIN" --city "$CITY" bd show "$bead_id" ${RIG_ARG1:+"$RIG_ARG1" "$RIG_ARG2"} --json 2>/dev/null \
            | jq -c 'if type == "array" then .[0] else . end' 2>/dev/null)"; then
            PREV_RETRIES="$(printf '%s' "$STATE" | jq -r --arg k "$bead_id" '.retries[$k] // 0')"
            NEXT_RETRIES=$((PREV_RETRIES + 1))
            if [ "$NEXT_RETRIES" -lt "$MAX_EMPTY_RETRIES" ]; then
                echo "notify-mayor-on-workflow-close: failed to read bead $bead_id (attempt $NEXT_RETRIES/$MAX_EMPTY_RETRIES); queuing retry" >&2
                NEW_PENDING="$(printf '%s' "$NEW_PENDING" | jq -c --arg k "$bead_id" '. + [$k] | unique')"
                NEW_RETRIES="$(printf '%s' "$NEW_RETRIES" | jq -c --arg k "$bead_id" --argjson n "$NEXT_RETRIES" '.[$k] = $n')"
                FAILED=$((FAILED + 1))
            else
                echo "notify-mayor-on-workflow-close: dropping $bead_id after $NEXT_RETRIES failed reads" >&2
            fi
            continue
        fi
        if [ -z "$BEAD_JSON" ] || [ "$BEAD_JSON" = "null" ]; then
            PREV_RETRIES="$(printf '%s' "$STATE" | jq -r --arg k "$bead_id" '.retries[$k] // 0')"
            NEXT_RETRIES=$((PREV_RETRIES + 1))
            if [ "$NEXT_RETRIES" -lt "$MAX_EMPTY_RETRIES" ]; then
                echo "notify-mayor-on-workflow-close: empty bead read for $bead_id (attempt $NEXT_RETRIES/$MAX_EMPTY_RETRIES); queuing retry" >&2
                NEW_PENDING="$(printf '%s' "$NEW_PENDING" | jq -c --arg k "$bead_id" '. + [$k] | unique')"
                NEW_RETRIES="$(printf '%s' "$NEW_RETRIES" | jq -c --arg k "$bead_id" --argjson n "$NEXT_RETRIES" '.[$k] = $n')"
                FAILED=$((FAILED + 1))
            else
                echo "notify-mayor-on-workflow-close: dropping $bead_id after $NEXT_RETRIES empty reads" >&2
            fi
            continue
        fi

        KIND="$(printf '%s' "$BEAD_JSON" | jq -r '.metadata."gc.kind" // ""')"
        OUTCOME="$(printf '%s' "$BEAD_JSON" | jq -r '.metadata."gc.outcome" // "unknown"')"
        FORMULA="$(printf '%s' "$BEAD_JSON" | jq -r '.metadata."gc.formula_name" // .title // ""')"
        STEP_ID="$(printf '%s' "$BEAD_JSON" | jq -r '.metadata."gc.step_id" // ""')"
        ROOT_ID="$(printf '%s' "$BEAD_JSON" | jq -r '.metadata."gc.root_bead_id" // ""')"
        ARTIFACT_ROOT="$(printf '%s' "$BEAD_JSON" | jq -r '.metadata."gc.var.artifact_root" // .metadata."gc.artifact_root" // ""')"
        FINAL_REPORT="$(printf '%s' "$BEAD_JSON" | jq -r '.metadata."gc.build.final_report_path" // ""')"
        REASON="$(printf '%s' "$BEAD_JSON" | jq -r '.close_reason // .metadata.close_reason // ""')"

        if [ "$KIND" = "workflow" ]; then
            SUBJECT="WORKFLOW CLOSED [$OUTCOME]: $bead_id ($FORMULA)"
        else
            SUBJECT="WORKFLOW STEP FAILED: $bead_id ($STEP_ID)"
        fi

        BODY="Bead: $bead_id
Kind: ${KIND:-step}
Formula/Title: $FORMULA
Outcome: $OUTCOME"
        [ -n "$ROOT_ID" ] && BODY="$BODY
Workflow root: $ROOT_ID"
        [ -n "$STEP_ID" ] && BODY="$BODY
Step: $STEP_ID"
        [ -n "$ARTIFACT_ROOT" ] && BODY="$BODY
Artifact root: $ARTIFACT_ROOT"
        [ -n "$FINAL_REPORT" ] && BODY="$BODY
Final report: $FINAL_REPORT"
        [ -n "$REASON" ] && BODY="$BODY
Close reason: $REASON"

        if ensure_mayor_recipient && "$GC_BIN" --city "$CITY" mail send "$RECIPIENT" -s "$SUBJECT" -m "$BODY" --notify >/dev/null; then
            STATE="$(printf '%s' "$STATE" | jq -c --arg k "$bead_id" --arg now "$NOW" '.sent[$k] = $now')"
            NOTIFIED=$((NOTIFIED + 1))
        else
            echo "notify-mayor-on-workflow-close: FAILED to notify ${RECIPIENT:-mayor (unresolved)} for $bead_id; queuing retry" >&2
            NEW_PENDING="$(printf '%s' "$NEW_PENDING" | jq -c --arg k "$bead_id" '. + [$k] | unique')"
            FAILED=$((FAILED + 1))
        fi
    done <<EOF
$CANDIDATE_IDS
EOF
fi

RETENTION_S="$(duration_to_seconds "$RETENTION")"
STATE="$(printf '%s' "$STATE" | jq -c --argjson keep "$RETENTION_S" --argjson seq "$MAX_SEEN_SEQ" --argjson pending "$NEW_PENDING" --argjson retries "$NEW_RETRIES" '
    .last_seq = $seq
    | .pending = $pending
    | .retries = $retries
    | .sent = ((.sent // {}) | with_entries(select((now - (.value | fromdateiso8601)) <= $keep)))
')"

TMP="$(mktemp "$STATE_DIR/.notify-mayor-on-workflow-close-state.XXXXXX")"
printf '%s\n' "$STATE" > "$TMP"
mv -f "$TMP" "$STATE_FILE"

if [ "$NOTIFIED" -gt 0 ]; then
    echo "notify-mayor-on-workflow-close: notified $RECIPIENT for $NOTIFIED bead(s)"
fi

if [ "$FAILED" -gt 0 ]; then
    echo "notify-mayor-on-workflow-close: $FAILED notification(s) failed (queued for retry)" >&2
    exit 1
fi
