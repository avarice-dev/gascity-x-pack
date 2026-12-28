Prepare per-iteration code-review context inside `evidence/review/<kind>/attempt-<N>/`, including `delta.diff` and active `REQUIREMENTS.md` context. (Deterministic lane routing and batch-skipping of unselected siblings run automatically in this step's `[steps.check]` via `transition.sh` -> `gc.transition.action = "setup-review"` -> `gc_ops.py select-lanes`.)

1. Resolve `ATTEMPT` via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && ATTEMPT="$(python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er '.attempt')"` (resolves enclosing scope attempt, `GC_ITERATION`, `gc.attempt`, else `1`) and read workflow root metadata via `"$S/workflow-meta" dump`. Fail closed if `gc.context.head_sha` or passing integration verify evidence (`$ARTIFACT_ROOT/evidence/checks/verify-integration-*.json`) is missing.
2. Set `KIND=report` when `gc.var.review_mode=report`, else `KIND=implementation`, and `ITER_DIR="$ARTIFACT_ROOT/evidence/review/$KIND/attempt-${ATTEMPT}"`. Create it fresh: never reuse or copy a prior attempt's files.
3. Query active `REQUIREMENTS.md` rules scoped to changed files:
   `python3 "$S/gc_ops.py" query --repo "$INT_WT" --diff "${BASE_SHA}..${INT_SHA}" --compact`
4. Compute `PREV_SHA` when `ATTEMPT > 1` from `$ARTIFACT_ROOT/evidence/review/$KIND/attempt-$((ATTEMPT-1))/ledger.json` (fallback `lanes-manifest.json`, `.candidate_sha`), and generate `delta.diff` when `PREV_SHA` exists and differs from `INT_SHA`. Write `$ITER_DIR/context.md` containing:
   - `gc.context.base_sha`, `gc.context.head_sha`, `gc.context.worktree`, `delta.diff` path (if `ATTEMPT > 1`)
   - `$ARTIFACT_ROOT/user-request.md`
   - `gc.requirements.{path,sha256}` + compact query output (Rank 1 — immutable)
   - `$ARTIFACT_ROOT/requirements.md`, `$ARTIFACT_ROOT/implementation-plan.md`, `$ARTIFACT_ROOT/decomposition.md`, `$ARTIFACT_ROOT/implementation-summary.md`
   - prior `attempt-$((ATTEMPT-1))/ledger.json` & `apply-summary.md` (when `ATTEMPT > 1`).
5. Validate bundle size (`<= 500KB`):
   `python3 "$S/gc_ops.py" validate-context --path "$ITER_DIR/context.md" --max-bytes 500000 --request-path "$ARTIFACT_ROOT/user-request.md"`
6. Close via `"$S/finish-work" --outcome pass "Prepared code-review iter-${ATTEMPT} context at $INT_SHA"`. Do not invoke provider-native subagents.
