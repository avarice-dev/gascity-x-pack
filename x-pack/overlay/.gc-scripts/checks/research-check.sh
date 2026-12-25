#!/usr/bin/env bash
set -euo pipefail

# Deterministic schema check gate for research workflow steps.
#
# Step metadata contract:
#   gc.research.schema                - research.{scope,evidence,spike,gap_fill,dossier,review}.v1
#   gc.research.artifact_file         - filename inside $ARTIFACT_ROOT (e.g., scope.md, dossier.md)
#   gc.research.lane                  - optional expected lane for research.evidence.v1
#   gc.research.review_stage          - optional expected stage for research.review.v1
#   gc.research.require_approved      - "true" to enforce status == approved on research.review.v1
#   gc.research.also_validate_dossier - "true" to also validate dossier.md (research.dossier.v1)

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC2034
CHECK_NAME="research-check"
# shellcheck source=lib-check-helpers.sh
source "$SCRIPT_DIR/lib-check-helpers.sh"

require_check_env gc python3 jq
BEAD_ID="$GC_BEAD_ID"

VALIDATOR="$SCRIPT_DIR/validate_research.py"
[ -f "$VALIDATOR" ] || fail_infra "validator missing: $VALIDATOR"

GC_ERR="$(mktemp)"
trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP

SHOW_JSON="$(fetch_bead_json "$BEAD_ID" "$GC_ERR")"

SCHEMA="$(metadata_value "$SHOW_JSON" "gc.research.schema")"
[ -n "$SCHEMA" ] || fail_artifact "step metadata gc.research.schema is missing on $BEAD_ID"

ARTIFACT_FILE="$(metadata_value "$SHOW_JSON" "gc.research.artifact_file")"
[ -n "$ARTIFACT_FILE" ] || fail_artifact "step metadata gc.research.artifact_file is missing on $BEAD_ID"

ROOT_ID="$(metadata_value "$SHOW_JSON" "gc.root_bead_id")"
ROOT_JSON="$SHOW_JSON"
if [ -n "$ROOT_ID" ] && [ "$ROOT_ID" != "$BEAD_ID" ]; then
  ROOT_JSON="$(fetch_bead_json "$ROOT_ID" "$GC_ERR")"
fi

ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.research.artifact_root")"
[ -n "$ARTIFACT_ROOT" ] || fail_artifact "missing gc.research.artifact_root on workflow root ${ROOT_ID:-$BEAD_ID}"

DEPTH="$(metadata_value "$ROOT_JSON" "gc.research.depth")"
OUTPUT_MODE="$(metadata_value "$ROOT_JSON" "gc.research.output_mode")"
[ -n "$OUTPUT_MODE" ] || OUTPUT_MODE="report"
SLUG="$(metadata_value "$ROOT_JSON" "gc.research.slug")"
RUN_SPIKE="$(metadata_value "$ROOT_JSON" "gc.research.run_spike")"
[ -n "$RUN_SPIKE" ] || RUN_SPIKE="auto"

ARTIFACT_PATH="$ARTIFACT_ROOT/$ARTIFACT_FILE"
DOSSIER_PATH="$ARTIFACT_ROOT/dossier.md"
SCOPE_PATH="$ARTIFACT_ROOT/scope.md"

LANE="$(metadata_value "$SHOW_JSON" "gc.research.lane")"
STAGE="$(metadata_value "$SHOW_JSON" "gc.research.review_stage")"
REQ_APPROVED="$(metadata_value "$SHOW_JSON" "gc.research.require_approved")"
ALSO_DOSSIER="$(metadata_value "$SHOW_JSON" "gc.research.also_validate_dossier")"

VALIDATOR_ARGS=(--schema "$SCHEMA" --artifact "$ARTIFACT_PATH")
[ -n "$DEPTH" ] && VALIDATOR_ARGS+=(--depth "$DEPTH")
[ -n "$OUTPUT_MODE" ] && VALIDATOR_ARGS+=(--output-mode "$OUTPUT_MODE")
[ -n "$SLUG" ] && VALIDATOR_ARGS+=(--slug "$SLUG")
[ -n "$LANE" ] && VALIDATOR_ARGS+=(--lane "$LANE")
[ -n "$STAGE" ] && VALIDATOR_ARGS+=(--stage "$STAGE")
[ -n "$RUN_SPIKE" ] && VALIDATOR_ARGS+=(--run-spike "$RUN_SPIKE")
if [ "$SCHEMA" = "research.spike.v1" ]; then
  VALIDATOR_ARGS+=(--scope-path "$SCOPE_PATH")
fi
if [ "$SCHEMA" = "research.review.v1" ]; then
  VALIDATOR_ARGS+=(--dossier-path "$DOSSIER_PATH")
fi
if [ "$REQ_APPROVED" = "true" ]; then
  VALIDATOR_ARGS+=(--require-approved)
fi

run_check_validator "$VALIDATOR" "${VALIDATOR_ARGS[@]}"

if [ "$ALSO_DOSSIER" = "true" ]; then
  D_ARGS=(--schema "research.dossier.v1" --artifact "$DOSSIER_PATH")
  [ -n "$DEPTH" ] && D_ARGS+=(--depth "$DEPTH")
  [ -n "$OUTPUT_MODE" ] && D_ARGS+=(--output-mode "$OUTPUT_MODE")
  [ -n "$SLUG" ] && D_ARGS+=(--slug "$SLUG")
  run_check_validator "$VALIDATOR" "${D_ARGS[@]}"
fi
