Verify read-only review resolution in `review_mode=report`.

This step is strictly read-only. Never modify repository source files, commit changes, or invoke remediation.

1. Confirm workflow root metadata `gc.var.review_mode=report` and verify `<artifact_root>/review-report.md` (`gc.context.artifact_root`) exists and is non-empty.
2. Confirm no unauthorized source modifications were made during finalization (`git status --porcelain` clean in the integration worktree if present).
3. Close this step via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Verified read-only report-mode review resolution"`.

Do not invoke provider-native subagents.
