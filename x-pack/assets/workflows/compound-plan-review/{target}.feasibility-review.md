Review the plan with the installed Compound Engineering feasibility reviewer persona.

Check whether the proposed approach can be implemented in this repository without hidden architecture decisions, missing dependencies, or migration gaps. Reject violations of active `REQUIREMENTS.md` rules (`blocking`); suppress critiques that contradict Rank 1.

Read `gc.build.plan_review_context_path` from the workflow root. Write this lane's JSON report to `<plan_review_iter_dir>/feasibility.json` (matching the `ce-json-reviewer` schema) and close with `gc.outcome=pass`, `design_review.feasibility_verdict=approve|iterate`, and `design_review.feasibility_report_path=<json path>`.

Do not invoke provider-native subagents. You are the Gas City lane for this persona.
