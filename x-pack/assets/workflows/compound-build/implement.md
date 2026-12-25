Use the assigned Compound Engineering work skill materialized for this agent.

Implement the approved decomposition using drain policy {{drain_policy}}, implementation target {{binding_prefix}}{{implementation_target}}, artifact root, and summary path supplied by the workflow. Work only on the assigned convoy members routed to this stage.

Run repo-discovered format/lint/typecheck/test/coverage gates from `gc_ops.py discover-gates` (plus matched `REQUIREMENTS.md` `verify` commands). **NEVER** skip quality gates by claiming a language exception; report `UNCOVERED` categories explicitly. Keep workflow/bead IDs strictly inside `{artifact_root}/`.

Do not invoke provider-native subagents or upstream plugin runtime commands.
