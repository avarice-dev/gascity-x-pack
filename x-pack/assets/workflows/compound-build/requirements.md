Use the assigned Compound Engineering brainstorm skill materialized for this agent (`{{.ConfigDir}}/skills/...` or `.claude/skills/`/`.agents/skills/`).

**Precedence hierarchy (Rank 1–5):**
1. Canonical `docs/REQUIREMENTS.md` (or explicit `root-legacy` `REQUIREMENTS.md`) — immutable ground truth.
2. Verbatim user request (`gc.build.user_request_path`).
3. Approved plan / decomposition artifacts inside `{artifact_root}/`.
4. Repo instructions (`AGENTS.md` / `CLAUDE.md` / `README.md`).
5. Reviewer/agent opinion.

Inject active requirements before drafting:
`python3 "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/gc_ops.py" query --repo "$LAUNCHER_ROOT" --compact`

If the request conflicts with Rank 1 (`REQUIREMENTS.md`), do **NOT** edit `REQUIREMENTS.md`, send mail, or create a human gate. Write a proposal file under `plans/requirements-proposals/<slug>.yaml` describing the proposed amendment, then fail closed via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome fail --meta gc.failure_class=hard "Rank-1 REQUIREMENTS.md conflict; proposal written"`.

**Workflow adapter & traceability boundary (H1):** Write lean `gc.build.requirements.v1` Markdown (`Summary`, `Requirements`, `Scope Boundaries` — no agile `W6H`/`User Stories`/`OQ-*` explosion) to `gc.build.requirements_path`. Keep `REQ-*`, `US-*`, `OQ-*`, `TS-*`, bead, and workflow IDs strictly inside `{artifact_root}/` — never in tracked source, tests, docs, or commit messages. Only canonical `REQUIREMENTS.md` IDs (`SYS-*`, `NG-*`, `<COMP>-*`) belong in tracked files when load-bearing.

Update workflow root metadata: `gc.build.requirements_path`, `gc.build.requirements_status=approved|draft|failed`, `gc.build.requirements_summary`. Never ask questions in `autonomous`/`headless` mode; record assumptions explicitly. Do not invoke provider-native subagents.

Front matter must name this run exactly: `workflow.id` = workflow root ID, `producer.stage: requirements`, `producer.attempt` = `gc_ops.py resolve-context` `.attempt` (the gate rejects any mismatch).

Gated by `.gc-scripts/checks/build-artifact-valid.sh` (`gc.build.requirements.v1`). On `gc.attempt > 1`, read `gc.attempt_log` and repair in place.
