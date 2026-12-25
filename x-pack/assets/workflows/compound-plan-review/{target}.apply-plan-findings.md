Apply required Compound Engineering plan-review findings to `requirements.md` / `implementation-plan.md` inside `{artifact_root}/`.

1. Read `gc.build.plan_review_report_path` (in `evidence/review/design/attempt-<N>/`, whose `ledger.json` decides approval: `design_review.verdict=done` with open blocking findings there is rejected). Write summary to `gc.build.plan_review_apply_summary_path`.
2. **HARD RULES:**
   - **NEVER** edit `docs/REQUIREMENTS.md` or root `REQUIREMENTS.md` to clear a finding. On a Rank-1 conflict, write `plans/requirements-proposals/<slug>.yaml` and fail closed (`gc.failure_class=hard`; no mail, no human gate).
   - **Traceability boundary (H1):** Keep `REQ-*`, `US-*`, `OQ-*`, bead, and workflow IDs strictly inside `{artifact_root}/` — never propose putting them in tracked source, tests, or commit messages.
3. If the synthesized report approves with 0 required findings:
   - Record `gc.build.plan_review_status=approved` on workflow root and close with `design_review.verdict=done`.
4. Otherwise apply fixes in place (keeping `gc.build.requirements.v1` / `gc.build.plan.v1` front matter and `ID | Status` coverage table intact, allowed `status`: `draft|questions|approved|changes_required|blocked|superseded`). Re-validate edited artifacts using `python3` (pure stdlib):
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   python3 "$S/validate_build_artifact.py" --schema gc.build.requirements.v1 --path "<requirements path>"
   python3 "$S/validate_build_artifact.py" --schema gc.build.plan.v1 --path "<plan path>"
   ```
   Update `gc.build.plan_review_status=draft` and close with `design_review.verdict=iterate`.
5. On final attempt (`gc.attempt == 4`) with open blocking findings, do NOT make blind unreviewed edits — escalate to Rig Owner / Mayor via bead state (`gc.failure_reason`) and close with `design_review.verdict=iterate`.
6. Always close with `gc.outcome=pass`, `design_review.report_path=<apply summary>`, and `design_review.output_path=<apply summary>`. Do not invoke provider-native subagents.
