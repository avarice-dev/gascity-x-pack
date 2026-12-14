Deep research lane: run an optional isolated empirical spike or benchmark when requested by `scope.md`.

1. Read root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump` (`gc.research.artifact_root`, `gc.research.run_spike`).
2. Read `"$ARTIFACT_ROOT/scope.md"` and inspect `spike_needed` and `spike_spec` in its YAML frontmatter.
3. **If `spike_needed` is `false`:**
   - Do NOT run any containers or experiments.
   - Write `"$ARTIFACT_ROOT/spike.md"` with exact `research.spike.v1` frontmatter:
     ```yaml
     ---
     schema: research.spike.v1
     status: skipped
     hypothesis: ""
     verdict: skipped
     ---
     Spike skipped because `scope.md` set `spike_needed: false` (run_spike policy respected).
     ```
   - Close with `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --allow-dirty --outcome pass "Spike skipped per scope.md"`.
4. **If `spike_needed` is `true`:**
   - Follow the `docker-tools` skill strictly:
     - Run any external toolchain, compiler, package install, or benchmark inside rootless Docker with `--rm --label gc.managed=true --label "gc.agent=${GC_AGENT:-unknown}"` and bounded timeouts.
     - Run Python via `uv run` (this repo's `pyproject.toml` + `uv.lock`); do NOT `pip install` or hand-create `.venv*` on the host.
     - Place any scratch scripts inside `"$ARTIFACT_ROOT/spike-tmp/"` (never pollute tracked repo files) and clean up all containers/networks/volumes before finishing.
     - Verify `git status --porcelain` has zero modifications to tracked repository files.
   - Write `"$ARTIFACT_ROOT/spike.md"` with exact `research.spike.v1` frontmatter:
     ```yaml
     ---
     schema: research.spike.v1
     status: ran
     hypothesis: "<hypothesis from scope.md>"
     command_or_env: "<exact docker/host command and image used>"
     result_summary: "<concise quantitative or pass/fail outcome>"
     verdict: confirmed # confirmed | refuted | inconclusive
     ---
     ```
     Follow with markdown (`>= 30` chars) containing raw observed measurements, commands, and interpretation.
   - Close with `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --allow-dirty --outcome pass "Completed empirical spike (verdict=<verdict>) in $ARTIFACT_ROOT/spike.md"`.
