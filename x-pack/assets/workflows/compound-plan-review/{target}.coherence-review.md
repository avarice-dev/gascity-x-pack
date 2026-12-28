Review the plan with the installed Compound Engineering coherence reviewer persona.

Check for internal contradictions, unresolved references, terminology drift, and ambiguity that would make implementers diverge. Reject violations of active `REQUIREMENTS.md` rules (`blocking`); suppress critiques that contradict Rank 1.

Read `<plan_review_iter_dir>/context.md` (derived from `gc.context.artifact_root` + `evidence/review/design/attempt-<N>`). Write this lane's JSON report to `<plan_review_iter_dir>/coherence.json` (matching the `ce-json-reviewer` schema) and close with `gc.outcome=pass`, `design_review.coherence_verdict=approve|iterate`, and `design_review.coherence_report_path=<json path>`.

Do not invoke provider-native subagents. You are the Gas City lane for this persona.

The lane JSON must carry top-level `workflow_id`, `attempt`, and `reviewed_sha`: copy `workflow_id`, `attempt`, and `candidate_sha` (as `reviewed_sha`) from `<plan_review_iter_dir>/lanes-manifest.json`. A file that does not match them is rejected.
