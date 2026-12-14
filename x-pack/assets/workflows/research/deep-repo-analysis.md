Deep research lane: analyze repository architecture, constraints, existing patterns, git history, and test coverage relevant to the scoped topic.

1. Read root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump` (`gc.research.artifact_root`, `gc.research.depth`, `gc.research.output_mode`).
2. Read `"$ARTIFACT_ROOT/scope.md"` (and `"$ARTIFACT_ROOT/context-input.md"` if present).
3. Inspect relevant repository code, configs, tests, docs, and git history. Do NOT modify tracked repository files.
4. Stay anchored to the scoped topic:
   - Document concrete internal facts relevant to the topic (existing conventions, coupling, compatibility boundaries, reusable building blocks, or why a topic is mostly external to the repo).
   - Do NOT invent unsolicited migration runbooks or implementation plans unless `topic` explicitly asks for one.
5. Write `"$ARTIFACT_ROOT/evidence-repo.md"` with exact `research.evidence.v1` YAML frontmatter (`lane: repo-analysis`, `depth: deep`):
   ```yaml
   ---
   schema: research.evidence.v1
   lane: repo-analysis
   depth: deep
   claims:
     - claim: "Concrete repository finding"
       confidence: high # high | medium | low
       source: "path/to/file.ext:42" # or "commit abc1234"
   unknowns:
     - "Any open repository ambiguity"
   ---
   ```
   Follow with structured markdown (`>= 100` chars) covering observed repository architecture, constraints, and how they relate to the scoped questions.
6. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Wrote repo analysis evidence to $ARTIFACT_ROOT/evidence-repo.md"
   ```
