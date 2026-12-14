Finalize the Compound Engineering code-review expansion.

Verify the latest loop verdict from the apply-review-findings lane.

Report-only path:

- If workflow root metadata `gc.var.review_mode=report`, do not require the
  apply-review-findings lane and do not apply fixes.
- Confirm the synthesized review report exists at workflow root metadata
  `gc.build.code_review_report_path`.
- Preserve the report's own verdict (`approved`, `changes_required`, or
  `blocked`). In report mode, producing the validated report is the successful
  deliverable even when findings require changes.
- Publish the synthesized report as the stage review report (see "Review report
  path" below).
- Update workflow root metadata:
  - `gc.build.code_review_status=reported`
  - `gc.build.code_review_report_path=<synthesized report path>`
- Close this expansion target with `gc.outcome=pass`,
  `code_review.verdict=reported`, and
  `code_review.report_path=<synthesized report path>`.

Approval path for `agent` and `interactive` modes:

- Confirm `code_review.verdict=done` on the apply-review-findings lane.
- Confirm workflow root metadata `gc.build.code_review_sha` equals
  `gc.build.integration_sha`; an approval of any other SHA does not count.
- Confirm the synthesized review report exists at workflow root metadata
  `gc.build.code_review_report_path`.
- Confirm the review fix summary exists at workflow root metadata
  `gc.build.review_fix_summary_path`.
- Publish the synthesized report as the stage review report (see "Review report
  path" below).
- Update workflow root metadata:
  - `gc.build.code_review_status=approved`
  - `gc.build.code_review_approved_at=<UTC timestamp>`
- Close this expansion target with `gc.outcome=pass`,
  `code_review.verdict=done`, and
  `code_review.report_path=<review fix summary path>`.

Review report path (both passing paths):

The terminal artifact check on this step and the build gate validate the file
recorded at workflow root metadata `gc.build.review_report_path` against
`gc.build.review.v1`. The build prepare stage pre-declares that key as
`<artifact_root>/review-report.md`, which this expansion does not otherwise
write, so publish the review report explicitly before closing:

- Resolve the review report path: use workflow root metadata
  `gc.build.review_report_path` when it is set; otherwise use the synthesized report
  path from `gc.build.code_review_report_path`.
- If the resolved review report path is relative, resolve it against
  `$GC_RIG_ROOT` before copying and recording it.
- If the review report path differs from the synthesized report path, copy the
  synthesized report to it with `mkdir -p "$(dirname "<review report path>")"`
  and `cp -f "<synthesized report path>" "<review report path>"`.
- Record the absolute review report path on the workflow root bead via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set`:
  `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set "gc.build.review_report_path=<absolute path>"`
- From `$GC_RIG_ROOT`, run the artifact validator and fix any error before closing:
  `GC_BEAD_ID=$("${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/current-bead" --id) "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/checks/build-artifact-valid.sh"`
- On repair attempts (`gc.attempt` greater than 1), first read the validator errors from `gc.attempt_log` on the validation loop control bead (the dependent of this step bead) and fix every listed error in place.
- Close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "<concise summary>"` (or on unresolved blockers, `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set "gc.build.code_review_status=failed"` and `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome fail --meta "code_review.report_path=<review fix summary path>" --meta "gc.failure_reason=<blocking finding>" "<summary>"`).
