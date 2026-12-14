Enforce the interactive approval boundary before applying code-review findings.

1. Read the absolute report path from `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" get gc.build.code_review_report_path`
   and compute its SHA-256 with `sha256sum < "$REPORT_PATH"`. Use only the digest.
   If the report has zero actionable findings, record root approval
   `not_required` and the current digest, then close via
   `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "No actionable code-review findings require approval"`.
2. Otherwise read `gc.build.approval_decision` and
   `gc.build.approval_decision_sha` from this claimed step using
   `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" --step dump`. If the decision is `approved` or `declined`
   and its digest matches this report, persist both on the workflow root
   as `gc.build.interactive_fix_approval` and
   `gc.build.interactive_fix_approval_report_sha`. For approval, close with
   `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Human approved fixes for the current report"`.
   For decline, close with
   `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome fail --meta gc.failure_class=human_declined "Human declined interactive review fixes"`.
3. Otherwise set root approval to `pending` with the current digest. Get the
   step ID and exact assignee with `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/current-bead" --json`. Record the
   blocker with `block-work`, then park the step in one update:
   `gc bd update "$STEP_ID" --if-status in_progress --if-assignee "$ASSIGNEE" --status blocked --assignee "" --add-label hold:external --set-metadata "gc.build.approval_requested_sha=$REPORT_SHA"`.
   Confirm the update succeeded before sending the request.
   Send mail to `human` with the digest and proposed fixes. Include the exact
   command `gc <binding> approve-review <rig> <step-id> <digest> approved`
   and the same command with `declined` for rejection. Fill in the rig
   name from the session's `GC_RIG` and use the formula's
   `{binding_prefix}` without its trailing dot as the command binding.
   Use `gc approve-review` for an unbound pack. End the turn after sending the mail. The command records the choice on this step and releases its
   hold and assignment so an operator can claim and finish it.

Never edit repository source files in this approval step.
