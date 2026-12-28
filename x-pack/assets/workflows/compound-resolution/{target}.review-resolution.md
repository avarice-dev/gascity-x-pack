Verify deterministic review resolution for Compound Engineering finalization (`gc.var.review_mode`, routed to `run-operator`).

This step is **strictly read-only** — do NOT edit source files, create commits, or invoke remediation.

1. Read workflow root metadata via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && ROOT_DUMP="$("$S/workflow-meta" dump)"`.
2. Confirm `gc.context.head_sha` is set and passing integration verify evidence exists under `$ARTIFACT_ROOT/evidence/checks/`.
   Then require the approval record for `$INT_SHA` and take its attempt (stop with `--outcome fail` if this prints nothing):
   ```bash
   REVIEWS="$ARTIFACT_ROOT/evidence/review/implementation"
   N="$(jq -r .attempt "$REVIEWS/latest-approval.json")" &&
   REVIEW_ATTEMPT="$(jq -er --arg id "$ROOT_ID" --arg sha "$INT_SHA" 'select(.workflow_id == $id and .verdict == "approved" and .candidate_sha == $sha) | .attempt' "$REVIEWS/attempt-$N/approval.json")"
   ```
3. Generate and strictly verify the local receipt against the review ledger and the integration verification evidence for `$INT_SHA` (enforces matching reviewed/verified SHAs, zero open blockers, zero coverage errors, and passing verification):
   ```bash
   TIER="$(printf '%s\n' "$ROOT_DUMP" | jq -r '.["gc.var.tier"] // ""')"
   PUBLISH_MODE="$(printf '%s\n' "$ROOT_DUMP" | jq -r '.["gc.var.publish_mode"] // ""')"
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
4. Confirm `gc.context.worktree` is clean and its `HEAD` matches `gc.context.head_sha`.
5. Close via `"$S/finish-work" --outcome pass "Verified zero-blocking review ledger and receipt match reviewed SHA"` (or `--outcome fail` if any check fails). Do not invoke provider-native subagents.
