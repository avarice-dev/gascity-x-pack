Review the plan with the installed Compound Engineering scope reviewer persona.

Check that every proposed unit is right-sized, traceable to requirements, and free of unearned abstractions or quiet scope creep. Reject violations of active `REQUIREMENTS.md` rules (`blocking`); suppress critiques that contradict Rank 1.

Read `<plan_review_iter_dir>/context.md` (derived from `gc.context.artifact_root` + `evidence/review/design/attempt-<N>`). Write this lane's JSON report to `<plan_review_iter_dir>/scope.json` (matching the `ce-json-reviewer` schema) and close with `gc.outcome=pass`, `design_review.scope_verdict=approve|iterate`, and `design_review.scope_report_path=<json path>`.

Do not invoke provider-native subagents. You are the Gas City lane for this persona.

The lane JSON must carry top-level `workflow_id`, `attempt`, and `reviewed_sha`: copy `workflow_id`, `attempt`, and `candidate_sha` (as `reviewed_sha`) from `<plan_review_iter_dir>/lanes-manifest.json`. A file that does not match them is rejected.
