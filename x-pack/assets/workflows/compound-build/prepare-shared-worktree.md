Prepare the shared worktree for `drain_policy=same-session` before the drain step starts. Infrastructure setup only — do not edit source files.

1. Read root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump`:
   - `ROOT_ID="$("${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" root-id)"`
   - `LAUNCHER_ROOT` (`gc.work_dir` — fail closed if missing or not a git checkout; never use `$(pwd)`)
   - `BASE_SHA` (`gc.build.base_sha` — fail closed if missing)
2. Create or reuse branch `compound-build/$ROOT_ID` at `WORKTREE="$(git -C "$LAUNCHER_ROOT" rev-parse --path-format=absolute --git-common-dir)/gc-worktrees/compound-build-$ROOT_ID"`:
   - If missing: `git -C "$LAUNCHER_ROOT" worktree add -b "compound-build/$ROOT_ID" "$WORKTREE" "$BASE_SHA"`.
   - If existing (retry): verify same `--git-common-dir`, checked-out branch `compound-build/$ROOT_ID`, clean tree, and `BASE_SHA` is an ancestor of `HEAD`. Fail closed otherwise.
3. Dual-write both `work_dir` and `gc.work_dir` identically on the workflow root bead (and record `gc.build.shared_worktree` + `gc.build.shared_branch`):
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   "$S/workflow-meta" set \
     "gc.build.shared_worktree=$WORKTREE" \
     "gc.build.shared_branch=compound-build/$ROOT_ID" \
     "work_dir=$LAUNCHER_ROOT" \
     "gc.work_dir=$LAUNCHER_ROOT"
   ```
4. Close this step via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Prepared shared worktree $WORKTREE at $BASE_SHA"`.
