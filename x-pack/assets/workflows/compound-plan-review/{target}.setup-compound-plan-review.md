Prepare the per-iteration Compound Engineering plan-review context inside an isolated `iter-<N>/` directory so every Ralph iteration refreshes cleanly.

1. Resolve `ATTEMPT` via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && ATTEMPT="$(python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er '.attempt')"` (resolves enclosing scope attempt, `GC_ITERATION`, `gc.attempt`, else `1`) and read workflow root metadata via `"$S/workflow-meta" dump`.
2. Resolve `ARTIFACT_ROOT`, `LAUNCHER_ROOT` (`gc.work_dir`), `gc.build.requirements_path`, `gc.build.plan_path`, and `gc.requirements.{path,sha256}`.
3. Query active `REQUIREMENTS.md` rules cleanly:
   `python3 "$S/gc_ops.py" query --repo "$LAUNCHER_ROOT" --compact`
4. Create `$ARTIFACT_ROOT/plan-review/iter-${ATTEMPT}/` and write `context.md` containing:
   - `gc.build.user_request_path` + `gc.build.user_request_sha256`
   - `gc.requirements.{path,sha256}` + compact query output (Rank 1 — immutable!)
   - `requirements_path`, `plan_path`, optional `context_path`
   - prior iteration `apply-summary.md` / `report.md` (when `ATTEMPT > 1`).
5. Validate context bundle size (`<= 500KB` for ACP safety) via:
   `python3 "$S/gc_ops.py" validate-context --path "$ARTIFACT_ROOT/plan-review/iter-${ATTEMPT}/context.md" --max-bytes 500000`
6. Record on workflow root:
   - `gc.build.plan_review_iter_dir=$ARTIFACT_ROOT/plan-review/iter-${ATTEMPT}`
   - `gc.build.plan_review_context_path=$ARTIFACT_ROOT/plan-review/iter-${ATTEMPT}/context.md`
   - `gc.build.plan_review_report_path=$ARTIFACT_ROOT/plan-review/iter-${ATTEMPT}/report.md`
   - `gc.build.plan_review_apply_summary_path=$ARTIFACT_ROOT/plan-review/iter-${ATTEMPT}/apply-summary.md`
   - `gc.build.plan_review_status=ready`
7. Close via `"$S/finish-work" --outcome pass "Prepared plan-review iter-${ATTEMPT} context"`. Do not invoke provider-native subagents.
