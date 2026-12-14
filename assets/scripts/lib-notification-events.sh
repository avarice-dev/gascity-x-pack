#!/usr/bin/env bash
# Shared cursor replay for the mayor notification orders.

_fetch_since_events() {
    local event_type="$1" err_file rc=0 err_text
    err_file="$(mktemp)"
    EVENTS="$("$GC_BIN" --city "$CITY" events --type "$event_type" --since "$LOOKBACK" 2>"$err_file")" || rc=$?
    err_text="$(cat "$err_file" 2>/dev/null || true)"
    rm -f "$err_file"
    if [ "$rc" -ne 0 ]; then
        [ -n "$err_text" ] && printf '%s\n' "$err_text" >&2
        return "$rc"
    fi
    if printf '%s' "$err_text" | grep -qiE 'ran out of time|showing the newest|truncat|narrower --since'; then
        echo "notification replay: incomplete --since window detected; refusing to advance cursor: $err_text" >&2
        return 1
    fi
    return 0
}

load_notification_events() {
    local event_type="$1" head bounds first
    head="$("$GC_BIN" --city "$CITY" events --seq)" || return 1
    if [[ ! $head =~ ^[0-9]+$ || ( -n $LAST_SEQ && ! $LAST_SEQ =~ ^[0-9]+$ ) ]]; then
        echo "notification replay: invalid event cursor (saved='$LAST_SEQ', head='$head')" >&2
        return 1
    fi

    EVENTS=""
    if [[ -z $LAST_SEQ || $LAST_SEQ == 0 ]]; then
        # Bootstrap deliberately covers only the configured lookback window.
        _fetch_since_events "$event_type" || return 1
        MAX_SEEN_SEQ="$head"
        return 0
    fi

    MAX_SEEN_SEQ="$LAST_SEQ"
    if (( head < LAST_SEQ )); then
        echo "notification replay: warning: event head $head is behind saved cursor $LAST_SEQ (journal reset); rebasing to lookback $LOOKBACK" >&2
        LAST_SEQ=""
        _fetch_since_events "$event_type" || return 1
        MAX_SEEN_SEQ="$head"
        return 0
    fi
    (( head > LAST_SEQ )) || return 0

    # Plain events lists are capped at one page. The watch command paginates
    # buffered replay. Read all types so a sequence gap signals journal loss
    # rather than the result of a type filter.
    EVENTS="$("$GC_BIN" --city "$CITY" events --watch --after "$LAST_SEQ" --timeout 30s)" || return 1
    bounds="$(jq -ers --argjson last "$LAST_SEQ" '
      if length > 0 and all(.[]; (.seq | type) == "number" and .seq > $last)
      then [map(.seq) | min, max] | @tsv
      else error("invalid or empty cursor replay")
      end
    ' <<< "$EVENTS")" || return 1
    # shellcheck disable=SC2034
    IFS=$'\t' read -r first MAX_SEEN_SEQ <<< "$bounds"
    if (( first > LAST_SEQ + 1 )); then
        echo "notification replay: warning: journal gap after $LAST_SEQ (first retained sequence $first)" >&2
    fi
}
