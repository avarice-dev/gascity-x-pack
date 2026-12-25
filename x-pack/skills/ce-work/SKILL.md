---
name: ce-work
description: Execute an approved plan efficiently while preserving scope, running repo-discovered quality gates, and producing verifiable implementation evidence.
argument-hint: "[path/to/plan.md or task brief]"
---

> **Gas City Headless / Autonomous Adapter:**
> - **No interactive side-doors:** Do not call `AskUserQuestion`, spawn `Agent`/`Task` subagents, use `ce-worktree` or `isolation: "worktree"`, run `git branch -m` / `git checkout -b` / `git pull origin`, create PRs (`gh pr ...`, `--pr`), send mail, or write under `/tmp/compound-engineering/`.
> - **Artifact root:** Use the workflow-provided `{artifact_root}` (never `/tmp/`).
> - **Single source of truth:** Respect `docs/REQUIREMENTS.md` (Rank 1) over plans and opinions. Never modify `REQUIREMENTS.md` to clear a failing check or review finding.

# Execute Work

Execute the assigned implementation unit directly inside the claimed worktree and produce clean, verified commits.

## Workflow

1. **Ground in context:** Read the active step instructions, plan/task brief, `docs/REQUIREMENTS.md` (if present), and relevant repository files (`AGENTS.md` / `CLAUDE.md` / existing tests and adjacent modules). On retry, read `gc.attempt_log` first, reproduce the specific failure, and repair in place without repeating unchanged exploratory checks.
2. **Start editing once grounded:** Begin editing as soon as you identify the change, affected behavior, and how to check it. Investigate further only to answer a specific unresolved question.
3. **Implement minimal change:** Make the smallest coherent edit tied to acceptance criteria that preserves existing repo patterns. Do not add speculative abstractions, unrequested options, or unrelated refactors. Record unrelated defects separately instead of fixing them here.
4. **Traceability boundary (`H1`):** Keep `U-*`, `R-*`, `REQ-*`, `TASK-*`, bead IDs, review finding IDs, and `plans/` paths strictly inside workflow artifacts and bead metadata — **never** in tracked code, comments, tests, docs, or commit messages. Only canonical `REQUIREMENTS.md` IDs belong in tracked files when load-bearing.
5. **Run verification with split ownership (`C6`):**
   - **Decomposed workflow items** (where `transition.sh` runs `verify-project.sh` on the exact submitted SHA): during implementation, run the narrowest relevant regression test (or observable behavior check) plus necessary formatting on edited files, and recheck affected behavior after a fix. Avoid running a redundant full test/lint/coverage suite just for reassurance at handoff; run the full suite only to diagnose a failure or when repository policy explicitly requires it earlier.
   - **Standalone and tiny workflows** (where no equivalent deterministic transition check owns full verification): run repo-discovered `format`, `lint`, `typecheck`, `test`, and `coverage` gates from `gc_ops.py discover-gates` (plus any matched `REQUIREMENTS.md` `verify` commands). For target-repo Python, use `uv run`.
   - **Never skip quality gates by claiming "this is C/C++/Zig/assembly/etc."** If a category reports `UNCOVERED`, explicitly record that gap in the verification report — never report a silent pass.
6. **Inspect diff & commit cleanly:** Review `git status` and `git diff` to ensure scope is clean and no dead code, stray artifacts, debug output, or hack-justifying/provenance comments remain. Commit only in-scope files on the assigned branch/worktree and confirm a clean tree (`git status --porcelain`).
7. **Report evidence & hand off immediately:** Record exact commands run, pass/fail outcomes, any `UNCOVERED` gate categories, and the resulting commit SHA. On decomposed items, record focused evidence and note that full project verification is owned by `transition.sh`. Hand off immediately once assigned outcomes are covered, the diff is in scope, and focused evidence is recorded — do not polish unrelated code.

## Focus & Stop Rules

- If completing the task requires materially broader ownership or excluded areas, stop and report the smallest decision or dependency needed.
- After two equivalent failures without new information, identify what the next attempt would test differently, or change strategy / report a concrete blocker with evidence and unblock condition.
- If a requirement conflicts with Rank 1 `docs/REQUIREMENTS.md`, write a proposal file under `plans/requirements-proposals/<slug>.yaml` and fail the step cleanly with `gc.failure_class=hard` (no mail, no human approval loops).
- If a check fails due to missing tooling or broken environment setup, report the exact failure output and stop without fabricating passes.

## Supporting References

- `references/non-code-execution.md` — non-code deliverable execution guidance
- `references/review-findings-followup.md` — addressing code-review findings cleanly
- `references/shipping-workflow.md` — direct local branch landing (no PR creation)
- `references/tracker-defer.md` — recording deferred non-blocking follow-ups
