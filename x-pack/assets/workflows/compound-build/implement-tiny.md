Implement the scoped `tier=tiny` change directly inside an isolated worktree, verify with combined quality/hygiene guards, and record integration metadata on the workflow root.

1. Read workflow root metadata via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && "$S/workflow-meta" dump`:
   - `ROOT_ID="$("$S/workflow-meta" root-id)"`
   - `LAUNCHER_ROOT` (`gc.work_dir` — fail closed if missing or not a git checkout; **never** use `$(pwd)`!)
   - `ARTIFACT_ROOT` (`gc.context.artifact_root`), `BASE_SHA` (`gc.context.base_sha`), `<artifact_root>/user-request.md`.
2. Create or reuse isolated worktree and branch (never edit the launcher checkout directly):
   - `BRANCH="compound-build/$ROOT_ID"`
   - `INT_WT="$(git -C "$LAUNCHER_ROOT" rev-parse --path-format=absolute --git-common-dir)/gc-worktrees/compound-build-$ROOT_ID"`
   - If `$INT_WT` does not exist, create it at `$BASE_SHA` on `$BRANCH`:
     `git -C "$LAUNCHER_ROOT" worktree add -B "$BRANCH" "$INT_WT" "$BASE_SHA"`
3. Implement the requested change cleanly inside `$INT_WT` following `ce-work` and repository conventions. Keep changes minimal and strictly scoped to `<artifact_root>/user-request.md`. Never edit `REQUIREMENTS.md` to clear a finding. Keep `REQ-*`, `TASK-*`, `plans/`, bead, and workflow IDs strictly inside `{artifact_root}/`.
4. Run focused checks on your edited change and commit cleanly inside `$INT_WT` (do **not** duplicate the full verification/hygiene suite here — `[steps.check]` runs `worktree-commit-hygiene.sh`, `verify-project.sh --mode integration`, and `repo-guard-check.sh --mode gate --bundle integration` on the committed SHA).
5. Capture immutable SHA and evidence:
   - `INTEGRATION_SHA="$(git -C "$INT_WT" rev-parse HEAD)"`
   - `git -C "$INT_WT" diff "$BASE_SHA..$INTEGRATION_SHA" > "$ARTIFACT_ROOT/integration.diff"`
   - Write `"$ARTIFACT_ROOT/integration-verification.md"` (SHAs, branch, worktree, focused checks executed, any `UNCOVERED` categories; note `transition.sh --action integrate` owns full integration verification).
6. Persist metadata on workflow root:
   ```bash
   "$S/workflow-meta" set \
     "work_dir=$LAUNCHER_ROOT" \
     "gc.work_dir=$LAUNCHER_ROOT" \
     "gc.context.base_sha=$BASE_SHA" \
     "gc.context.branch=$BRANCH" \
     "gc.context.worktree=$INT_WT" \
     "gc.context.head_sha=$INTEGRATION_SHA"
   ```
7. Close via `"$S/finish-work" --outcome pass "Implemented tier=tiny change on $BRANCH at $INTEGRATION_SHA; awaiting transition.sh integration checks"`.

Note: `[steps.check]` runs `.gc-scripts/checks/transition.sh` (`transition.sh --action integrate`, `max_attempts = 2`) with pre-checks `worktree-commit-hygiene.sh`, `verify-project.sh`, and `repo-guard-check.sh` (`gc.guard.mode = "gate"`, bundle `integration`).
