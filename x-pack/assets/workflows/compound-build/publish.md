Publish the finalized `compound-build` result according to `gc.var.publish_mode` (`branch` | `ff_local` | `push`). Zero PR creation, zero mail.

Run the deterministic publish helper from the launcher checkout:

```bash
S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
for TRY in 1 2 3; do
  RC=0; "$S/publish-build.sh" || RC=$?
  [ "$RC" -eq 75 ] && [ "$TRY" -lt 3 ] || break
  sleep 30
done
if [ "$RC" -eq 0 ]; then
  "$S/finish-work" --outcome pass "Published compound-build result"
else
  "$S/finish-work" --allow-dirty --outcome fail "compound-build publish failed (see gc.build.publish_error)"
fi
```

Exit 75 is transient and rerunning is safe: a destination already at the approved SHA is left alone. The helper never force-pushes.

What the helper enforces before any Git landing:
1. Reads `gc.var.publish_mode`, `gc.var.review_mode`, `gc.build.integration_worktree` (`INT_WT`), `gc.build.integration_branch`, `gc.build.integration_sha` (`INT_SHA`), `gc.build.integration_verified`, `gc.build.integration_verified_sha`, `gc.build.code_review_status`, `gc.build.code_review_sha`, and this workflow's approval record (`evidence/review/{implementation,report}/latest-approval.json`).
2. Rejects `review_mode=report` combined with `ff_local` or `push` (report mode is read-only; keep `branch` / `noop`).
3. Requires `gc.build.integration_verified=true`, `gc.build.integration_verified_sha == INT_SHA`, `gc.build.code_review_status=approved` (for `review_mode=agent`; `reported` allowed only in `report`+`branch`), `gc.build.code_review_sha == INT_SHA`, an approval record and a clean `$INT_WT` and integration branch at `INT_SHA`, and passing `gc_ops.py diff-guard` on `base_sha..INT_SHA`. A missing `publish_mode` or target branch fails.
4. Executes `publish_mode` without force-pushes or PRs: `branch` keeps the integration branch (`noop`/`branch_kept`), `ff_local` verifies a launcher with no tracked modifications, on the default branch, and runs `git -C "$LAUNCHER_ROOT" merge --ff-only "$INT_SHA"`, `push` verifies `origin` and pushes `${INT_SHA}:refs/heads/${BRANCH}` with remote SHA verification.
5. Records `gc.build.publish_status`, `gc.build.publish_action`, `gc.build.publish_recorded_at`, `gc.build.publish_artifact_path`, `gc.build.publish_reason`, `gc.build.publish_remote_status`, `gc.build.published_sha`, and (on failure) `gc.build.publish_error`.
