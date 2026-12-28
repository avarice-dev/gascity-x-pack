Run the Compound Engineering gap-analysis review lane (routed to `ce-corr-rev`).

Compare the implementation diff against the verbatim user request (`<artifact_root>/user-request.md`), active `REQUIREMENTS.md` (`gc.requirements.{path,sha256}`), approved plan, and implementation summary. Flag only missing delivered behavior, violated Rank-1 requirements (`blocking`), untested acceptance criteria, or silent plan drift.

Read `<iter_dir>/context.md` and `<artifact_root>/user-request.md` (where `<artifact_root>` is `gc.context.artifact_root` and `<iter_dir>` is `<artifact_root>/evidence/review/<kind>/attempt-<N>`). Write this lane's JSON report to `<iter_dir>/gap-analysis.json` (matching the `ce-json-reviewer` schema). Close with `gc.outcome=pass`, `code_review.review_verdict=approve|iterate`, and `code_review.lane_report_path=<json path>`. Do not set `code_review.verdict` or `code_review.report_path`.

Do not invoke provider-native subagents or upstream plugin runtime commands.

The lane JSON must carry top-level `workflow_id`, `attempt`, and `reviewed_sha`: copy `workflow_id`, `attempt`, and `candidate_sha` (as `reviewed_sha`) from `<code_review_iter_dir>/lanes-manifest.json`. A file that does not match them is rejected.
