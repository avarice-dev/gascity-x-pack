Integrate all per-bead documentation commits onto a single review branch and worktree.

1. Read `gc.root_bead_id` from your step bead, then read `gc.work_dir` (`LAUNCHER_ROOT` — **never** use `$(pwd)` or `$(pwd -P)`!), `gc.docs_sweep.artifact_root`, `gc.docs_sweep.base_sha`, `gc.docs_sweep.edit_convoy_id`, and `gc.docs_sweep.edit_count` from workflow root via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && "$S/workflow-meta" dump`.
2. Create or reuse branch `docs-sweep/$ROOT_ID` and worktree `SWEEP_WT="$LAUNCHER_ROOT/worktrees/docs-sweep-$ROOT_ID"` from `BASE_SHA` (never modify the launcher checkout directly):
   - If missing: `git -C "$LAUNCHER_ROOT" worktree add -b "$BRANCH" "$SWEEP_WT" "$BASE_SHA"`.
   - If existing (retry): verify same `--git-common-dir`, branch `$BRANCH`, `BASE_SHA` ancestor of `HEAD`, and clean tree.
   - Persist `gc.docs_sweep.branch=$BRANCH`, `gc.docs_sweep.worktree=$SWEEP_WT` on workflow root.
3. If `edit_count` is `0`: write empty notes to `$ARTIFACT_ROOT/combined.diff` and `$ARTIFACT_ROOT/integration-summary.md` and close with pass.
4. Otherwise collect closed edit beads from `gc.docs_sweep.edit_convoy_id` in order (`EDIT-01`, `EDIT-02`, ...), skipping IDs already listed in `gc.docs_sweep.applied_items`:
   - Verify each item worktree is clean and `ITEM_BASE_SHA` is an ancestor of `COMMIT_SHA` (`>= 1` commit).
   - Validate owned-file boundary using `python3` (pure stdlib):
     ```bash
     python3 "$S/checks/validate_docs_sweep.py" --schema docs-sweep.range \
       --work-dir "$ITEM_WORK_DIR" --base-sha "$ITEM_BASE_SHA" \
       --commit-sha "$COMMIT_SHA" --owned-files "<comma-separated owned_files>"
     ```
   - Inside `$SWEEP_WT`, cherry-pick `${ITEM_BASE_SHA}..${COMMIT_SHA}` and append the bead ID to `gc.docs_sweep.applied_items`.
   - After all edit beads apply cleanly, remove each clean temporary item worktree under `$LAUNCHER_ROOT/worktrees/` with non-forced `git -C "$LAUNCHER_ROOT" worktree remove "$ITEM_WORK_DIR"`.
5. Generate `$ARTIFACT_ROOT/combined.diff` (`git -C "$SWEEP_WT" diff "$BASE_SHA..HEAD"`) and `$ARTIFACT_ROOT/integration-summary.md`. Confirm clean `$SWEEP_WT`, and persist `gc.docs_sweep.final_sha="$(git -C "$SWEEP_WT" rev-parse HEAD)"` on workflow root via `"$S/workflow-meta" set`.
6. Close via `"$S/finish-work" --outcome pass "Integrated <N> doc edit commits onto branch $BRANCH"`.
