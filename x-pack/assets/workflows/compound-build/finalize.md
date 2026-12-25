Use the assigned Compound Engineering final synthesis skill. Finalization lane delegation is defined by the formula graph; this stage records artifact inventory, deterministic review-ledger verification, and final synthesis.

**`write_compound_docs` gate (H4):** Do NOT create unsolicited `docs/solutions/` entries or mutate `AGENTS.md`/`CLAUDE.md`/`CONCEPTS.md`. Only if `gc.var.write_compound_docs == "true"`, distilled solution notes may be written strictly under `docs/solutions/`.

Do not invoke provider-native subagents or upstream plugin runtime commands.

Gated by `.gc-scripts/checks/build-artifact-valid.sh` (`gc.build.final-report.v1`). On `gc.attempt > 1`, read `gc.attempt_log` and repair in place.
