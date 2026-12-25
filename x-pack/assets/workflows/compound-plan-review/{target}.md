Finalize the Compound Engineering plan-review expansion.

Verify the latest synthesized verdict is approved, record the review report path on the parent build step, and close this expansion target. If the loop exhausted attempts or has unresolved required findings, record a failing review outcome with the report path.

Use workflow root metadata `gc.build.plan_review_report_path` and
`gc.build.plan_review_apply_summary_path`. On success, update the workflow root
with `gc.build.plan_review_status=approved` and
`gc.build.plan_review_approved_at=<UTC timestamp>`, then close with
`gc.outcome=pass`.

Plan artifact validation: this step is gated by
`.gc-scripts/checks/build-artifact-valid.sh`, which validates the plan
recorded at workflow root metadata `gc.build.plan_path` (fallback
`gc.var.plan_path`) against schema `gc.build.plan.v1`. The design approval
records the plan's SHA-256 and `mint-convoy` refuses any other bytes, so the
plan is read-only from here on:

- From `$GC_RIG_ROOT`, run the artifact validator with the claimed bead id
  before setting `gc.outcome=pass`:
  `GC_BEAD_ID=$("${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/current-bead" --id) "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/checks/build-artifact-valid.sh"`.
- Do not edit the plan, including its front matter. If it fails validation,
  close with `gc.outcome=fail` and the validator error so it is planned and
  reviewed again. Its front-matter `status` must be one of `draft`,
  `questions`, `approved`, or `superseded`.
- On repair attempts (`gc.attempt` greater than 1), first read the validator
  errors from `gc.attempt_log` on the validation loop control bead (the
  dependent of this step bead).
