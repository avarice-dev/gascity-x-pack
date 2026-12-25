#!/usr/bin/env bash
set -euo pipefail

# Deterministic schema and boundary check gate for docs-sweep steps.
#
# Step metadata contract:
#   gc.docs_sweep.schema            - docs-sweep.plan.v1 | docs-sweep.edit.v1 | docs-sweep.review.v1
#   gc.docs_sweep.artifact_path_key - root metadata key holding the artifact path (plan/review)
#   gc.docs_sweep.review_stage      - optional expected stage name for docs-sweep.review.v1

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC2034
CHECK_NAME="docs-sweep-check"
# shellcheck source=lib-check-helpers.sh
. "$SCRIPT_DIR/lib-check-helpers.sh"

fail() {
  fail_artifact "$@"
}

BEAD_ID="${GC_BEAD_ID:-}"
require_check_env gc python3 jq

VALIDATOR="$SCRIPT_DIR/validate_docs_sweep.py"
[ -f "$VALIDATOR" ] || fail_infra "validator missing: $VALIDATOR"

GC_ERR="$(mktemp)"
trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP

SHOW_JSON="$(fetch_bead_json "$BEAD_ID" "$GC_ERR")"

SCHEMA="$(metadata_value "$SHOW_JSON" "gc.docs_sweep.schema")"
[ -n "$SCHEMA" ] || fail_infra "step metadata gc.docs_sweep.schema is missing on $BEAD_ID"

ROOT_ID="$(metadata_value "$SHOW_JSON" "gc.root_bead_id")"
ROOT_JSON="$SHOW_JSON"
if [ -n "$ROOT_ID" ] && [ "$ROOT_ID" != "$BEAD_ID" ]; then
  ROOT_JSON="$(fetch_bead_json "$ROOT_ID" "$GC_ERR")"
fi

REPO_ROOT="$(resolve_rig_root "$SCRIPT_DIR")"

case "$SCHEMA" in
  docs-sweep.plan.v1)
    PATH_KEY="$(metadata_value "$SHOW_JSON" "gc.docs_sweep.artifact_path_key")"
    [ -n "$PATH_KEY" ] || PATH_KEY="gc.docs_sweep.plan_path"
    ARTIFACT_PATH="$(metadata_value "$ROOT_JSON" "$PATH_KEY")"
    [ -n "$ARTIFACT_PATH" ] || fail "missing $PATH_KEY on workflow root ${ROOT_ID:-$BEAD_ID}"
    ARTIFACT_PATH="$(resolve_artifact_path "$ARTIFACT_PATH" "$REPO_ROOT")"
    INCLUDE_ARCHIVE="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.include_archive")"
    SCOPE="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.scope")"
    # The scans an empty plan is checked against sit beside the plan unless an artifact root is recorded.
    ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.artifact_root")"
    if [ -n "$ARTIFACT_ROOT" ]; then
      SCAN_DIR="$(resolve_artifact_path "$ARTIFACT_ROOT" "$REPO_ROOT")"
    else
      SCAN_DIR="$(dirname "$ARTIFACT_PATH")"
    fi
    run_check_validator "$VALIDATOR" \
      --schema "$SCHEMA" \
      --artifact "$ARTIFACT_PATH" \
      --repo-root "$REPO_ROOT" \
      --include-archive "${INCLUDE_ARCHIVE:-false}" \
      --scope "${SCOPE:-all}" \
      --scan "$SCAN_DIR/pre-scan.json" \
      --scan "$SCAN_DIR/stale-refs.json"
    ;;

  docs-sweep.edit.v1)
    # Resolve source anchor from docs-sweep-edit root -> gc.input_convoy_id -> gc.drain_member_id
    INPUT_CONVOY="$(metadata_value "$ROOT_JSON" "gc.input_convoy_id")"
    [ -n "$INPUT_CONVOY" ] || fail "missing gc.input_convoy_id on docs-sweep-edit root ${ROOT_ID:-$BEAD_ID}"
    CONVOY_JSON="$(fetch_bead_json "$INPUT_CONVOY" "$GC_ERR")"
    SYNTH_KIND="$(metadata_value "$CONVOY_JSON" "gc.synthetic_kind")"
    if [ "$SYNTH_KIND" = "drain-unit-convoy" ]; then
      ANCHOR_ID="$(metadata_value "$CONVOY_JSON" "gc.drain_member_id")"
    else
      ANCHOR_ID="$INPUT_CONVOY"
    fi
    [ -n "$ANCHOR_ID" ] || fail "could not resolve source anchor bead from $INPUT_CONVOY"
    ANCHOR_JSON="$(fetch_bead_json "$ANCHOR_ID" "$GC_ERR")"
    WORK_DIR="$(metadata_value "$ANCHOR_JSON" "work_dir")"
    OWNED_FILES="$(metadata_value "$ANCHOR_JSON" "owned_files")"
    COMMIT_SHA="$(metadata_value "$ANCHOR_JSON" "commit_sha")"
    SUMMARY_PATH="$(metadata_value "$ANCHOR_JSON" "summary_path")"
    # Scope, archive policy and the fallback base belong to the sweep that minted the anchor.
    SWEEP_JSON="$ROOT_JSON"
    PARENT_ID="$(metadata_value "$ANCHOR_JSON" "gc.docs_sweep.root_bead_id")"
    if [ -n "$PARENT_ID" ]; then
      SWEEP_JSON="$(fetch_bead_json "$PARENT_ID" "$GC_ERR")"
    fi
    INCLUDE_ARCHIVE="$(metadata_value "$SWEEP_JSON" "gc.docs_sweep.include_archive")"
    SCOPE="$(metadata_value "$SWEEP_JSON" "gc.docs_sweep.scope")"
    BASE_SHA="$(metadata_value "$ANCHOR_JSON" "base_sha")"
    [ -n "$BASE_SHA" ] || BASE_SHA="$(metadata_value "$SWEEP_JSON" "gc.docs_sweep.base_sha")"
    [ -n "$BASE_SHA" ] || fail "missing base_sha for source anchor $ANCHOR_ID"
    [ -n "$WORK_DIR" ] || fail "missing work_dir on source anchor $ANCHOR_ID"
    [ -n "$OWNED_FILES" ] || fail "missing owned_files on source anchor $ANCHOR_ID"
    [ -n "$COMMIT_SHA" ] || fail "missing commit_sha on source anchor $ANCHOR_ID"
    [ -n "$SUMMARY_PATH" ] || fail "missing summary_path on source anchor $ANCHOR_ID"
    SUMMARY_PATH="$(resolve_artifact_path "$SUMMARY_PATH" "$REPO_ROOT")"
    run_check_validator "$VALIDATOR" \
      --schema "$SCHEMA" \
      --artifact "$SUMMARY_PATH" \
      --work-dir "$WORK_DIR" \
      --owned-files "$OWNED_FILES" \
      --commit-sha "$COMMIT_SHA" \
      --base-sha "$BASE_SHA" \
      --include-archive "${INCLUDE_ARCHIVE:-false}" \
      --scope "${SCOPE:-all}"
    ;;

  docs-sweep.review.v1)
    PATH_KEY="$(metadata_value "$SHOW_JSON" "gc.docs_sweep.artifact_path_key")"
    [ -n "$PATH_KEY" ] || fail "missing gc.docs_sweep.artifact_path_key on step $BEAD_ID"
    ARTIFACT_PATH="$(metadata_value "$ROOT_JSON" "$PATH_KEY")"
    [ -n "$ARTIFACT_PATH" ] || fail "missing $PATH_KEY on workflow root ${ROOT_ID:-$BEAD_ID}"
    ARTIFACT_PATH="$(resolve_artifact_path "$ARTIFACT_PATH" "$REPO_ROOT")"
    STAGE="$(metadata_value "$SHOW_JSON" "gc.docs_sweep.review_stage")"
    ROOT_VERDICT=""
    if [ "$STAGE" = "synthesize-review" ]; then
      ROOT_VERDICT="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.review_verdict")"
      [ -n "$ROOT_VERDICT" ] || fail "missing gc.docs_sweep.review_verdict on workflow root ${ROOT_ID:-$BEAD_ID}"
    fi
    # Reviews are bound to the sweep worktree's live HEAD, never the launcher checkout.
    SWEEP_WT="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.worktree")"
    [ -n "$SWEEP_WT" ] && [ -d "$SWEEP_WT" ] || fail "gc.docs_sweep.worktree is not a directory: ${SWEEP_WT:-<unset>}"
    REVIEWED_SHA="$(git -C "$SWEEP_WT" rev-parse --verify HEAD 2>/dev/null)" || \
      fail "cannot resolve live HEAD in $SWEEP_WT"
    CTX="$(resolve_context_json "$SCRIPT_DIR/../gc_ops.py" --bead-id "$BEAD_ID")"
    REVIEW_ARGS=(--schema "$SCHEMA" --artifact "$ARTIFACT_PATH" --stage "$STAGE" --root-verdict "$ROOT_VERDICT"
      --workflow-id "${ROOT_ID:-$BEAD_ID}" --attempt "$(printf '%s' "$CTX" | jq -r '.attempt // "0"')"
      --reviewed-sha "$REVIEWED_SHA")
    if [ "$STAGE" = "synthesize-review" ]; then
      for _key in gc.docs_sweep.fact_check_path gc.docs_sweep.loss_style_path; do
        _input="$(metadata_value "$ROOT_JSON" "$_key")"
        [ -n "$_input" ] || fail "missing $_key on workflow root ${ROOT_ID:-$BEAD_ID}"
        REVIEW_ARGS+=(--inputs "$(resolve_artifact_path "$_input" "$REPO_ROOT")")
      done
    fi
    run_check_validator "$VALIDATOR" "${REVIEW_ARGS[@]}"
    ;;

  *)
    fail "unsupported gc.docs_sweep.schema: $SCHEMA"
    ;;
esac
