## MANDATORY SKILL REQUIREMENT (READ FIRST)

Load `repo-docs` (`SKILL.md`, `references/simplification.md`, `references/verification.md`) from `{{.ConfigDir}}/skills/`, `.claude/skills/{{binding_prefix}}repo-docs/`, or `.agents/skills/`.

## Task: Fix blocking review findings on the sweep branch

1. Read `gc.docs_sweep.artifact_root`, `gc.docs_sweep.worktree`, `gc.docs_sweep.review_synthesis_path`, and `gc.docs_sweep.review_verdict` from workflow root.
2. If `gc.docs_sweep.review_verdict` is `pass` (0 blocking findings): write `$ARTIFACT_ROOT/fix-summary.md` noting 0 blocking findings / no edits needed, and close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "No blocking review findings to fix"`.
3. Otherwise `cd "$SWEEP_WT"` (never edit the launcher checkout). **Never** edit `REQUIREMENTS.md` to clear a finding. Fix every confirmed `blocking` finding:
   - Restore genuine fact losses as *sharpened clauses*, not bulk prose.
   - Align factual claims with verified live code.
   - Fix broken links, anchors, or invalid fences; never reflow untouched prose.
   - Commit in small focused batches (**max 1–2 files per commit**).
4. Re-run link/anchor/fence checks and `python3 "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/gc_ops.py" stale-refs --repo "$SWEEP_WT"`. Confirm `git status --porcelain` is clean and update `gc.docs_sweep.final_sha="$(git -C "$SWEEP_WT" rev-parse HEAD)"` on workflow root via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set`.
5. Write `$ARTIFACT_ROOT/fix-summary.md` (fixed finding IDs, commit SHAs, verification output).
6. Close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Fixed all blocking review findings on sweep branch"`.

Gated by `.gc-scripts/checks/repo-guard-check.sh` (`gc.guard.bundle = "docs"`, bounded 3-attempt Ralph loop).
