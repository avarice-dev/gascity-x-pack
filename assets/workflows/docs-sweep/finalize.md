Verify the completed `docs-sweep` branch and optionally push it to `origin`.

Do NOT write a `final-report.md` file.

1. Read `gc.root_bead_id` from your step bead, then read `gc.docs_sweep.base_sha`, `gc.docs_sweep.branch`, `gc.docs_sweep.worktree`, and `gc.docs_sweep.edit_count` from the workflow root bead.
2. Inside `$SWEEP_WT` (`gc.docs_sweep.worktree`):
   - Verify `git status --porcelain` is clean (fail if uncommitted changes remain).
   - Verify every edit commit in `git log --oneline "$BASE_SHA..HEAD"` touched at most 1–2 doc files.
   - Record `FINAL_SHA=$(git rev-parse HEAD)` on the workflow root bead (`gc.docs_sweep.final_sha=$FINAL_SHA`).
3. Handle `push={{push}}`:
   - If `{{push}}` is `true` and `$FINAL_SHA` differs from `$BASE_SHA`:
     - Push the verified commit explicitly: `git push -u origin "${FINAL_SHA}:refs/heads/${BRANCH}"`.
     - Record `gc.docs_sweep.pushed=true` on the workflow root bead.
   - Otherwise (when `{{push}}` is `false` or there were 0 commits):
     - Do NOT push or merge. Keep the local branch `$BRANCH` ready for local review.
     - Record `gc.docs_sweep.pushed=false` on the workflow root bead.
4. Clean up the temporary sweep worktree (after pushing/verifying; this removes only the checkout directory and leaves `$BRANCH` intact locally and on `origin`):
   - `cd` out of `$SWEEP_WT` back to the main repository checkout (`REPO_ROOT="$(dirname "$(git -C "$SWEEP_WT" rev-parse --path-format=absolute --git-common-dir)")"`).
   - Remove the worktree: `git -C "$REPO_ROOT" worktree remove "$SWEEP_WT"`.
5. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Verified branch $BRANCH at $FINAL_SHA (pushed=<true|false>) and removed worktree $SWEEP_WT"
   ```
