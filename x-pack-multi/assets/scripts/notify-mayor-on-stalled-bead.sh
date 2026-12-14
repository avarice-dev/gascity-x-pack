#!/usr/bin/env bash
# notify-mayor-on-stalled-bead — detect alive-but-stalled workflow workers and
# wake this pack's mayor session with `gc mail send --notify`.
#
# Zero-token exec order: runs on a 10m cooldown in bash/jq. When all workflows
# are healthy and progressing, exits 0 silently with zero LLM calls.
#
# Stall heuristic (avoids false positives on long-running active tasks):
#   1. Find assigned `in_progress` workflow step beads across all non-HQ rigs
#      (those carrying `gc.root_bead_id`, excluding `human` and `mayor`).
#   2. Skip beads legitimately parked on a human gate / active session wait.
#   3. Track a fingerprint of `gc session logs <sid> --tail 5` (plus bead
#      `updated_at`) in runtime state. Whenever the bead or session logs change,
#      reset the bead's `last_activity_epoch` to now.
#   4. Alert mayor only when BOTH:
#        - bead age since `updated_at` >= STALE_SECONDS (default 1200s / 20m)
#        - session has shown no new log/bead activity for >= STALE_SECONDS
#   5. Dedupe alerts per bead with RENOTIFY_SECONDS (default 3600s / 60m).
set -euo pipefail

if ! command -v jq >/dev/null 2>&1; then
    echo "notify-mayor-on-stalled-bead: jq is required but not found in PATH" >&2
    exit 1
fi

CITY="${GC_CITY_PATH:-${GC_CITY:-${GC_STORE_ROOT:-.}}}"
GC_BIN="${GC_BIN:-gc}"
# Empty means "resolve this pack's mayor session when there is something to send".
RECIPIENT="${GC_STALLED_BEAD_RECIPIENT:-}"
# shellcheck source=lib-session-aliases.sh
. "$(dirname "$0")/lib-session-aliases.sh"
STALE_SECONDS="${GC_STALLED_BEAD_THRESHOLD_SECONDS:-1200}"
RENOTIFY_SECONDS="${GC_STALLED_BEAD_RENOTIFY_SECONDS:-3600}"
RETENTION_SECONDS="${GC_STALLED_BEAD_RETENTION_SECONDS:-86400}"

STATE_DIR="${GC_PACK_STATE_DIR:-${GC_CITY_RUNTIME_DIR:-$CITY/.gc/runtime}/packs/${GC_PACK_NAME:-x-pack}}"
STATE_FILE="$STATE_DIR/notify-mayor-on-stalled-bead-state.json"
mkdir -p "$STATE_DIR"

NOW_EPOCH="$(date -u +%s)"
NOW_ISO="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

STATE="$(cat "$STATE_FILE" 2>/dev/null || true)"
echo "$STATE" | jq -e 'type == "object"' >/dev/null 2>&1 || STATE='{}'

# Collect live session metadata once so we can check state and open waits.
if ! SESSIONS_JSON="$("$GC_BIN" --city "$CITY" session list --json 2>/dev/null)" ||
   ! printf '%s' "$SESSIONS_JSON" | jq -e 'type == "object" and (.sessions | type == "array")' >/dev/null 2>&1; then
    echo "notify-mayor-on-stalled-bead: failed to list sessions in $CITY" >&2
    exit 1
fi

# Collect durable waits from gc wait list --json (gc session list omits wait fields).
OPEN_WAIT_SESSIONS=""
if WAITS_JSON="$("$GC_BIN" --city "$CITY" wait list --json 2>/dev/null)" &&
   printf '%s' "$WAITS_JSON" | jq -e 'type == "object" and (.waits | type == "array")' >/dev/null 2>&1; then
    OPEN_WAIT_SESSIONS="$(printf '%s' "$WAITS_JSON" | jq -r '
        .waits[]
        | select(((.status // "") | ascii_downcase) != "closed"
                 and ((.state // "") | ascii_downcase) != "closed"
                 and ((.state // "") | ascii_downcase) != "canceled")
        | .session_id // empty
    ')"
fi

if ! RIG_LIST="$("$GC_BIN" --city "$CITY" rig list --json 2>/dev/null)" ||
   ! printf '%s' "$RIG_LIST" | jq -e 'type == "object" and (.rigs | type == "array")' >/dev/null 2>&1; then
    echo "notify-mayor-on-stalled-bead: failed to list rigs in $CITY" >&2
    exit 1
fi
RIG_NAMES="$(printf '%s' "$RIG_LIST" | jq -r '.rigs[] | select(.hq == false and .suspended == false) | .name')"
[ -n "$RIG_NAMES" ] || exit 0

hash_text() {
    if command -v sha256sum >/dev/null 2>&1; then
        printf '%s' "$1" | sha256sum | awk '{print $1}'
    else
        printf '%s' "$1" | cksum | awk '{print $1}'
    fi
}

iso_to_epoch() {
    local ts="$1"
    [ -n "$ts" ] && [ "$ts" != "null" ] || { echo 0; return 0; }
    date -u -d "$ts" +%s 2>/dev/null || echo 0
}

NOTIFIED=0
FAILED=0
QUERY_FAILED=0
SEEN_IDS="[]"

while IFS= read -r rig; do
    [ -n "$rig" ] || continue

    if ! BEADS_JSON="$("$GC_BIN" --city "$CITY" bd list --rig "$rig" --include-ephemeral --status=in_progress --json --limit=0 2>/dev/null)" \
        || ! echo "$BEADS_JSON" | jq -e 'type == "array"' >/dev/null 2>&1; then
        echo "notify-mayor-on-stalled-bead: bead query failed for rig $rig" >&2
        QUERY_FAILED=$((QUERY_FAILED + 1))
        continue
    fi

    if ! ROWS="$(printf '%s' "$BEADS_JSON" | jq -c --arg recip "$RECIPIENT" '
        .[]
        | (.assignee // "") as $asg
        | select($asg != "" and $asg != "human" and $asg != $recip and (($asg | test("(^|[/.])mayor$")) | not))
        | select((.metadata["gc.root_bead_id"] // "") != "")
        | {
            id: .id,
            assignee: .assignee,
            updated_at: (.updated_at // ""),
            started_at: (.started_at // ""),
            claimed_at: (.metadata["gc.claimed_at"] // ""),
            session_id: (.metadata["gc.session_id"] // .assignee)
          }
    ' 2>/dev/null)"; then
        echo "notify-mayor-on-stalled-bead: jq filter failed for rig $rig" >&2
        QUERY_FAILED=$((QUERY_FAILED + 1))
        continue
    fi

    [ -n "$ROWS" ] || continue

    while IFS= read -r row; do
        [ -n "$row" ] || continue

        BEAD_ID="$(printf '%s' "$row" | jq -r '.id')"
        ASSIGNEE="$(printf '%s' "$row" | jq -r '.assignee')"
        UPDATED_AT="$(printf '%s' "$row" | jq -r '.updated_at')"
        SESSION_ID="$(printf '%s' "$row" | jq -r '.session_id')"

        SEEN_IDS="$(printf '%s' "$SEEN_IDS" | jq --arg id "$BEAD_ID" '. + [$id]')"

        # Check live session info (skip dead sessions — orphan-sweep owns those).
        # Prefer exact session ID match; fall back to alias/name only if unambiguous.
        SESSION_MATCHES="$(printf '%s' "$SESSIONS_JSON" | jq -c --arg sid "$SESSION_ID" --arg asg "$ASSIGNEE" '
            [ .sessions[]? | select(.id == $sid or .id == $asg) ] as $exact
            | if ($exact | length) > 0 then $exact
              else [ .sessions[]? | select(.session_name == $asg or .name == $asg or .alias == $asg or .agent_name == $asg) ]
              end
        ' 2>/dev/null)" || SESSION_MATCHES="[]"
        MATCH_COUNT="$(printf '%s' "$SESSION_MATCHES" | jq 'length' 2>/dev/null || echo 0)"
        if [ "$MATCH_COUNT" -eq 0 ]; then
            continue
        fi
        if [ "$MATCH_COUNT" -gt 1 ]; then
            echo "notify-mayor-on-stalled-bead: warning: ambiguous session match ($MATCH_COUNT sessions) for assignee $ASSIGNEE (bead $BEAD_ID); skipping tick" >&2
            continue
        fi
        SESSION_ROW="$(printf '%s' "$SESSION_MATCHES" | jq -c '.[0]')"

        RESOLVED_SID="$(printf '%s' "$SESSION_ROW" | jq -r '.id // empty')"
        [ -n "$RESOLVED_SID" ] && SESSION_ID="$RESOLVED_SID"

        SESSION_STATE="$(printf '%s' "$SESSION_ROW" | jq -r '(.state // "") | ascii_downcase')"
        SESSION_WAIT="$(printf '%s' "$SESSION_ROW" | jq -r '.wait // empty')"
        HAS_OPEN_WAIT=0
        if [ -n "$OPEN_WAIT_SESSIONS" ] && printf '%s\n' "$OPEN_WAIT_SESSIONS" | grep -Fxq "$SESSION_ID"; then
            HAS_OPEN_WAIT=1
        fi

        # Skip sessions legitimately parked on an active wait or asleep.
        if [ "$HAS_OPEN_WAIT" -eq 1 ] || [ -n "$SESSION_WAIT" ] || [ "$SESSION_STATE" = "asleep" ] || [ "$SESSION_STATE" = "suspended" ] || [ "$SESSION_STATE" = "closed" ]; then
            continue
        fi

        UPDATED_EPOCH="$(iso_to_epoch "$UPDATED_AT")"
        if [ "$UPDATED_EPOCH" -le 0 ]; then
            echo "notify-mayor-on-stalled-bead: warning: invalid updated_at '${UPDATED_AT}' on bead $BEAD_ID; skipping" >&2
            continue
        fi
        BEAD_IDLE_SECONDS=$((NOW_EPOCH - UPDATED_EPOCH))

        # Fast-path: bead itself was updated recently.
        if [ "$UPDATED_EPOCH" -gt 0 ] && [ "$BEAD_IDLE_SECONDS" -lt "$STALE_SECONDS" ]; then
            STATE="$(printf '%s' "$STATE" | jq \
                --arg id "$BEAD_ID" \
                --arg upd "$UPDATED_AT" \
                --argjson now "$NOW_EPOCH" \
                --arg now_iso "$NOW_ISO" \
                '.[$id] = ((.[$id] // {}) + {updated_at: $upd, last_activity_epoch: $now, last_seen_iso: $now_iso})')"
            continue
        fi

        # Bead hasn't been updated for >= STALE_SECONDS. Check whether the
        # worker session has produced new log output since our last check.
        # Treat log-read failure as an observation error rather than inactivity.
        if ! RAW_LOG="$("$GC_BIN" --city "$CITY" session logs "$SESSION_ID" --tail 5 2>/dev/null)"; then
            echo "notify-mayor-on-stalled-bead: warning: failed to read logs for session $SESSION_ID (bead $BEAD_ID); skipping tick" >&2
            continue
        fi
        LOG_TAIL="$(printf '%s\n' "$RAW_LOG" | tail -n 20)"
        FINGERPRINT="$(hash_text "${UPDATED_AT}|${LOG_TAIL}")"

        PREV_FP="$(printf '%s' "$STATE" | jq -r --arg id "$BEAD_ID" '.[$id].fingerprint // ""')"
        PREV_ACT="$(printf '%s' "$STATE" | jq -r --arg id "$BEAD_ID" '.[$id].last_activity_epoch // 0')"
        LAST_NOTIFIED="$(printf '%s' "$STATE" | jq -r --arg id "$BEAD_ID" '.[$id].last_notified_epoch // 0')"

        if [ "$FINGERPRINT" != "$PREV_FP" ] || [ "$PREV_ACT" -eq 0 ]; then
            # First observation or session produced new output since last sweep.
            # On first observation of an already-old bead, start the quiet clock
            # now so we require at least one quiet interval before paging mayor,
            # UNLESS bead has been untouched for >= 2x STALE_SECONDS with no
            # prior record (catches long stalls immediately on first deploy).
            if [ "$PREV_ACT" -eq 0 ] && [ "$BEAD_IDLE_SECONDS" -ge $((STALE_SECONDS * 2)) ]; then
                EFF_ACT="$UPDATED_EPOCH"
            else
                EFF_ACT="$NOW_EPOCH"
            fi
            STATE="$(printf '%s' "$STATE" | jq \
                --arg id "$BEAD_ID" \
                --arg upd "$UPDATED_AT" \
                --arg fp "$FINGERPRINT" \
                --argjson act "$EFF_ACT" \
                --arg now_iso "$NOW_ISO" \
                '.[$id] = ((.[$id] // {}) + {updated_at: $upd, fingerprint: $fp, last_activity_epoch: $act, last_seen_iso: $now_iso})')"
            PREV_ACT="$EFF_ACT"
        fi

        QUIET_SECONDS=$((NOW_EPOCH - PREV_ACT))
        if [ "$QUIET_SECONDS" -lt "$STALE_SECONDS" ]; then
            continue
        fi

        # Respect re-notify cooldown so mayor isn't spammed every 10m.
        if [ "$LAST_NOTIFIED" -gt 0 ] && [ $((NOW_EPOCH - LAST_NOTIFIED)) -lt "$RENOTIFY_SECONDS" ]; then
            continue
        fi

        QUIET_MINS=$((QUIET_SECONDS / 60))

        # Mail persists across session boundaries: send identifiers only, never
        # terminal output, which can hold credentials or private repository data.
        SUBJECT="STALLED BEAD: $BEAD_ID (${QUIET_MINS}m quiet)"
        BODY="Bead:    $BEAD_ID
Session: $SESSION_ID
Quiet:   ${QUIET_MINS}m
Inspect: gc session peek $SESSION_ID"

        if ensure_mayor_recipient && "$GC_BIN" --city "$CITY" mail send "$RECIPIENT" -s "$SUBJECT" -m "$BODY" --notify >/dev/null; then
            STATE="$(printf '%s' "$STATE" | jq \
                --arg id "$BEAD_ID" \
                --argjson now "$NOW_EPOCH" \
                --arg now_iso "$NOW_ISO" \
                '.[$id] = ((.[$id] // {}) + {last_notified_epoch: $now, last_notified_iso: $now_iso})')"
            NOTIFIED=$((NOTIFIED + 1))
        else
            echo "notify-mayor-on-stalled-bead: FAILED to mail ${RECIPIENT:-mayor (unresolved)} for $BEAD_ID" >&2
            FAILED=$((FAILED + 1))
        fi
    done <<< "$ROWS"
done <<< "$RIG_NAMES"

# Prune entries for beads no longer in_progress after retention window.
if PRUNED_STATE="$(printf '%s' "$STATE" | jq \
    --argjson seen "$SEEN_IDS" \
    --argjson now "$NOW_EPOCH" \
    --argjson keep "$RETENTION_SECONDS" '
    with_entries(
        select(
            (.key as $k | $seen | index($k) != null)
            or (($now - (.value.last_activity_epoch // 0)) <= $keep)
        )
    )
')"; then
    STATE="$PRUNED_STATE"
else
    echo "notify-mayor-on-stalled-bead: failed to prune state; keeping unpruned state" >&2
fi

TMP="$(mktemp "$STATE_DIR/.notify-mayor-on-stalled-bead-state.XXXXXX")"
printf '%s\n' "$STATE" > "$TMP"
mv -f "$TMP" "$STATE_FILE"

if [ "$NOTIFIED" -gt 0 ]; then
    echo "notify-mayor-on-stalled-bead: alerted $RECIPIENT on $NOTIFIED stalled bead(s)"
fi

if [ "$FAILED" -gt 0 ]; then
    echo "notify-mayor-on-stalled-bead: $FAILED notification(s) failed" >&2
    exit 1
fi
if [ "$QUERY_FAILED" -gt 0 ]; then
    echo "notify-mayor-on-stalled-bead: $QUERY_FAILED rig query(ies) failed" >&2
    exit 1
fi
