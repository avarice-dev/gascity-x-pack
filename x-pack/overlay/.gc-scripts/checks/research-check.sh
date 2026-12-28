#!/usr/bin/env bash
set -euo pipefail

# Deterministic schema check gate for research workflow steps.
#
# Step metadata contract:
#   gc.artifact.schema - research.{scope,evidence,spike,gap_fill,dossier,review}.v1
#   gc.artifact.file   - filename inside $ARTIFACT_ROOT (e.g., scope.md, dossier.md)
#   gc.artifact.lane   - optional expected lane for research.evidence.v1
#
# Review stage is derived from gc.step_id leaf (light-verify, fact-check, adversarial-critique).
# When STEP_LEAF == light-verify, status == approved and dossier.md validation are required.

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC2034
CHECK_NAME="research-check"
# shellcheck source=lib-check-helpers.sh
source "$SCRIPT_DIR/lib-check-helpers.sh"

require_check_env gc python3 jq
BEAD_ID="$GC_BEAD_ID"

VALIDATOR="$SCRIPT_DIR/validate_research.py"
GC_OPS="$SCRIPT_DIR/../gc_ops.py"
[ -f "$VALIDATOR" ] || fail_infra "validator missing: $VALIDATOR"

GC_ERR="$(mktemp)"
trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP

SHOW_JSON="$(fetch_bead_json "$BEAD_ID" "$GC_ERR")"

SCHEMA="$(metadata_value "$SHOW_JSON" "gc.artifact.schema")"
[ -n "$SCHEMA" ] || fail_artifact "step metadata gc.artifact.schema is missing on $BEAD_ID"

ARTIFACT_FILE="$(metadata_value "$SHOW_JSON" "gc.artifact.file")"
[ -n "$ARTIFACT_FILE" ] || fail_artifact "step metadata gc.artifact.file is missing on $BEAD_ID"

ROOT_ID="$(metadata_value "$SHOW_JSON" "gc.root_bead_id")"
ROOT_JSON="$SHOW_JSON"
if [ -n "$ROOT_ID" ] && [ "$ROOT_ID" != "$BEAD_ID" ]; then
  ROOT_JSON="$(fetch_bead_json "$ROOT_ID" "$GC_ERR")"
fi

ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.context.artifact_root")"
[ -n "$ARTIFACT_ROOT" ] || fail_artifact "missing gc.context.artifact_root on workflow root ${ROOT_ID:-$BEAD_ID}"

DEPTH="$(metadata_value "$ROOT_JSON" "gc.var.depth")"
case "$DEPTH" in
  light|deep) ;;
  *) fail_artifact "gc.var.depth must be light|deep on workflow root ${ROOT_ID:-$BEAD_ID}, got '${DEPTH}'" ;;
esac
OUTPUT_MODE="$(metadata_value "$ROOT_JSON" "gc.var.output_mode")"
[ -n "$OUTPUT_MODE" ] || OUTPUT_MODE="report"
SLUG="$(metadata_value "$ROOT_JSON" "gc.context.slug")"
RUN_SPIKE="$(metadata_value "$ROOT_JSON" "gc.var.run_spike")"
[ -n "$RUN_SPIKE" ] || RUN_SPIKE="auto"

ARTIFACT_PATH="$ARTIFACT_ROOT/$ARTIFACT_FILE"
DOSSIER_PATH="$ARTIFACT_ROOT/dossier.md"
SCOPE_PATH="$ARTIFACT_ROOT/scope.md"

LANE="$(metadata_value "$SHOW_JSON" "gc.artifact.lane")"
STEP_LEAF="$(metadata_value "$SHOW_JSON" "gc.step_id")"
STEP_LEAF="$(printf '%s' "$STEP_LEAF" | sed -E 's/\.(iteration|attempt)\.[0-9]+$//')"
STEP_LEAF="${STEP_LEAF##*.}"
STAGE=""
if [ "$SCHEMA" = "research.review.v1" ]; then
  STAGE="$STEP_LEAF"
fi

VALIDATOR_ARGS=(--schema "$SCHEMA" --artifact "$ARTIFACT_PATH")
[ -n "$DEPTH" ] && VALIDATOR_ARGS+=(--depth "$DEPTH")
[ -n "$OUTPUT_MODE" ] && VALIDATOR_ARGS+=(--output-mode "$OUTPUT_MODE")
[ -n "$SLUG" ] && VALIDATOR_ARGS+=(--slug "$SLUG")
[ -n "$LANE" ] && VALIDATOR_ARGS+=(--lane "$LANE")
[ -n "$STAGE" ] && VALIDATOR_ARGS+=(--stage "$STAGE")
if [ "$SCHEMA" = "research.scope.v1" ]; then
  VALIDATOR_ARGS+=(--run-spike "$RUN_SPIKE")
fi
if [ "$SCHEMA" = "research.spike.v1" ]; then
  VALIDATOR_ARGS+=(--scope-path "$SCOPE_PATH")
fi
ATTEMPT=""
if [ "$SCHEMA" = "research.review.v1" ] || [ "$SCHEMA" = "research.gap_fill.v1" ]; then
  CTX="$(resolve_context_json "$GC_OPS" --bead-id "$BEAD_ID")"
  ATTEMPT="$(printf '%s' "$CTX" | jq -r '.attempt // ""')"
  VALIDATOR_ARGS+=(--dossier-path "$DOSSIER_PATH" --workflow-id "${ROOT_ID:-$BEAD_ID}" --attempt "$ATTEMPT")
fi
if [ "$STEP_LEAF" = "light-verify" ]; then
  VALIDATOR_ARGS+=(--require-approved)
fi

run_check_validator "$VALIDATOR" "${VALIDATOR_ARGS[@]}"

if [ "$STEP_LEAF" = "light-verify" ]; then
  D_ARGS=(--schema "research.dossier.v1" --artifact "$DOSSIER_PATH")
  [ -n "$DEPTH" ] && D_ARGS+=(--depth "$DEPTH")
  [ -n "$OUTPUT_MODE" ] && D_ARGS+=(--output-mode "$OUTPUT_MODE")
  [ -n "$SLUG" ] && D_ARGS+=(--slug "$SLUG")
  run_check_validator "$VALIDATOR" "${D_ARGS[@]}"
fi

# A revision made after gap-fill ran has not been reviewed, so the step that made it may not approve it.
if [ "$STEP_LEAF" = "revise-dossier" ] && grep -qE '^status:[[:space:]]*ran[[:space:]]*($|#)' "$ARTIFACT_ROOT/gap-fill.md" 2>/dev/null; then
  MEMBERS="$(gmol_ready "$ROOT_ID")" || fail_infra "gmol_ready query failed for workflow root $ROOT_ID"
  SELF_APPROVED="$(printf '%s' "$MEMBERS" | jq -r --arg ref "$(metadata_value "$SHOW_JSON" "gc.step_ref")" '
    [ .[] | (.metadata["gc.step_ref"] // "") as $sr
      | select($ref != "" and ($sr | ltrimstr($ref)) as $tail | $sr == $ref + $tail and ($tail | test("^(\\.iteration\\.[0-9]+)?$")))
      | select((.metadata["research_review.verdict"] // "") == "approved") ] | length')"
  [ "$SELF_APPROVED" = "0" ] || fail_artifact "gap-fill ran: revise-dossier may not approve its own revision"
fi

# Light research has no review loop: this check is where its single approval record is made.
if [ "$STEP_LEAF" = "light-verify" ]; then
  _rc=0
  _out="$(run_py "$GC_OPS" evaluate-approval --kind research --root-id "${ROOT_ID:-$BEAD_ID}" --step-id "$BEAD_ID" \
    --attempt "$ATTEMPT" --artifact-root "$ARTIFACT_ROOT" 2>&1)" || _rc=$?
  if [ "$_rc" -eq "$EX_TEMPFAIL" ]; then
    fail_infra "evaluate-approval infra error: $(printf '%s' "$_out" | head -c 400)"
  elif [ "$_rc" -ne 0 ]; then
    fail_artifact "light research approval rejected: $(printf '%s' "$_out" | head -c 1500)"
  fi
fi
