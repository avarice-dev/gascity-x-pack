Check deployment readiness with the installed Compound Engineering deployment
verification agent.

This bead only runs after the cheap conditional gate selected deployment
verification for this change. Produce Go/No-Go deployment checks, read-only
verification queries, rollback concerns, and monitoring focus areas. Do not
re-run applicability as a no-op; skipped deployment-verification lanes are
closed by the gate.

Read `<code_review_iter_dir>/context.md` (derived from `gc.context.artifact_root` + `evidence/review/<kind>/attempt-<N>`). Write this lane
artifact to `<code_review_iter_dir>/deployment-verification.json`. Close
with `gc.outcome=pass`, `code_review.review_verdict=approve|iterate`, and
`code_review.lane_report_path=<lane artifact path>`. Do not set
`code_review.verdict` or `code_review.report_path`; the apply-review-findings
lane owns the final loop verdict consumed by the approval check.

Do not invoke provider-native subagents. You are the Gas City lane for this CE
conditional agent.

Reject violations of active `REQUIREMENTS.md` rules (`blocking`); suppress critiques contradicting Rank 1. Write structured JSON matching the `ce-json-reviewer` schema.

The lane JSON must carry top-level `workflow_id`, `attempt`, and `reviewed_sha`: copy `workflow_id`, `attempt`, and `candidate_sha` (as `reviewed_sha`) from `<code_review_iter_dir>/lanes-manifest.json`. A file that does not match them is rejected.
