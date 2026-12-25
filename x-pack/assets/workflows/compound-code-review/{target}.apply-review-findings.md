Apply required Compound Engineering code-review findings inside `gc.build.integration_worktree`.

1. Read `gc.build.code_review_report_path` and `gc.build.code_review_iter_dir` (`evidence/review/implementation/attempt-<N>/`; its `ledger.json` decides approval). Write summary to `gc.build.review_fix_summary_path` (anchored to `gc.work_dir`, never `$INT_WT`).
2. **HARD RULES:**
   - **NEVER** edit `docs/REQUIREMENTS.md` or root `REQUIREMENTS.md` to clear a finding. On a Rank-1 conflict, write `plans/requirements-proposals/<slug>.yaml` and fail closed (`gc.failure_class=hard`; no mail, no human gate).
   - **Traceability boundary (H1):** Keep `REQ-*`, `TASK-*`, `plans/`, bead, and workflow IDs strictly inside `{artifact_root}/` — never in tracked code, comments, tests, or commit messages.
   - **Final-attempt guard:** When `gc.attempt == 4` and open blocking findings remain, do **NOT** make blind unreviewed code edits! Escalate to Rig Owner / Mayor via bead state (`gc.failure_reason`) and close with `--meta "gc.failure_class=hard"` alongside `code_review.verdict=iterate`.
   - Zero interactive human-approval gates (`review_mode` is `agent` or `report`).
3. If the synthesized report approves with 0 required fixes:
   - Write a no-op apply summary, set `gc.build.code_review_status=approved`, and close with `code_review.verdict=done`.
4. Otherwise apply fixes in `$INT_WT` on `gc.build.integration_branch`, commit the fixes cleanly, update `gc.build.prev_code_review_sha` to the old `gc.build.code_review_sha` and `gc.build.integration_sha` to `NEW_SHA`, set `gc.build.integration_verified=false` and clear `gc.build.integration_verified_sha` (set `gc.build.integration_verified_sha=""` rather than stamping it prematurely), set `gc.build.code_review_status=draft`, and close with `code_review.verdict=iterate` (the step check `transition.sh --action integrate` executes `worktree-commit-hygiene.sh`, `verify-project.sh --mode integration` + `repo-guard-check.sh` and stamps both `gc.build.integration_verified=true` and `gc.build.integration_verified_sha` after checks pass).
5. Re-validate any edited build artifact with `python3` (pure stdlib):
   `python3 "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/validate_build_artifact.py" --schema <schema> --path "<path>"`
6. Always close with `gc.outcome=pass`, `code_review.report_path=<summary>`, and `code_review.output_path=<summary>`.

Gated by `.gc-scripts/checks/transition.sh` (`gc.transition.action = "integrate"`, `pre_checks = "worktree-commit-hygiene.sh,verify-project.sh,repo-guard-check.sh"`). Do not invoke provider-native subagents.
