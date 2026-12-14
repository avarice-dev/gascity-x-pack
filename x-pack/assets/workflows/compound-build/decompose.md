Decompose the approved requirements and plan into executable implementation work units.

Convert the approved requirements and plan into executable work units. The
decomposition must preserve traceability back to the plan, create or identify
the implementation beads that will form the implementation convoy, and avoid
implementation choices not already supported by the approved artifacts.

Create a new implementation convoy for the work units. Do not reuse the source
or launch convoy from `gc.var.convoy_id`; that convoy only carried the original
workflow request. The implementation convoy must contain only the runnable work
unit beads that the drain stage should execute.

Record the implementation convoy ID and decomposition path on the workflow root bead using `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set`:

`"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set "gc.input_convoy_id=<implementation-convoy-id>" "gc.build.implementation_convoy_id=<implementation-convoy-id>" "gc.build.decomposition_path=<absolute path>"`

Verify the recorded implementation convoy is not the original launch/source convoy.

Before finishing this step, close it with `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "<concise reason>"` (never pass a bead ID to `finish-work`).

Artifact validation: this stage is gated by `.gc-scripts/checks/build-artifact-valid.sh`, which validates the artifact recorded at `gc.build.decomposition_path` (fallback `gc.var.decomposition_path`) against schema `gc.build.decomposition.v1`. On repair attempts (`gc.attempt` greater than 1), read the validator errors from `gc.attempt_log` on the validation loop control bead (the dependent of this step bead) and repair the artifact in place instead of rewriting it. Two bounded repair attempts follow the first failure; exhausting them closes this stage with `gc.outcome=fail` and machine-readable validation errors that block downstream stages. Never ask questions in autonomous or headless mode; record unresolved ambiguity inside the artifact.
