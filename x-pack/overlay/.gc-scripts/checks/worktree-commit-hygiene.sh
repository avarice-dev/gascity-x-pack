#!/usr/bin/env bash
# Worktree & commit hygiene check gate.
# Delegates checkout/base/HEAD/cleanliness/ancestry validation to the single
# formula-agnostic gc_ops.py resolve-context helper, runs gc_ops.py gate
# (unless --skip-gate / GC_HYGIENE_SKIP_GATE=1 when chained with repo-guard-check.sh),
# and creates optional refs/gc-checkpoints/... ONLY after all checks pass.
#
# Usage:
#   worktree-commit-hygiene.sh [--repo PATH] [--base-sha SHA] [--head-sha SHA]
#                              [--checkpoint] [--artifact-root PATH] [--skip-gate]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC2034
CHECK_NAME="worktree-commit-hygiene"
# shellcheck source=lib-check-helpers.sh
source "$SCRIPT_DIR/lib-check-helpers.sh"

REPO_PATH=""
BASE_SHA=""
HEAD_SHA=""
CHECKPOINT=0
ARTIFACT_ROOT=""
SKIP_GATE="${GC_HYGIENE_SKIP_GATE:-0}"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --repo) REPO_PATH="${2:-}"; shift 2 ;;
    --repo=*) REPO_PATH="${1#--repo=}"; shift ;;
    --base-sha) BASE_SHA="${2:-}"; shift 2 ;;
    --base-sha=*) BASE_SHA="${1#--base-sha=}"; shift ;;
    --head-sha) HEAD_SHA="${2:-}"; shift 2 ;;
    --head-sha=*) HEAD_SHA="${1#--head-sha=}"; shift ;;
    --checkpoint) CHECKPOINT=1; shift ;;
    --artifact-root) ARTIFACT_ROOT="${2:-}"; shift 2 ;;
    --artifact-root=*) ARTIFACT_ROOT="${1#--artifact-root=}"; shift ;;
    --skip-gate) SKIP_GATE=1; shift ;;
    -h|--help)
      echo "Usage: worktree-commit-hygiene.sh [--repo PATH] [--base-sha SHA] [--head-sha SHA] [--checkpoint] [--artifact-root PATH] [--skip-gate]"
      exit 0
      ;;
    *) fail_infra "unknown argument: $1" ;;
  esac
done

command -v git >/dev/null 2>&1 || fail_infra "git is required on PATH"
command -v jq >/dev/null 2>&1 || fail_infra "jq is required on PATH"
GC_OPS="$SCRIPT_DIR/../gc_ops.py"
[ -f "$GC_OPS" ] || fail_infra "gc_ops.py missing: $GC_OPS"

if [ -n "${GC_BEAD_ID:-}" ] && command -v "${GC_BIN:-gc}" >/dev/null 2>&1; then
  GC_ERR="$(mktemp)"
  trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP
  BEAD_JSON="$(fetch_bead_json "$GC_BEAD_ID" "$GC_ERR")"
  if [ "$CHECKPOINT" -eq 0 ] && [ "$(metadata_value "$BEAD_JSON" "gc.worktree.checkpoint")" = "true" ]; then
    CHECKPOINT=1
  fi
fi

FALLBACK_REPO=""
if [ -z "$REPO_PATH" ]; then
  FALLBACK_REPO="$(resolve_rig_root "$SCRIPT_DIR" 2>/dev/null || true)"
fi

CTX_ARGS=(--require-clean --require-committed)
[ -n "${GC_BEAD_ID:-}" ] && CTX_ARGS+=(--bead-id "$GC_BEAD_ID")
[ -n "$REPO_PATH" ] && CTX_ARGS+=(--repo "$REPO_PATH")
[ -n "$BASE_SHA" ] && CTX_ARGS+=(--base-sha "$BASE_SHA")
[ -n "$HEAD_SHA" ] && CTX_ARGS+=(--head-sha "$HEAD_SHA")
[ -n "$ARTIFACT_ROOT" ] && CTX_ARGS+=(--artifact-root "$ARTIFACT_ROOT")
[ -n "$FALLBACK_REPO" ] && CTX_ARGS+=(--fallback-repo "$FALLBACK_REPO")

CTX_JSON="$(resolve_context_json "$GC_OPS" "${CTX_ARGS[@]}")"
REPO_PATH="$(printf '%s' "$CTX_JSON" | jq -r '.repo_path // ""')"
BASE_SHA="$(printf '%s' "$CTX_JSON" | jq -r '.base_sha // ""')"
HEAD_SHA="$(printf '%s' "$CTX_JSON" | jq -r '.live_head_sha // ""')"
ROOT_ID="$(printf '%s' "$CTX_JSON" | jq -r '.root_id // ""')"
[ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(printf '%s' "$CTX_JSON" | jq -r '.artifact_root // ""')"

if [ "$SKIP_GATE" != "1" ]; then
  GATE_ARGS=(gate --bundle work --repo "$REPO_PATH" --diff "${BASE_SHA}..${HEAD_SHA}")
  [ -n "$ARTIFACT_ROOT" ] && GATE_ARGS+=(--artifact-root "$ARTIFACT_ROOT")
  OUT=""
  RC=0
  OUT="$(run_py "$GC_OPS" "${GATE_ARGS[@]}" 2>&1)" || RC=$?
  case "$RC" in
    0) ;;
    "$EX_TEMPFAIL")
      fail_infra "gc_ops.py gate reported infra error: $(printf '%s' "$OUT" | head -c 500)"
      ;;
    1)
      emit_digest_and_fail "worktree-gate" "$OUT" 1
      ;;
    *)
      fail_infra "gc_ops.py gate unexpected exit $RC: $(printf '%s' "$OUT" | head -c 500)"
      ;;
  esac
fi

# Checkpoint ONLY after hygiene + gate checks have passed.
if [ "$CHECKPOINT" -eq 1 ]; then
  REF_ROOT="${ROOT_ID:-local}"
  REF_STEP="${GC_BEAD_ID:-head}"
  CP_REF="refs/gc-checkpoints/${REF_ROOT}/${REF_STEP}"
  git -C "$REPO_PATH" update-ref "$CP_REF" "$HEAD_SHA" || fail_infra "failed to create checkpoint ref $CP_REF"
fi

echo "worktree-commit-hygiene: passed ($HEAD_SHA)"
exit 0
