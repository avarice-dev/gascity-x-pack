#!/usr/bin/env bash
# Check script for compound-plan-review design-review retry loops.

set -euo pipefail

gmol() {   # root_id -> molecule-member JSON array
    # `gc bd list --metadata-field` is a collection query carrying no bead id,
    # so on a city that relocates the graph class bd has nothing to route on and
    # refuses the read -- and the `2>/dev/null` below turned that refusal into an
    # empty set, so this gate never saw design_review.verdict and looped until Ralph
    # ran out of attempts.
    #
    # `gc ready` is the federating reader: city store, rig stores and the
    # relocated graph store, across both tiers. It takes exactly one --status
    # and has no --all, so the member set is the union of one leg per status.
    # The four legs are independent reads, so run them concurrently: a check
    # gate has a 10m budget and each `gc ready` costs ~17s on a loaded city.
    # A leg that fails is reported on stderr and fails the function rather than
    # contributing an empty set -- silent starvation is the bug being fixed.
    local root="$1" tmp st rc=0
    tmp="$(mktemp -d)" || return 1
    for st in open in_progress blocked closed; do
        { gc ready --metadata-field "gc.root_bead_id=$root" --status "$st" --limit 0 --json \
            >"$tmp/$st.json" || printf '%s\n' "$st" >>"$tmp/failed"; } &
    done
    wait
    if [ -s "$tmp/failed" ]; then
        echo "gmol: gc ready failed for status: $(tr '\n' ' ' <"$tmp/failed")" >&2
        rc=1
    fi
    if [ "$rc" -eq 0 ]; then
        jq -es 'if length == 4 and all(.[]; type == "array") then (add // [] | unique_by(.id) | sort_by(.updated_at // "")) else error("expected 4 arrays") end' "$tmp"/*.json || rc=1
    fi
    rm -rf "$tmp"
    return "$rc"
}

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC2034
CHECK_NAME="design-review-approved"
# shellcheck source=lib-check-helpers.sh
source "$SCRIPT_DIR/lib-check-helpers.sh"

require_check_env gc jq
BEAD_ID="$GC_BEAD_ID"

GC_ERR="$(mktemp)"
# EXIT alone does not fire on an untrapped signal, and check gates run under a
# documented 10m dispatcher budget -- timeout kills are an expected path, not a
# hypothetical one, so each would leak this capture file. SIGKILL leaks either way.
trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP
BEAD_JSON="$(fetch_bead_json "$BEAD_ID" "$GC_ERR")"
ROOT_ID=$(printf '%s\n' "$BEAD_JSON" | jq -r 'if type == "array" then (.[0].metadata["gc.root_bead_id"] // "") else (.metadata["gc.root_bead_id"] // "") end')
ATTEMPT=$(printf '%s\n' "$BEAD_JSON" | jq -r 'if type == "array" then (.[0].metadata["gc.attempt"] // "") else (.metadata["gc.attempt"] // "") end')
SCOPE_REF=$(printf '%s\n' "$BEAD_JSON" | jq -r 'if type == "array" then (.[0].metadata["gc.scope_ref"] // .[0].metadata["gc.step_ref"] // "") else (.metadata["gc.scope_ref"] // .metadata["gc.step_ref"] // "") end')
STEP_ID=$(printf '%s\n' "$BEAD_JSON" | jq -r 'if type == "array" then (.[0].metadata["gc.step_id"] // "") else (.metadata["gc.step_id"] // "") end')
if [ -z "$ROOT_ID" ]; then
    echo "ERROR: missing gc.root_bead_id on $BEAD_ID" >&2
    exit 1
fi

GMOL_JSON="$(gmol "$ROOT_ID")" || fail_infra "gmol query failed for workflow root $ROOT_ID"
VERDICT=$(
    printf '%s\n' "$GMOL_JSON" |
        jq -r --arg root "$ROOT_ID" --arg attempt "$ATTEMPT" --arg scope "$SCOPE_REF" --arg step "$STEP_ID" '
            [
              .[]
              | select(.metadata["gc.root_bead_id"] == $root)
              | select(($attempt == "") or ((.metadata["gc.attempt"] // "") == $attempt))
              | select(
                  if $attempt != "" and $scope != "" then
                    ((.metadata["gc.scope_ref"] // "") == $scope)
                  elif $step != "" then
                    ((.metadata["gc.ralph_step_id"] // "") == $step) or
                    (((.metadata["gc.scope_ref"] // "") | startswith($step + ".iteration.")))
                  elif $scope != "" then
                    ((.metadata["gc.scope_ref"] // "") == $scope)
                  else
                    ((.metadata["gc.continuation_group"] // "") as $cg | ($cg == "compound-plan-review-fixes" or $cg == "design-review-fixes"))
                  end
                )
              | {attempt: ((.metadata["gc.attempt"] // "0") | tonumber? // 0), updated_at: (.updated_at // ""), verdict: (.metadata["design_review.verdict"] // "")}
              | select(.verdict != "")
            ] | sort_by(.attempt, .updated_at) | last.verdict // ""
        '
)

case "$VERDICT" in
    done|approved|pass)
        echo "Design review approved"
        exit 0
        ;;
    iterate|fail|retry|"")
        echo "Design review needs another pass"
        exit 1
        ;;
    *)
        echo "Unknown design-review verdict: $VERDICT" >&2
        exit 1
        ;;
esac
