Finalize the Compound Engineering code-review expansion.

The terminal report at `gc.build.review_report_path` is `gc.build.review.v2`. Copy the synthesized body unchanged and set its front matter to this step: `workflow.id` = workflow root ID, `producer.stage: review`, `producer.attempt` = this step's `gc_ops.py resolve-context` `.attempt`, and `reviewed_sha` = the full 40-hex `gc.build.integration_sha`. Never change `status` or findings while copying.

**Report-only path (`gc.var.review_mode=report`):**
- Do not require `apply-review-findings` or edits. Confirm `gc.build.code_review_report_path` exists and passes `gc_ops.py validate-verdict --mode code`.
- Copy synthesized report to `gc.build.review_report_path` if paths differ, record `gc.build.code_review_status=reported`, and close with `gc.outcome=pass`, `code_review.verdict=reported`, and `code_review.report_path=<report path>`.

**Agent approval path (`gc.var.review_mode=agent`):**
- Confirm `code_review.verdict=done`, `gc.build.code_review_sha == gc.build.integration_sha`, `gc.build.code_review_report_path` exists, and `gc.build.review_fix_summary_path` exists.
- Copy synthesized report to `gc.build.review_report_path` (resolved against `$GC_RIG_ROOT` if relative) if paths differ, record `gc.build.review_report_path=<abs>`, `gc.build.code_review_status=approved`, and `gc.build.code_review_approved_at=<UTC timestamp>`.
- Validate locally and close:
  ```bash
  S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
  GC_BEAD_ID="$("$S/current-bead" --id)" "$S/checks/build-artifact-valid.sh" &&
  "$S/finish-work" --outcome pass "Code review finalized and approved"
  ```
- On unresolved blockers, set `gc.build.code_review_status=failed` and close with `"$S/finish-work" --outcome fail --meta "gc.failure_reason=<blocking finding>" "<summary>"`.
