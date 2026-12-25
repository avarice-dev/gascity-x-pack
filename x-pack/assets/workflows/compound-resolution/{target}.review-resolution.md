Verify deterministic review resolution for Compound Engineering finalization (`review_mode={review_mode}`, routed to `run-operator`).

This step is **strictly read-only** — do NOT edit source files, create commits, or invoke remediation.

1. Read workflow root metadata via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && "$S/workflow-meta" dump`.
2. Confirm `gc.build.code_review_status=approved`, `gc.build.code_review_sha == gc.build.integration_sha`, and `gc.build.integration_verified=true`.
   Then require the approval record for `$INT_SHA` and take its attempt (stop with `--outcome fail` if this prints nothing):
   ```bash
   REVIEWS="$ARTIFACT_ROOT/evidence/review/implementation"
   N="$(jq -r .attempt "$REVIEWS/latest-approval.json")" &&
   REVIEW_ATTEMPT="$(jq -er --arg id "$ROOT_ID" --arg sha "$INT_SHA" 'select(.workflow_id == $id and .verdict == "approved" and .candidate_sha == $sha) | .attempt' "$REVIEWS/attempt-$N/approval.json")"
   ```
3. Generate and strictly verify the local receipt against the review ledger and the integration verification evidence for `$INT_SHA` (enforces matching reviewed/verified SHAs, zero open blockers, zero coverage errors, and passing verification):
   ```bash
   python3 "$S/gc_ops.py" receipt \
     --repo "$INT_WT" \
     --artifact-root "$ARTIFACT_ROOT" \
     --base-sha "$BASE_SHA" \
     --head-sha "$INT_SHA" \
     --ledger "$ARTIFACT_ROOT/evidence/review/implementation/attempt-$REVIEW_ATTEMPT/ledger.json" \
     --verify-mode integration \
     --tier "${TIER:-standard}" \
     --publish-mode "${PUBLISH_MODE:-ff_local}" \
     --workflow-id "$ROOT_ID" \
     --strict
   ```
4. Confirm `gc.build.integration_worktree` is clean and its `HEAD` matches `gc.build.integration_sha`.
5. Close via `"$S/finish-work" --outcome pass "Verified zero-blocking review ledger and receipt match reviewed SHA"` (or `--outcome fail` if any check fails). Do not invoke provider-native subagents.
