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
  "$S/finish-work" --allow-dirty --outcome fail "docs-sweep publish failed (see gc.docs_sweep.publish_error)"
fi
```

Exit 75 is transient and rerunning is safe: a destination already at the approved SHA is left alone. The helper never force-pushes.

What the helper enforces before any Git landing:
1. Reads `gc.docs_sweep.{review_verdict,reviewed_sha,final_sha,head_sha,base_sha,base_branch,branch,worktree}`, `gc.work_dir` (`LAUNCHER_ROOT`), and `gc.var.publish_mode` (no default for it or for any branch). Fails closed unless the latest docs-sweep approval record is `approved` for `FINAL_SHA`, `gc.docs_sweep.review_verdict == "pass"`, explicit `final_sha` (or `head_sha`) is set, and `gc.docs_sweep.reviewed_sha == FINAL_SHA == HEAD` of `$SWEEP_WT`.
2. Verifies clean `$SWEEP_WT` sharing the launcher repository, valid `FINAL_SHA`, and passing `gc_ops.py diff-guard` over `${BASE_SHA}..${FINAL_SHA}` (`BASE_SHA` is required).
3. Executes `publish_mode` without PRs or force-pushes: `branch` keeps the sweep branch (`publish_action=branch_kept`, `pushed=false`), `ff_local` verifies `$LAUNCHER_ROOT` has no tracked modifications, is on frozen `gc.docs_sweep.base_branch` and runs `git -C "$LAUNCHER_ROOT" merge --ff-only "$FINAL_SHA"`, `push` verifies `origin` and pushes `${FINAL_SHA}:refs/heads/${BRANCH}` with remote SHA verification (`publish_action=push`, `pushed=true`).
4. Records `gc.docs_sweep.final_sha`, `gc.docs_sweep.publish_status`, `gc.docs_sweep.publish_action`, `gc.docs_sweep.published_sha`, `gc.docs_sweep.pushed`, and (on failure) `gc.docs_sweep.publish_error`. Clean worktree removal runs in post-settlement `teardown`.
