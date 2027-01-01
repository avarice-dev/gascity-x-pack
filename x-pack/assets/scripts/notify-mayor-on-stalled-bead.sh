#!/usr/bin/env bash
# notify-mayor-on-stalled-bead — detect alive-but-stalled workflow workers and
# wake this pack's mayor session with `gc session nudge`.
#
# Zero-token exec order: runs on a 15m cooldown in bash/jq. When all workflows
# are healthy and progressing, exits 0 silently with zero LLM calls.
#
# Covers:
#   - Alive-but-stalled workers (reads transcripts via `gc session logs`,
#     including ACP transcripts under `.gc/transcripts/acp` in gc v1.6.0, with
#     fallback to bead `updated_at` + session metadata fingerprinting when logs
#     are empty or unavailable).
#   - Skips beads marked `gc.awaiting_human`.
#   - Enriches stalled alerts with recent `work.escalated` / `work.rate_limited`
#     event context when available.
#   - acp-readloop-watchdog (active ACP sessions silent >= 2x STALE_SECONDS).
#   - claim-contention-alert (multiple in_progress beads claimed by one session).
#
# Uses `gc session nudge` (zero `gc mail` dependency).
set -euo pipefail

if ! command -v jq >/dev/null 2>&1; then
    echo "notify-mayor-on-stalled-bead: jq is required but not found in PATH" >&2
    exit 1
fi

CITY="${GC_CITY_PATH:-${GC_CITY:-${GC_STORE_ROOT:-.}}}"
GC_BIN="${GC_BIN:-gc}"
RECIPIENT="${GC_STALLED_BEAD_RECIPIENT:-}"
# shellcheck source=lib-session-aliases.sh
. "$(dirname "$0")/lib-session-aliases.sh"
STALE_SECONDS="${GC_STALLED_BEAD_THRESHOLD_SECONDS:-1200}"
RENOTIFY_SECONDS="${GC_STALLED_BEAD_RENOTIFY_SECONDS:-3600}"
RETENTION_SECONDS="${GC_STALLED_BEAD_RETENTION_SECONDS:-86400}"

STATE_DIR="${GC_PACK_STATE_DIR:-${GC_CITY_RUNTIME_DIR:-$CITY/.gc/runtime}/packs/${GC_PACK_NAME:-x-pack}}"
STATE_FILE="$STATE_DIR/notify-mayor-on-stalled-bead-state.json"
mkdir -p "$STATE_DIR"
STALLED_IDS=()
STALLED_LINES=()

NOW_EPOCH="$(date -u +%s)"
NOW_ISO="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

STATE="$(cat "$STATE_FILE" 2>/dev/null || true)"
echo "$STATE" | jq -e 'type == "object"' >/dev/null 2>&1 || STATE='{}'

if ! SESSIONS_JSON="$("$GC_BIN" --city "$CITY" session list --json 2>/dev/null)" ||
   ! printf '%s' "$SESSIONS_JSON" | jq -e 'type == "object" and (.sessions | type == "array")' >/dev/null 2>&1; then
    echo "notify-mayor-on-stalled-bead: failed to list sessions in $CITY" >&2
    exit 1
fi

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

nudge_mayor() {
    local message
    message="$(truncate_nudge "$1")"
    ensure_mayor_recipient || return 1
    "$GC_BIN" --city "$CITY" session nudge "$RECIPIENT" "$message" >/dev/null
}

EVENTS_LOADED=0
EVENTS_ESC_JSON='[]'
EVENTS_RL_JSON='[]'

load_work_events() {
    [ "$EVENTS_LOADED" -eq 0 ] || return 0
    EVENTS_LOADED=1
    local win_s=$((STALE_SECONDS * 2))
    [ "$win_s" -lt 3600 ] && win_s=3600
    local raw
    if raw="$("$GC_BIN" --city "$CITY" events --type work.escalated --since "${win_s}s" 2>/dev/null)" && [ -n "$raw" ]; then
        EVENTS_ESC_JSON="$(printf '%s\n' "$raw" | jq -Rsc 'split("\n") | map(fromjson? | select(type == "object"))' 2>/dev/null || echo '[]')"
    fi
    if raw="$("$GC_BIN" --city "$CITY" events --type work.rate_limited --since "${win_s}s" 2>/dev/null)" && [ -n "$raw" ]; then
        EVENTS_RL_JSON="$(printf '%s\n' "$raw" | jq -Rsc 'split("\n") | map(fromjson? | select(type == "object"))' 2>/dev/null || echo '[]')"
    fi
}

NOTIFIED=0
FAILED=0
QUERY_FAILED=0
SEEN_IDS="[]"
SESSION_CLAIMS_FILE="$(mktemp)"
trap 'rm -f "$SESSION_CLAIMS_FILE"' EXIT

SUSPENDED_RIGS_JSON="$(printf '%s' "$RIG_LIST" | jq -c '[.rigs[] | select(.hq == false and .suspended == true) | .name]')"
SUSPENDED_PREFIXES_JSON="$(printf '%s' "$RIG_LIST" | jq -c '[.rigs[] | select(.hq == false and .suspended == true) | .prefix // empty]')"

if ! BEADS_JSON="$("$GC_BIN" --city "$CITY" beads list --status in_progress --format=json 2>/dev/null)" \
    || ! echo "$BEADS_JSON" | jq -e 'type == "array"' >/dev/null 2>&1; then
    echo "notify-mayor-on-stalled-bead: split-aware bead query failed" >&2
    QUERY_FAILED=$((QUERY_FAILED + 1))
    ROWS=""
elif ! ROWS="$(printf '%s' "$BEADS_JSON" | jq -c \
    --arg recip "$RECIPIENT" \
    --argjson s_rigs "$SUSPENDED_RIGS_JSON" \
    --argjson s_pfxs "$SUSPENDED_PREFIXES_JSON" '
    .[]
    | (.assignee // "") as $asg
    | (.metadata // {}) as $meta
    | ($meta["gc.var.rig_name"] // "") as $vrig
    | ($meta["gc.execution_routed_to"] // "") as $ert
    | ((.id // "") | split("-")[0]) as $pfx
    | select(($s_rigs | index($vrig)) == null)
    | select(($s_pfxs | index($pfx)) == null)
    | select((($asg | contains("/")) and ($s_rigs | index($asg | split("/")[0]) != null)) | not)
    | select((($ert | contains("/")) and ($s_rigs | index($ert | split("/")[0]) != null)) | not)
    | select($asg != "" and $asg != "human" and $asg != $recip and (($asg | test("(^|[/.])mayor$")) | not))
    | select(($meta["gc.root_bead_id"] // "") != "")
    | select((($meta["gc.awaiting_human"] // "") | tostring | ascii_downcase | gsub("^\\s+|\\s+$"; "")) as $ah | ($ah == "" or $ah == "false" or $ah == "0" or $ah == "null"))
    | {
        id: .id,
        assignee: .assignee,
        updated_at: (.updated_at // ""),
        started_at: (.started_at // ""),
        claimed_at: ($meta["gc.claimed_at"] // ""),
        session_id: ($meta["gc.session_id"] // .assignee)
      }
' 2>/dev/null)"; then
    echo "notify-mayor-on-stalled-bead: jq filter failed for beads list" >&2
    QUERY_FAILED=$((QUERY_FAILED + 1))
    ROWS=""
fi

while IFS= read -r row; do
    [ -n "$row" ] || continue

    BEAD_ID="$(printf '%s' "$row" | jq -r '.id')"
    ASSIGNEE="$(printf '%s' "$row" | jq -r '.assignee')"
    UPDATED_AT="$(printf '%s' "$row" | jq -r '.updated_at')"
    SESSION_ID="$(printf '%s' "$row" | jq -r '.session_id')"

    SEEN_IDS="$(printf '%s' "$SEEN_IDS" | jq --arg id "$BEAD_ID" '. + [$id]')"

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

    # Record claim for claim-contention detection across rigs.
    printf '%s\t%s\n' "$SESSION_ID" "$BEAD_ID" >> "$SESSION_CLAIMS_FILE"

    SESSION_STATE="$(printf '%s' "$SESSION_ROW" | jq -r '(.state // "") | ascii_downcase')"
    SESSION_WAIT="$(printf '%s' "$SESSION_ROW" | jq -r '.wait // empty')"
    HAS_OPEN_WAIT=0
    if [ -n "$OPEN_WAIT_SESSIONS" ] && grep -Fxq "$SESSION_ID" <<< "$OPEN_WAIT_SESSIONS"; then
        HAS_OPEN_WAIT=1
    fi

    if [ "$HAS_OPEN_WAIT" -eq 1 ] || [ -n "$SESSION_WAIT" ] || [ "$SESSION_STATE" = "asleep" ] || [ "$SESSION_STATE" = "suspended" ] || [ "$SESSION_STATE" = "closed" ]; then
        continue
    fi

    UPDATED_EPOCH="$(iso_to_epoch "$UPDATED_AT")"
    if [ "$UPDATED_EPOCH" -le 0 ]; then
        echo "notify-mayor-on-stalled-bead: warning: invalid updated_at '${UPDATED_AT}' on bead $BEAD_ID; skipping" >&2
        continue
    fi
    BEAD_IDLE_SECONDS=$((NOW_EPOCH - UPDATED_EPOCH))

    if [ "$UPDATED_EPOCH" -gt 0 ] && [ "$BEAD_IDLE_SECONDS" -lt "$STALE_SECONDS" ]; then
        STATE="$(printf '%s' "$STATE" | jq \
            --arg id "$BEAD_ID" \
            --arg upd "$UPDATED_AT" \
            --argjson now "$NOW_EPOCH" \
            --arg now_iso "$NOW_ISO" \
            '.[$id] = ((.[$id] // {}) + {updated_at: $upd, last_activity_epoch: $now, last_seen_iso: $now_iso})')"
        continue
    fi

    # Check worker logs (including ACP transcripts under .gc/transcripts/acp in
    # gc v1.6.0); fall back to bead updated_at + session metadata when logs are
    # empty or unavailable.
    LOGS_UNAVAILABLE=0
    if RAW_LOG="$("$GC_BIN" --city "$CITY" session logs "$SESSION_ID" --tail 5 2>/dev/null)" && [ -n "${RAW_LOG//[[:space:]]/}" ]; then
        LOG_TAIL="$(printf '%s\n' "$RAW_LOG" | tail -n 20)"
        FINGERPRINT="$(hash_text "${UPDATED_AT}|${LOG_TAIL}")"
    else
        LOGS_UNAVAILABLE=1
        LOG_TAIL=""
        META_FP="$(printf '%s' "$SESSION_ROW" | jq -r '[.state // "", .last_nudge_delivered_at // "", .execution_claim_nudge_at // ""] | join("|")')"
        FINGERPRINT="$(hash_text "NO_LOGS|${UPDATED_AT}|${META_FP}")"
    fi

    PREV_FP="$(printf '%s' "$STATE" | jq -r --arg id "$BEAD_ID" '.[$id].fingerprint // ""')"
    PREV_ACT="$(printf '%s' "$STATE" | jq -r --arg id "$BEAD_ID" '.[$id].last_activity_epoch // 0')"
    LAST_NOTIFIED="$(printf '%s' "$STATE" | jq -r --arg id "$BEAD_ID" '.[$id].last_notified_epoch // 0')"

    if [ "$FINGERPRINT" != "$PREV_FP" ] || [ "$PREV_ACT" -eq 0 ]; then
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

    if [ "$LAST_NOTIFIED" -gt 0 ] && [ $((NOW_EPOCH - LAST_NOTIFIED)) -lt "$RENOTIFY_SECONDS" ]; then
        continue
    fi

    QUIET_MINS=$((QUIET_SECONDS / 60))
    NOTE=""
    if [ "$LOGS_UNAVAILABLE" -eq 1 ]; then
        NOTE=" (logs unavailable or empty — check usage/rate limit or transcript)"
        INSPECT_HINT="gc session list --json"
    else
        if grep -qiE 'usage limit|rate[ -]?limit|hit your limit|quota exceeded|too many requests|((http|status|code|error)[^0-9]{1,8}429\b)|(\b429[[:space:]]+too many)' <<< "$LOG_TAIL"; then
            NOTE=" (possible provider usage/rate limit in logs)"
        fi
        INSPECT_HINT="gc session peek $SESSION_ID"
    fi

    load_work_events
    EVENT_CTX=""
    if [ "$EVENTS_ESC_JSON" != "[]" ]; then
        ESC_CTX="$(printf '%s' "$EVENTS_ESC_JSON" | jq -r --arg bid "$BEAD_ID" --arg sid "$SESSION_ID" '
            [ .[] | select(((.payload? // {}).bead_id // "") == $bid or ((.payload? // {}).session_id // .session_id // "") == $sid) ]
            | last
            | if . == null then "" else
                (.payload? // {}) as $p
                | "work.escalated"
                + (if (($p.rung // "") | tostring) != "" then " rung=" + (($p.rung | tostring) | gsub("[\\r\\n]+"; " ")) else "" end)
                + (if (($p.reason // "") | tostring) != "" then " reason=" + (($p.reason | tostring) | gsub("[\\r\\n]+"; " ")) else "" end)
              end
        ' 2>/dev/null || true)"
        [ -n "$ESC_CTX" ] && EVENT_CTX="$ESC_CTX"
    fi
    if [ "$EVENTS_RL_JSON" != "[]" ]; then
        RL_CTX="$(printf '%s' "$EVENTS_RL_JSON" | jq -r --arg bid "$BEAD_ID" --arg sid "$SESSION_ID" '
            [ .[] | select(((.payload? // {}).session_id // .session_id // "") == $sid or (((.payload? // {}).claims // []) | index($bid) != null)) ]
            | last
            | if . == null then "" else
                (.payload? // {}) as $p
                | "work.rate_limited"
                + (if (($p.transition // "") | tostring) != "" then " transition=" + (($p.transition | tostring) | gsub("[\\r\\n]+"; " ")) else "" end)
                + (if (($p.cause // "") | tostring) != "" then " cause=" + (($p.cause | tostring) | gsub("[\\r\\n]+"; " "))
                   elif (($p.error_code // "") | tostring) != "" then " code=" + (($p.error_code | tostring) | gsub("[\\r\\n]+"; " "))
                   else "" end)
              end
        ' 2>/dev/null || true)"
        [ -n "$RL_CTX" ] && EVENT_CTX="${EVENT_CTX:+${EVENT_CTX}; }${RL_CTX}"
    fi
    [ -n "$EVENT_CTX" ] && EVENT_CTX=" [${EVENT_CTX}]"

    STALLED_IDS+=("$BEAD_ID")
    STALLED_LINES+=("$BEAD_ID (${QUIET_MINS}m quiet, session $SESSION_ID)${NOTE}${EVENT_CTX} — Inspect: $INSPECT_HINT")
done <<< "$ROWS"

if [ "${#STALLED_IDS[@]}" -gt 0 ]; then
    if [ "${#STALLED_IDS[@]}" -eq 1 ]; then
        MSG="STALLED BEAD: ${STALLED_LINES[0]}"
    else
        MSG="STALLED BEADS (${#STALLED_IDS[@]}):"
        for line in "${STALLED_LINES[@]}"; do
            MSG="${MSG}
- ${line}"
        done
    fi

    if nudge_mayor "$MSG"; then
        IDS_JSON="$(printf '%s\n' "${STALLED_IDS[@]}" | jq -R . | jq -s .)"
        STATE="$(printf '%s' "$STATE" | jq \
            --argjson ids "$IDS_JSON" \
            --argjson now "$NOW_EPOCH" \
            --arg now_iso "$NOW_ISO" '
            reduce $ids[] as $id (.; .[$id] = ((.[$id] // {}) + {last_notified_epoch: $now, last_notified_iso: $now_iso}))
        ')"
        NOTIFIED=$((NOTIFIED + ${#STALLED_IDS[@]}))
    else
        echo "notify-mayor-on-stalled-bead: FAILED to nudge ${RECIPIENT:-mayor (unresolved)} for ${#STALLED_IDS[@]} stalled bead(s)" >&2
        FAILED=$((FAILED + 1))
    fi
fi

# Claim-contention check: alert if a single session holds >1 in_progress bead.
if [ -s "$SESSION_CLAIMS_FILE" ]; then
    while IFS=$'\t' read -r sid count beads; do
        [ -n "$sid" ] || continue
        [ "$count" -gt 1 ] || continue
        KEY="contention:${sid}"
        LAST_C="$(printf '%s' "$STATE" | jq -r --arg id "$KEY" '.[$id].last_notified_epoch // 0')"
        if [ "$LAST_C" -gt 0 ] && [ $((NOW_EPOCH - LAST_C)) -lt "$RENOTIFY_SECONDS" ]; then
            continue
        fi
        MSG="CLAIM CONTENTION: session $sid holds $count in_progress beads: $beads"
        if nudge_mayor "$MSG"; then
            STATE="$(printf '%s' "$STATE" | jq \
                --arg id "$KEY" \
                --argjson now "$NOW_EPOCH" \
                --arg now_iso "$NOW_ISO" \
                '.[$id] = {last_activity_epoch: $now, last_notified_epoch: $now, last_notified_iso: $now_iso}')"
            NOTIFIED=$((NOTIFIED + 1))
        else
            FAILED=$((FAILED + 1))
        fi
    done < <(awk -F'\t' '{c[$1]++; b[$1]=(b[$1]?b[$1]","$2:$2)} END {for (s in c) if (c[s]>1) printf "%s\t%d\t%s\n", s, c[s], b[s]}' "$SESSION_CLAIMS_FILE")
fi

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
    echo "notify-mayor-on-stalled-bead: nudged $RECIPIENT on $NOTIFIED alert(s)"
fi

if [ "$FAILED" -gt 0 ]; then
    echo "notify-mayor-on-stalled-bead: $FAILED notification(s) failed" >&2
    exit 1
fi
if [ "$QUERY_FAILED" -gt 0 ]; then
    echo "notify-mayor-on-stalled-bead: $QUERY_FAILED rig query(ies) failed" >&2
    exit 1
fi
