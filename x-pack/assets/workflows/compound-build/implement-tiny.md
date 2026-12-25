Implement the scoped `tier=tiny` change directly inside an isolated worktree, verify with combined quality/hygiene guards, and record integration metadata on the workflow root.

1. Read workflow root metadata via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && "$S/workflow-meta" dump`:
   - `ROOT_ID="$("$S/workflow-meta" root-id)"`
   - `LAUNCHER_ROOT` (`gc.work_dir` — fail closed if missing or not a git checkout; **never** use `$(pwd)`!)
   - `ARTIFACT_ROOT`, `BASE_SHA` (`gc.build.base_sha`), `gc.build.user_request_path`.
2. Create or reuse isolated worktree and branch (never edit the launcher checkout directly):
   - `BRANCH="compound-build/$ROOT_ID"`
   - `INT_WT="$LAUNCHER_ROOT/worktrees/compound-build-$ROOT_ID"`
   - If `$INT_WT` does not exist, create it at `$BASE_SHA` on `$BRANCH`:
     `git -C "$LAUNCHER_ROOT" worktree add -B "$BRANCH" "$INT_WT" "$BASE_SHA"`
3. Implement the requested change cleanly inside `$INT_WT` following `ce-work` and repository conventions. Keep changes minimal and strictly scoped to `gc.build.user_request_path`. Never edit `REQUIREMENTS.md` to clear a finding. Keep `REQ-*`, `TASK-*`, `plans/`, bead, and workflow IDs strictly inside `{artifact_root}/`.
4. Commit cleanly in `$INT_WT`, then run combined verification and hygiene guards:
   ```bash
   "$S/checks/verify-project.sh" --mode integration --repo "$INT_WT" --artifact-root "$ARTIFACT_ROOT" &&
   "$S/checks/worktree-commit-hygiene.sh" --repo "$INT_WT" --base-sha "$BASE_SHA" --checkpoint --artifact-root "$ARTIFACT_ROOT" &&
   "$S/checks/repo-guard-check.sh" --mode gate --bundle integration --repo "$INT_WT" --base-sha "$BASE_SHA" --artifact-root "$ARTIFACT_ROOT"
   ```
5. Capture immutable SHA and evidence:
   - `INTEGRATION_SHA="$(git -C "$INT_WT" rev-parse HEAD)"`
   - `git -C "$INT_WT" diff "$BASE_SHA..$INTEGRATION_SHA" > "$ARTIFACT_ROOT/integration.diff"`
   - Write `"$ARTIFACT_ROOT/integration-verification.md"` (SHAs, branch, worktree, gates executed, pass/fail output, any `UNCOVERED` categories).
6. Persist metadata on workflow root:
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
7. Close via `"$S/finish-work" --outcome pass "Implemented tier=tiny change on $BRANCH at $INTEGRATION_SHA with combined gates passing"`.

Note: `[steps.check]` runs `.gc-scripts/checks/transition.sh` (`transition.sh --action integrate`, `max_attempts = 2`) with pre-checks `worktree-commit-hygiene.sh`, `verify-project.sh`, and `repo-guard-check.sh` (`gc.guard.mode = "gate"`, bundle `integration`).
