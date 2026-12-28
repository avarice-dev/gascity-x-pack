Write the canonical build implementation summary (`implementation-summary.md`, schema `gc.build.implementation-summary.v1`).

1. Read workflow root metadata via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && "$S/workflow-meta" dump`. Fail closed if `gc.context.head_sha` or passing integration verify evidence (`$ARTIFACT_ROOT/evidence/checks/verify-integration-*.json`) is missing.
2. Derive `<artifact_root>/implementation-summary.md` (`gc.context.artifact_root`, anchored to `gc.work_dir`, never `$(pwd)`).
3. Collect closed implementation anchors and per-item summaries (`<artifact_root>/task-<source-anchor-id>-summary.md`). Verify all accepted requirement IDs from `<artifact_root>/requirements.md` are accounted for.
4. Write Markdown with YAML front matter (`schema`, `workflow`, `methodology`, `producer`, `status`, `trace` — mapping objects, not dotted keys). `trace.upstream[]` entries carry `path`, `hash` (`sha256:<digest>` or `bead:<id>`), and optional `ids`; `trace.coverage[]` statuses (`covered`, `not_applicable`, `deferred`, `blocked`, `out_of_scope`, `superseded`) must match the Markdown `ID | Status` table exactly. Front matter must name this run exactly: `workflow.id` = workflow root ID, `producer.stage: summarize-implementation`, `producer.attempt` = `gc_ops.py resolve-context` `.attempt` (the gate rejects any mismatch).
5. Required `##` sections: `Summary`, `Intended Behavior`, `Changed Files`, `Verification` (include `discover-gates` output and any `UNCOVERED` categories), and `Remaining Risks`. Include convoy ID (`gc.mint.convoy_id`), anchor IDs, `gc.context.head_sha`, `gc.context.branch`, `gc.context.worktree`, and `<artifact_root>/integration-verification.md`.
6. **Traceability boundary (H1):** Keep `REQ-*`, `US-*`, `TASK-*`, bead, and workflow IDs strictly inside `{artifact_root}/` — never claim they were added to tracked code/commits.
7. Validate locally and close:
   ```bash
   GC_BEAD_ID="$("$S/current-bead" --id)" "$S/checks/build-artifact-valid.sh" &&
   "$S/finish-work" --outcome pass "Canonical implementation summary verified"
   ```
   On `gc.attempt > 1`, read `gc.attempt_log` and repair in place.
