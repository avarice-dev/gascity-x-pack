Synthesize all Compound Engineering code-review JSON lanes in `<code_review_iter_dir>/`.

1. Read `gc.build.code_review_context_path`, `gc.build.code_review_iter_dir`, and `gc.build.integration_sha` from workflow root.
2. Run deterministic schema mechanics and ledger reduction BEFORE writing the verdict:
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   ATTEMPT="$(python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er '.attempt')" &&
   python3 "$S/gc_ops.py" findings-mechanics --input-dir "$ITER_DIR" &&
   python3 "$S/gc_ops.py" review-ledger --input-dir "$ITER_DIR" \
     --ledger "$ARTIFACT_ROOT/code-review/findings-ledger.json" \
     --output "$ITER_DIR/ledger-summary.json" \
     --attempt "$ATTEMPT" --max-attempts 4 \
     --reviewed-sha "$INT_SHA" --mode code
   ```
3. Count lanes skipped by `select-lanes` as coverage records, not failures. Reject violations of active `REQUIREMENTS.md` (`blocking`); suppress critiques contradicting Rank 1. Enforce `P0 >= 50` / `P1 >= 75` blocking gates, R29/R30 on attempt `>= 2`, tie-breaker, and Step 6b soft-bucket demotion.
4. Write `gc.build.code_review_report_path` (`<iter_dir>/review-report.md`) valid for `gc.build.review.v1`: YAML front matter with mapping objects (`schema`, `workflow`, `methodology`, `producer`, `status: approved|changes_required|blocked`, `reviewed_sha: <INT_SHA>`, `trace`), matching `ID | Status` table (allowed statuses: `covered|blocked|deferred|not_applicable|out_of_scope|superseded`), and `## Verdict`, `## Findings`, `## Verification`.
5. Close with `gc.outcome=pass`, `code_review.review_verdict=approve|iterate`, and `code_review.review_report_path=<report path>`. Do not set `code_review.verdict` or `code_review.report_path`; `apply-review-findings` owns the final loop verdict checked by `.gc-scripts/checks/review-approved.sh`.

Do not invoke provider-native subagents.
