Run a focused single-pass hybrid (repository + web) investigation answering the scoped research questions.

1. Read root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump` to get `gc.research.artifact_root`, `gc.research.depth`, and `gc.research.output_mode`.
2. Read `"$ARTIFACT_ROOT/scope.md"` (and `"$ARTIFACT_ROOT/context-input.md"` if present).
3. Stay strictly anchored to the scoped questions and `topic`:
   - Investigate **Repository evidence** (relevant source files, configs, docs, tests, git history) when applicable.
   - Investigate **External/web evidence** (primary official documentation, architecture/internals, specs/RFCs, benchmarks, real-world usage). Do not guess volatile external facts from training data. If web access is unavailable or yields no evidence, record that explicitly in `unknowns`.
   - Do NOT drift into unsolicited implementation runbooks, "why not to use X" polemics, or long catalogs of competing alternatives unless `topic` explicitly asks for a comparison or `output_mode == "grill-me"`.
4. Do NOT modify tracked repository files.
5. Write `"$ARTIFACT_ROOT/evidence-light.md"` with exact `research.evidence.v1` YAML frontmatter:
   ```yaml
   ---
   schema: research.evidence.v1
   lane: light-hybrid
   depth: light
   claims:
     - claim: "Concrete, verifiable finding"
       confidence: high # high | medium | low
       source: "path/to/file.ext:42" # or "https://..." or "commit abc1234"
   unknowns:
     - "Any unresolved question or unavailable external source"
   ---
   ```
   - `claims` may be empty `[]` ONLY if `unknowns` explains why no evidence was found.
   - Every `source` must cite a concrete URL (`https://...`), repo file path (`path/to/file.ext` or `path/to/file.ext:line`), or git commit (`commit <sha>`).
   - Follow with structured markdown (`>= 100` chars) organized by scoped question, separating verified observations from inferences.
6. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Wrote light hybrid evidence to $ARTIFACT_ROOT/evidence-light.md"
   ```
