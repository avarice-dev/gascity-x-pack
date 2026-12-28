Deep research lane: run an optional isolated empirical spike or benchmark when requested by `scope.md`.

1. Read root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump` (`gc.context.artifact_root`).
2. Read `"$ARTIFACT_ROOT/scope.md"` and inspect `spike_needed` and `spike_spec` in its YAML frontmatter.
3. **If `spike_needed` is `false`:**
   - Do NOT run any containers or experiments. Write `"$ARTIFACT_ROOT/spike.md"` (`schema: research.spike.v1`, `status: skipped`, `hypothesis: ""`, `verdict: skipped`).
   - Close with `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Spike skipped per scope.md"`.
4. **If `spike_needed` is `true`:**
   - Follow the `docker-tools` skill: use rootless Docker (`--rm --label gc.managed=true --label "gc.agent=${GC_AGENT:-unknown}"`) with bounded timeouts when isolation helps (e.g., untrusted experiments, services, or missing toolchains).
   - For target-repo Python work, use `uv run` (`pyproject.toml` + `uv.lock`); do NOT `pip install` or create `.venv*` on the host.
   - Keep scratch scripts inside `"$ARTIFACT_ROOT/spike-tmp/"`; confirm `git status --porcelain` has zero modifications to tracked files.
   - Write `"$ARTIFACT_ROOT/spike.md"` (`schema: research.spike.v1`, `status: ran`, `hypothesis`, `command_or_env`, `result_summary`, `verdict: confirmed|refuted|inconclusive`) with raw measurements (`>= 30` chars).
   - Close with `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Completed empirical spike (verdict=<verdict>) in $ARTIFACT_ROOT/spike.md"`.
