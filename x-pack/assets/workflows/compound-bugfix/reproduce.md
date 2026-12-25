Create a minimal failing reproducer for the bug report and confirm it fails **Red** (a genuine failure: not exit 0, 2-5, 124-127, or a signal).

1. Read workflow root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump` (never interpolate raw launch vars into shell commands):
   - `BUG_REPORT`: `gc.var.bug_report`
   - `REPRO_CMD`: `gc.var.repro_cmd` (optional)
   - `BASE_REF`: `gc.var.base_ref` (optional)
   - `ROOT_ID="$("${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" root-id)"`
   - `LAUNCHER_ROOT=$(git -C "${GC_RIG_ROOT:-${GC_DIR:-.}}" rev-parse --show-toplevel)`
   - Dual-write `work_dir=$LAUNCHER_ROOT` and `gc.work_dir=$LAUNCHER_ROOT` (never use `$(pwd)` for durable paths).
2. Create or reuse a dedicated worktree `WORKTREE="$(git -C "$LAUNCHER_ROOT" rev-parse --path-format=absolute --git-common-dir)/gc-worktrees/bugfix-$ROOT_ID"` on branch `bugfix/$ROOT_ID` from frozen `gc.bugfix.base_sha` (resolve via `resolve-base "$BASE_REF"` on first attempt). Record both `work_dir` and `gc.work_dir` as `$WORKTREE`, plus `gc.bugfix.base_sha` and `gc.bugfix.branch=bugfix/$ROOT_ID`.
3. Resolve `ARTIFACT_ROOT`: `gc.var.artifact_root` (if set) else `$LAUNCHER_ROOT/plans/bugfix-$ROOT_ID`. Ensure `git check-ignore -q "$ARTIFACT_ROOT"` (or note if external).
4. **Discover repo quality gates** via:
   `python3 "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/gc_ops.py" discover-gates --repo "$WORKTREE"`
   Use the target repo's own test runner (`uv run` for Python repos, or whatever `discover-gates` finds for C/C++/Zig/Rust/Go/JS/etc.). Never skip verification by language; note any `UNCOVERED` category explicitly.
5. Author (or reuse) a minimal, deterministic reproducer file `$REPRO_FILE` (repo-relative) inside `$WORKTREE` and a reproducible `$REPRO_CMD` exercising the reported bug. Do **NOT** modify production code to fix the bug yet.
6. Run `$REPRO_CMD` inside `$WORKTREE` and confirm it fails with a genuine assertion/runtime/compile defect (exit codes 2-5, 124-127 and >= 128 are usage, collection, runner or signal errors and are rejected; it must finish within 300s and leave the tree unchanged).
7. Compute `REPRO_SHA256="$(sha256sum "$WORKTREE/$REPRO_FILE" | awk '{print $1}')"`, commit the reproducer cleanly (if tracked test file), and persist on workflow root:
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   "$S/workflow-meta" set \
     "gc.bugfix.repro_cmd=$REPRO_CMD" \
     "gc.bugfix.repro_file=$REPRO_FILE" \
     "gc.bugfix.repro_sha256=$REPRO_SHA256" \
     "gc.bugfix.artifact_root=$ARTIFACT_ROOT" \
     "work_dir=$WORKTREE" \
     "gc.work_dir=$WORKTREE"
   ```
8. Close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Reproducer pinned and confirmed Red ($REPRO_FILE)"`.

Gated by `.gc-scripts/checks/verify-project.sh` (`gc.verify.mode = "repro-red"`).
