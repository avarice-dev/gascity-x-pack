Use the assigned Compound Engineering work skill materialized for this agent.

Implement the approved decomposition inside the shared worktree prepared by `prepare-shared-worktree` (`gc.build.shared_worktree` / `gc.build.shared_branch`) using implementation target {{binding_prefix}}{{implementation_target}}.

Run repo-discovered format/lint/typecheck/test/coverage gates from `gc_ops.py discover-gates` (plus matched `REQUIREMENTS.md` `verify` commands). **NEVER** skip quality gates by claiming a language exception; report `UNCOVERED` categories explicitly. Keep workflow/bead IDs strictly inside `{artifact_root}/`.

Do not invoke provider-native subagents or upstream plugin runtime commands.
