Review the plan with the installed Compound Engineering coherence reviewer persona.

Check for internal contradictions, unresolved references, terminology drift, and ambiguity that would make implementers diverge. Reject violations of active `REQUIREMENTS.md` rules (`blocking`); suppress critiques that contradict Rank 1.

Read `gc.build.plan_review_context_path` from the workflow root. Write this lane's JSON report to `<plan_review_iter_dir>/coherence.json` (matching the `ce-json-reviewer` schema) and close with `gc.outcome=pass`, `design_review.coherence_verdict=approve|iterate`, and `design_review.coherence_report_path=<json path>`.

Do not invoke provider-native subagents. You are the Gas City lane for this persona.
