#!/usr/bin/env bash
# rig-owner-triage.sh — wake every rig-owner session for a survey pass.
#
# Zero-token plumbing: enumerate rig-owner sessions city-wide and nudge each
# with the standard triage prompt. The decision of what to escalate (and what
# rollups/status to write) stays entirely with each rig-owner, informed by its
# prompt. This script never reads beads and never decides escalations.
set -euo pipefail

if ! command -v jq >/dev/null 2>&1; then
    echo "rig-owner-triage: jq is required but not found in PATH" >&2
    exit 1
fi

GC_BIN="${GC_BIN:-gc}"
CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-${GC_STORE_ROOT:-.}}}"

# shellcheck disable=SC2034
CITY="$CITY_DIR"
# shellcheck source=lib-session-aliases.sh
. "$(dirname "$0")/lib-session-aliases.sh"

# Only this pack's owners (by backing template), active or asleep.
session_ids="$(pack_session_lookup rig-owners)"

if [ -z "$session_ids" ]; then
    echo "rig-owner-triage: no live rig-owner sessions"
    exit 0
fi

NUDGE_TIMEOUT="${GC_TRIAGE_NUDGE_TIMEOUT:-15}"
nudged=0
failed=0
while IFS= read -r sid; do
    [ -n "$sid" ] || continue
    nudge_cmd=("$GC_BIN" --city "$CITY_DIR" session nudge "$sid" --delivery queue
        "Triage tick: survey your rig, write rollups for anything off-baseline, refresh your status file.")
    if command -v timeout >/dev/null 2>&1; then
        nudge_cmd=(timeout "$NUDGE_TIMEOUT" "${nudge_cmd[@]}")
    fi
    rc=0
    "${nudge_cmd[@]}" >/dev/null || rc=$?
    if [ "$rc" -eq 0 ]; then
        nudged=$((nudged + 1))
    else
        echo "rig-owner-triage: nudge failed for session $sid (exit $rc)" >&2
        failed=$((failed + 1))
    fi
done <<< "$session_ids"

echo "rig-owner-triage: nudged $nudged rig-owner session(s)"

[ "$failed" -eq 0 ]
