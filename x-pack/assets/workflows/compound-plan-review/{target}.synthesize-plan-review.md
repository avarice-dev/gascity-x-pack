Synthesize the 3 Compound Engineering plan-review JSON lanes (`coherence.json`, `feasibility.json`, `scope.json`).

1. Read `gc.build.plan_review_context_path` and `gc.build.plan_review_iter_dir` from workflow root.
2. Run deterministic mechanics & ledger check via:
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   ATTEMPT="$(python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er '.attempt')" &&
   python3 "$S/gc_ops.py" findings-mechanics --input-dir "$ITER_DIR" &&
   python3 "$S/gc_ops.py" review-ledger --input-dir "$ITER_DIR" --ledger "$ARTIFACT_ROOT/plan-review/ledger.json" --output "$ITER_DIR/ledger-summary.json" --attempt "$ATTEMPT" --max-attempts 4 --mode plan
   ```
3. Deduplicate overlaps, reject violations of active `REQUIREMENTS.md` (`blocking`), suppress critiques contradicting Rank 1, and enforce `P0 >= 50` / `P1 >= 75` blocking gates. Write synthesized report to `gc.build.plan_review_report_path` (`<iter_dir>/report.md`).
4. Close with `gc.outcome=pass`, `design_review.review_verdict=approve|iterate`, and `design_review.review_report_path=<report path>`. Do not set `design_review.verdict`; `apply-plan-findings` owns the final loop verdict consumed by `.gc-scripts/checks/review-approved.sh`.

Do not invoke provider-native subagents.
