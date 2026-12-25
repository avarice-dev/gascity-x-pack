#!/usr/bin/env bash
# Language-agnostic project verification gate: a thin wrapper that resolves the
# step's context and hands execution to gc_ops.py run-gates, which runs the gates
# discovered in that checkout and writes the verification evidence.
#
# Usage:
#   verify-project.sh [--mode item|integration|repro-red|fix-green]
#                     [--repo PATH] [--artifact-root PATH] [--components CSV]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC2034
CHECK_NAME="verify-project"
# shellcheck source=lib-check-helpers.sh
source "$SCRIPT_DIR/lib-check-helpers.sh"

MODE=""
REPO_PATH=""
ARTIFACT_ROOT=""
COMPONENTS=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    --mode) MODE="${2:-}"; shift 2 ;;
    --mode=*) MODE="${1#--mode=}"; shift ;;
    --repo) REPO_PATH="${2:-}"; shift 2 ;;
    --repo=*) REPO_PATH="${1#--repo=}"; shift ;;
    --artifact-root) ARTIFACT_ROOT="${2:-}"; shift 2 ;;
    --artifact-root=*) ARTIFACT_ROOT="${1#--artifact-root=}"; shift ;;
    --components) COMPONENTS="${2:-}"; shift 2 ;;
    --components=*) COMPONENTS="${1#--components=}"; shift ;;
    -h|--help)
      echo "Usage: verify-project.sh [--mode item|integration|repro-red|fix-green] [--repo PATH] [--artifact-root PATH] [--components CSV]"
      exit 0
      ;;
    *) fail_infra "unknown argument: $1" ;;
  esac
done

command -v jq >/dev/null 2>&1 || fail_infra "jq is required on PATH"
GC_OPS="$SCRIPT_DIR/../gc_ops.py"
[ -f "$GC_OPS" ] || fail_infra "gc_ops.py missing: $GC_OPS"

ROOT_ID=""
CTX_JSON="{}"
if [ -n "${GC_BEAD_ID:-}" ] && command -v "${GC_BIN:-gc}" >/dev/null 2>&1; then
  GC_ERR="$(mktemp)"
  trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP
  BEAD_JSON="$(fetch_bead_json "$GC_BEAD_ID" "$GC_ERR")"
  [ -n "$MODE" ] || MODE="$(metadata_value "$BEAD_JSON" "gc.verify.mode")"
  [ -n "$COMPONENTS" ] || COMPONENTS="$(metadata_value "$BEAD_JSON" "gc.verify.components")"
  ROOT_ID="$(metadata_value "$BEAD_JSON" "gc.root_bead_id")"
  [ -n "$ROOT_ID" ] || ROOT_ID="$GC_BEAD_ID"
fi

[ -n "$MODE" ] || MODE="item"
case "$MODE" in
  item|integration|repro-red|fix-green) ;;
  *) fail_infra "invalid --mode / gc.verify.mode '$MODE' (expected item|integration|repro-red|fix-green)" ;;
esac

if [ -n "${GC_BEAD_ID:-}" ]; then
  CTX_ARGS=(--bead-id "$GC_BEAD_ID")
  [ "$MODE" = "integration" ] && CTX_ARGS+=(--scope integration)
  [ -n "$REPO_PATH" ] && CTX_ARGS+=(--repo "$REPO_PATH")
  [ -n "$ARTIFACT_ROOT" ] && CTX_ARGS+=(--artifact-root "$ARTIFACT_ROOT")
  if [ -z "$REPO_PATH" ]; then
    FALLBACK_REPO="$(resolve_rig_root "$SCRIPT_DIR" 2>/dev/null || true)"
    [ -n "$FALLBACK_REPO" ] && CTX_ARGS+=(--fallback-repo "$FALLBACK_REPO")
  fi
  CTX_JSON="$(resolve_context_json "$GC_OPS" "${CTX_ARGS[@]}")"
  REPO_PATH="$(printf '%s' "$CTX_JSON" | jq -r '.repo_path // ""')"
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(printf '%s' "$CTX_JSON" | jq -r '.artifact_root // ""')"
fi

ctx_value() {
  printf '%s' "$CTX_JSON" | jq -r --arg key "$1" --arg default "$2" '.[$key] // "" | if . == "" then $default else . end'
}

[ -n "$REPO_PATH" ] || REPO_PATH="$(resolve_rig_root "$SCRIPT_DIR")"
[ -d "$REPO_PATH" ] || fail_infra "repository directory not found: $REPO_PATH"
CANDIDATE_SHA="$(git -C "$REPO_PATH" rev-parse --verify 'HEAD^{commit}' 2>/dev/null)" || \
  fail_artifact "verification needs a committed git checkout: $REPO_PATH"

BASE_SHA="$(ctx_value base_sha "")"
# A manual run has no recorded base and judges the checked-out commit alone.
[ -n "${GC_BEAD_ID:-}" ] || BASE_SHA="$CANDIDATE_SHA"

RC=0
run_py "$GC_OPS" run-gates --mode "$MODE" --repo "$REPO_PATH" --artifact-root "$ARTIFACT_ROOT" \
  --workflow-id "${ROOT_ID:-local}" --step-id "${GC_BEAD_ID:-cli}" \
  --attempt "$(ctx_value attempt "${GC_ITERATION:-1}")" \
  --base-sha "$BASE_SHA" --candidate-sha "$CANDIDATE_SHA" \
  --logical-step-key "$(ctx_value logical_step_key "local")" \
  --anchor-id "$(ctx_value anchor_id "")" \
  --components "$COMPONENTS" || RC=$?
case "$RC" in
  0|1|"$EX_TEMPFAIL") exit "$RC" ;;
  *) fail_infra "gc_ops.py run-gates failed to run (exit $RC)" ;;
esac
