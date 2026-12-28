Apply required Compound Engineering code-review findings inside `gc.context.worktree`.

1. Resolve `ARTIFACT_ROOT` (`gc.context.artifact_root`) and `ATTEMPT` via `resolve-context`; set `ITER_DIR="$ARTIFACT_ROOT/evidence/review/implementation/attempt-${ATTEMPT}"`. Read `$ITER_DIR/review-report.md` (its `ledger.json` decides approval). Write summary to `$ITER_DIR/apply-summary.md` (anchored to `gc.work_dir`, never `$INT_WT`).
2. **HARD RULES:**
   - **NEVER** edit `docs/REQUIREMENTS.md` or root `REQUIREMENTS.md` to clear a finding. On a Rank-1 conflict, write `plans/requirements-proposals/<slug>.yaml` and fail closed (`gc.failure_class=hard`; no mail, no human gate).
   - **Traceability boundary (H1):** Keep `REQ-*`, `TASK-*`, `plans/`, bead, and workflow IDs strictly inside `{artifact_root}/` — never in tracked code, comments, tests, or commit messages.
   - **Final-attempt guard:** When `gc.attempt == 4` and open blocking findings remain, do **NOT** make blind unreviewed code edits! Escalate to Rig Owner / Mayor via bead state (`gc.failure_reason`) and close with `--meta "gc.failure_class=hard"` alongside `code_review.verdict=iterate`.
   - Zero interactive human-approval gates (`review_mode` is `agent` or `report`).
3. If the synthesized report approves with 0 required fixes:
   - Write a no-op apply summary and close with `code_review.verdict=done`.
4. Otherwise apply fixes in `$INT_WT` on `gc.context.branch`, commit the fixes cleanly (`NEW_SHA="$(git -C "$INT_WT" rev-parse HEAD)"`), run integration verification and repo hygiene gates directly (`S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"`; `GC_BEAD_ID="$("$S/current-bead" --id)" "$S/checks/verify-project.sh" --mode integration --repo "$INT_WT" --artifact-root "$ARTIFACT_ROOT"` and `"$S/checks/repo-guard-check.sh" --mode gate --bundle integration --repo "$INT_WT" --base-sha "$BASE_SHA" --head-sha "$NEW_SHA" --artifact-root "$ARTIFACT_ROOT"`), then update `gc.context.head_sha=$NEW_SHA` on the workflow root and close with `code_review.verdict=iterate`.
5. Re-validate any edited build artifact with `python3`:
   `python3 "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/validate_build_artifact.py" --schema <schema> --path "<path>"`
6. Always close with `gc.outcome=pass`, `code_review.report_path=<summary>`, and `code_review.output_path=<summary>`.

The outer `compound-code-review-loop` check (`.gc-scripts/checks/review-approved.sh`) validates approval and verification evidence. Do not invoke provider-native subagents.
