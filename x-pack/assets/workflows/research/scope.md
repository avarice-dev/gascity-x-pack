Scope the research investigation to produce a focused, topic-faithful plan for downstream lanes.

1. Read root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump` to get `gc.research.artifact_root`, `gc.research.topic`, `gc.research.depth`, `gc.research.output_mode`, `gc.research.slug`, `gc.research.run_spike`, and optional `gc.research.context_path`.
2. Read `"$ARTIFACT_ROOT/context-input.md"` if present.
3. Perform quick read-only repository reconnaissance (README, top-level structure, relevant modules/configs, recent git log) so your research questions are grounded in the actual codebase when relevant. Do NOT modify tracked repository files.
4. **Topic fidelity (mandatory):**
   - Anchor every research question directly to `topic` (and `context-input.md` if provided).
   - Do NOT reframe a request to understand X into a debate about whether X is "worth it", do NOT invent unsolicited migration/implementation runbooks, and do NOT broaden the scope into an open-ended catalog of competing alternatives unless `topic` explicitly asks for a comparison or `output_mode == "grill-me"`.
   - Adjacent tools or context may be noted briefly only where they clarify the requested subject itself.
5. Determine `spike_needed` (strict boolean):
   - If `depth == "light"`: MUST be `false`.
   - If `depth == "deep"` and `run_spike == "always"`: MUST be `true`.
   - If `depth == "deep"` and `run_spike == "never"`: MUST be `false`.
   - If `depth == "deep"` and `run_spike == "auto"`: set `true` ONLY when an empirical experiment, benchmark, or compatibility test in rootless Docker would materially resolve an uncertainty; otherwise `false`.
6. Write `"$ARTIFACT_ROOT/scope.md"` with exact `research.scope.v1` YAML frontmatter:
   ```yaml
   ---
   schema: research.scope.v1
   topic: "<exact topic>"
   depth: light # or deep (must match root metadata)
   output_mode: report # or grill-me (must match root metadata)
   slug: "<slug>" # must match root metadata
   questions:
     - "Concrete research question 1?"
     - "Concrete research question 2?"
   # In report mode, leave decision_axes as [] (or omit it).
   # In grill-me mode, decision_axes MUST have >= 1 item:
   decision_axes: []
   spike_needed: false # or true
   # Include spike_spec ONLY when spike_needed is true:
   spike_spec:
     hypothesis: "Testable falsifiable hypothesis"
     method: "Exact isolated experiment/benchmark to run in rootless Docker (timeout, cleanup)"
     success_signal: "Observable metric or pass/fail criterion"
   ---
   ```
   Follow the frontmatter with clear markdown (`>= 50` chars) detailing:
   - Topic framing & repository context observed (staying anchored to what was asked)
   - Repo inspection targets (specific paths/areas, or why repo context is minimal)
   - External/web research targets (primary docs, specs/RFCs, internals, real-world usage/benchmarks of the requested topic)
   - Explicit scope boundaries (what is out of scope — e.g. unsolicited runbooks or unrequested tool comparisons)
   - If `output_mode == "grill-me"`: key decision axes and trade-offs to surface for `/grill-me`
7. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Wrote scope to $ARTIFACT_ROOT/scope.md"
   ```
