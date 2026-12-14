Prepare the Compound Engineering code-review context.

This step runs at the start of every review-loop attempt, because an earlier
attempt may have advanced the integration head. Re-read the metadata and rebuild
the whole context bundle; never reuse a bundle from a previous attempt. Record
the integration SHA this attempt reviews as `gc.build.code_review_sha` on the
workflow root.

Resolve the implementation summary, immutable `gc.build.integration_sha`,
`gc.build.integration_worktree`, `gc.build.base_sha`, changed files
(`base_sha..integration_sha`), requirements, plan, decomposition output, and
artifact root. Fail closed if `gc.build.integration_sha` or
`gc.build.integration_verified=true` is missing from workflow root metadata.
Write a compact context bundle for the review lanes referencing the exact
integration worktree and `base_sha..integration_sha` diff range.

Create `{artifact_root}/code-review/` if needed. Record every path below as an
absolute path: use root metadata `gc.build.artifact_root` (else
`gc.var.artifact_root`), resolving a relative value against `$GC_RIG_ROOT`. Write:

- Review context: `{artifact_root}/code-review/context.md`
- Synthesized report path: `{artifact_root}/code-review/review-report.md`
- Review-fix summary path: `{artifact_root}/code-review/apply-summary.md`

Record those paths on the workflow root as:

- `gc.build.code_review_context_path`
- `gc.build.code_review_report_path`
- `gc.build.review_fix_summary_path`
- `gc.build.code_review_status=ready`

Close this setup step with `gc.outcome=pass` only after the context file exists
and the root metadata points at all three paths.

Do not invoke provider-native subagents or upstream plugin runtime commands.
This graph stage is the delegation mechanism.
