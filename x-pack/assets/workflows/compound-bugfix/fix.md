Fix the root cause inside the bugfix worktree while keeping the pinned reproducer file completely unchanged, then confirm **Green** across the reproducer and all repo-discovered quality gates.

1. Read `gc.work_dir` (verify it equals `work_dir`), `gc.bugfix.repro_cmd`, `gc.bugfix.repro_file`, `gc.bugfix.repro_sha256`, `gc.bugfix.base_sha`, and `gc.bugfix.artifact_root` from workflow root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump`.
2. **HARD RULE:** Do NOT edit, weaken, delete, or skip `gc.bugfix.repro_file`. `verify-project.sh` (`gc.verify.mode = "fix-green"`) checks `repro_sha256` and hard-fails immediately if the reproducer file changes.
3. Diagnose and implement the minimal root-cause fix inside `$WORKTREE`. Keep workflow/bead IDs strictly inside `$ARTIFACT_ROOT/` — never in tracked code, comments, tests, or commit messages. Do not touch `REQUIREMENTS.md` unless approved.
4. Run repo-discovered format/lint/typecheck/test/coverage gates via:
   `python3 "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/gc_ops.py" discover-gates --repo "$WORKTREE"`
   **NEVER** skip quality gates by claiming the repo uses C/C++/Zig/assembly/etc. Record any `UNCOVERED` category explicitly in `$ARTIFACT_ROOT/fix-summary.md` — never claim a silent pass.
5. Verify the reproducer now exits `0`, confirm `git status --porcelain` is clean after committing your minimal fix, set `HEAD_SHA="$(git -C "$WORKTREE" rev-parse HEAD)"`, record `gc.bugfix.head_sha=$HEAD_SHA` on the workflow root, and run:
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   "$S/checks/worktree-commit-hygiene.sh" --repo "$WORKTREE" --base-sha "$BASE_SHA" --head-sha "$HEAD_SHA" --checkpoint &&
   "$S/checks/repo-guard-check.sh" --bundle work --repo "$WORKTREE" --base-sha "$BASE_SHA" --head-sha "$HEAD_SHA"
   ```
6. Write `$ARTIFACT_ROOT/fix-summary.md` (root cause, minimal diff summary, gate output, any `UNCOVERED` categories).
7. Close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Root-cause fix committed at $HEAD_SHA; reproducer and discovered gates Green"`.

Gated by `.gc-scripts/checks/verify-project.sh` (`gc.verify.mode = "fix-green"`, 3× identical failure digest stamps `gc.failure_class=hard`).
