Use the assigned Compound Engineering code-review synthesis skill. Review lane routing, `delta.diff` isolation, `findings-mechanics`, `review-ledger`, and synthesis are driven by the formula graph.

Required review fixes are handled by the single `apply-review-findings` lane with implementation target {{binding_prefix}}{{implementation_target}}.

Do not invoke provider-native subagents or upstream plugin runtime commands.

The terminal code-review step writes the review report to `<artifact_root>/review-report.md` (`gc.context.artifact_root`) before closing with `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "<concise summary>"`.

Gated by `.gc-scripts/checks/build-artifact-valid.sh` (`gc.build.review.v2`). On `gc.attempt > 1`, read `gc.attempt_log` and repair in place.
