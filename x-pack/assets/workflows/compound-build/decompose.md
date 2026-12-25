Decompose the approved requirements and plan into executable implementation work units and write `gc.build.decomposition_path` (`schema: gc.build.decomposition.v1`).

**Precedence hierarchy (Rank 1–5):** Canonical `REQUIREMENTS.md` > verbatim user request > approved plan > repo instructions > opinion. Query scoped active requirements via `python3 "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/gc_ops.py" query --repo "$LAUNCHER_ROOT" --compact --paths "<planned-paths>"`. On a Rank-1 conflict, write `plans/requirements-proposals/<slug>.yaml` and fail closed (`gc.failure_class=hard`; no mail, no human gate).

**Convoy minting is deterministic:** Do **NOT** manually run `bd create` to create the implementation convoy. This step's check (`transition.sh`, `gc.transition.action = "mint-convoy"`, `gc.transition.mode = "build"`, pre-check `build-artifact-valid.sh`) validates `decomposition.md` and idempotently mints the convoy and child beads via `gc_ops.py mint-convoy` (writing `gc.input_convoy_id`, `gc.build.implementation_convoy_id`, and `gc.build.work_item_count`).

**Traceability boundary (H1):** Keep `REQ-*`, `TASK-*`, bead, and workflow IDs strictly inside `{artifact_root}/` — never require workers to embed them in tracked code, comments, tests, docs, or commit messages. Only canonical `REQUIREMENTS.md` IDs belong in tracked files when load-bearing.

Record `gc.build.decomposition_path=<absolute path>` via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set`, then close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Decomposition artifact written for deterministic convoy minting"`.

On `gc.attempt > 1`, read errors from `gc.attempt_log` and repair `decomposition.md` in place.
