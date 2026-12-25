#!/usr/bin/env bash
# Deterministic compound-build publisher (called by compound-build/publish.md).
# Enforces fail-closed review/verification/diff-guard gates before any Git landing
# and executes publish_mode (branch | ff_local | push) with explicit metadata updates.
# Exits 0 on success and 1 on any failure (2 on bad CLI usage) so callers can compose
# with finish-work --outcome pass|fail.
set -euo pipefail

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
WORKFLOW_META="$SCRIPT_DIR/workflow-meta"
GC_OPS="$SCRIPT_DIR/gc_ops.py"
# shellcheck source=lib-worker-env.sh
source "$SCRIPT_DIR/lib-worker-env.sh"

usage() {
  echo "Usage: publish-build.sh [-h|--help]"
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "publish-build: unknown argument '$1'" >&2
      usage >&2
      exit 2
      ;;
  esac
done

HAVE_ROOT=0
USE_DIRECT_BD=0
ROOT_ID=""
PUBLISH_MODE=""
REMOTE_FAILED=0
STAGED_ARTIFACT_TMP=""
STAGED_ARTIFACT_DST=""

cleanup_staged() {
  if [ -n "${STAGED_ARTIFACT_TMP:-}" ] && [ -e "$STAGED_ARTIFACT_TMP" ]; then
    rm -f "$STAGED_ARTIFACT_TMP" || true
  fi
}
trap cleanup_staged EXIT

utc_now() {
  date -u +"%Y-%m-%dT%H:%M:%SZ"
}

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
    local now updates=()
    now="$(utc_now)"
    updates=(
      "gc.build.publish_status=failed"
      "gc.build.publish_action=failed"
      "gc.build.publish_error=$msg"
      "gc.build.publish_reason=$msg"
      "gc.build.publish_recorded_at=$now"
    )
    if [ "$REMOTE_FAILED" -eq 1 ]; then
      updates+=("gc.build.publish_remote_status=failed")
    fi
    set_root_meta "${updates[@]}" >/dev/null 2>&1 || true
  fi
  echo "publish-build: $msg" >&2
  exit 1
}

stage_publish_artifact() {
  local status="$1" action="$2" sha="$3" reason="$4" remote_status="${5:-}"
  [ -n "$ARTIFACT_ROOT" ] || return 0
  local art_dir="$ARTIFACT_ROOT"
  case "$art_dir" in
    /*) ;;
    *) art_dir="${LAUNCHER_ROOT%/}/$art_dir" ;;
  esac
  if ! mkdir -p "$art_dir" 2>/dev/null; then
    fail_publish "Could not create publish artifact directory: $art_dir"
  fi
  local art_path="${art_dir%/}/publish-result.md"
  if [ -d "$art_path" ]; then
    fail_publish "Publish artifact path is a directory: $art_path"
  fi
  local tmp_path=""
  if ! tmp_path="$(mktemp "${art_dir%/}/.publish-result.XXXXXX" 2>/dev/null)"; then
    fail_publish "Could not stage publish artifact in directory: $art_dir"
  fi
  STAGED_ARTIFACT_TMP="$tmp_path"
  STAGED_ARTIFACT_DST="$art_path"
  {
    printf '%s\n' "---"
    printf 'schema: gc.build.publish-result.v1\n'
    printf 'status: %s\n' "$status"
    printf 'action: %s\n' "$action"
    printf 'publish_mode: %s\n' "$PUBLISH_MODE"
    printf 'review_mode: %s\n' "$REVIEW_MODE"
    printf 'integration_branch: %s\n' "$INT_BRANCH"
    printf 'default_branch: %s\n' "$DEFAULT_BRANCH"
    printf 'published_sha: %s\n' "$sha"
    if [ -n "$remote_status" ]; then
      printf 'remote_status: %s\n' "$remote_status"
    fi
    printf 'recorded_at: %s\n' "$NOW"
    printf '%s\n\n' "---"
    printf '# Publish Result\n\n%s\n' "$reason"
  } > "$STAGED_ARTIFACT_TMP" || fail_publish "Could not write staged publish artifact: $STAGED_ARTIFACT_TMP"
}

commit_publish_artifact() {
  [ -n "$STAGED_ARTIFACT_TMP" ] || return 0
  if mv -f "$STAGED_ARTIFACT_TMP" "$STAGED_ARTIFACT_DST"; then
    PUBLISHED_ARTIFACT_PATH="$STAGED_ARTIFACT_DST"
    STAGED_ARTIFACT_TMP=""
  else
    # Destination ref already landed; never report publish_status=failed post-landing.
    echo "publish-build: warning: could not move staged artifact to $STAGED_ARTIFACT_DST" >&2
  fi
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

INT_SHA="$(meta_get_opt "gc.build.integration_sha" "$ROOT_META")"
INT_BRANCH="$(meta_get_opt "gc.build.integration_branch" "$ROOT_META")"
INT_WT="$(meta_get_opt "gc.build.integration_worktree" "$ROOT_META")"
DEFAULT_BRANCH="$(meta_get_opt "gc.build.default_branch" "$ROOT_META")"
[ -n "$DEFAULT_BRANCH" ] || DEFAULT_BRANCH="main"
BASE_SHA="$(meta_get_opt "gc.build.base_sha" "$ROOT_META")"
CODE_REVIEW_STATUS="$(meta_get_opt "gc.build.code_review_status" "$ROOT_META")"
CODE_REVIEW_SHA="$(meta_get_opt "gc.build.code_review_sha" "$ROOT_META")"
INT_VERIFIED="$(meta_get_opt "gc.build.integration_verified" "$ROOT_META")"
INT_VERIFIED_SHA="$(meta_get_opt "gc.build.integration_verified_sha" "$ROOT_META")"
ARTIFACT_ROOT="$(meta_get_opt "gc.build.artifact_root" "$ROOT_META")"
PUBLISH_MODE="$(meta_get_opt "gc.var.publish_mode" "$ROOT_META")"
[ -n "$PUBLISH_MODE" ] || PUBLISH_MODE="ff_local"
REVIEW_MODE="$(meta_get_opt "gc.var.review_mode" "$ROOT_META")"
[ -n "$REVIEW_MODE" ] || REVIEW_MODE="agent"

LAUNCHER_ROOT="$(meta_get_opt "gc.build.launcher_root" "$ROOT_META")"
[ -n "$LAUNCHER_ROOT" ] || LAUNCHER_ROOT="$(meta_get_opt "gc.work_dir" "$ROOT_META")"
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

case "$REVIEW_MODE" in
  agent|report) ;;
  *) fail_publish "Invalid review_mode '$REVIEW_MODE' (expected agent|report)" ;;
esac

# Mandatory fail-closed gates BEFORE any Git landing.
if [ "$REVIEW_MODE" = "report" ] && [ "$PUBLISH_MODE" != "branch" ]; then
  fail_publish "review_mode=report is read-only; publish_mode=$PUBLISH_MODE is forbidden (use branch)"
fi

[ -n "$INT_SHA" ] || fail_publish "Missing required gc.build.integration_sha"
[ -n "$INT_BRANCH" ] || fail_publish "Missing required gc.build.integration_branch"
[ -d "$LAUNCHER_ROOT" ] || fail_publish "Launcher root directory does not exist: $LAUNCHER_ROOT"
git -C "$LAUNCHER_ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1 || \
  fail_publish "Launcher root is not a git worktree: $LAUNCHER_ROOT"

if [ "$REVIEW_MODE" = "report" ]; then
  # In report mode (already restricted to publish_mode=branch), allow reported or approved.
  case "$CODE_REVIEW_STATUS" in
    approved|reported) ;;
    *) fail_publish "Refusing publish: gc.build.code_review_status='${CODE_REVIEW_STATUS:-missing}' (expected reported or approved in report mode)" ;;
  esac
else
  if [ "$CODE_REVIEW_STATUS" != "approved" ]; then
    fail_publish "Refusing publish: gc.build.code_review_status='${CODE_REVIEW_STATUS:-missing}' (expected approved)"
  fi
fi

if [ -z "$CODE_REVIEW_SHA" ] || [ "$CODE_REVIEW_SHA" != "$INT_SHA" ]; then
  fail_publish "Refusing publish: gc.build.code_review_sha='${CODE_REVIEW_SHA:-missing}' does not match integration_sha='$INT_SHA'"
fi

if [ "$INT_VERIFIED" != "true" ]; then
  fail_publish "Refusing publish: gc.build.integration_verified='${INT_VERIFIED:-missing}' (expected true)"
fi

if [ -z "$INT_VERIFIED_SHA" ] || [ "$INT_VERIFIED_SHA" != "$INT_SHA" ]; then
  fail_publish "Refusing publish: gc.build.integration_verified_sha='${INT_VERIFIED_SHA:-missing}' does not match integration_sha='$INT_SHA'"
fi

VERIFY_REPO="$LAUNCHER_ROOT"
if [ -n "$INT_WT" ]; then
  [ -d "$INT_WT" ] || fail_publish "Integration worktree does not exist: $INT_WT"
  git -C "$INT_WT" rev-parse --is-inside-work-tree >/dev/null 2>&1 || \
    fail_publish "Integration worktree is not a git worktree: $INT_WT"
  LAUNCHER_COMMON="$(git -C "$LAUNCHER_ROOT" rev-parse --path-format=absolute --git-common-dir)" || \
    fail_publish "Could not resolve git-common-dir for launcher root: $LAUNCHER_ROOT"
  INT_COMMON="$(git -C "$INT_WT" rev-parse --path-format=absolute --git-common-dir)" || \
    fail_publish "Could not resolve git-common-dir for integration worktree: $INT_WT"
  [ "$LAUNCHER_COMMON" = "$INT_COMMON" ] || \
    fail_publish "Integration worktree $INT_WT does not belong to launcher repository $LAUNCHER_ROOT"
  VERIFY_REPO="$INT_WT"
fi

if ! RESOLVED_INT_SHA="$(git -C "$VERIFY_REPO" rev-parse --verify "${INT_SHA}^{commit}" 2>/dev/null)"; then
  fail_publish "Integration commit '$INT_SHA' not found in $VERIFY_REPO"
fi

if [ -n "$INT_WT" ]; then
  INT_HEAD="$(git -C "$INT_WT" rev-parse HEAD 2>/dev/null || true)"
  if [ "$INT_HEAD" != "$RESOLVED_INT_SHA" ]; then
    fail_publish "Integration worktree HEAD '${INT_HEAD:-unknown}' does not match integration_sha '$RESOLVED_INT_SHA'"
  fi
  if ! WT_STATUS="$(git -C "$INT_WT" status --porcelain --untracked-files=all 2>&1)"; then
    fail_publish "git status failed in integration worktree $INT_WT: $WT_STATUS"
  fi
  if [ -n "$WT_STATUS" ]; then
    fail_publish "Integration worktree $INT_WT is dirty: $WT_STATUS"
  fi
else
  if ! LAUNCH_STATUS="$(git -C "$LAUNCHER_ROOT" status --porcelain --untracked-files=all 2>&1)"; then
    fail_publish "git status failed in launcher root $LAUNCHER_ROOT: $LAUNCH_STATUS"
  fi
  if [ -n "$LAUNCH_STATUS" ]; then
    fail_publish "Launcher root $LAUNCHER_ROOT is dirty: $LAUNCH_STATUS"
  fi
  if git -C "$LAUNCHER_ROOT" show-ref --verify --quiet "refs/heads/${INT_BRANCH}"; then
    BRANCH_SHA="$(git -C "$LAUNCHER_ROOT" rev-parse "refs/heads/${INT_BRANCH}")"
    if [ "$BRANCH_SHA" != "$RESOLVED_INT_SHA" ]; then
      fail_publish "Integration branch '$INT_BRANCH' is at '$BRANCH_SHA', expected '$RESOLVED_INT_SHA'"
    fi
  else
    LAUNCH_HEAD="$(git -C "$LAUNCHER_ROOT" rev-parse HEAD 2>/dev/null || true)"
    if [ "$LAUNCH_HEAD" != "$RESOLVED_INT_SHA" ]; then
      fail_publish "Launcher HEAD '${LAUNCH_HEAD:-unknown}' does not match integration_sha '$RESOLVED_INT_SHA' and branch '$INT_BRANCH' is missing"
    fi
  fi
fi

if [ -n "$BASE_SHA" ]; then
  [ -f "$GC_OPS" ] || fail_publish "Missing gc_ops.py at $GC_OPS"
  if ! DG_OUT="$(PYTHONDONTWRITEBYTECODE=1 python3 "$GC_OPS" diff-guard --repo "$VERIFY_REPO" --diff "${BASE_SHA}..${RESOLVED_INT_SHA}" 2>&1)"; then
    fail_publish "diff-guard failed for ${BASE_SHA}..${RESOLVED_INT_SHA}: $DG_OUT"
  fi
fi

NOW="$(utc_now)"
PUBLISHED_ARTIFACT_PATH=""
PUB_STATUS=""
PUB_ACTION=""
PUB_REASON=""
PUB_REMOTE_STATUS=""

# Preflight mode-specific gates and determine outcome BEFORE staging artifact or mutating refs.
case "$PUBLISH_MODE" in
  branch)
    if ! git -C "$VERIFY_REPO" show-ref --verify --quiet "refs/heads/${INT_BRANCH}"; then
      fail_publish "Integration branch 'refs/heads/${INT_BRANCH}' does not exist"
    fi
    BRANCH_SHA="$(git -C "$VERIFY_REPO" rev-parse "refs/heads/${INT_BRANCH}")"
    if [ "$BRANCH_SHA" != "$RESOLVED_INT_SHA" ]; then
      fail_publish "Integration branch '$INT_BRANCH' points to '$BRANCH_SHA', expected '$RESOLVED_INT_SHA'"
    fi
    PUB_STATUS="noop"
    PUB_ACTION="branch_kept"
    PUB_REASON="Preserved integration branch $INT_BRANCH at $RESOLVED_INT_SHA"
    ;;
  ff_local)
    if ! LAUNCH_STATUS="$(git -C "$LAUNCHER_ROOT" status --porcelain --untracked-files=all 2>&1)"; then
      fail_publish "git status failed in launcher root $LAUNCHER_ROOT: $LAUNCH_STATUS"
    fi
    if [ -n "$LAUNCH_STATUS" ]; then
      fail_publish "Launcher checkout $LAUNCHER_ROOT is dirty: $LAUNCH_STATUS"
    fi
    CUR_BRANCH="$(git -C "$LAUNCHER_ROOT" symbolic-ref -q --short HEAD 2>/dev/null || true)"
    if [ "$CUR_BRANCH" != "$DEFAULT_BRANCH" ]; then
      fail_publish "Launcher is on '${CUR_BRANCH:-detached}', expected default branch '$DEFAULT_BRANCH'"
    fi
    if ! git -C "$LAUNCHER_ROOT" merge-base --is-ancestor HEAD "$RESOLVED_INT_SHA" 2>/dev/null; then
      fail_publish "Launcher branch '$DEFAULT_BRANCH' diverged from '$RESOLVED_INT_SHA'; refusing non-fast-forward merge"
    fi
    PUB_STATUS="published"
    PUB_ACTION="ff_local"
    PUB_REASON="Fast-forwarded $DEFAULT_BRANCH to $RESOLVED_INT_SHA"
    ;;
  push)
    if ! git -C "$VERIFY_REPO" remote get-url origin >/dev/null 2>&1; then
      REMOTE_FAILED=1
      fail_publish "Requested push failed: origin remote is unavailable"
    fi
    PUB_STATUS="published"
    PUB_ACTION="push"
    PUB_REMOTE_STATUS="pushed"
    PUB_REASON="Pushed $RESOLVED_INT_SHA to origin/refs/heads/$INT_BRANCH"
    ;;
esac

# Stage the complete publish artifact BEFORE any Git ref mutation so artifact
# creation/write errors fail closed without moving destination refs.
stage_publish_artifact "$PUB_STATUS" "$PUB_ACTION" "$RESOLVED_INT_SHA" "$PUB_REASON" "$PUB_REMOTE_STATUS"

case "$PUBLISH_MODE" in
  branch)
    ;;
  ff_local)
    if ! MERGE_OUT="$(git -C "$LAUNCHER_ROOT" merge --ff-only "$RESOLVED_INT_SHA" 2>&1)"; then
      fail_publish "git merge --ff-only $RESOLVED_INT_SHA failed: $MERGE_OUT"
    fi
    LANDED_SHA="$(git -C "$LAUNCHER_ROOT" rev-parse HEAD)"
    if [ "$LANDED_SHA" != "$RESOLVED_INT_SHA" ]; then
      fail_publish "Post-merge HEAD '$LANDED_SHA' does not match integration_sha '$RESOLVED_INT_SHA'"
    fi
    ;;
  push)
    if ! PUSH_OUT="$(git -C "$VERIFY_REPO" push -u origin "${RESOLVED_INT_SHA}:refs/heads/${INT_BRANCH}" 2>&1)"; then
      REMOTE_FAILED=1
      fail_publish "git push -u origin ${RESOLVED_INT_SHA}:refs/heads/${INT_BRANCH} failed: $PUSH_OUT"
    fi
    REMOTE_SHA="$(git -C "$VERIFY_REPO" ls-remote --heads origin "refs/heads/${INT_BRANCH}" 2>/dev/null | awk 'NR==1{print $1}')"
    if [ "$REMOTE_SHA" != "$RESOLVED_INT_SHA" ]; then
      REMOTE_FAILED=1
      fail_publish "Remote ref refs/heads/${INT_BRANCH} is '${REMOTE_SHA:-missing}', expected '$RESOLVED_INT_SHA'"
    fi
    ;;
esac

commit_publish_artifact

META_UPDATES=(
  "gc.build.publish_status=$PUB_STATUS"
  "gc.build.publish_action=$PUB_ACTION"
  "gc.build.published_sha=$RESOLVED_INT_SHA"
  "gc.build.publish_reason=$PUB_REASON"
  "gc.build.publish_recorded_at=$NOW"
)
if [ -n "$PUB_REMOTE_STATUS" ]; then
  META_UPDATES+=("gc.build.publish_remote_status=$PUB_REMOTE_STATUS")
fi
if [ -n "$PUBLISHED_ARTIFACT_PATH" ]; then
  META_UPDATES+=("gc.build.publish_artifact_path=$PUBLISHED_ARTIFACT_PATH")
fi
set_root_meta "${META_UPDATES[@]}"

printf 'publish-build: ok (mode=%s, status=%s, action=%s, sha=%s)\n' \
  "$PUBLISH_MODE" "$PUB_STATUS" "$PUB_ACTION" "$RESOLVED_INT_SHA"
