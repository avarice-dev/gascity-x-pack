Create a minimal failing reproducer for the bug report and confirm it fails **Red** (a genuine failure: not exit 0, 2-5, 124-127, or a signal).

1. Read workflow root metadata safely (**never** interpolate raw launch vars into shell commands; **never** use `$(pwd)` for durable paths):
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   ROOT_ID="$("$S/workflow-meta" root-id)" &&
   ROOT_DUMP="$("$S/workflow-meta" dump)" &&
   LAUNCHER_ROOT="$(git -C "${GC_RIG_ROOT:-${GC_DIR:-.}}" rev-parse --show-toplevel)"
   ```
   Read from `$ROOT_DUMP` via `jq`:
   - `BUG_REPORT`: `gc.var.bug_report`
   - `REPRO_CMD`: `gc.var.repro_cmd` (optional)
   - `BASE_REF`: `gc.var.base_ref` (optional)
   - `RAW_ART`: `gc.var.artifact_root` (optional)
2. Keep `work_dir=$LAUNCHER_ROOT` and `gc.work_dir=$LAUNCHER_ROOT` (NEVER overwrite `work_dir` or `gc.work_dir` with `$WORKTREE`). Freeze `BASE_SHA` / `BASE_BRANCH` only on the first attempt (guard with existing `gc.context.base_sha`):
   ```bash
   EXISTING_BASE_SHA="$(printf '%s' "$ROOT_DUMP" | jq -r '.["gc.context.base_sha"] // ""')"
   if [ -n "$EXISTING_BASE_SHA" ]; then
     BASE_SHA="$EXISTING_BASE_SHA"
     BASE_BRANCH="$(printf '%s' "$ROOT_DUMP" | jq -r '.["gc.context.base_branch"] // ""')"
   else
     RESOLVED="$(cd "$LAUNCHER_ROOT" && "$S/resolve-base" "$BASE_REF")"
     BASE_NAME="${RESOLVED% *}"
     BASE_SHA="${RESOLVED##* }"
     CAND="${BASE_NAME#refs/heads/}"
     BASE_BRANCH=""
     if [ -n "$CAND" ] && git -C "$LAUNCHER_ROOT" show-ref --verify --quiet "refs/heads/$CAND"; then
       BASE_BRANCH="$CAND"
     fi
   fi
   ```
3. Create or reuse a dedicated worktree `WORKTREE="$(git -C "$LAUNCHER_ROOT" rev-parse --path-format=absolute --git-common-dir)/gc-worktrees/bugfix-$ROOT_ID"` on branch `BRANCH="bugfix/$ROOT_ID"` from frozen `$BASE_SHA`.
4. Resolve `ARTIFACT_ROOT`: `RAW_ART` (anchored to `$LAUNCHER_ROOT` if relative) else `$LAUNCHER_ROOT/plans/bugfix-$ROOT_ID`. Ensure `mkdir -p "$ARTIFACT_ROOT"` and `git check-ignore -q "$ARTIFACT_ROOT"` (or note if external).
5. **Discover repo quality gates** via:
   `python3 "$S/gc_ops.py" discover-gates --repo "$WORKTREE"`
   Use the target repo's own test runner (`uv run` for Python repos, or whatever `discover-gates` finds for C/C++/Zig/Rust/Go/JS/etc.). Never skip verification by language; note any `UNCOVERED` category explicitly.
6. Author (or reuse) a minimal, deterministic reproducer file `$REPRO_FILE` (repo-relative) inside `$WORKTREE` and a reproducible `$REPRO_CMD` exercising the reported bug. Do **NOT** modify production code to fix the bug yet.
7. Run `$REPRO_CMD` inside `$WORKTREE` and confirm it fails with a genuine assertion/runtime/compile defect (exit codes 2-5, 124-127 and >= 128 are usage, collection, runner or signal errors and are rejected; it must finish within 300s and leave the tree unchanged).
8. Commit the reproducer cleanly (if tracked test file) and persist context and reproducer metadata on the workflow root. Do **NOT** write `gc.verify.repro_sha256` — `verify-project.sh` (`repro-red`) writes it as the sole Red-verified token:
   ```bash
   "$S/workflow-meta" set \
     "work_dir=$LAUNCHER_ROOT" \
     "gc.work_dir=$LAUNCHER_ROOT" \
     "gc.context.artifact_root=$ARTIFACT_ROOT" \
     "gc.context.worktree=$WORKTREE" \
     "gc.context.branch=$BRANCH" \
     "gc.context.base_sha=$BASE_SHA" \
     "gc.context.base_branch=$BASE_BRANCH" \
     "gc.verify.repro_cmd=$REPRO_CMD" \
     "gc.verify.repro_file=$REPRO_FILE"
   ```
9. Close via `"$S/finish-work" --outcome pass "Reproducer pinned and ready for Red check ($REPRO_FILE)"`.

Gated by `.gc-scripts/checks/verify-project.sh` (`gc.verify.mode = "repro-red"`), which verifies the failure and solely records `gc.verify.repro_sha256`.
