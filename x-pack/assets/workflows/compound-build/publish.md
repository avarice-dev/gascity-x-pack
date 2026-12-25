Publish the finalized `compound-build` result according to `gc.var.publish_mode` (`branch` | `ff_local` | `push`). Zero PR creation, zero mail.

Run the deterministic publish helper from the launcher checkout:

```bash
S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
if "$S/publish-build.sh"; then
  "$S/finish-work" --outcome pass "Published compound-build result"
else
  "$S/finish-work" --allow-dirty --outcome fail "compound-build publish failed (see gc.build.publish_error)"
fi
```

What the helper enforces before any Git landing:
1. Reads `gc.var.publish_mode`, `gc.var.review_mode`, `gc.build.integration_worktree` (`INT_WT`), `gc.build.integration_branch`, `gc.build.integration_sha` (`INT_SHA`), `gc.build.integration_verified`, `gc.build.integration_verified_sha`, `gc.build.code_review_status`, and `gc.build.code_review_sha`.
2. Rejects `review_mode=report` combined with `ff_local` or `push` (report mode is read-only; keep `branch` / `noop`).
3. Requires `gc.build.integration_verified=true`, `gc.build.integration_verified_sha == INT_SHA`, `gc.build.code_review_status=approved` (for `review_mode=agent`; `reported` allowed only in `report`+`branch`), `gc.build.code_review_sha == INT_SHA`, clean `$INT_WT` at `INT_SHA`, and passing `gc_ops.py diff-guard`.
4. Executes `publish_mode` without force-pushes or PRs: `branch` keeps the integration branch (`noop`/`branch_kept`), `ff_local` verifies clean launcher on default branch and runs `git -C "$LAUNCHER_ROOT" merge --ff-only "$INT_SHA"`, `push` verifies `origin` and pushes `${INT_SHA}:refs/heads/${BRANCH}` with remote SHA verification.
5. Records `gc.build.publish_status`, `gc.build.publish_action`, `gc.build.publish_recorded_at`, `gc.build.publish_artifact_path`, `gc.build.publish_reason`, `gc.build.publish_remote_status`, `gc.build.published_sha`, and (on failure) `gc.build.publish_error`.
