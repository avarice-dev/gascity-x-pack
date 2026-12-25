Apply required Compound Engineering code-review findings inside `gc.build.integration_worktree`.

1. Read `gc.build.code_review_report_path` and `gc.build.code_review_iter_dir` (`evidence/review/implementation/attempt-<N>/`; its `ledger.json` decides approval). Write summary to `gc.build.review_fix_summary_path` (anchored to `gc.work_dir`, never `$INT_WT`).
2. **HARD RULES:**
   - **NEVER** edit `docs/REQUIREMENTS.md` or root `REQUIREMENTS.md` to clear a finding. On a Rank-1 conflict, write `plans/requirements-proposals/<slug>.yaml` and fail closed (`gc.failure_class=hard`; no mail, no human gate).
   - **Traceability boundary (H1):** Keep `REQ-*`, `TASK-*`, `plans/`, bead, and workflow IDs strictly inside `{artifact_root}/` — never in tracked code, comments, tests, or commit messages.
   - **Final-attempt guard:** When `gc.attempt == 4` and open blocking findings remain, do **NOT** make blind unreviewed code edits! Escalate to Rig Owner / Mayor via bead state (`gc.failure_reason`) and close with `--meta "gc.failure_class=hard"` alongside `code_review.verdict=iterate`.
   - Zero interactive human-approval gates (`review_mode` is `agent` or `report`).
3. If the synthesized report approves with 0 required fixes:
   - Write a no-op apply summary, set `gc.build.code_review_status=approved`, and close with `code_review.verdict=done`.
4. Otherwise apply fixes in `$INT_WT` on `gc.build.integration_branch`, commit the fixes cleanly (`NEW_SHA="$(git -C "$INT_WT" rev-parse HEAD)"`), run integration verification and repo hygiene gates directly (`S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"`; `"$S/checks/verify-project.sh" --mode integration --repo "$INT_WT" --base-sha "$BASE_SHA" --head-sha "$NEW_SHA" --artifact-root "$ARTIFACT_ROOT"` and `"$S/checks/repo-guard-check.sh" --mode gate --bundle integration --repo "$INT_WT" --base-sha "$BASE_SHA" --head-sha "$NEW_SHA" --artifact-root "$ARTIFACT_ROOT"`), then update `gc.build.prev_code_review_sha` to the old `gc.build.code_review_sha`, `gc.build.integration_sha=$NEW_SHA`, `gc.build.integration_verified=true`, `gc.build.integration_verified_sha=$NEW_SHA`, `gc.build.code_review_status=draft`, and close with `code_review.verdict=iterate`.
5. Re-validate any edited build artifact with `python3`:
   `python3 "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/validate_build_artifact.py" --schema <schema> --path "<path>"`
6. Always close with `gc.outcome=pass`, `code_review.report_path=<summary>`, and `code_review.output_path=<summary>`.

The outer `compound-code-review-loop` check (`.gc-scripts/checks/review-approved.sh`) validates approval and verification evidence. Do not invoke provider-native subagents.
