Finalize the Compound Engineering plan-review expansion.

Verify the latest synthesized verdict is approved, record the review report path on the parent build step, and close this expansion target. If the loop exhausted attempts or has unresolved required findings, record a failing review outcome with the report path.

Verify the latest design approval record (`<artifact_root>/evidence/review/design/latest-approval.json`) is approved, then close this expansion target with `gc.outcome=pass`. If the loop exhausted attempts or has unresolved required findings, close with a failing outcome and the report path (`<artifact_root>/evidence/review/design/attempt-<N>/report.md`).

Plan artifact validation: this step is gated by
`.gc-scripts/checks/build-artifact-valid.sh`, which validates
`<artifact_root>/implementation-plan.md` (`gc.context.artifact_root`) against
schema `gc.build.plan.v1`. The design approval records the plan's SHA-256 and
`mint-convoy` refuses any other bytes, so the plan is read-only from here on:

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
