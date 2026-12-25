Assemble all implementation commits in dependency order into a dedicated integration worktree and run combined language-agnostic verification + hygiene/REQUIREMENTS guards. Never modify the launcher checkout directly.

1. Read workflow root metadata via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && "$S/workflow-meta" dump`:
   - `ROOT_ID="$("$S/workflow-meta" root-id)"`
   - `LAUNCHER_ROOT` (`gc.work_dir` — fail closed if missing or not a git checkout; **never** use `$(pwd)`!)
   - `ARTIFACT_ROOT`, `BASE_SHA` (`gc.build.base_sha`), `gc.var.drain_policy`, `gc.build.implementation_convoy_id`.
2. Collect passing, closed source anchors in drain manifest order. Require each anchor's `work_dir` (matching `gc.work_dir` when set), `gc.implementation.base_sha`, and `gc.implementation.head_sha`. Verify clean worktrees and ancestry.
3. Assemble or verify the integration branch (`BRANCH="compound-build/$ROOT_ID"`):
   - **Separate:** `INT_WT="$LAUNCHER_ROOT/worktrees/compound-build-$ROOT_ID"`. Create at `BASE_SHA` if missing and cherry-pick each non-empty `<item-base>..<item-head>` range in drain order. On retry, verify repo, branch, and already-applied commits before continuing.
   - **Same-session:** Use `gc.build.shared_worktree` as `INT_WT` and `gc.build.shared_branch` as `BRANCH`; verify ordered contiguous commit ranges ending at `HEAD`.
4. Run combined verification and hygiene guards inside `$INT_WT` (**never** skip quality gates by language; record `UNCOVERED` gaps explicitly):
   ```bash
   "$S/checks/verify-project.sh" --mode integration --repo "$INT_WT" --artifact-root "$ARTIFACT_ROOT" &&
   "$S/checks/worktree-commit-hygiene.sh" --repo "$INT_WT" --base-sha "$BASE_SHA" --checkpoint --artifact-root "$ARTIFACT_ROOT" &&
   "$S/checks/repo-guard-check.sh" --mode gate --bundle integration --repo "$INT_WT" --base-sha "$BASE_SHA" --artifact-root "$ARTIFACT_ROOT"
   ```
   - If verification fails, fix integration regressions in `$INT_WT`, commit cleanly, and re-run. If unfixable, close with `"$S/finish-work" --outcome fail "<reason>"`.
   - If `repo-guard-check.sh` detects an unapproved `REQUIREMENTS.md` mutation, STOP — never edit `REQUIREMENTS.md`; close with `--outcome fail --meta gc.failure_class=hard`.
5. Capture immutable SHA and evidence:
   - `INTEGRATION_SHA="$(git -C "$INT_WT" rev-parse HEAD)"`
   - `git -C "$INT_WT" diff "$BASE_SHA..$INTEGRATION_SHA" > "$ARTIFACT_ROOT/integration.diff"`
   - Write `"$ARTIFACT_ROOT/integration-verification.md"` (SHAs, branch, worktree, gates executed, pass/fail output, any `UNCOVERED` categories).
6. Persist metadata on workflow root (dual-writing `work_dir` = `gc.work_dir` = `$LAUNCHER_ROOT`):
   ```bash
   "$S/workflow-meta" set \
     "work_dir=$LAUNCHER_ROOT" \
     "gc.work_dir=$LAUNCHER_ROOT" \
     "gc.build.base_sha=$BASE_SHA" \
     "gc.build.integration_branch=$BRANCH" \
     "gc.build.integration_worktree=$INT_WT" \
     "gc.build.integration_sha=$INTEGRATION_SHA" \
     "gc.build.integration_verified=true" \
     "gc.build.integration_verified_sha=$INTEGRATION_SHA" \
     "gc.build.integration_verification_path=$ARTIFACT_ROOT/integration-verification.md"
   ```
7. Close via `"$S/finish-work" --outcome pass "Integrated onto $BRANCH at $INTEGRATION_SHA with combined gates passing"`.

Note: `[steps.check]` runs `.gc-scripts/checks/transition.sh` (`transition.sh --action integrate`, `max_attempts = 2`) with pre-checks `worktree-commit-hygiene.sh`, `verify-project.sh`, and `repo-guard-check.sh` (`gc.guard.mode = "gate"`, bundle `integration`) to hard-halt on any unapproved `REQUIREMENTS.md` mutation or hygiene/verification failure.
