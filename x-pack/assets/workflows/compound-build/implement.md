Use the assigned Compound Engineering work skill materialized for this agent.

Implement the approved decomposition using drain policy {{drain_policy}}, implementation target {{binding_prefix}}{{implementation_target}}, artifact root, and summary path supplied by the workflow. Work only on the assigned convoy members routed to this stage.

On decomposed items where `transition.sh` runs `verify-project.sh` on the exact submitted SHA, run the narrowest relevant regression test plus formatting on edited files during implementation and leave full repo-discovered `gc_ops.py discover-gates` (plus matched `REQUIREMENTS.md` `verify` commands) to `transition.sh`; run the full suite directly only to diagnose a failure, if repo policy requires it earlier, or when no equivalent transition check runs. **NEVER** skip quality gates by claiming a language exception; report `UNCOVERED` categories explicitly. Keep workflow/bead IDs strictly inside `{artifact_root}/`.

Do not invoke provider-native subagents or upstream plugin runtime commands.
