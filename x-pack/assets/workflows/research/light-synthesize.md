Synthesize the light research evidence into a clear, citation-backed write-up matching `gc.research.output_mode`.

1. Read root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump` (`gc.research.artifact_root`, `gc.research.topic`, `gc.research.depth`, `gc.research.output_mode`, `gc.research.slug`).
2. Read `"$ARTIFACT_ROOT/scope.md"`, `"$ARTIFACT_ROOT/evidence-light.md"`, and `"$ARTIFACT_ROOT/context-input.md"` (if present).
3. **Topic fidelity (mandatory):**
   - Answer what the user asked to research directly and thoroughly.
   - Do NOT turn the write-up into an unsolicited implementation runbook, migration checklist, or "reasons not to use X" essay.
   - Do NOT pad with competing alternatives unless `topic` explicitly asks for a comparison or `output_mode == "grill-me"` (brief adjacent context is fine only where it clarifies the topic itself).
4. Write `"$ARTIFACT_ROOT/dossier.md"` conforming strictly to `research.dossier.v1` for the active `output_mode`:
   - **If `output_mode == "report"` (default):**
     ```yaml
     ---
     schema: research.dossier.v1
     topic: "<exact topic>"
     depth: light
     output_mode: report
     slug: "<slug>"
     sources_count: 5 # integer >= 1 matching distinct cited sources
     ---
     ```
     Include ALL six required `## ` top-level sections (each with substantive content `>= 20` chars):
     - `## Executive Summary` — concise framing of the topic and headline discoveries.
     - `## Verified Findings & Evidence` — factual findings tied to concrete file paths, commit SHAs, or URLs.
     - `## Analysis & Synthesis` — clear explanation of how the subject works, key mechanics/patterns, and how it relates to the repo/context (without forcing A-vs-B decisions or an implementation runbook).
     - `## Caveats, Limitations & Related Context` — honest technical limits, gotchas, or operational realities of the subject, plus brief adjacent context only where it sharpens understanding.
     - `## Open Unknowns & Assumptions` — anything not empirically verified or left open.
     - `## Sources & Citations` — deduplicated list of all cited repo files, commits, and URLs.
   - **If `output_mode == "grill-me"`:**
     ```yaml
     ---
     schema: research.dossier.v1
     topic: "<exact topic>"
     depth: light
     output_mode: grill-me
     slug: "<slug>"
     sources_count: 5 # integer >= 1 matching distinct cited sources
     decision_points:
       - id: DP-1
         title: "Short decision title"
         options:
           - "Option A — summary"
           - "Option B — summary"
         recommendation: "Option A (reason)"
     ---
     ```
     Include ALL six required `## ` top-level sections (each with substantive content `>= 20` chars):
     - `## Executive Summary` — concise framing of the topic, key takeaways, and recommended direction.
     - `## Verified Findings & Evidence` — factual findings tied to concrete file paths, commit SHAs, or URLs.
     - `## Decision Matrix` — for each `DP-N`, present options, trade-offs, recommendation, and "what changes if we pick X vs Y" so a future `/grill-me` session can lock in each decision cleanly.
     - `## Risks, Constraints & Non-Goals` — concrete technical/operational constraints, failure modes, and explicit non-goals.
     - `## Open Unknowns & Assumptions` — anything not empirically verified or requiring human judgment.
     - `## Sources & Citations` — deduplicated list of all cited repo files, commits, and URLs.
5. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Wrote light research dossier (output_mode=$OUTPUT_MODE) to $ARTIFACT_ROOT/dossier.md"
   ```
