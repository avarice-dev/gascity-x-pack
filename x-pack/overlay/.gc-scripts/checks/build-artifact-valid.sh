#!/usr/bin/env bash
set -euo pipefail

# Generic producer-stage build-artifact validation gate.
#
# The checked formula step names its artifact contract in step metadata:
#   gc.artifact.schema - expected schema id (e.g. gc.build.requirements.v1)
#
# Artifact paths are derived by convention from gc.context.artifact_root
# (fallback gc.var.artifact_root), schema, anchor_id, and attempt.
#
# The step bead (and the ralph control bead cloned from it) carries that
# metadata, so this script reads $GC_BEAD_ID, resolves the workflow root via
# gc.root_bead_id, resolves the artifact path, and validates the artifact with
# the shared base validator. All failures print machine-readable lines on
# stderr; the dispatcher records them in gc.attempt_log as repair context for
# the next bounded producer attempt. This gate never prompts.
#
# The artifact must also belong to this run: workflow.id, producer.stage,
# producer.attempt, and reviewed_sha/head_sha are compared with the values
# gc_ops.py resolve-context reports for the step, unless given as flags.
#
# Usage: build-artifact-valid.sh [--workflow-id ID] [--stage NAME] [--attempt N]
#                                [--expected-sha SHA] [--allow-non-passing]

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC2034
CHECK_NAME="build-artifact-check"
# shellcheck source=lib-check-helpers.sh
. "$SCRIPT_DIR/lib-check-helpers.sh"

fail() {
  fail_artifact "$@"
}

WORKFLOW_ID=""
STAGE=""
ATTEMPT=""
EXPECTED_SHA=""
ALLOW_NON_PASSING=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --workflow-id) WORKFLOW_ID="${2:-}"; shift 2 ;;
    --stage) STAGE="${2:-}"; shift 2 ;;
    --attempt) ATTEMPT="${2:-}"; shift 2 ;;
    --expected-sha) EXPECTED_SHA="${2:-}"; shift 2 ;;
    --allow-non-passing) ALLOW_NON_PASSING=1; shift ;;
    -h|--help)
      echo "Usage: build-artifact-valid.sh [--workflow-id ID] [--stage NAME] [--attempt N] [--expected-sha SHA] [--allow-non-passing]"
      exit 0
      ;;
    *) fail_infra "unknown argument: $1" ;;
  esac
done

BEAD_ID="${GC_BEAD_ID:-}"
require_check_env gc python3 jq

GC_ERR="$(mktemp)"
# EXIT alone does not fire on an untrapped signal, and check gates run under a
# documented 10m dispatcher budget -- timeout kills are an expected path, not a
# hypothetical one, so each would leak this capture file. SIGKILL leaks either way.
trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP
SHOW_JSON="$(fetch_bead_json "$BEAD_ID" "$GC_ERR")"

SCHEMA="$(metadata_value "$SHOW_JSON" "gc.artifact.schema")"
[ -n "$SCHEMA" ] || fail_infra "step metadata gc.artifact.schema is missing on $BEAD_ID"

ROOT_ID="$(metadata_value "$SHOW_JSON" "gc.root_bead_id")"
ROOT_JSON="$SHOW_JSON"
if [ -n "$ROOT_ID" ] && [ "$ROOT_ID" != "$BEAD_ID" ]; then
  ROOT_JSON="$(fetch_bead_json "$ROOT_ID" "$GC_ERR")"
fi

CTX_JSON="$(resolve_context_json "$SCRIPT_DIR/../gc_ops.py" --bead-id "$BEAD_ID")"
ANCHOR_ID="$(printf '%s' "$CTX_JSON" | jq -r '.anchor_id // ""')"

ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.context.artifact_root")"
[ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.var.artifact_root")"
[ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(printf '%s' "$CTX_JSON" | jq -r '.artifact_root // ""')"
[ -n "$ARTIFACT_ROOT" ] || fail "no artifact_root recorded on workflow root ${ROOT_ID:-$BEAD_ID} (checked gc.context.artifact_root, gc.var.artifact_root)"

case "$ARTIFACT_ROOT" in
  /*) ;;
  *)
    # Formula artifact roots may be rig-relative. A producer runs in a disposable
    # per-bead worktree, so GC_WORK_DIR points at the wrong place whenever the
    # runtime provides the durable rig root.
    BASE_ROOT="${GC_RIG_ROOT:-${GC_BEADS_SCOPE_ROOT:-${GC_DIR:-}}}"
    if [ -z "$BASE_ROOT" ]; then
      INSTALLED_RIG_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
      if [ -d "$INSTALLED_RIG_ROOT/.gc" ]; then
        BASE_ROOT="$INSTALLED_RIG_ROOT"
      fi
    fi
    if [ -n "$BASE_ROOT" ]; then
      ARTIFACT_ROOT="$BASE_ROOT/$ARTIFACT_ROOT"
    else
      [ -n "${GC_WORK_DIR:-}" ] || fail "artifact_root $ARTIFACT_ROOT is relative and no rig-root environment is set"
      ARTIFACT_ROOT="$GC_WORK_DIR/$ARTIFACT_ROOT"
    fi
    ;;
esac
ARTIFACT_ROOT="${ARTIFACT_ROOT%/}"

case "$SCHEMA" in
  gc.build.requirements.v1)
    ARTIFACT_PATH="$ARTIFACT_ROOT/requirements.md"
    ;;
  gc.build.plan.v1)
    ARTIFACT_PATH="$ARTIFACT_ROOT/implementation-plan.md"
    ;;
  gc.build.decomposition.v1)
    ARTIFACT_PATH="$ARTIFACT_ROOT/decomposition.md"
    ;;
  gc.build.implementation-summary.v1)
    if [ -n "$ANCHOR_ID" ]; then
      ARTIFACT_PATH="$ARTIFACT_ROOT/task-${ANCHOR_ID}-summary.md"
    else
      ARTIFACT_PATH="$ARTIFACT_ROOT/implementation-summary.md"
    fi
    ;;
  gc.build.review.v2)
    ARTIFACT_PATH="$ARTIFACT_ROOT/review-report.md"
    ;;
  gc.build.final-report.v1)
    ARTIFACT_PATH="$ARTIFACT_ROOT/factory-run.md"
    ;;
  *)
    fail_infra "unsupported gc.artifact.schema '$SCHEMA' on $BEAD_ID"
    ;;
esac
[ -f "$ARTIFACT_PATH" ] || fail "artifact $ARTIFACT_PATH (schema=$SCHEMA) does not exist"

VALIDATOR="$SCRIPT_DIR/../validate_build_artifact.py"
[ -f "$VALIDATOR" ] || fail_infra "validate_build_artifact.py not found at $VALIDATOR"

CTX_STAGE="$(printf '%s' "$CTX_JSON" | jq -r '.stage // ""')"
if [ -z "$STAGE" ] && [ "$SCHEMA" = "gc.build.plan.v1" ] && [ -n "$CTX_STAGE" ] && [ "$CTX_STAGE" != "plan" ]; then
  # plan-review re-validates the plan stage's artifact, so its own stage and attempt do not apply.
  STAGE="plan"
else
  [ -n "$STAGE" ] || STAGE="$CTX_STAGE"
  [ -n "$ATTEMPT" ] || ATTEMPT="$(printf '%s' "$CTX_JSON" | jq -r '.attempt // ""')"
fi
[ -n "$WORKFLOW_ID" ] || WORKFLOW_ID="$(printf '%s' "$CTX_JSON" | jq -r '.root_id // ""')"
[ -n "$EXPECTED_SHA" ] || EXPECTED_SHA="$(printf '%s' "$CTX_JSON" | jq -r '.claimed_head_sha // ""')"
# A read-only report run finishes by recording its findings, not by clearing them.
if [ "$SCHEMA" = "gc.build.review.v2" ] && [ "$(metadata_value "$ROOT_JSON" "gc.var.review_mode")" = "report" ]; then
  ALLOW_NON_PASSING=1
fi

if [ "$SCHEMA" = "gc.build.review.v2" ] && [ -z "$EXPECTED_SHA" ]; then
  fail "schema=$SCHEMA requires a recorded head SHA to bind reviewed_sha to (none resolved for $BEAD_ID)"
fi
# Every engine-run step carries gc.step_id, so a missing stage means the bead cannot be bound.
[ -n "$STAGE" ] || fail "cannot resolve the producer stage for $BEAD_ID (no gc.step_id or gc.step_ref); refusing to skip the producer.stage check"

VALIDATOR_ARGS=(--schema "$SCHEMA" --path "$ARTIFACT_PATH")
[ -n "$WORKFLOW_ID" ] && VALIDATOR_ARGS+=(--workflow-id "$WORKFLOW_ID")
VALIDATOR_ARGS+=(--stage "$STAGE")
[ -n "$ATTEMPT" ] && VALIDATOR_ARGS+=(--attempt "$ATTEMPT")
[ -n "$EXPECTED_SHA" ] && VALIDATOR_ARGS+=(--expected-sha "$EXPECTED_SHA")
[ "$ALLOW_NON_PASSING" -eq 1 ] && VALIDATOR_ARGS+=(--allow-non-passing)

run_check_validator "$VALIDATOR" "${VALIDATOR_ARGS[@]}" ||
  fail "schema=$SCHEMA path=$ARTIFACT_PATH failed validation"
echo "build artifact valid: schema=$SCHEMA path=$ARTIFACT_PATH"
