Resolve open blocking review findings on the `simplify-sweep` branch.

1. Read `gc.simplify_sweep.{artifact_root,worktree,review_verdict,review_ledger_path,no_changes}` from workflow root (`S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && "$S/workflow-meta" dump`).
2. If `gc.simplify_sweep.no_changes == "true"` or `gc.simplify_sweep.review_verdict == "pass"`: close via `"$S/finish-work" --outcome pass "No blocking review findings to resolve"`.
3. Otherwise `cd "$SWEEP_WT"` (never edit the launcher checkout; **never** edit `REQUIREMENTS.md` or `docs/REQUIREMENTS.md`).
4. Read `$REVIEW_LEDGER_PATH` and fix every `status == "open"` + `blocking == true` finding with the smallest coherent change (or revert an unsafe simplification).
5. Run relevant project checks/tests in `$SWEEP_WT`, verify `git status --porcelain` is clean after committing, and update `gc.simplify_sweep.final_sha="$(git -C "$SWEEP_WT" rev-parse HEAD)"` on workflow root via `"$S/workflow-meta" set`.
6. Close via `"$S/finish-work" --outcome pass "Resolved blocking simplify-sweep review findings"`.
