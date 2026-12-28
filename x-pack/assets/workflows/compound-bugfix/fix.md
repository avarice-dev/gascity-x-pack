Fix the root cause inside the bugfix worktree while keeping the pinned reproducer file completely unchanged, then confirm **Green** across the reproducer and all repo-discovered quality gates.

1. Read `$WORKTREE` (`gc.context.worktree`), `$BASE_SHA` (`gc.context.base_sha`), `$ARTIFACT_ROOT` (`gc.context.artifact_root`), and `gc.verify.{repro_cmd,repro_file,repro_sha256}` from workflow root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump`.
2. **HARD RULE:** Do NOT edit, weaken, delete, or skip `gc.verify.repro_file`. `verify-project.sh` (`gc.verify.mode = "fix-green"`) checks `gc.verify.repro_sha256` and hard-fails immediately if the reproducer file changes.
3. Diagnose and implement the minimal root-cause fix inside `$WORKTREE`. Keep workflow/bead IDs strictly inside `$ARTIFACT_ROOT/` — never in tracked code, comments, tests, or commit messages. Do not touch `REQUIREMENTS.md` unless approved.
4. Run repo-discovered format/lint/typecheck/test/coverage gates via:
   `python3 "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/gc_ops.py" discover-gates --repo "$WORKTREE"`
   **NEVER** skip quality gates by claiming the repo uses C/C++/Zig/assembly/etc. Record any `UNCOVERED` category explicitly in `$ARTIFACT_ROOT/fix-summary.md` — never claim a silent pass.
5. Verify the reproducer now exits `0`, confirm `git -C "$WORKTREE" status --porcelain` is clean after committing your minimal fix, set `HEAD_SHA="$(git -C "$WORKTREE" rev-parse HEAD)"`, and persist `gc.context.head_sha=$HEAD_SHA` on the workflow root via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set "gc.context.head_sha=$HEAD_SHA"`.
6. Write `$ARTIFACT_ROOT/fix-summary.md` (root cause, minimal diff summary, gate output, any `UNCOVERED` categories).
7. Close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Root-cause fix committed at $HEAD_SHA; reproducer and discovered gates Green"`.
   `finish-work` enforces `gc.step.required_checks = "clean_git,hygiene_gate"` before closing.

Gated by `.gc-scripts/checks/verify-project.sh` (`gc.verify.mode = "fix-green"`, 3× identical failure digest stamps `gc.failure_class=hard`).
