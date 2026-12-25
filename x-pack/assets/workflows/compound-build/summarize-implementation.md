Write the canonical build implementation summary (`implementation-summary.md`, schema `gc.build.implementation-summary.v1`).

1. Read workflow root metadata via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && "$S/workflow-meta" dump`. Fail closed if `gc.build.integration_sha` or `gc.build.integration_verified=true` is missing.
2. If `gc.build.implementation_summary_path` is empty, derive `<artifact_root>/implementation-summary.md` (anchored to `gc.work_dir`, never `$(pwd)`) and record it via `"$S/workflow-meta" set "gc.build.implementation_summary_path=<abs-path>"`.
3. Collect closed implementation anchors and per-item summaries (`gc.implementation.summary_path`, `gc.build.implementation_summary_path`, or `gc.var.summary_path`). Verify all accepted requirement IDs from `gc.build.requirements_path` are accounted for.
4. Write Markdown with YAML front matter (`schema`, `workflow`, `methodology`, `producer`, `status`, `trace` — mapping objects, not dotted keys). `trace.upstream[]` entries carry `path`, `hash` (`sha256:<digest>` or `bead:<id>`), and optional `ids`; `trace.coverage[]` statuses (`covered`, `not_applicable`, `deferred`, `blocked`, `out_of_scope`, `superseded`) must match the Markdown `ID | Status` table exactly. Front matter must name this run exactly: `workflow.id` = workflow root ID, `producer.stage: summarize-implementation`, `producer.attempt` = `gc_ops.py resolve-context` `.attempt` (the gate rejects any mismatch).
5. Required `##` sections: `Summary`, `Intended Behavior`, `Changed Files`, `Verification` (include `discover-gates` output and any `UNCOVERED` categories), and `Remaining Risks`. Include convoy ID, anchor IDs, `integration_sha`, `integration_branch`, `integration_worktree`, and `integration_verification_path`.
6. **Traceability boundary (H1):** Keep `REQ-*`, `US-*`, `TASK-*`, bead, and workflow IDs strictly inside `{artifact_root}/` — never claim they were added to tracked code/commits.
7. Validate locally and close:
   ```bash
   GC_BEAD_ID="$("$S/current-bead" --id)" "$S/checks/build-artifact-valid.sh" &&
   "$S/finish-work" --outcome pass "Canonical implementation summary verified"
   ```
   On `gc.attempt > 1`, read `gc.attempt_log` and repair in place.
