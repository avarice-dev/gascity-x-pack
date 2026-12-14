Implement this Compound Engineering item with {{binding_prefix}}{{implementation_target}}.

Read `work_dir` from the source anchor, validate that it is an absolute existing
git worktree, set `WORKTREE` to that path, and `cd "$WORKTREE"` before reading
or editing source files. If `work_dir` is missing, invalid, or points at the
launcher checkout, fail before editing. `gc.work_dir` is the launcher rig root,
not the implementation worktree; do not edit, test, or commit in the launcher
checkout.

Use the installed ce-work guidance as the implementation prompt for this Gas
City lane. Implement only the owned source anchor boundary, run focused
verification from inside the worktree, then make a focused commit in the
worktree (`git add` the changed files and `git commit`). The inherited
`close-source-anchor` step fails closed when the worktree has no implementation
commit, so uncommitted edits are a failed implementation, not a pass. Resolve the artifact root (`{{artifact_root}}` if non-empty, else `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" get gc.build.artifact_root` / `gc.var.artifact_root`, or `"${GC_RIG_ROOT:-${GC_DIR}}/plans/build"`). If the resolved path is relative, anchor it to `"${GC_RIG_ROOT:-${GC_DIR}}"` (never to `$WORKTREE`) before writing an implementation summary to `<artifact-root>/task-<source-anchor-id>-summary.md`. Record the absolute summary
path on the workflow root bead via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set "gc.implementation.summary_path=<abs-path>"`
(required by `build-artifact-valid.sh`), on this implement step (`--meta gc.implementation.summary_path=<abs-path>`),
and on the source anchor alongside the focused commit hash, changed files, and
verification result.

Close this step via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass --meta "gc.implementation.summary_path=<abs-path>" "<summary>"`
only after the work is implemented, verified, and committed.

Do not invoke provider-native subagents. Leave the source anchor open for the
close-source-anchor step.

Artifact validation: this step is gated by `.gc-scripts/checks/build-artifact-valid.sh`, which validates the summary recorded at `gc.implementation.summary_path` (fallbacks `gc.build.implementation_summary_path`, then `gc.var.summary_path`) against schema `gc.build.implementation-summary.v1`. On repair attempts (`gc.attempt` greater than 1), read the validator errors from `gc.attempt_log` on the validation loop control bead (the dependent of this step bead) and repair the summary in place instead of rewriting it. Two bounded repair attempts follow the first failure; exhausting them closes this stage with `gc.outcome=fail` and machine-readable validation errors that block downstream stages. Never ask questions in headless mode; record unresolved ambiguity inside the summary.
