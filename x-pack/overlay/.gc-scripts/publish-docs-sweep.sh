#!/usr/bin/env bash
# Deterministic docs-sweep publisher (called by docs-sweep/finalize.md).
# Enforces review_verdict == pass, commit/worktree integrity, and diff-guard
# before executing publish_mode (branch | ff_local | push).
# Exits 0 on success and 1 on any failure (2 on bad CLI usage) so callers can
# compose with finish-work --outcome pass|fail.
set -euo pipefail

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
WORKFLOW_META="$SCRIPT_DIR/workflow-meta"
GC_OPS="$SCRIPT_DIR/gc_ops.py"
# shellcheck source=lib-worker-env.sh
source "$SCRIPT_DIR/lib-worker-env.sh"

usage() {
  echo "Usage: publish-docs-sweep.sh [-h|--help]"
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "publish-docs-sweep: unknown argument '$1'" >&2
      usage >&2
      exit 2
      ;;
  esac
done

HAVE_ROOT=0
USE_DIRECT_BD=0
ROOT_ID=""
PUBLISH_MODE=""
PUSH_FAILED=0

sanitize_msg() {
  local raw="$1"
  raw="$(printf '%s' "$raw" | tr '\r\n' '  ')"
  printf '%s' "${raw:0:500}"
}

meta_get_opt() {
  local key="$1" dump="$2"
  jq -r --arg k "$key" '
    .[$k]
    | if . == null then ""
      elif type == "boolean" then (if . then "true" else "false" end)
      elif type == "string" then .
      elif type == "number" then tostring
      else "" end
  ' <<< "$dump"
}

set_root_meta() {
  local args=() kv
  for kv in "$@"; do
    if [ "$USE_DIRECT_BD" -eq 1 ]; then
      args+=("--set-metadata" "$kv")
    else
      args+=("$kv")
    fi
  done
  [ "${#args[@]}" -gt 0 ] || return 0
  if [ "$USE_DIRECT_BD" -eq 1 ]; then
    gc_bd update "$ROOT_ID" "${args[@]}" >/dev/null
  else
    "$WORKFLOW_META" set "${args[@]}"
  fi
}

fail_publish() {
  local msg
  msg="$(sanitize_msg "$1")"
  if [ "$HAVE_ROOT" -eq 1 ]; then
    local updates=(
      "gc.docs_sweep.publish_status=failed"
      "gc.docs_sweep.publish_action=failed"
      "gc.docs_sweep.publish_error=$msg"
    )
    if [ "$PUSH_FAILED" -eq 1 ]; then
      updates+=("gc.docs_sweep.pushed=false")
    fi
    set_root_meta "${updates[@]}" >/dev/null 2>&1 || true
  fi
  echo "publish-docs-sweep: $msg" >&2
  exit 1
}

if [ -n "${GC_ROOT_BEAD_ID:-}" ]; then
  ROOT_ID="$GC_ROOT_BEAD_ID"
  USE_DIRECT_BD=1
  if ! RAW_ROOT="$(gc_bd show "$ROOT_ID" --json 2>/dev/null)" || [ -z "$RAW_ROOT" ]; then
    fail_publish "Could not read workflow root bead '$ROOT_ID'"
  fi
  if ! ROOT_META="$(printf '%s' "$RAW_ROOT" | jq -e '
    (if type == "array" then (if length == 1 then .[0] else error("expected single bead") end) else . end)
    | (.metadata // {})
  ' 2>/dev/null)"; then
    fail_publish "Could not parse metadata JSON for workflow root bead '$ROOT_ID'"
  fi
  HAVE_ROOT=1
else
  if ! ROOT_ID="$("$WORKFLOW_META" root-id)"; then
    fail_publish "Could not resolve workflow root bead id"
  fi
  if ! ROOT_META="$("$WORKFLOW_META" dump)"; then
    fail_publish "Could not dump metadata for workflow root bead '$ROOT_ID'"
  fi
  HAVE_ROOT=1
fi

REVIEW_VERDICT="$(meta_get_opt "gc.docs_sweep.review_verdict" "$ROOT_META")"
REVIEWED_SHA="$(meta_get_opt "gc.docs_sweep.reviewed_sha" "$ROOT_META")"
FINAL_SHA="$(meta_get_opt "gc.docs_sweep.final_sha" "$ROOT_META")"
if [ -z "$FINAL_SHA" ]; then
  FINAL_SHA="$(meta_get_opt "gc.docs_sweep.head_sha" "$ROOT_META")"
fi
BASE_SHA="$(meta_get_opt "gc.docs_sweep.base_sha" "$ROOT_META")"
BASE_BRANCH="$(meta_get_opt "gc.docs_sweep.base_branch" "$ROOT_META")"
[ -n "$BASE_BRANCH" ] || BASE_BRANCH="main"
BRANCH="$(meta_get_opt "gc.docs_sweep.branch" "$ROOT_META")"
[ -n "$BRANCH" ] || BRANCH="$(meta_get_opt "gc.docs_sweep.sweep_branch" "$ROOT_META")"
SWEEP_WT="$(meta_get_opt "gc.docs_sweep.worktree" "$ROOT_META")"
PUBLISH_MODE="$(meta_get_opt "gc.var.publish_mode" "$ROOT_META")"
[ -n "$PUBLISH_MODE" ] || PUBLISH_MODE="ff_local"

LAUNCHER_ROOT="$(meta_get_opt "gc.work_dir" "$ROOT_META")"
[ -n "$LAUNCHER_ROOT" ] || LAUNCHER_ROOT="$(meta_get_opt "work_dir" "$ROOT_META")"
[ -n "$LAUNCHER_ROOT" ] || LAUNCHER_ROOT="${GC_RIG_ROOT:-}"
[ -n "$LAUNCHER_ROOT" ] || LAUNCHER_ROOT="${GC_DIR:-}"
if [ -z "$LAUNCHER_ROOT" ]; then
  # shellcheck source=checks/lib-check-helpers.sh
  source "$SCRIPT_DIR/checks/lib-check-helpers.sh"
  LAUNCHER_ROOT="$(resolve_rig_root "$SCRIPT_DIR")"
fi

case "$PUBLISH_MODE" in
  branch|ff_local|push) ;;
  *) fail_publish "Invalid publish_mode '$PUBLISH_MODE' (expected branch|ff_local|push)" ;;
esac

# Mandatory fail-closed gates BEFORE any Git landing.
if [ "$REVIEW_VERDICT" != "pass" ]; then
  fail_publish "Refusing publish: gc.docs_sweep.review_verdict='${REVIEW_VERDICT:-missing}' (expected pass)"
fi

[ -d "$LAUNCHER_ROOT" ] || fail_publish "Launcher root directory does not exist: $LAUNCHER_ROOT"
git -C "$LAUNCHER_ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1 || \
  fail_publish "Launcher root is not a git worktree: $LAUNCHER_ROOT"

VERIFY_REPO="$LAUNCHER_ROOT"
if [ -n "$SWEEP_WT" ]; then
  [ -d "$SWEEP_WT" ] || fail_publish "Docs-sweep worktree does not exist: $SWEEP_WT"
  git -C "$SWEEP_WT" rev-parse --is-inside-work-tree >/dev/null 2>&1 || \
    fail_publish "Docs-sweep worktree is not a git worktree: $SWEEP_WT"
  LAUNCHER_COMMON="$(git -C "$LAUNCHER_ROOT" rev-parse --path-format=absolute --git-common-dir)" || \
    fail_publish "Could not resolve git-common-dir for launcher root: $LAUNCHER_ROOT"
  SWEEP_COMMON="$(git -C "$SWEEP_WT" rev-parse --path-format=absolute --git-common-dir)" || \
    fail_publish "Could not resolve git-common-dir for docs-sweep worktree: $SWEEP_WT"
  [ "$LAUNCHER_COMMON" = "$SWEEP_COMMON" ] || \
    fail_publish "Docs-sweep worktree $SWEEP_WT does not belong to launcher repository $LAUNCHER_ROOT"
  if ! WT_STATUS="$(git -C "$SWEEP_WT" status --porcelain --untracked-files=all 2>&1)"; then
    fail_publish "git status failed in docs-sweep worktree $SWEEP_WT: $WT_STATUS"
  fi
  if [ -n "$WT_STATUS" ]; then
    fail_publish "Docs-sweep worktree $SWEEP_WT is dirty: $WT_STATUS"
  fi
  VERIFY_REPO="$SWEEP_WT"
fi

[ -n "$FINAL_SHA" ] || fail_publish "Missing required gc.docs_sweep.final_sha (or head_sha)"
[ -n "$REVIEWED_SHA" ] || fail_publish "Missing required gc.docs_sweep.reviewed_sha"

if ! RESOLVED_FINAL_SHA="$(git -C "$VERIFY_REPO" rev-parse --verify "${FINAL_SHA}^{commit}" 2>/dev/null)"; then
  fail_publish "Final commit '$FINAL_SHA' not found in $VERIFY_REPO"
fi

if [ "$REVIEWED_SHA" != "$RESOLVED_FINAL_SHA" ]; then
  fail_publish "Refusing publish: gc.docs_sweep.reviewed_sha='$REVIEWED_SHA' does not match final_sha='$RESOLVED_FINAL_SHA'"
fi

if [ -n "$SWEEP_WT" ]; then
  SWEEP_HEAD="$(git -C "$SWEEP_WT" rev-parse HEAD 2>/dev/null || true)"
  if [ "$SWEEP_HEAD" != "$RESOLVED_FINAL_SHA" ]; then
    fail_publish "Docs-sweep worktree HEAD '${SWEEP_HEAD:-unknown}' does not match final_sha '$RESOLVED_FINAL_SHA'"
  fi
fi

if [ -n "$BASE_SHA" ]; then
  [ -f "$GC_OPS" ] || fail_publish "Missing gc_ops.py at $GC_OPS"
  if ! DG_OUT="$(PYTHONDONTWRITEBYTECODE=1 python3 "$GC_OPS" diff-guard --repo "$VERIFY_REPO" --diff "${BASE_SHA}..${RESOLVED_FINAL_SHA}" 2>&1)"; then
    fail_publish "diff-guard failed for ${BASE_SHA}..${RESOLVED_FINAL_SHA}: $DG_OUT"
  fi
fi

PUB_STATUS=""
PUB_ACTION=""
PUSHED="false"

case "$PUBLISH_MODE" in
  branch)
    if [ -n "$BRANCH" ]; then
      if ! git -C "$VERIFY_REPO" show-ref --verify --quiet "refs/heads/${BRANCH}"; then
        fail_publish "Docs-sweep branch 'refs/heads/${BRANCH}' does not exist"
      fi
      BRANCH_SHA="$(git -C "$VERIFY_REPO" rev-parse "refs/heads/${BRANCH}")"
      if [ "$BRANCH_SHA" != "$RESOLVED_FINAL_SHA" ]; then
        fail_publish "Docs-sweep branch '$BRANCH' points to '$BRANCH_SHA', expected '$RESOLVED_FINAL_SHA'"
      fi
    fi
    PUB_STATUS="noop"
    PUB_ACTION="branch_kept"
    PUSHED="false"
    ;;
  ff_local)
    if ! LAUNCH_STATUS="$(git -C "$LAUNCHER_ROOT" status --porcelain --untracked-files=all 2>&1)"; then
      fail_publish "git status failed in launcher root $LAUNCHER_ROOT: $LAUNCH_STATUS"
    fi
    if [ -n "$LAUNCH_STATUS" ]; then
      fail_publish "Launcher checkout $LAUNCHER_ROOT is dirty: $LAUNCH_STATUS"
    fi
    CUR_BRANCH="$(git -C "$LAUNCHER_ROOT" symbolic-ref -q --short HEAD 2>/dev/null || true)"
    if [ "$CUR_BRANCH" != "$BASE_BRANCH" ]; then
      fail_publish "Launcher is on '${CUR_BRANCH:-detached}', expected frozen base_branch '$BASE_BRANCH'"
    fi
    if ! git -C "$LAUNCHER_ROOT" merge-base --is-ancestor HEAD "$RESOLVED_FINAL_SHA" 2>/dev/null; then
      fail_publish "Launcher branch '$BASE_BRANCH' diverged from '$RESOLVED_FINAL_SHA'; refusing non-fast-forward merge"
    fi
    if ! MERGE_OUT="$(git -C "$LAUNCHER_ROOT" merge --ff-only "$RESOLVED_FINAL_SHA" 2>&1)"; then
      fail_publish "git merge --ff-only $RESOLVED_FINAL_SHA failed: $MERGE_OUT"
    fi
    LANDED_SHA="$(git -C "$LAUNCHER_ROOT" rev-parse HEAD)"
    if [ "$LANDED_SHA" != "$RESOLVED_FINAL_SHA" ]; then
      fail_publish "Post-merge HEAD '$LANDED_SHA' does not match final_sha '$RESOLVED_FINAL_SHA'"
    fi
    PUB_STATUS="published"
    PUB_ACTION="ff_local"
    PUSHED="false"
    ;;
  push)
    PUSH_BRANCH="${BRANCH:-$BASE_BRANCH}"
    if ! git -C "$VERIFY_REPO" remote get-url origin >/dev/null 2>&1; then
      PUSH_FAILED=1
      fail_publish "Requested push failed: origin remote is unavailable"
    fi
    if ! PUSH_OUT="$(git -C "$VERIFY_REPO" push -u origin "${RESOLVED_FINAL_SHA}:refs/heads/${PUSH_BRANCH}" 2>&1)"; then
      PUSH_FAILED=1
      fail_publish "git push -u origin ${RESOLVED_FINAL_SHA}:refs/heads/${PUSH_BRANCH} failed: $PUSH_OUT"
    fi
    REMOTE_SHA="$(git -C "$VERIFY_REPO" ls-remote --heads origin "refs/heads/${PUSH_BRANCH}" 2>/dev/null | awk 'NR==1{print $1}')"
    if [ "$REMOTE_SHA" != "$RESOLVED_FINAL_SHA" ]; then
      PUSH_FAILED=1
      fail_publish "Remote ref refs/heads/${PUSH_BRANCH} is '${REMOTE_SHA:-missing}', expected '$RESOLVED_FINAL_SHA'"
    fi
    PUB_STATUS="published"
    PUB_ACTION="push"
    PUSHED="true"
    ;;
esac

set_root_meta \
  "gc.docs_sweep.final_sha=$RESOLVED_FINAL_SHA" \
  "gc.docs_sweep.publish_status=$PUB_STATUS" \
  "gc.docs_sweep.publish_action=$PUB_ACTION" \
  "gc.docs_sweep.published_sha=$RESOLVED_FINAL_SHA" \
  "gc.docs_sweep.pushed=$PUSHED"

printf 'publish-docs-sweep: ok (mode=%s, status=%s, action=%s, sha=%s, pushed=%s)\n' \
  "$PUBLISH_MODE" "$PUB_STATUS" "$PUB_ACTION" "$RESOLVED_FINAL_SHA" "$PUSHED"
