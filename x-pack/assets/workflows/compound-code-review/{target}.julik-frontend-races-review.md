Review frontend race risk with the installed Compound Engineering Julik
frontend-races persona.

This bead only runs after the cheap conditional gate selected frontend-race
review for this change. Inspect timing-sensitive frontend code, DOM lifecycle
behavior, async UI flows, or related state transitions and return structured
findings for synthesis. Do not re-run applicability as a no-op; skipped
frontend-race lanes are closed by the gate.

Read `<code_review_iter_dir>/context.md` (derived from `gc.context.artifact_root` + `evidence/review/<kind>/attempt-<N>`). Write this lane
artifact to `<code_review_iter_dir>/julik-frontend-races.json`. Close with
`gc.outcome=pass`, `code_review.review_verdict=approve|iterate`, and
`code_review.lane_report_path=<lane artifact path>`. Do not set
`code_review.verdict` or `code_review.report_path`; the apply-review-findings
lane owns the final loop verdict consumed by the approval check.

Do not invoke provider-native subagents. You are the Gas City lane for this
conditional persona.

Reject violations of active `REQUIREMENTS.md` rules (`blocking`); suppress critiques contradicting Rank 1. Write structured JSON matching the `ce-json-reviewer` schema.

The lane JSON must carry top-level `workflow_id`, `attempt`, and `reviewed_sha`: copy `workflow_id`, `attempt`, and `candidate_sha` (as `reviewed_sha`) from `<code_review_iter_dir>/lanes-manifest.json`. A file that does not match them is rejected.
