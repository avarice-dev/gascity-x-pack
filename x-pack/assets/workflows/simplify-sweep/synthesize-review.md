Synthesize `correctness`, `maintainability`, and `testing` review lane outputs using `gc_ops.py review-ledger`.

1. Read `gc.simplify_sweep.{artifact_root,worktree,no_changes}` from workflow root (`S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && ROOT_ID="$("$S/workflow-meta" root-id)" && "$S/workflow-meta" dump`).
2. If `gc.simplify_sweep.no_changes == "true"`, record `gc.simplify_sweep.review_verdict=pass` on workflow root and close via `"$S/finish-work" --outcome pass --meta "gc.simplify_sweep.review_verdict=pass" "No code changes to synthesize"`.
3. Resolve `ATTEMPT`, `REVIEWED_SHA`, and `REVIEW_DIR`:
   ```bash
   ATTEMPT="$(python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er .attempt)" &&
   REVIEWED_SHA="$(git -C "$SWEEP_WT" rev-parse HEAD)" &&
   REVIEW_DIR="$ARTIFACT_ROOT/evidence/review/simplify-sweep/attempt-$ATTEMPT" && mkdir -p "$REVIEW_DIR"
   ```
4. Write `$REVIEW_DIR/lanes-manifest.json` with `{"required_lanes":["correctness","maintainability","testing"],"optional_lanes":[],"skipped_lanes":[],"kind":"simplify-sweep","workflow_id":"$ROOT_ID","attempt":$ATTEMPT,"candidate_sha":"$REVIEWED_SHA"}`.
5. Inspect `correctness.json`, `maintainability.json`, and `testing.json` in `$REVIEW_DIR`. Verify cited `file:line` in `$SWEEP_WT`; **NEVER downgrade confirmed behavioral regressions, broken invariants, or test failures to advisory**.
6. Run `findings-mechanics` and `review-ledger` for schema + cross-attempt tracking:
   ```bash
   BIND=(--input-dir "$REVIEW_DIR" --manifest "$REVIEW_DIR/lanes-manifest.json" --workflow-id "$ROOT_ID" --attempt "$ATTEMPT" --reviewed-sha "$REVIEWED_SHA" --mode code)
   PRIOR=()
   if [ "$ATTEMPT" -gt 1 ]; then
     PRIOR=(--prior-ledger "$ARTIFACT_ROOT/evidence/review/simplify-sweep/attempt-$((ATTEMPT-1))/ledger.json")
   fi
   python3 "$S/gc_ops.py" findings-mechanics "${BIND[@]}" &&
   python3 "$S/gc_ops.py" review-ledger "${BIND[@]}" "${PRIOR[@]}" --max-attempts 3 --output "$REVIEW_DIR/ledger.json"
   ```
7. Set `VERDICT=pass` if `ledger.json` has `verdict == "approved"` and `open_blocking == 0`, else `needs-fixes`. Record on workflow root:
   ```bash
   "$S/workflow-meta" set "gc.simplify_sweep.review_verdict=$VERDICT" \
     "gc.simplify_sweep.reviewed_sha=$REVIEWED_SHA" \
     "gc.simplify_sweep.review_ledger_path=$REVIEW_DIR/ledger.json"
   ```
8. Close via `"$S/finish-work" --outcome pass --meta "gc.simplify_sweep.review_verdict=$VERDICT" "Review synthesis complete (verdict=$VERDICT)"`.
