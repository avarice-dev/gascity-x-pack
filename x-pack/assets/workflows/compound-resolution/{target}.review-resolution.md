Verify deterministic review resolution for Compound Engineering finalization (`review_mode={review_mode}`, routed to `run-operator`).

This step is **strictly read-only** — do NOT edit source files, create commits, or invoke remediation.

1. Read workflow root metadata via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && "$S/workflow-meta" dump`.
2. Confirm `gc.build.code_review_status=approved`, `gc.build.code_review_sha == gc.build.integration_sha`, and `gc.build.integration_verified=true`.
3. Verify zero open blocking findings via `gc_ops.py review-ledger` (if `gc.build.code_review_iter_dir` is set) and generate/refresh the local receipt:
   ```bash
   python3 "$S/gc_ops.py" receipt \
     --repo "$INT_WT" \
     --artifact-root "$ARTIFACT_ROOT" \
     --base-sha "$BASE_SHA" \
     --head-sha "$INT_SHA" \
     --tier "${TIER:-standard}" \
     --publish-mode "${PUBLISH_MODE:-ff_local}" \
     --workflow-id "$ROOT_ID"
   ```
4. Confirm `gc.build.integration_worktree` is clean and its `HEAD` matches `gc.build.integration_sha`.
5. Close via `"$S/finish-work" --outcome pass "Verified zero-blocking review ledger and receipt match reviewed SHA"` (or `--outcome fail` if any check fails). Do not invoke provider-native subagents.
