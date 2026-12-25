#!/usr/bin/env bash
# Worktree & commit hygiene check gate.
# Verifies: clean tree, HEAD strictly ahead of base_sha, gc.work_dir == work_dir,
# optional refs/gc-checkpoints/... ref creation, and gc_ops.py gate --bundle work.
#
# Usage:
#   worktree-commit-hygiene.sh [--repo PATH] [--base-sha SHA] [--head-sha SHA]
#                              [--checkpoint] [--artifact-root PATH]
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
    -h|--help)
      echo "Usage: worktree-commit-hygiene.sh [--repo PATH] [--base-sha SHA] [--head-sha SHA] [--checkpoint] [--artifact-root PATH]"
      exit 0
      ;;
    *) fail_infra "unknown argument: $1" ;;
  esac
done

command -v git >/dev/null 2>&1 || fail_infra "git is required on PATH"
GC_OPS="$SCRIPT_DIR/../gc_ops.py"
[ -f "$GC_OPS" ] || fail_infra "gc_ops.py missing: $GC_OPS"

ROOT_ID=""
if [ -n "${GC_BEAD_ID:-}" ] && command -v "${GC_BIN:-gc}" >/dev/null 2>&1; then
  GC_ERR="$(mktemp)"
  trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP
  BEAD_JSON="$(fetch_bead_json "$GC_BEAD_ID" "$GC_ERR")"
  if [ "$CHECKPOINT" -eq 0 ] && [ "$(metadata_value "$BEAD_JSON" "gc.worktree.checkpoint")" = "true" ]; then
    CHECKPOINT=1
  fi
  ROOT_ID="$(metadata_value "$BEAD_JSON" "gc.root_bead_id")"
  ROOT_JSON="$BEAD_JSON"
  if [ -n "$ROOT_ID" ] && [ "$ROOT_ID" != "$GC_BEAD_ID" ]; then
    ROOT_JSON="$(fetch_bead_json "$ROOT_ID" "$GC_ERR")"
  fi
  WD="$(metadata_value "$BEAD_JSON" "work_dir")"
  GC_WD="$(metadata_value "$BEAD_JSON" "gc.work_dir")"
  if [ -n "$WD" ] && [ -n "$GC_WD" ] && [ "$WD" != "$GC_WD" ]; then
    fail_artifact "work_dir mismatch: work_dir='$WD' != gc.work_dir='$GC_WD'"
  fi
  [ -n "$REPO_PATH" ] || REPO_PATH="${GC_WD:-$WD}"
  if [ -z "$REPO_PATH" ]; then
    R_WD="$(metadata_value "$ROOT_JSON" "work_dir")"
    R_GC_WD="$(metadata_value "$ROOT_JSON" "gc.work_dir")"
    if [ -n "$R_WD" ] && [ -n "$R_GC_WD" ] && [ "$R_WD" != "$R_GC_WD" ]; then
      fail_artifact "root work_dir mismatch: work_dir='$R_WD' != gc.work_dir='$R_GC_WD'"
    fi
    REPO_PATH="${R_GC_WD:-$R_WD}"
  fi
  if [ -z "$REPO_PATH" ]; then
    REPO_PATH="$(resolve_anchor_work_dir "$BEAD_JSON" "$ROOT_JSON" "$GC_ERR")"
  fi
  [ -n "$BASE_SHA" ] || BASE_SHA="$(metadata_value "$BEAD_JSON" "base_sha")"
  [ -n "$BASE_SHA" ] || BASE_SHA="$(metadata_value "$ROOT_JSON" "gc.build.base_sha")"
  [ -n "$BASE_SHA" ] || BASE_SHA="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.base_sha")"
  [ -n "$HEAD_SHA" ] || HEAD_SHA="$(metadata_value "$BEAD_JSON" "commit_sha")"
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.build.artifact_root")"
fi

if [ -z "$REPO_PATH" ]; then
  REPO_PATH="$(resolve_rig_root "$SCRIPT_DIR")"
fi
[ -d "$REPO_PATH" ] || fail_artifact "worktree directory does not exist: $REPO_PATH"
git -C "$REPO_PATH" rev-parse --is-inside-work-tree >/dev/null 2>&1 || fail_artifact "not a git worktree: $REPO_PATH"

DIRTY="$(git -C "$REPO_PATH" status --porcelain)" || fail_infra "git status failed in $REPO_PATH"
if [ -n "$DIRTY" ]; then
  emit_digest_and_fail "dirty-worktree" "$DIRTY" 1
fi

ACTUAL_HEAD="$(git -C "$REPO_PATH" rev-parse HEAD)" || fail_infra "git rev-parse HEAD failed in $REPO_PATH"
[ -n "$HEAD_SHA" ] || HEAD_SHA="$ACTUAL_HEAD"

if [ -n "$BASE_SHA" ]; then
  if [ "$HEAD_SHA" = "$BASE_SHA" ]; then
    fail_artifact "no new commits: HEAD ($HEAD_SHA) == base_sha ($BASE_SHA)"
  fi
  if ! git -C "$REPO_PATH" merge-base --is-ancestor "$BASE_SHA" "$HEAD_SHA" 2>/dev/null; then
    fail_artifact "base_sha ($BASE_SHA) is not an ancestor of HEAD ($HEAD_SHA)"
  fi
fi

if [ "$CHECKPOINT" -eq 1 ]; then
  REF_ROOT="${ROOT_ID:-local}"
  REF_STEP="${GC_BEAD_ID:-head}"
  CP_REF="refs/gc-checkpoints/${REF_ROOT}/${REF_STEP}"
  git -C "$REPO_PATH" update-ref "$CP_REF" "$HEAD_SHA" || fail_infra "failed to create checkpoint ref $CP_REF"
fi

GATE_ARGS=(gate --bundle work --repo "$REPO_PATH")
[ -n "$ARTIFACT_ROOT" ] && GATE_ARGS+=(--artifact-root "$ARTIFACT_ROOT")
if [ -n "$BASE_SHA" ]; then
  GATE_ARGS+=(--diff "${BASE_SHA}..${HEAD_SHA}")
fi

OUT=""
RC=0
OUT="$(run_py "$GC_OPS" "${GATE_ARGS[@]}" 2>&1)" || RC=$?
case "$RC" in
  0)
    echo "worktree-commit-hygiene: passed ($HEAD_SHA)"
    exit 0
    ;;
  "$EX_TEMPFAIL")
    fail_infra "gc_ops.py gate reported infra error: $(printf '%s' "$OUT" | head -c 500)"
    ;;
  *)
    emit_digest_and_fail "worktree-gate" "$OUT" 1
    ;;
esac
