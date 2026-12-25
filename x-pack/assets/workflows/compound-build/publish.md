Publish the finalized `compound-build` result according to `gc.var.publish_mode` (`branch` | `ff_local` | `push`). Zero PR creation, zero mail.

1. Read workflow root metadata via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && "$S/workflow-meta" dump`:
   - `PUBLISH_MODE` (`gc.var.publish_mode`, default `ff_local`)
   - `REVIEW_MODE` (`gc.var.review_mode`, default `agent`)
   - `INT_WT` (`gc.build.integration_worktree`), `BRANCH` (`gc.build.integration_branch`), `INT_SHA` (`gc.build.integration_sha`), `LAUNCHER_ROOT` (`gc.work_dir`).
2. Reject `review_mode=report` combined with `ff_local` or `push` (report mode is read-only; keep `branch` / `noop`).
3. Verify `gc.build.integration_verified=true`, `gc.build.integration_verified_sha == INT_SHA == $(git -C "$INT_WT" rev-parse HEAD)`, and clean `$INT_WT`. For `review_mode=agent`, also require `gc.build.code_review_status=approved` and `gc.build.code_review_sha == INT_SHA`. Fail closed otherwise.
4. Execute `publish_mode` strictly from `$INT_WT` / `$BRANCH`:
   - **`branch`:** Leave `$BRANCH` ready locally; record `publish_status=noop`, `publish_action=branch_kept`.
   - **`ff_local`:** Verify `$LAUNCHER_ROOT` is clean on its target branch and fast-forward merge: `git -C "$LAUNCHER_ROOT" merge --ff-only "$INT_SHA"`. Fail closed if diverged or dirty; record `publish_status=published`, `publish_action=ff_local`.
   - **`push`:** Push verified SHA explicitly: `git -C "$INT_WT" push -u origin "${INT_SHA}:refs/heads/${BRANCH}"`. Record `publish_status=published`, `publish_action=push` (plus `gc.build.publish_remote_status`).
5. Write publish result artifact under `$ARTIFACT_ROOT/publish-result.md` and record on workflow root:
   - `gc.build.publish_status`, `gc.build.publish_action`, `gc.build.publish_recorded_at`, `gc.build.publish_artifact_path`, `gc.build.publish_reason`.
6. Close via `"$S/finish-work" --outcome pass "Publish complete (publish_mode=$PUBLISH_MODE)"`.
