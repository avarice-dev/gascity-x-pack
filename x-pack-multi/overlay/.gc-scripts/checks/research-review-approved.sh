#!/usr/bin/env bash
# Check script for research-deep-review bounded retry loop.
# Validates dossier.md against research.dossier.v1 AND checks the single-owner
# research_review.verdict written by {target}.revise-dossier for the current attempt.

set -euo pipefail

gmol() {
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
CHECK_NAME="research-review-approved"
# shellcheck source=lib-check-helpers.sh
. "$SCRIPT_DIR/lib-check-helpers.sh"

BEAD_ID="${GC_BEAD_ID:-}"
require_check_env gc uv jq

VALIDATOR="$SCRIPT_DIR/validate_research.py"
[ -f "$VALIDATOR" ] || fail_infra "validator missing: $VALIDATOR"

GC_ERR="$(mktemp)"
trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP

BEAD_JSON="$(fetch_bead_json "$BEAD_ID" "$GC_ERR")"

ROOT_ID="$(metadata_value "$BEAD_JSON" "gc.root_bead_id")"
ATTEMPT="$(metadata_value "$BEAD_JSON" "gc.attempt")"
SCOPE_REF="$(metadata_value "$BEAD_JSON" "gc.scope_ref")"
[ -n "$SCOPE_REF" ] || SCOPE_REF="$(metadata_value "$BEAD_JSON" "gc.step_ref")"
STEP_ID="$(metadata_value "$BEAD_JSON" "gc.step_id")"

[ -n "$ROOT_ID" ] || fail_infra "missing gc.root_bead_id on $BEAD_ID"

ROOT_JSON="$(fetch_bead_json "$ROOT_ID" "$GC_ERR")"

ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.research.artifact_root")"
DEPTH="$(metadata_value "$ROOT_JSON" "gc.research.depth")"
OUTPUT_MODE="$(metadata_value "$ROOT_JSON" "gc.research.output_mode")"
[ -n "$OUTPUT_MODE" ] || OUTPUT_MODE="report"
SLUG="$(metadata_value "$ROOT_JSON" "gc.research.slug")"

[ -n "$ARTIFACT_ROOT" ] || { echo "ERROR: missing gc.research.artifact_root on $ROOT_ID" >&2; exit 1; }

# Always validate the dossier artifact itself before checking verdict
VALIDATOR_ARGS=(--schema "research.dossier.v1" --artifact "$ARTIFACT_ROOT/dossier.md")
[ -n "$DEPTH" ] && VALIDATOR_ARGS+=(--depth "$DEPTH")
[ -n "$OUTPUT_MODE" ] && VALIDATOR_ARGS+=(--output-mode "$OUTPUT_MODE")
[ -n "$SLUG" ] && VALIDATOR_ARGS+=(--slug "$SLUG")
run_check_validator "$VALIDATOR" "${VALIDATOR_ARGS[@]}"

GMOL_JSON="$(gmol "$ROOT_ID")" || fail_infra "gmol query failed for workflow root $ROOT_ID"
VERDICT="$(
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
              ((.metadata["gc.continuation_group"] // "") == "research-deep-review-fixes")
            end
          )
        | {attempt: ((.metadata["gc.attempt"] // "0") | tonumber? // 0), updated_at: (.updated_at // ""), verdict: (.metadata["research_review.verdict"] // "")}
        | select(.verdict != "")
      ] | sort_by(.attempt, .updated_at) | last.verdict // ""
    '
)" || fail_infra "cannot read research review verdict for $ROOT_ID"

case "$VERDICT" in
  approved|done|pass)
    APPROVED_SHA256="$(metadata_value "$ROOT_JSON" "gc.research.approved_dossier_sha256")"
    if [ "$DEPTH" = "deep" ] && [ -z "$APPROVED_SHA256" ]; then
      echo "Research deep review missing gc.research.approved_dossier_sha256 on $ROOT_ID" >&2
      exit 1
    fi
    if [ -n "$APPROVED_SHA256" ]; then
      ACTUAL_SHA256="$(sha256sum "$ARTIFACT_ROOT/dossier.md" | awk '{print $1}')"
      if [ "$ACTUAL_SHA256" != "$APPROVED_SHA256" ]; then
        echo "Research deep review dossier digest mismatch ($ACTUAL_SHA256 != $APPROVED_SHA256)" >&2
        exit 1
      fi
    fi
    echo "Research deep review approved"
    exit 0
    ;;
  iterate|fail|retry|"")
    echo "Research deep review requires another pass (verdict=${VERDICT:-empty})"
    exit 1
    ;;
  *)
    echo "Unknown research_review.verdict: $VERDICT" >&2
    exit 1
    ;;
esac
