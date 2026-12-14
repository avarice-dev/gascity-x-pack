Integrate all per-bead documentation commits onto a single review branch and worktree.

1. Read `gc.root_bead_id` from your step bead, then read `gc.docs_sweep.artifact_root`, `gc.docs_sweep.base_sha`, `gc.docs_sweep.edit_convoy_id`, and `gc.docs_sweep.edit_count` from the workflow root bead.
2. Create or reuse an integration branch and dedicated worktree from `BASE_SHA` (do NOT modify the launcher checkout directly):
   - `BRANCH="docs-sweep/$("${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" root-id)"`
   - `SWEEP_WT="$(pwd -P)/worktrees/docs-sweep-$("${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" root-id)"`
   - If `$SWEEP_WT` does not exist:
     `git worktree add -b "$BRANCH" "$SWEEP_WT" "$BASE_SHA"`
   - If `$SWEEP_WT` already exists (retry): verify its `git -C "$SWEEP_WT" rev-parse --path-format=absolute --git-common-dir` matches the launcher's `--git-common-dir`, its branch is `$BRANCH`, `BASE_SHA` is an ancestor of `HEAD`, and `git -C "$SWEEP_WT" status --porcelain --untracked-files=all` is clean. Fail closed otherwise.
   - Record both on the workflow root bead:
     ```bash
     "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set \
       "gc.docs_sweep.branch=$BRANCH" \
       "gc.docs_sweep.worktree=$SWEEP_WT"
     ```
3. If `edit_count` is `0`:
   - Write an empty note to `"$ARTIFACT_ROOT/combined.diff"` and `"$ARTIFACT_ROOT/integration-summary.md"` noting 0 edits were planned.
   - Close this step:
     ```bash
     "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "No edit beads to integrate on branch $BRANCH"
     ```
4. Otherwise, collect all closed edit beads from `gc.docs_sweep.edit_convoy_id` in order (`EDIT-01`, `EDIT-02`, ...):
   - First check `gc.docs_sweep.applied_items` on the workflow root: if an edit bead's ID is already recorded as applied (retry after partial progress), skip inspecting or cherry-picking its worktree.
   - For each remaining edit bead, read its `commit_sha`, `base_sha` (defaulting to workflow root `BASE_SHA`), `work_dir`, and `owned_files` metadata.
   - Verify the item worktree is clean (`git -C "$ITEM_WORK_DIR" status --porcelain --untracked-files=all` is empty) and that `ITEM_BASE_SHA` is an ancestor of `COMMIT_SHA` with at least one commit (`[ "$(git -C "$ITEM_WORK_DIR" rev-list --count "${ITEM_BASE_SHA}..${COMMIT_SHA}")" -ge 1 ]`). Fail closed if dirty or invalid.
   - Before cherry-picking, check that **every** commit in the range touches only that bead's `owned_files` (both sides of renames), and fail closed otherwise:
     `uv run --no-project --script "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/checks/validate_docs_sweep.py" --schema docs-sweep.range --work-dir "$ITEM_WORK_DIR" --base-sha "$ITEM_BASE_SHA" --commit-sha "$COMMIT_SHA" --owned-files "<comma-separated owned_files>"`
   - Inside `$SWEEP_WT`, cherry-pick the **full commit range** (`git cherry-pick "${ITEM_BASE_SHA}..${COMMIT_SHA}"`) so multi-commit repairs never lose earlier edits, then append the edit bead ID to `gc.docs_sweep.applied_items` on the workflow root.
   - Because edit beads have disjoint `owned_files`, cherry-picks should apply cleanly. If an unexpected conflict occurs, resolve it carefully preserving both edits or fail closed with a clear diagnostic.
   - **Only after all edit beads have been cherry-picked cleanly** (never mid-loop, so retries stay intact), for each temporary item worktree that still exists on disk, verify it is owned by this repo under `$(pwd -P)/worktrees/` and is completely clean (`git -C "$ITEM_WORK_DIR" status --porcelain --untracked-files=all` empty), then remove it with ordinary (non-forced) `git worktree remove "$ITEM_WORK_DIR"` (never `--force`) so only `$SWEEP_WT` remains.
5. Generate combined diff and summary inside `$SWEEP_WT`:
   - `git diff "$BASE_SHA..HEAD" > "$ARTIFACT_ROOT/combined.diff"`
   - Write `"$ARTIFACT_ROOT/integration-summary.md"` listing the branch, worktree path, cherry-picked commits (1–2 files each), and touched files.
6. Verify `$SWEEP_WT` has a clean working tree (`git status --porcelain` is empty).
7. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Integrated <N> doc edit commits onto branch $BRANCH"
   ```
