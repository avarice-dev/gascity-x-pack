Deep research lane: surface concrete technical limitations, operational caveats, edge cases, and practical realities of the scoped topic.

1. Read root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump` (`gc.research.artifact_root`, `gc.research.depth`, `gc.research.output_mode`).
2. Read `"$ARTIFACT_ROOT/scope.md"` (and `"$ARTIFACT_ROOT/context-input.md"` if present).
3. Inspect relevant repo files/configs and external evidence with calibrated judgment:
   - **In `report` mode (default):** Focus on concrete technical limits, known gotchas, failure modes, edge cases, and operational realities *of the subject being researched*. Do NOT turn this into a "50 reasons X isn't worth it" argument, do NOT lecture the user away from the topic, and do NOT catalog competing alternatives unless `topic` explicitly asks for a comparison.
   - **In `grill-me` mode (or when `topic` explicitly asks for a comparison):** Also steelman counter-arguments and trade-offs across the candidate options under consideration.
   - Do NOT modify tracked repository files.
4. Write `"$ARTIFACT_ROOT/evidence-risks.md"` with exact `research.evidence.v1` YAML frontmatter (`lane: risks-tradeoffs`, `depth: deep`):
   ```yaml
   ---
   schema: research.evidence.v1
   lane: risks-tradeoffs
   depth: deep
   claims:
     - claim: "Concrete limitation, caveat, or failure mode"
       confidence: medium # high | medium | low
       source: "path/to/file.ext:18" # or "https://..." or "commit abc1234"
   unknowns:
     - "Caveat or edge case needing empirical validation"
   ---
   ```
   Follow with structured markdown (`>= 100` chars) organizing verified limitations, operational caveats, and practical edge cases (plus option counter-arguments only in `grill-me` mode or explicit comparisons).
5. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Wrote limitations and caveats evidence to $ARTIFACT_ROOT/evidence-risks.md"
   ```
