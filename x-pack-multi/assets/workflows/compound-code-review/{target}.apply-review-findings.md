Apply required Compound Engineering code-review findings.

Read the synthesized review report and resolve required findings in this single
lane. Preserve traceability to the reviewer, finding id, severity, file anchors,
and acceptance criteria.

Read the synthesized report from `gc.build.code_review_report_path`. Write the
review-fix summary to the absolute path recorded in `gc.build.review_fix_summary_path`
(anchoring any relative path to `${GC_RIG_ROOT:-${GC_DIR}}` — never to `$INT_WT`).

Before editing source files in interactive mode, read `gc.var.review_mode`,
`gc.build.interactive_fix_approval`, and
`gc.build.interactive_fix_approval_report_sha` from the workflow root. Hash
the current synthesized report with `sha256sum < "$REPORT_PATH"`. Edit only
when the root records `approved` for that exact digest. A `not_required`
decision permits only the no-op path. If actionable fixes lack matching
approval, record the mismatch and fail the step without editing.

Close this lane only after the review-fix artifact records changed files, tests
run, resolved findings, and blockers. If there are no required fixes, record a
no-op review-fix artifact instead of editing code.

If the synthesized report approves the implementation with no required fixes,
perform a no-op pass, update workflow root metadata with
`gc.build.code_review_status=approved`, and close with
`code_review.verdict=done`. If you committed a fix (`gc.build.integration_sha`
now differs from `gc.build.code_review_sha`) or required fixes remain, update
workflow root metadata with `gc.build.code_review_status=draft` and close with
`code_review.verdict=iterate`: approval is only accepted for a reviewed SHA.

Always close with `gc.outcome=pass`,
`code_review.report_path=<review fix summary path>`, and
`code_review.output_path=<review fix summary path>`.

Keep edited build artifacts schema-valid. Stage checks and the build gate's final artifact check validate these
Markdown build artifacts, so any edit you make to one must leave it valid:

- The implementation summary at workflow root metadata `gc.build.implementation_summary_path`, schema `gc.build.implementation-summary.v1`:
  front-matter `status` must be one of `draft`, `approved`, `blocked`, or `superseded`.
- The synthesized review report at workflow root metadata `gc.build.code_review_report_path`, schema `gc.build.review.v1`:
  front-matter `status` must be one of `draft`, `questions`, `approved`, `changes_required`, `blocked`, or `superseded`.

When you edit one of them:

- Edit it in place and preserve its YAML front matter: keep `schema`,
  `workflow`, `methodology`, `producer`, and `trace` intact, and keep
  `trace.coverage` and the Markdown `ID`/`Status` coverage table in sync.
- Use only the allowed `status` values listed above. Do not invent statuses
  such as `reviewed`; record review progress in the apply summary and bead
  metadata, not in the artifact's front matter.
- Before closing with `gc.outcome=pass`, from `$GC_RIG_ROOT`, re-run the
  validator on every build artifact you edited and fix every reported error:
  `uv run --no-project --script "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/validate_build_artifact.py" --schema <schema> --path "<artifact path>"`.
- On a repeated attempt (`gc.attempt` greater than 1), first read the validator
  errors from `gc.attempt_log` on the loop control bead and repair the
  artifact in place.
- Apply any code fixes inside `gc.build.integration_worktree` on
  `gc.build.integration_branch`, re-run combined verification, commit the
  verified fix, and update `gc.build.integration_sha` and
  `gc.build.integration_verified_sha` together on the workflow root via
  `NEW_SHA="$(git -C "$INT_WT" rev-parse HEAD)" && "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set "gc.build.integration_sha=$NEW_SHA" "gc.build.integration_verified=true" "gc.build.integration_verified_sha=$NEW_SHA"`
  so downstream finalization and publication always verify the latest
  tested integration SHA.

Do not invoke provider-native subagents. This graph lane is the delegation
mechanism.
