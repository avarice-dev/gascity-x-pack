Resolve open blocking review findings on the `simplify-sweep` branch.

1. Read `gc.context.{artifact_root,worktree,no_changes}` from workflow root (`S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && "$S/workflow-meta" dump`).
2. If `gc.context.no_changes == "true"`: close via `"$S/finish-work" --allow-dirty --outcome pass "No code changes to resolve (no_changes=true)"`.
3. Resolve `ATTEMPT="$(python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er .attempt)"` and `REVIEW_LEDGER_PATH="$ARTIFACT_ROOT/evidence/review/simplify-sweep/attempt-$ATTEMPT/ledger.json"`. If `jq -r '.verdict // ""' "$REVIEW_LEDGER_PATH"` is `approved`: close via `"$S/finish-work" --outcome pass "No blocking review findings to resolve"`.
4. Otherwise `cd "$SWEEP_WT"` (never edit the launcher checkout; **never** edit `REQUIREMENTS.md` or `docs/REQUIREMENTS.md`).
5. Read `$REVIEW_LEDGER_PATH` and fix every `status == "open"` + `blocking == true` finding with the smallest coherent change (or revert an unsafe simplification).
6. Run relevant project checks/tests in `$SWEEP_WT`, verify `git status --porcelain` is clean after committing, and update `gc.context.head_sha="$(git -C "$SWEEP_WT" rev-parse HEAD)"` on workflow root via `"$S/workflow-meta" set`.
7. Close via `"$S/finish-work" --outcome pass "Resolved blocking simplify-sweep review findings"`.
