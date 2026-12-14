Verify review resolution for Compound Engineering finalization (`review_mode={review_mode}`).

This step is **strictly verification-only** in all modes — do NOT edit source files or create new commits here (any code fixes belong inside the `compound-code-review` fix/re-review loop so published commits are always reviewed).

1. Check `review_mode` (both rendered `{review_mode}` and workflow root `gc.var.review_mode`):
   - If `report`: verify the review report exists at `gc.build.code_review_report_path` and close with `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Verified report-mode review resolution (read-only)"`.
   - If `interactive`: hash the current synthesized report from root metadata
     `gc.build.code_review_report_path` with `sha256sum < "$REPORT_PATH"`.
     Verify `gc.build.code_review_status=approved`,
     `gc.build.code_review_sha == gc.build.integration_sha`, and either:
     - `gc.build.interactive_fix_approval=approved` with a matching
       `gc.build.interactive_fix_approval_report_sha`, **or**
     - `gc.build.interactive_fix_approval=not_required` when 0 actionable
       findings remain in the synthesized report.
     Fail the step via `finish-work --outcome fail` if any check fails or unresolved blockers remain.
   - If `agent`: verify `gc.build.code_review_status=approved`,
     `gc.build.code_review_sha == gc.build.integration_sha`, and
     `gc.build.integration_verified=true`, and confirm no unresolved blocking findings
     remain in the synthesized report. Fail the step via `finish-work --outcome fail`
     if remediation is still required.
2. Confirm `gc.build.integration_worktree` is clean and its `HEAD` matches `gc.build.integration_sha`. Close this step with `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Verified review resolution matches reviewed SHA"` only after all checks pass.

Do not invoke provider-native subagents. You are the Gas City lane for this verification.
