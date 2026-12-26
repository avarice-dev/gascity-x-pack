Review the integrated `simplify-sweep` diff for **maintainability** (clarity, boring engineering, genuine complexity reduction rather than shifted complexity).

1. Read `gc.simplify_sweep.{artifact_root,worktree,base_sha,no_changes}` from workflow root (`S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && ROOT_ID="$("$S/workflow-meta" root-id)" && "$S/workflow-meta" dump`).
2. If `gc.simplify_sweep.no_changes == "true"`, close immediately via `"$S/finish-work" --outcome pass "No code changes to review (no_changes=true)"`.
3. Resolve `ATTEMPT`, `REVIEWED_SHA`, and `REVIEW_DIR`:
   ```bash
   ATTEMPT="$(python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er .attempt)" &&
   REVIEWED_SHA="$(git -C "$SWEEP_WT" rev-parse HEAD)" &&
   REVIEW_DIR="$ARTIFACT_ROOT/evidence/review/simplify-sweep/attempt-$ATTEMPT" && mkdir -p "$REVIEW_DIR"
   ```
4. Inspect `git -C "$SWEEP_WT" diff "${BASE_SHA}..${REVIEWED_SHA}"` in `$SWEEP_WT`. Verify every edit simplifies control flow, state, or indirection without introducing speculative abstractions, dead code, or obscured error paths. Flag genuine regressions or unjustified complexity as `P0`/`P1` (`confidence: 75` or `100` from `{0, 25, 50, 75, 100}`, `autofix_class: "manual"`, `owner: "downstream-resolver"`). (`lanes-manifest.json` is written later by `synthesize-review`.)
5. Write `$REVIEW_DIR/maintainability.json` matching the `ce-json-reviewer` code-review schema (`skills/ce-code-review/references/findings-schema.json`, validated by `gc_ops.py findings-mechanics --mode code`), with top-level `reviewer: "maintainability"`, `review_key: "maintainability"`, `workflow_id: "$ROOT_ID"`, `attempt: $ATTEMPT`, `reviewed_sha: "$REVIEWED_SHA"`, `findings: [...]`, `residual_risks: []`, `testing_gaps: []`.
6. Close via `"$S/finish-work" --outcome pass "Maintainability review written"`.
