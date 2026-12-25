#!/usr/bin/env bash
# Deterministic research dossier publisher (called by research/finalize.md).
# Enforces detached worktree, canonical containment below docs/research (no symlinks),
# optional approved-dossier SHA-256 verification, and compare-and-swap local ref updates.
set -euo pipefail

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
WORKFLOW_META="$SCRIPT_DIR/workflow-meta"
BLOCK_WORK="$SCRIPT_DIR/block-work"
FINISH_WORK="$SCRIPT_DIR/finish-work"
VALIDATOR="$SCRIPT_DIR/checks/validate_research.py"

block_and_exit() {
  "$BLOCK_WORK" "$1"
  exit 0
}

meta_get_opt() {
  local key="$1" dump="$2"
  jq -r --arg k "$key" '.[$k] // ""' <<< "$dump"
}

ROOT_ID="$("$WORKFLOW_META" root-id)"
ROOT_META="$("$WORKFLOW_META" dump)"

ARTIFACT_ROOT="$(meta_get_opt "gc.research.artifact_root" "$ROOT_META")"
OUTPUT_PATH="$(meta_get_opt "gc.research.output_path" "$ROOT_META")"
SLUG="$(meta_get_opt "gc.research.slug" "$ROOT_META")"
DEPTH="$(meta_get_opt "gc.research.depth" "$ROOT_META")"
OUTPUT_MODE="$(meta_get_opt "gc.research.output_mode" "$ROOT_META")"
[ -n "$OUTPUT_MODE" ] || OUTPUT_MODE="report"
HAS_ORIGIN="$(meta_get_opt "gc.research.has_origin" "$ROOT_META")"
PUBLISH_MODE="$(meta_get_opt "gc.research.publish_mode" "$ROOT_META")"
[ -n "$PUBLISH_MODE" ] || PUBLISH_MODE="$(meta_get_opt "gc.var.publish_mode" "$ROOT_META")"
PUSH="$(meta_get_opt "gc.research.push" "$ROOT_META")"
[ -n "$PUSH" ] || PUSH="false"
if [ -z "$PUBLISH_MODE" ]; then
  if [ "$PUSH" = "true" ]; then
    PUBLISH_MODE="push"
  else
    PUBLISH_MODE="ff_local"
  fi
fi
case "$PUBLISH_MODE" in
  branch|ff_local|push) ;;
  *) block_and_exit "Invalid publish_mode '$PUBLISH_MODE' (expected branch|ff_local|push)" ;;
esac
if [ "$PUBLISH_MODE" = "push" ]; then
  PUSH="true"
else
  PUSH="false"
fi
BASE_BRANCH="$(meta_get_opt "gc.research.base_branch" "$ROOT_META")"
BASE_SHA="$(meta_get_opt "gc.research.base_sha" "$ROOT_META")"
RECORDED_FINAL_SHA="$(meta_get_opt "gc.research.final_sha" "$ROOT_META")"
APPROVED_SHA256="$(meta_get_opt "gc.research.approved_dossier_sha256" "$ROOT_META")"
LAUNCHER_ROOT="$(meta_get_opt "gc.work_dir" "$ROOT_META")"
[ -n "$LAUNCHER_ROOT" ] || LAUNCHER_ROOT="$(meta_get_opt "work_dir" "$ROOT_META")"
if [ -z "$LAUNCHER_ROOT" ]; then
  # shellcheck source=checks/lib-check-helpers.sh
  source "$SCRIPT_DIR/checks/lib-check-helpers.sh"
  LAUNCHER_ROOT="$(resolve_rig_root "$SCRIPT_DIR")"
fi

for req in ARTIFACT_ROOT OUTPUT_PATH SLUG DEPTH BASE_BRANCH BASE_SHA; do
  if [ -z "${!req}" ]; then
    block_and_exit "Missing required research root metadata: $req"
  fi
done

DOSSIER="$ARTIFACT_ROOT/dossier.md"
[ -f "$DOSSIER" ] || block_and_exit "Missing research dossier: $DOSSIER"

# 1. Validate dossier schema via python3 directly (zero uv).
PYTHONDONTWRITEBYTECODE=1 python3 "$VALIDATOR" \
  --schema research.dossier.v1 \
  --artifact "$DOSSIER" \
  --depth "$DEPTH" \
  --output-mode "$OUTPUT_MODE" \
  --slug "$SLUG"

# 2. Verify approved dossier digest (required for both light and deep research).
if [ -z "$APPROVED_SHA256" ]; then
  block_and_exit "Missing required gc.research.approved_dossier_sha256 for ${DEPTH} research publication"
fi
ACTUAL_SHA256="$(sha256sum "$DOSSIER" | awk '{print $1}')"
if [ "$ACTUAL_SHA256" != "$APPROVED_SHA256" ]; then
  block_and_exit "Dossier digest mismatch: current $ACTUAL_SHA256 != approved $APPROVED_SHA256"
fi

# 3. Guard against unexpected tracked or untracked changes at destination in launcher checkout.
DEST_STATUS="$(git -C "$LAUNCHER_ROOT" status --porcelain --untracked-files=all -- "$OUTPUT_PATH")"
if [ -n "$DEST_STATUS" ]; then
  block_and_exit "Unexpected tracked or untracked changes at destination $OUTPUT_PATH: $DEST_STATUS"
fi

# 4. Create or reuse dedicated detached publish worktree anchored to LAUNCHER_ROOT (never $(pwd -P)).
PUB_WT="${LAUNCHER_ROOT%/}/worktrees/research-publish-${ROOT_ID}"
EXPECTED_SHA="${RECORDED_FINAL_SHA:-$BASE_SHA}"
if [ ! -d "$PUB_WT" ]; then
  mkdir -p "$(dirname "$PUB_WT")"
  if ! git -C "$LAUNCHER_ROOT" worktree add --detach "$PUB_WT" "$EXPECTED_SHA"; then
    block_and_exit "Could not create the research publish worktree"
  fi
fi

LAUNCHER_COMMON="$(git -C "$LAUNCHER_ROOT" rev-parse --path-format=absolute --git-common-dir)"
PUB_COMMON="$(git -C "$PUB_WT" rev-parse --path-format=absolute --git-common-dir)"
PUB_TOP="$(git -C "$PUB_WT" rev-parse --show-toplevel)"
HEAD_SHA="$(git -C "$PUB_WT" rev-parse HEAD)"

if [ -z "$LAUNCHER_COMMON" ] || [ "$PUB_COMMON" != "$LAUNCHER_COMMON" ] || [ "$PUB_TOP" != "$PUB_WT" ]; then
  block_and_exit "Publish worktree $PUB_WT does not match the launcher repository"
fi

# Always require detached HEAD on every path (never commit to an attached branch).
if git -C "$PUB_WT" symbolic-ref -q HEAD >/dev/null 2>&1; then
  block_and_exit "Publish worktree $PUB_WT is on an attached branch; refusing to publish"
fi

if ! WT_DIRTY="$(git -C "$PUB_WT" status --porcelain --untracked-files=all)" || [ -n "$WT_DIRTY" ]; then
  block_and_exit "Publish worktree $PUB_WT is dirty or unreadable: $WT_DIRTY"
fi

verify_dossier_commit() {
  local sha="$1" parents touched
  parents="$(git -C "$PUB_WT" rev-list --parents -n 1 "$sha")" &&
    [ "$parents" = "$sha $BASE_SHA" ] &&
    touched="$(git -C "$PUB_WT" diff-tree --no-commit-id --name-only --no-renames -r "$sha")" &&
    [ "$touched" = "$OUTPUT_PATH" ]
}

# Validate canonical containment below $PUB_WT/docs/research with zero symlink components.
if ! PYTHONDONTWRITEBYTECODE=1 python3 - "$PUB_WT" "$OUTPUT_PATH" <<'PY'
import os
import posixpath
import sys
from pathlib import Path

wt = Path(sys.argv[1]).resolve()
rel = sys.argv[2]

if not rel or rel.startswith("/") or "\\" in rel:
    sys.exit("output path must be a relative POSIX path")
norm = posixpath.normpath(rel)
if norm != rel or not norm.startswith("docs/research/") or not norm.endswith(".md"):
    sys.exit(f"output path must be canonical under docs/research/*.md: {rel!r}")
parts = Path(norm).parts
if ".." in parts or ".git" in parts:
    sys.exit(f"forbidden path component in {rel!r}")

cur = wt
for part in parts:
    cur = cur / part
    if cur.is_symlink():
        sys.exit(f"refusing symlink component at {cur}")

allowed_root = (wt / "docs" / "research").resolve()
resolved_dest = Path(os.path.realpath(str(wt / norm)))
try:
    resolved_dest.relative_to(allowed_root)
except ValueError:
    sys.exit(f"destination escapes docs/research: {resolved_dest}")
PY
then
  block_and_exit "Destination path $OUTPUT_PATH failed symlink/containment verification"
fi

DEST="$PUB_WT/$OUTPUT_PATH"
if [ "$HEAD_SHA" != "$EXPECTED_SHA" ]; then
  if verify_dossier_commit "$HEAD_SHA" && cmp -s "$DOSSIER" "$DEST"; then
    RECORDED_FINAL_SHA="$HEAD_SHA"
    "$WORKFLOW_META" set "gc.research.final_sha=$RECORDED_FINAL_SHA"
  else
    block_and_exit "Publish worktree $PUB_WT HEAD $HEAD_SHA does not match expected $EXPECTED_SHA"
  fi
fi

if [ -n "$RECORDED_FINAL_SHA" ] && ! verify_dossier_commit "$RECORDED_FINAL_SHA"; then
  block_and_exit "Recorded dossier must be one commit above $BASE_SHA touching only $OUTPUT_PATH"
fi

# 5. Copy and commit (or reuse unchanged verified commit).
PREV_RECORDED_SHA="$RECORDED_FINAL_SHA"
if [ -n "$RECORDED_FINAL_SHA" ] && cmp -s "$DOSSIER" "$DEST"; then
  FINAL_SHA="$RECORDED_FINAL_SHA"
  COMMITTED=false
else
  if ! mkdir -p "$(dirname "$DEST")" ||
     ! cp -- "$DOSSIER" "$DEST" ||
     ! git -C "$PUB_WT" add -- "$OUTPUT_PATH" ||
     ! STAGED="$(git -C "$PUB_WT" diff --cached --name-only --no-renames)" ||
     [ "$STAGED" != "$OUTPUT_PATH" ]; then
    block_and_exit "Could not stage only $OUTPUT_PATH for research publication"
  fi

  COMMIT_ARGS=(-m "docs(research): ${SLUG} (${DEPTH})")
  if [ -n "$RECORDED_FINAL_SHA" ]; then
    COMMIT_ARGS+=(--amend)
  fi
  if ! git -C "$PUB_WT" commit "${COMMIT_ARGS[@]}" ||
     ! FINAL_SHA="$(git -C "$PUB_WT" rev-parse HEAD)" ||
     ! verify_dossier_commit "$FINAL_SHA"; then
    block_and_exit "Could not verify a dossier-only commit above $BASE_SHA"
  fi
  "$WORKFLOW_META" set "gc.research.final_sha=$FINAL_SHA"
  COMMITTED=true
fi

# Verify committed dossier blob in git matches approved SHA-256 before any landing.
COMMITTED_SHA256="$(git -C "$PUB_WT" show "${FINAL_SHA}:${OUTPUT_PATH}" | sha256sum | awk '{print $1}')"
if [ "$COMMITTED_SHA256" != "$APPROVED_SHA256" ]; then
  block_and_exit "Committed dossier blob digest mismatch: $COMMITTED_SHA256 != approved $APPROVED_SHA256"
fi

# 6. Push idempotently when PUSH=true; record failure (never silent pass) while preserving recovery branch.
PUSHED=false
PUBLISH_FAIL_REASON=""
if [ "$PUSH" = "true" ]; then
  if [ "$HAS_ORIGIN" != "true" ]; then
    PUBLISH_FAIL_REASON="Requested push failed: origin remote is unavailable (has_origin=${HAS_ORIGIN:-false})"
  elif ! git -C "$PUB_WT" fetch origin "$BASE_BRANCH"; then
    PUBLISH_FAIL_REASON="Requested push failed: git fetch origin $BASE_BRANCH failed"
  elif git -C "$PUB_WT" merge-base --is-ancestor "$FINAL_SHA" "origin/$BASE_BRANCH"; then
    PUSHED=true
  elif ! git -C "$PUB_WT" merge-base --is-ancestor "origin/$BASE_BRANCH" "$FINAL_SHA"; then
    PUBLISH_FAIL_REASON="Requested push failed: origin/$BASE_BRANCH diverged during research run; refusing non-fast-forward push"
  else
    UNPUSHED="$(git -C "$PUB_WT" rev-list "origin/${BASE_BRANCH}..${FINAL_SHA}")"
    if [ -z "$UNPUSHED" ]; then
      PUSHED=true
    elif [ "$UNPUSHED" = "$FINAL_SHA" ]; then
      if git -C "$PUB_WT" push origin "${FINAL_SHA}:refs/heads/${BASE_BRANCH}"; then
        PUSHED=true
      else
        PUBLISH_FAIL_REASON="Requested push failed: git push origin ${FINAL_SHA}:refs/heads/${BASE_BRANCH} failed"
      fi
    else
      PUBLISH_FAIL_REASON="Requested push failed: refusing to push multiple or unrelated commits on ${BASE_BRANCH}: $UNPUSHED"
    fi
  fi
fi

# 7. Preserve commit on local retention branch (compare-and-swap, never branch -f) when not pushed.
FF_LOCAL=false
RET_REF=""
if [ "$PUSHED" = "false" ]; then
  RET_REF="refs/heads/research/${SLUG}-${ROOT_ID}"
  if git -C "$PUB_WT" show-ref --verify --quiet "$RET_REF"; then
    CUR_REF_SHA="$(git -C "$PUB_WT" rev-parse "$RET_REF")"
    if [ "$CUR_REF_SHA" != "$FINAL_SHA" ]; then
      if [ -n "$PREV_RECORDED_SHA" ] && [ "$CUR_REF_SHA" = "$PREV_RECORDED_SHA" ]; then
        git -C "$PUB_WT" update-ref "$RET_REF" "$FINAL_SHA" "$PREV_RECORDED_SHA"
      else
        block_and_exit "Retention branch $RET_REF already exists at unexpected commit $CUR_REF_SHA; refusing to overwrite"
      fi
    fi
  else
    git -C "$PUB_WT" update-ref "$RET_REF" "$FINAL_SHA" "0000000000000000000000000000000000000000"
  fi
  # In ff_local mode, fast-forward local launcher branch when safe; fail closed otherwise.
  if [ "$PUBLISH_MODE" = "ff_local" ]; then
    CUR_LOCAL_BRANCH="$(git -C "$LAUNCHER_ROOT" symbolic-ref -q --short HEAD 2>/dev/null || true)"
    LAUNCHER_STATUS=""
    if [ "$CUR_LOCAL_BRANCH" != "$BASE_BRANCH" ]; then
      PUBLISH_FAIL_REASON="Requested ff_local failed: launcher is on '${CUR_LOCAL_BRANCH:-detached}', expected '$BASE_BRANCH'"
    elif ! LAUNCHER_STATUS="$(git -C "$LAUNCHER_ROOT" status --porcelain --untracked-files=all 2>&1)" || [ -n "$LAUNCHER_STATUS" ]; then
      PUBLISH_FAIL_REASON="Requested ff_local failed: launcher checkout is dirty or unreadable"
    elif ! git -C "$LAUNCHER_ROOT" merge-base --is-ancestor HEAD "$FINAL_SHA" 2>/dev/null; then
      PUBLISH_FAIL_REASON="Requested ff_local failed: launcher branch '$BASE_BRANCH' diverged from $FINAL_SHA"
    elif git -C "$LAUNCHER_ROOT" merge --ff-only "$FINAL_SHA"; then
      FF_LOCAL=true
    else
      PUBLISH_FAIL_REASON="Requested ff_local failed: git merge --ff-only $FINAL_SHA failed"
    fi
  fi
fi

# 8. Remove clean publish worktree.
if [ -n "$(git -C "$PUB_WT" status --porcelain --untracked-files=all)" ]; then
  block_and_exit "Publish worktree $PUB_WT became dirty before cleanup; preserving checkout"
fi
git -C "$LAUNCHER_ROOT" worktree remove "$PUB_WT"

# 9. Record final metadata and close step with the actual outcome.
META_UPDATES=(
  "gc.research.committed=$COMMITTED"
  "gc.research.pushed=$PUSHED"
  "gc.research.ff_local=$FF_LOCAL"
  "gc.research.publish_mode=$PUBLISH_MODE"
  "gc.research.final_sha=$FINAL_SHA"
  "gc.research.final_output_path=$OUTPUT_PATH"
)
if [ -n "$PUBLISH_FAIL_REASON" ]; then
  META_UPDATES+=("gc.research.publish_error=$PUBLISH_FAIL_REASON")
  "$WORKFLOW_META" set "${META_UPDATES[@]}"
  "$FINISH_WORK" --allow-dirty --outcome fail "${PUBLISH_FAIL_REASON} (recovery branch preserved: ${RET_REF:-none}, commit=$FINAL_SHA)"
else
  "$WORKFLOW_META" set "${META_UPDATES[@]}"
  "$FINISH_WORK" --outcome pass "Published $OUTPUT_PATH at $FINAL_SHA (mode=$PUBLISH_MODE, committed=$COMMITTED, pushed=$PUSHED, ff_local=$FF_LOCAL)"
fi
