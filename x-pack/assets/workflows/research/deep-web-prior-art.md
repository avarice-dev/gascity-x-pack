Deep research lane: investigate primary external documentation, design/internals, real-world usage, RFCs, and benchmarks for the scoped topic.

1. Read root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump` (`gc.research.artifact_root`, `gc.research.depth`, `gc.research.output_mode`).
2. Read `"$ARTIFACT_ROOT/scope.md"` (and `"$ARTIFACT_ROOT/context-input.md"` if present).
3. Search external web sources, primary official documentation, architecture/internals write-ups, standards/RFCs, benchmarks, and real-world case studies. Never guess volatile versions, APIs, or benchmarks from training data. If web search is unavailable or yields no evidence, record that explicitly in `unknowns`. Do NOT modify tracked repository files.
4. **Topic fidelity (mandatory):**
   - Go deep on the subject requested in `topic` (how it works, ecosystem, capabilities, real-world evidence).
   - Only compare competing alternatives if `topic` explicitly asks for a comparison or `output_mode == "grill-me"`. Brief mentions of adjacent tools/concepts are fine only where they help explain the subject itself.
   - Do NOT turn the investigation into an unsolicited setup runbook or an essay arguing against the subject.
5. Write `"$ARTIFACT_ROOT/evidence-web.md"` with exact `research.evidence.v1` YAML frontmatter (`lane: web-prior-art`, `depth: deep`):
   ```yaml
   ---
   schema: research.evidence.v1
   lane: web-prior-art
   depth: deep
   claims:
     - claim: "Concrete external finding or benchmark"
       confidence: high # high | medium | low
       source: "https://example.com/docs (accessed 2026-12-12)"
   unknowns:
     - "Any unverified external detail or unavailable source"
   ---
   ```
   Follow with structured markdown (`>= 100` chars) synthesizing primary documentation, design mechanics, real-world evidence, and (only when requested or in `grill-me` mode) candidate comparisons with full URLs.
6. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Wrote web prior-art evidence to $ARTIFACT_ROOT/evidence-web.md"
   ```
