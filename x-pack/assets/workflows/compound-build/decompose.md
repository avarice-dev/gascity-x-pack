Decompose the approved requirements and plan into executable implementation work units and write `gc.build.decomposition_path` (`schema: gc.build.decomposition.v1`).

**Precedence hierarchy (Rank 1–5):** Canonical `REQUIREMENTS.md` > verbatim user request > approved plan > repo instructions > opinion. Query scoped active requirements via `python3 "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/gc_ops.py" query --repo "$LAUNCHER_ROOT" --compact --paths "<planned-paths>"`. On a Rank-1 conflict, write `plans/requirements-proposals/<slug>.yaml` and fail closed (`gc.failure_class=hard`; no mail, no human gate).

**Work-item fidelity (required per item):** Every `work_items` entry MUST cite its approved plan unit via `metadata.plan_unit` (e.g., `U1`, `U2`; must exist in the approved plan when it defines unit IDs) and render all of the following faithfully from the approved plan into the child bead description — never title-only:
- **Objective:** concrete goal of the unit.
- **Observable outcomes:** testable behaviors/results (for non-behavioral/docs/config units, state the explicit non-behavioral reason).
- **Owned paths:** repo-relative files matching `files`.
- **Exclusions:** negative scope / out-of-scope paths or behavior this unit must NOT change.
- **Focused verification:** unit-specific check/test command or `Test expectation: none -- <reason>` for non-behavioral/docs units.

Put the full item body under `### <ITEM-ID>` and **omit** the YAML `description` field so `mint-convoy` passes the full Markdown section verbatim (never write a short YAML `description` that truncates or drops details from `### <ITEM-ID>`).

**Convoy minting is deterministic:** Do **NOT** manually run `bd create` to create the implementation convoy. This step's check (`transition.sh`, `gc.transition.action = "mint-convoy"`, `gc.transition.mode = "build"`, pre-check `build-artifact-valid.sh`) validates `decomposition.md` atomically before creating any convoy or child bead and idempotently mints them via `gc_ops.py mint-convoy` (writes `gc.input_convoy_id`, `gc.build.implementation_convoy_id`, and `gc.build.work_item_count`).

**Traceability boundary (H1):** Keep `REQ-*`, `TASK-*`, bead, and workflow IDs strictly inside `{artifact_root}/` — never require workers to embed them in tracked code, comments, tests, docs, or commit messages. Only canonical `REQUIREMENTS.md` IDs belong in tracked files when load-bearing.

Record `gc.build.decomposition_path=<absolute path>` via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set`, then close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Decomposition artifact written for deterministic convoy minting"`.

On `gc.attempt > 1`, read errors from `gc.attempt_log` and repair `decomposition.md` in place.
