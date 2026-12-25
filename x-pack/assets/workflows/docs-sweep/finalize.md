Verify the completed `docs-sweep` branch, run `diff-guard`, and publish per `gc.var.publish_mode` (`branch` | `ff_local` | `push`). Do NOT write `final-report.md`. Zero PR creation, zero mail.

1. Read `gc.docs_sweep.{base_sha,branch,worktree,edit_count}`, `gc.work_dir` (`LAUNCHER_ROOT`), and `gc.var.publish_mode` (default `ff_local`) from workflow root via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && "$S/workflow-meta" dump`.
2. Inside `$SWEEP_WT`:
   - Confirm `git status --porcelain` is clean.
   - Confirm every commit in `git log --oneline "$BASE_SHA..HEAD"` touched at most 1–2 doc files.
   - Run `diff-guard`: `python3 "$S/gc_ops.py" diff-guard --repo "$SWEEP_WT" --base-sha "$BASE_SHA"`. Fail closed (`gc.failure_class=hard`) on any unapproved `REQUIREMENTS.md` mutation.
   - Capture `FINAL_SHA="$(git -C "$SWEEP_WT" rev-parse HEAD)"` and record `gc.docs_sweep.final_sha=$FINAL_SHA`.
3. Execute `publish_mode` (no PRs):
   - **`branch`:** Leave `$BRANCH` ready locally; record `gc.docs_sweep.publish_action=branch_kept`, `gc.docs_sweep.pushed=false`.
   - **`ff_local`:** Verify `$LAUNCHER_ROOT` is clean and fast-forward merge: `git -C "$LAUNCHER_ROOT" merge --ff-only "$FINAL_SHA"`. Fail closed if dirty or diverged; record `gc.docs_sweep.publish_action=ff_local`, `gc.docs_sweep.pushed=false`.
   - **`push`:** Push explicitly: `git -C "$SWEEP_WT" push -u origin "${FINAL_SHA}:refs/heads/${BRANCH}"`. Record `gc.docs_sweep.publish_action=push`, `gc.docs_sweep.pushed=true`.
4. Close via `"$S/finish-work" --outcome pass "Verified $BRANCH at $FINAL_SHA (publish_mode=$PUBLISH_MODE)"`. (Clean worktree removal runs in post-settlement `teardown`.)
