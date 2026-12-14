#!/usr/bin/env bash
# notify-mayor-on-human-mail — forward mail addressed to "human" to mayor with
# --notify so interactive approval gates and escalations wake the mayor session.
# Uses a persisted gc events --after <seq> cursor + retry queue for failed deliveries.
set -euo pipefail

if ! command -v jq >/dev/null 2>&1; then
    echo "notify-mayor-on-human-mail: jq is required but not found in PATH" >&2
    exit 1
fi

CITY="${GC_CITY_PATH:-${GC_CITY:-${GC_STORE_ROOT:-.}}}"
GC_BIN="${GC_BIN:-gc}"
# shellcheck disable=SC2034
LOOKBACK="${GC_NOTIFY_HUMAN_MAIL_LOOKBACK:-5m}"
RETENTION="${GC_NOTIFY_HUMAN_MAIL_RETENTION:-2h}"
# Empty means "resolve this pack's mayor session when there is something to send".
RECIPIENT="${GC_NOTIFY_HUMAN_MAIL_RECIPIENT:-}"
# shellcheck source=lib-session-aliases.sh
. "$(dirname "$0")/lib-session-aliases.sh"

STATE_DIR="${GC_PACK_STATE_DIR:-${GC_CITY_RUNTIME_DIR:-$CITY/.gc/runtime}/packs/${GC_PACK_NAME:-x-pack}}"
STATE_FILE="$STATE_DIR/notify-mayor-on-human-mail-state.json"
mkdir -p "$STATE_DIR"

duration_to_seconds() {
    case "$1" in
        *h) echo $(( ${1%h} * 3600 )) ;;
        *m) echo $(( ${1%m} * 60 )) ;;
        *s) echo "${1%s}" ;;
        *)  echo "$1" ;;
    esac
}

# Load or migrate state: {last_seq: int|null, sent: {id: iso}, pending: {id: row}}
RAW_STATE=""
if [ -f "$STATE_FILE" ]; then
    RAW_STATE="$(cat "$STATE_FILE")"
fi
if [ -z "$RAW_STATE" ]; then
    STATE='{"last_seq":null,"sent":{},"pending":{}}'
else
    STATE="$(printf '%s' "$RAW_STATE" | jq -c '
        if type != "object" then
            {"last_seq":null,"sent":{},"pending":{}}
        elif has("sent") and has("last_seq") then
            . + {pending: (.pending // {})}
        else
            {"last_seq":null,"sent":.,"pending":{}}
        end
    ' 2>/dev/null || printf '{"last_seq":null,"sent":{},"pending":{}}')"
fi

LAST_SEQ="$(printf '%s' "$STATE" | jq -r '.last_seq // empty')"

# shellcheck source=lib-notification-events.sh
. "$(dirname "$0")/lib-notification-events.sh"
load_notification_events mail.sent || {
    echo "notify-mayor-on-human-mail: event replay failed" >&2
    exit 1
}

NOW="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
PREVIEW_LIMIT="${GC_NOTIFY_HUMAN_MAIL_PREVIEW_CHARS:-500}"
MAX_PENDING="${GC_NOTIFY_HUMAN_MAIL_MAX_PENDING:-50}"
[[ $PREVIEW_LIMIT =~ ^[0-9]+$ ]] || PREVIEW_LIMIT=500
[[ $MAX_PENDING =~ ^[0-9]+$ ]] || MAX_PENDING=50
RETENTION_S="$(duration_to_seconds "$RETENTION")"

NEW_CANDIDATES=""
if [ -n "$EVENTS" ]; then
    if ! NEW_CANDIDATES="$(printf '%s\n' "$EVENTS" \
        | jq -c --arg recip "$RECIPIENT" --arg now "$NOW" --argjson last_seq "${LAST_SEQ:-0}" --argjson preview_max "$PREVIEW_LIMIT" '
                 select(.type == "mail.sent" and (.seq // 0) > $last_seq)
                 | (.payload.message.from // .actor // "") as $sender
                 | select((.message == "human" or (.payload.message.to // "") == "human")
                          and ($recip == "" or $sender != $recip)
                          and (($sender | test("(^|[/.])mayor$")) | not))
                 | (.payload.message.id // .subject // "") as $id
                 | (.payload.message.body // "") as $raw_body
                 | {
                     id: $id,
                     from: (.payload.message.from // .actor // "unknown"),
                     rig: (.payload.rig // ""),
                     subject: (.payload.message.subject // "(no subject)"),
                     body: (if ($raw_body | length) > $preview_max
                            then ($raw_body[0:$preview_max] + "\n...[truncated; run: gc mail read " + $id + "]")
                            else $raw_body end),
                     thread_id: (.payload.message.thread_id // ""),
                     queued_at: $now
                   }
                 | select(.id != "")')"; then
        echo "notify-mayor-on-human-mail: jq filter failed on events JSONL" >&2
        exit 1
    fi
fi

# Expire stale pending entries and normalize oversized legacy bodies BEFORE delivery.
PENDING_ROWS="$(printf '%s' "$STATE" | jq -c --argjson keep "$RETENTION_S" --argjson preview_max "$PREVIEW_LIMIT" '
    (.pending // {})
    | to_entries
    | map(select((.value.queued_at // null) == null or (now - (.value.queued_at | fromdateiso8601)) <= $keep))
    | map(.key as $k | .value + {
        id: (.value.id // $k),
        body: ((.value.body // "") | if length > $preview_max then .[0:$preview_max] + "\n...[truncated; run: gc mail read " + ($k) + "]" else . end)
      })
    | .[]
')"
ALL_ROWS="$(printf '%s\n%s\n' "$PENDING_ROWS" "$NEW_CANDIDATES" | awk 'NF')"

NOTIFIED=0
FAILED=0
PENDING_TMP="$(mktemp "$STATE_DIR/.notify-mayor-on-human-mail-pending.XXXXXX")"
trap 'rm -f "$PENDING_TMP"' EXIT

if [ -n "$ALL_ROWS" ]; then
    while IFS= read -r row; do
        [ -n "$row" ] || continue

        MSG_ID="$(printf '%s' "$row" | jq -r '.id')"
        [ -n "$MSG_ID" ] || continue

        if printf '%s' "$STATE" | jq -e --arg k "$MSG_ID" '.sent | has($k)' >/dev/null 2>&1; then
            STATE="$(printf '%s' "$STATE" | jq -c --arg k "$MSG_ID" --arg now "$NOW" '.sent[$k] = $now')"
            continue
        fi

        FROM="$(printf '%s' "$row" | jq -r '.from')"
        RIG="$(printf '%s' "$row" | jq -r '.rig')"
        ORIG_SUBJECT="$(printf '%s' "$row" | jq -r '.subject')"
        ORIG_BODY="$(printf '%s' "$row" | jq -r '.body')"
        THREAD_ID="$(printf '%s' "$row" | jq -r '.thread_id')"

        FWD_SUBJECT="HUMAN MAIL [from $FROM]: $ORIG_SUBJECT"
        FWD_BODY="Original mail ID: $MSG_ID
From: $FROM
To: human
Read full message: gc mail read $MSG_ID"
        [ -n "$RIG" ] && FWD_BODY="$FWD_BODY
Rig: $RIG"
        [ -n "$THREAD_ID" ] && FWD_BODY="$FWD_BODY
Thread: $THREAD_ID"
        FWD_BODY="$FWD_BODY

---
$ORIG_BODY"

        if ensure_mayor_recipient && "$GC_BIN" --city "$CITY" mail send "$RECIPIENT" -s "$FWD_SUBJECT" -m "$FWD_BODY" --notify >/dev/null; then
            STATE="$(printf '%s' "$STATE" | jq -c --arg k "$MSG_ID" --arg now "$NOW" '.sent[$k] = $now')"
            NOTIFIED=$((NOTIFIED + 1))
        else
            echo "notify-mayor-on-human-mail: FAILED to forward $MSG_ID to ${RECIPIENT:-mayor (unresolved)}; queuing retry" >&2
            printf '%s\n' "$row" | jq -c --arg k "$MSG_ID" --arg now "$NOW" --argjson preview_max "$PREVIEW_LIMIT" '
                . + {
                    id: $k,
                    queued_at: (.queued_at // $now),
                    body: ((.body // "") | if length > $preview_max then .[0:$preview_max] + "\n...[truncated; run: gc mail read " + $k + "]" else . end)
                }
            ' >> "$PENDING_TMP"
            FAILED=$((FAILED + 1))
        fi
    done <<EOF
$ALL_ROWS
EOF
fi

STATE="$(printf '%s' "$STATE" | jq -c --argjson keep "$RETENTION_S" --argjson seq "$MAX_SEEN_SEQ" --slurpfile pending_list "$PENDING_TMP" --argjson max_pending "$MAX_PENDING" '
    .last_seq = $seq
    | .pending = (
        ($pending_list // [])
        | map({key: .id, value: .})
        | from_entries
        | to_entries
        | map(select((.value.queued_at // null) == null or (now - (.value.queued_at | fromdateiso8601)) <= $keep))
        | sort_by(.value.queued_at // "")
        | (if $max_pending <= 0 then [] elif length > $max_pending then .[-$max_pending:] else . end)
        | from_entries
      )
    | .sent = ((.sent // {}) | with_entries(select((now - (.value | fromdateiso8601)) <= $keep)))
')"

TMP="$(mktemp "$STATE_DIR/.notify-mayor-on-human-mail-state.XXXXXX")"
printf '%s\n' "$STATE" > "$TMP"
mv -f "$TMP" "$STATE_FILE"

if [ "$NOTIFIED" -gt 0 ]; then
    echo "notify-mayor-on-human-mail: forwarded $NOTIFIED human mail(s) to $RECIPIENT"
fi

if [ "$FAILED" -gt 0 ]; then
    echo "notify-mayor-on-human-mail: $FAILED notification(s) failed (queued for retry)" >&2
    exit 1
fi
