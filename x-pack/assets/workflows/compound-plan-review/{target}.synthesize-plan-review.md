Synthesize the 3 Compound Engineering plan-review JSON lanes (`coherence.json`, `feasibility.json`, `scope.json`).

1. Read `gc.build.plan_review_context_path` and `gc.build.plan_review_iter_dir` (`ITER_DIR`, `evidence/review/design/attempt-<N>/`) from workflow root. `workflow_id`, `attempt`, and `reviewed_sha` come from its `lanes-manifest.json`; name them in the report.
2. Run deterministic mechanics & ledger check via:
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   ATTEMPT="$(python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er '.attempt')" &&
   MANIFEST="$ITER_DIR/lanes-manifest.json"
   BIND=(--input-dir "$ITER_DIR" --manifest "$MANIFEST" --workflow-id "$(jq -r .workflow_id "$MANIFEST")" --attempt "$ATTEMPT" --reviewed-sha "$(jq -r .candidate_sha "$MANIFEST")" --mode plan)
   PRIOR=(); [ "$ATTEMPT" -gt 1 ] && PRIOR=(--prior-ledger "$(dirname "$ITER_DIR")/attempt-$((ATTEMPT-1))/ledger.json")
   python3 "$S/gc_ops.py" findings-mechanics "${BIND[@]}" &&
   python3 "$S/gc_ops.py" review-ledger "${BIND[@]}" "${PRIOR[@]}" --max-attempts 4 --output "$ITER_DIR/ledger.json"
   ```
3. Deduplicate overlaps, reject violations of active `REQUIREMENTS.md` (`blocking`), suppress critiques contradicting Rank 1, and enforce `P0 >= 50` / `P1 >= 75` blocking gates — never downgrade a confirmed requirement gap, contradiction, or factual mismatch to advisory/P2 just to pass the review. Write synthesized report to `gc.build.plan_review_report_path` (`<iter_dir>/report.md`).
4. Close with `gc.outcome=pass`, `design_review.review_verdict=approve|iterate`, and `design_review.review_report_path=<report path>`. Do not set `design_review.verdict`; `apply-plan-findings` owns the final loop verdict consumed by `.gc-scripts/checks/review-approved.sh`.

Do not invoke provider-native subagents.
