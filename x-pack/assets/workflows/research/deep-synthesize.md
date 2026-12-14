Synthesize all four deep research lanes into a comprehensive, citation-backed write-up matching `gc.research.output_mode`.

1. Read root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump` (`gc.research.artifact_root`, `gc.research.topic`, `gc.research.depth`, `gc.research.output_mode`, `gc.research.slug`).
2. Read ALL upstream artifacts:
   - `"$ARTIFACT_ROOT/scope.md"`
   - `"$ARTIFACT_ROOT/context-input.md"` (if present)
   - `"$ARTIFACT_ROOT/evidence-repo.md"`
   - `"$ARTIFACT_ROOT/evidence-web.md"`
   - `"$ARTIFACT_ROOT/evidence-risks.md"`
   - `"$ARTIFACT_ROOT/spike.md"`
3. Reconcile conflicting findings explicitly (never paper over disagreements between repo observations, external evidence, caveats, and spike results).
4. **Topic fidelity (mandatory):**
   - Stay directly anchored to `topic` — explain what was discovered clearly and thoroughly.
   - Do NOT invent unsolicited implementation runbooks, migration checklists, or rollout plans unless `topic` explicitly asks for one.
   - Do NOT turn a request to understand X into a referendum on whether X is "worth it", and do NOT pad with long lists of competing alternatives unless `topic` explicitly asks for a comparison or `output_mode == "grill-me"`.
5. Write `"$ARTIFACT_ROOT/dossier.md"` conforming strictly to `research.dossier.v1` for the active `output_mode`:
   - **If `output_mode == "report"` (default):**
     ```yaml
     ---
     schema: research.dossier.v1
     topic: "<exact topic>"
     depth: deep
     output_mode: report
     slug: "<slug>"
     sources_count: 10 # integer >= 1 matching distinct cited sources
     ---
     ```
     Include ALL six required `## ` top-level sections (each with substantive content `>= 20` chars):
     - `## Executive Summary` — concise framing of the topic, headline discoveries, and spike outcome (if run).
     - `## Verified Findings & Evidence` — synthesized factual findings from repo, web, and empirical spike, every claim tied to concrete file paths, commit SHAs, or URLs.
     - `## Analysis & Synthesis` — clear, thorough explanation of how the subject works, key mechanics/patterns, and relevance to the repo/context (without forcing A-vs-B decisions or an implementation runbook).
     - `## Caveats, Limitations & Related Context` — honest technical limitations, gotchas, and operational realities of the subject, plus brief adjacent context only where it sharpens understanding.
     - `## Open Unknowns & Assumptions` — unresolved questions, unavailable sources, and open areas.
     - `## Sources & Citations` — deduplicated list of all cited repo files, commits, and URLs.
   - **If `output_mode == "grill-me"`:**
     ```yaml
     ---
     schema: research.dossier.v1
     topic: "<exact topic>"
     depth: deep
     output_mode: grill-me
     slug: "<slug>"
     sources_count: 10 # integer >= 1 matching distinct cited sources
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
     - `## Executive Summary` — concise framing, headline findings, spike verdict (if run), and recommended direction.
     - `## Verified Findings & Evidence` — synthesized factual findings from repo, web, and empirical spike, every claim tied to concrete file paths, commit SHAs, or URLs.
     - `## Decision Matrix` — structured around each `DP-N` for a future `/grill-me` session: options, concrete trade-offs, recommendation, and "what changes if we pick X vs Y" (so locked decisions feed cleanly into `compound-build`).
     - `## Risks, Constraints & Non-Goals` — steelmanned counter-arguments, failure modes, security/ops burdens, and explicit non-goals.
     - `## Open Unknowns & Assumptions` — unresolved questions, unavailable sources, and judgment calls left for the human.
     - `## Sources & Citations` — deduplicated list of all cited repo files, commits, and URLs.
6. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Synthesized deep research dossier (output_mode=$OUTPUT_MODE) to $ARTIFACT_ROOT/dossier.md"
   ```
