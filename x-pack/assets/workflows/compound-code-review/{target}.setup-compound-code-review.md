Prepare per-iteration code-review context inside `evidence/review/<kind>/attempt-<N>/`, including `delta.diff` and active `REQUIREMENTS.md` context. (Deterministic lane routing and batch-skipping of unselected siblings run automatically in this step's `[steps.check]` via `transition.sh` -> `gc.transition.action = "setup-review"` -> `gc_ops.py select-lanes`.)

1. Resolve `ATTEMPT` via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && ATTEMPT="$(python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er '.attempt')"` (resolves enclosing scope attempt, `GC_ITERATION`, `gc.attempt`, else `1`) and read workflow root metadata via `"$S/workflow-meta" dump`. Fail closed if `gc.build.integration_sha` or `gc.build.integration_verified=true` is missing.
2. Set `KIND=report` when `gc.var.review_mode=report`, else `KIND=implementation`, and `ITER_DIR="$ARTIFACT_ROOT/evidence/review/$KIND/attempt-${ATTEMPT}"`. Create it fresh: never reuse or copy a prior attempt's files.
3. Query active `REQUIREMENTS.md` rules scoped to changed files:
   `python3 "$S/gc_ops.py" query --repo "$INT_WT" --diff "${BASE_SHA}..${INT_SHA}" --compact`
4. Generate `delta.diff` when `gc.build.prev_code_review_sha` exists and differs from `INT_SHA`, and write `context.md` containing:
   - `base_sha`, `integration_sha`, `integration_worktree`, `delta.diff` path (if `ATTEMPT > 1`)
   - `gc.build.user_request_path` + `gc.build.user_request_sha256`
   - `gc.requirements.{path,sha256}` + compact query output (Rank 1 — immutable)
   - `requirements_path`, `plan_path`, `decomposition_path`, `implementation_summary_path`
   - prior `attempt-$((ATTEMPT-1))/ledger.json` & `apply-summary.md` (when `ATTEMPT > 1`).
5. Validate bundle size (`<= 500KB`):
   `python3 "$S/gc_ops.py" validate-context --path "$ITER_DIR/context.md" --max-bytes 500000 --request-path "$USER_REQ" --expected-request-sha "$REQ_SHA256"`
6. Record on workflow root:
   - `gc.build.code_review_sha=$INT_SHA`
   - `gc.build.code_review_iter_dir=$ITER_DIR`
   - `gc.build.code_review_context_path=$ITER_DIR/context.md`
   - `gc.build.code_review_report_path=$ITER_DIR/review-report.md`
   - `gc.build.review_fix_summary_path=$ITER_DIR/apply-summary.md`
   - `gc.build.code_review_status=ready`
7. Close via `"$S/finish-work" --outcome pass "Prepared code-review iter-${ATTEMPT} context at $INT_SHA"`. Do not invoke provider-native subagents.
