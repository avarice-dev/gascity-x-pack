Finalize the Compound Engineering build.

Record the final resolution summary path, final verdict, and artifact paths on the workflow root bead via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set`. Close with pass or fail according to the synthesized resolution.

Write the final report to `gc.build.final_report_path` (default `<artifact_root>/factory-run.md`, resolved against `$GC_RIG_ROOT`) as Markdown with YAML front matter starting on line 1 (`schema: gc.build.final-report.v1`, mapping objects for `workflow`, `methodology`, `producer`, `trace`, `status: approved|blocked`, matching `ID | Status` coverage table with allowed statuses `covered|not_applicable|deferred|blocked|out_of_scope|superseded`), and `##` headings in order: `Summary`, `Outcome`, `Artifacts`, `Remaining Risks`.

Front matter must name this run exactly: `workflow.id` = workflow root ID, `producer.stage: finalize`, `producer.attempt` = `gc_ops.py resolve-context` `.attempt` (the gate rejects any mismatch).

**Traceability boundary (H1):** Keep `REQ-*`, `TASK-*`, bead, and workflow IDs strictly inside `{artifact_root}/` — never put them in tracked source, docs, or commit messages.

Validate locally and close:
```bash
S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
GC_BEAD_ID="$("$S/current-bead" --id)" "$S/checks/build-artifact-valid.sh" &&
"$S/finish-work" --outcome pass "Final resolution report validated and recorded"
```
(On failure: `"$S/finish-work" --outcome fail --meta "gc.failure_reason=<reason>" "<summary>"`.)
