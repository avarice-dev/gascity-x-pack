Synthesize all Compound Engineering code-review JSON lanes in `<code_review_iter_dir>/` (`evidence/review/<kind>/attempt-<N>/`). The report carries the same `workflow_id`, `attempt`, and `reviewed_sha` as the lanes manifest.

1. Read `gc.build.code_review_context_path`, `gc.build.code_review_iter_dir`, and `gc.build.integration_sha` from workflow root.
2. Run deterministic schema mechanics and ledger reduction BEFORE writing the verdict:
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   ATTEMPT="$(python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er '.attempt')" &&
   ROOT_ID="$("$S/workflow-meta" root-id)" &&
   BIND=(--input-dir "$ITER_DIR" --manifest "$ITER_DIR/lanes-manifest.json" --workflow-id "$ROOT_ID" --attempt "$ATTEMPT" --reviewed-sha "$INT_SHA" --mode code)
   PRIOR=()
   if [ "$ATTEMPT" -gt 1 ]; then
     PRIOR=(--prior-ledger "$(dirname "$ITER_DIR")/attempt-$((ATTEMPT-1))/ledger.json")
   fi
   python3 "$S/gc_ops.py" findings-mechanics "${BIND[@]}" &&
   python3 "$S/gc_ops.py" review-ledger "${BIND[@]}" "${PRIOR[@]}" --max-attempts 4 --output "$ITER_DIR/ledger.json"
   ```
3. Count lanes skipped by `select-lanes` as coverage records, not failures. Reject violations of active `REQUIREMENTS.md` (`blocking`); suppress critiques contradicting Rank 1. Enforce `P0 >= 50` / `P1 >= 75` blocking gates, R29/R30 on attempt `>= 2`, tie-breaker, and Step 6b soft-bucket demotion — never downgrade a confirmed correctness bug, broken requirement, or factual contract mismatch to advisory/P2 just to pass the review.
4. Write `gc.build.code_review_report_path` (`<iter_dir>/review-report.md`) valid for `gc.build.review.v2`: YAML front matter with mapping objects (`schema`, `workflow.id: <ROOT_ID>`, `methodology`, `producer.stage: synthesize-code-review`, `producer.attempt: <ATTEMPT>`, `status: approved|changes_required|blocked`, `reviewed_sha: <INT_SHA>` as the full 40-hex commit, `open_blocking: <the integer from ledger.json>`, `trace`), matching `ID | Status` table (allowed statuses: `covered|blocked|deferred|not_applicable|out_of_scope|superseded`), and `## Verdict`, `## Findings`, `## Verification`.
5. Close with `gc.outcome=pass`, `code_review.review_verdict=approve|iterate`, and `code_review.review_report_path=<report path>`. Do not set `code_review.verdict` or `code_review.report_path`; `apply-review-findings` owns the final loop verdict checked by `.gc-scripts/checks/review-approved.sh`.

Do not invoke provider-native subagents.
