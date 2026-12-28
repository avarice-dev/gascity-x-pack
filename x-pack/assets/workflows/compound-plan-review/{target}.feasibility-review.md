Review the plan with the installed Compound Engineering feasibility reviewer persona.

Check whether the proposed approach can be implemented in this repository without hidden architecture decisions, missing dependencies, or migration gaps. Reject violations of active `REQUIREMENTS.md` rules (`blocking`); suppress critiques that contradict Rank 1.

Read `<plan_review_iter_dir>/context.md` (derived from `gc.context.artifact_root` + `evidence/review/design/attempt-<N>`). Write this lane's JSON report to `<plan_review_iter_dir>/feasibility.json` (matching the `ce-json-reviewer` schema) and close with `gc.outcome=pass`, `design_review.feasibility_verdict=approve|iterate`, and `design_review.feasibility_report_path=<json path>`.

Do not invoke provider-native subagents. You are the Gas City lane for this persona.

The lane JSON must carry top-level `workflow_id`, `attempt`, and `reviewed_sha`: copy `workflow_id`, `attempt`, and `candidate_sha` (as `reviewed_sha`) from `<plan_review_iter_dir>/lanes-manifest.json`. A file that does not match them is rejected.
