Finalize the Compound Engineering code-review expansion.

The terminal report at `<artifact_root>/review-report.md` (`gc.context.artifact_root`) is `gc.build.review.v2`. Copy the synthesized body from `<artifact_root>/evidence/review/<kind>/attempt-<N>/review-report.md` (where `<N>` is `.attempt` from `latest-approval.json`) unchanged and set its front matter to this step: `workflow.id` = workflow root ID, `producer.stage: review`, `producer.attempt` = this step's `gc_ops.py resolve-context` `.attempt`, and `reviewed_sha` = the full 40-hex `gc.context.head_sha`. Never change `status` or findings while copying.

**Report-only path (`gc.var.review_mode=report`):**
- Do not require `apply-review-findings` or edits. Confirm `<artifact_root>/evidence/review/report/attempt-<N>/review-report.md` exists and passes `gc_ops.py validate-verdict --mode code`.
- Copy synthesized report to `<artifact_root>/review-report.md` and close with `gc.outcome=pass`, `code_review.verdict=reported`, and `code_review.report_path=<report path>`.

**Agent approval path (`gc.var.review_mode=agent`):**
- Confirm `code_review.verdict=done`, `latest-approval.json` covers `gc.context.head_sha`, and `<artifact_root>/evidence/review/implementation/attempt-<N>/{review-report.md,apply-summary.md}` exist.
- Copy synthesized report to `<artifact_root>/review-report.md`.
- Validate locally and close:
  ```bash
  S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
  GC_BEAD_ID="$("$S/current-bead" --id)" "$S/checks/build-artifact-valid.sh" &&
  "$S/finish-work" --outcome pass "Code review finalized and approved"
  ```
- On unresolved blockers, close with `"$S/finish-work" --outcome fail --meta "gc.failure_reason=<blocking finding>" "<summary>"`.
