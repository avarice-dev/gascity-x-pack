Use the assigned Compound Engineering planning skill materialized for this agent.

**Precedence hierarchy (Rank 1–5):**
1. Canonical `REQUIREMENTS.md` (immutable — query via `python3 "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/gc_ops.py" query --repo "$LAUNCHER_ROOT" --compact --paths "<planned-paths>"`).
2. Verbatim user request (`gc.build.user_request_path`).
3. Requirements artifact (`gc.build.requirements_path`).
4. Repo instructions (`AGENTS.md` / `CLAUDE.md` / `README.md`).
5. Opinion.

If a planned change conflicts with Rank 1, do **NOT** edit `REQUIREMENTS.md`, send mail, or poll a human gate: write `plans/requirements-proposals/<slug>.yaml` and fail closed (`gc.outcome=fail`, `gc.failure_class=hard`).

**Quality gate discovery (C6):** Run `python3 "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/gc_ops.py" discover-gates --repo "$LAUNCHER_ROOT"` and incorporate discovered `format`/`lint`/`typecheck`/`test`/`coverage` commands (`uv run` for Python repos) into the plan's Verification section. **NEVER** skip quality gates by claiming a repo uses C/C++/Zig/assembly/etc. Explicitly list any `UNCOVERED` category.

**Traceability boundary (H1):** Write lean `gc.build.plan.v1` Markdown (`Summary`, `Requirements`, `Proposed Implementation`, `Scope Boundaries`, `Verification`) to `gc.build.plan_path`. Keep `REQ-*`, `TASK-*`, `plans/`, bead, and workflow IDs strictly inside `{artifact_root}/` — never in tracked code, comments, tests, or commit messages.

Update workflow root metadata: `gc.build.plan_path`, `gc.build.plan_status=approved|draft|failed`, `gc.build.plan_summary`. Never ask questions in `autonomous`/`headless` mode. Do not invoke provider-native subagents.

Give every implementation unit a stable ID in its own heading (`### U1: <title>`, `### U2: ...`); decomposition is rejected when the approved plan defines no units.

Front matter must name this run exactly: `workflow.id` = workflow root ID, `producer.stage: plan`, `producer.attempt` = `gc_ops.py resolve-context` `.attempt` (the gate rejects any mismatch).

Gated by `.gc-scripts/checks/build-artifact-valid.sh` (`gc.build.plan.v1`). On `gc.attempt > 1`, read `gc.attempt_log` and repair in place.
