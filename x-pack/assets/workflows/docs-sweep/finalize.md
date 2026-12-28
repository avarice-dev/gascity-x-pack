Verify and publish the completed `docs-sweep` branch per `gc.var.publish_mode` (`branch` | `ff_local` | `push`). Do NOT write `final-report.md`. Zero PR creation, zero mail.

Run the deterministic publish helper from the launcher checkout:

```bash
S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
for TRY in 1 2 3; do
  RC=0; "$S/publish-docs-sweep.sh" || RC=$?
  [ "$RC" -eq 75 ] && [ "$TRY" -lt 3 ] || break
  sleep 30
done
if [ "$RC" -eq 0 ]; then
  "$S/finish-work" --outcome pass "Published docs-sweep result"
else
  "$S/finish-work" --allow-dirty --outcome fail "docs-sweep publish failed (see gc.publish.error)"
fi
```

Exit 75 is transient and rerunning is safe: a destination already at the approved SHA is left alone. The helper never force-pushes.

What the helper enforces before any Git landing:
1. Reads `gc.context.{head_sha,base_sha,base_branch,branch,worktree}`, `gc.work_dir` (`LAUNCHER_ROOT`), and `gc.var.publish_mode` (no default for it or for any branch). Fails closed unless the latest docs-sweep approval record is `approved` for `HEAD_SHA` and `HEAD_SHA == HEAD` of `$SWEEP_WT`.
2. Verifies clean `$SWEEP_WT` sharing the launcher repository, valid `HEAD_SHA`, and passing `gc_ops.py diff-guard` over `${BASE_SHA}..${HEAD_SHA}` (`BASE_SHA` is required).
3. Executes `publish_mode` without PRs or force-pushes: `branch` keeps the sweep branch (`gc.publish.outcome=retained`), `ff_local` verifies `$LAUNCHER_ROOT` has no tracked modifications, is on frozen `gc.context.base_branch` and runs `git -C "$LAUNCHER_ROOT" merge --ff-only "$HEAD_SHA"` (`gc.publish.outcome=landed`), `push` verifies `origin` and pushes `${HEAD_SHA}:refs/heads/${BRANCH}` with remote SHA verification (`gc.publish.outcome=landed`).
4. Records `gc.context.head_sha`, `gc.publish.outcome` (`landed` | `retained` | `skipped` | `failed`), and (on failure) `gc.publish.error`. Clean worktree removal runs in post-settlement `teardown`.
