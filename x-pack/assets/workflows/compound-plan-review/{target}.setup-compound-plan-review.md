Prepare the per-iteration Compound Engineering plan-review context inside an isolated `evidence/review/design/attempt-<N>/` directory so every Ralph iteration refreshes cleanly.

1. Resolve `ATTEMPT` via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && ATTEMPT="$(python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er '.attempt')"` (resolves enclosing scope attempt, `GC_ITERATION`, `gc.attempt`, else `1`) and read workflow root metadata via `"$S/workflow-meta" dump`.
2. Resolve `ARTIFACT_ROOT` (`gc.context.artifact_root`), `LAUNCHER_ROOT` (`gc.work_dir`), and `gc.requirements.{path,sha256}`. Artifact paths are derived by convention under `$ARTIFACT_ROOT`: `user-request.md`, `requirements.md`, `implementation-plan.md`.
3. Query active `REQUIREMENTS.md` rules cleanly:
   `python3 "$S/gc_ops.py" query --repo "$LAUNCHER_ROOT" --compact`
4. Set `ROOT_ID="$("$S/workflow-meta" root-id)"` and `ITER_DIR="$ARTIFACT_ROOT/evidence/review/design/attempt-${ATTEMPT}"` and record the reviewed commit and required lanes (it refuses a directory holding another attempt's files):
   `python3 "$S/gc_ops.py" select-lanes --kind design --repo "$LAUNCHER_ROOT" --workflow-id "$ROOT_ID" --attempt "$ATTEMPT" --artifact-root "$ARTIFACT_ROOT" --head-sha "$(git -C "$LAUNCHER_ROOT" rev-parse HEAD)"`
   Then write `$ITER_DIR/context.md` containing:
   - `$ARTIFACT_ROOT/user-request.md`
   - `gc.requirements.{path,sha256}` + compact query output (Rank 1 — immutable!)
   - `$ARTIFACT_ROOT/requirements.md`, `$ARTIFACT_ROOT/implementation-plan.md`, optional `context_path`
   - prior iteration `apply-summary.md` / `report.md` (from `attempt-$((ATTEMPT-1))/`, when `ATTEMPT > 1`).
5. Validate context bundle size (`<= 500KB` for ACP safety) via:
   `python3 "$S/gc_ops.py" validate-context --path "$ITER_DIR/context.md" --max-bytes 500000`
6. Close via `"$S/finish-work" --outcome pass "Prepared plan-review iter-${ATTEMPT} context"`. Do not invoke provider-native subagents.
