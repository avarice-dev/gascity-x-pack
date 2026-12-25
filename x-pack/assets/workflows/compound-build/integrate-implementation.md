Assemble all implementation commits in dependency order into a dedicated integration worktree and run combined language-agnostic verification + hygiene/REQUIREMENTS guards. Never modify the launcher checkout directly.

1. Read workflow root metadata via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && "$S/workflow-meta" dump`:
   - `ROOT_ID="$("$S/workflow-meta" root-id)"`
   - `LAUNCHER_ROOT` (`gc.work_dir` — fail closed if missing or not a git checkout; **never** use `$(pwd)`!)
   - `ARTIFACT_ROOT`, `BASE_SHA` (`gc.build.base_sha`), `gc.var.drain_policy`, `gc.build.implementation_convoy_id`.
2. Collect passing, closed source anchors in drain manifest order. Require each anchor's `work_dir` (matching `gc.work_dir` when set), `gc.implementation.base_sha`, and `gc.implementation.head_sha`. Verify clean worktrees and ancestry.
3. Assemble or verify the integration branch (`BRANCH="compound-build/$ROOT_ID"`):
   - **Separate:** `INT_WT="$(git -C "$LAUNCHER_ROOT" rev-parse --path-format=absolute --git-common-dir)/gc-worktrees/compound-build-$ROOT_ID"`. Create at `BASE_SHA` if missing and cherry-pick each non-empty `<item-base>..<item-head>` range in drain order. On retry, verify repo, branch, and already-applied commits before continuing.
   - **Same-session:** Use `gc.build.shared_worktree` as `INT_WT` and `gc.build.shared_branch` as `BRANCH`; verify ordered contiguous commit ranges ending at `HEAD`.
4. Confirm `$INT_WT` is clean and run focused integration checks only as needed to diagnose regressions — do **not** duplicate the full verification/hygiene suite here (`[steps.check]` runs `worktree-commit-hygiene.sh`, `verify-project.sh --mode integration`, and `repo-guard-check.sh --mode gate --bundle integration` on the committed SHA).
   - If a regression fails, fix it in `$INT_WT`, commit cleanly, and re-check. If unfixable, close with `"$S/finish-work" --outcome fail "<reason>"`.
   - On a Rank-1 `REQUIREMENTS.md` conflict, STOP — never edit `REQUIREMENTS.md`; close with `--outcome fail --meta gc.failure_class=hard`.
5. Capture immutable SHA and evidence:
   - `INTEGRATION_SHA="$(git -C "$INT_WT" rev-parse HEAD)"`
   - `git -C "$INT_WT" diff "$BASE_SHA..$INTEGRATION_SHA" > "$ARTIFACT_ROOT/integration.diff"`
   - Write `"$ARTIFACT_ROOT/integration-verification.md"` (SHAs, branch, worktree, integrated units, focused checks executed, any `UNCOVERED` categories; note `transition.sh --action integrate` owns full integration verification).
6. Persist metadata on workflow root (dual-writing `work_dir` = `gc.work_dir` = `$LAUNCHER_ROOT`; clear `integration_verified` so `transition.sh --action integrate` stamps both keys only after checks pass):
   ```bash
   "$S/workflow-meta" set \
     "work_dir=$LAUNCHER_ROOT" \
     "gc.work_dir=$LAUNCHER_ROOT" \
     "gc.build.base_sha=$BASE_SHA" \
     "gc.build.integration_branch=$BRANCH" \
     "gc.build.integration_worktree=$INT_WT" \
     "gc.build.integration_sha=$INTEGRATION_SHA" \
     "gc.build.integration_verified=false" \
     "gc.build.integration_verified_sha=" \
     "gc.build.integration_verification_path=$ARTIFACT_ROOT/integration-verification.md"
   ```
7. Close via `"$S/finish-work" --outcome pass "Integrated onto $BRANCH at $INTEGRATION_SHA; awaiting transition.sh integration checks"`.

Note: `[steps.check]` runs `.gc-scripts/checks/transition.sh` (`transition.sh --action integrate`, `max_attempts = 2`) with pre-checks `worktree-commit-hygiene.sh`, `verify-project.sh`, and `repo-guard-check.sh` (`gc.guard.mode = "gate"`, bundle `integration`) to hard-halt on any unapproved `REQUIREMENTS.md` mutation or hygiene/verification failure.
