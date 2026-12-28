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
  "$S/finish-work" --allow-dirty --outcome fail "compound-build publish failed (see gc.publish.error)"
fi
```

Exit 75 is transient and rerunning is safe: a destination already at the approved SHA is left alone. The helper never force-pushes.

What the helper enforces before any Git landing:
1. Reads `gc.var.publish_mode`, `gc.var.review_mode`, `gc.context.worktree` (`INT_WT`), `gc.context.branch`, `gc.context.head_sha` (`INT_SHA`), `gc.context.base_branch`, `gc.context.base_sha`, and this workflow's approval record (`evidence/review/{implementation,report}/latest-approval.json`).
2. Rejects `review_mode=report` combined with `ff_local` or `push` (report mode is read-only; keep `branch` / `noop`).
3. Requires a valid approval record covering `INT_SHA` (`verdict=approved` for `review_mode=agent`, which already enforces passing integration verification and zero open blockers; `report` mode keeps a branch only), a clean `$INT_WT` and integration branch at `INT_SHA`, and passing `gc_ops.py diff-guard` on `base_sha..INT_SHA`. A missing `publish_mode` or `gc.context.base_branch` (for `ff_local`) fails.
4. Executes `publish_mode` without force-pushes or PRs: `branch` keeps the integration branch (`retained`), `ff_local` verifies a launcher with no tracked modifications, on the default branch, and runs `git -C "$LAUNCHER_ROOT" merge --ff-only "$INT_SHA"`, `push` verifies `origin` and pushes `${INT_SHA}:refs/heads/${BRANCH}` with remote SHA verification.
5. Writes `<artifact_root>/publish-result.md` (`gc.build.publish-result.v1` frontmatter) and records `gc.publish.outcome` (`landed`|`retained`|`failed`), `gc.context.head_sha`, and `gc.publish.error` (cleared on success).
