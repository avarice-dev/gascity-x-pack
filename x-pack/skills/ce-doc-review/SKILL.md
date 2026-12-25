---
name: ce-doc-review
description: Review requirements, plans, or specs with role-specific lenses. Use when improving an existing planning document or during ce-plan's mandatory Markdown review step.
argument-hint: "[mode:headless|mode:non-interactive] [path/to/document.md]"
---

> **Gas City Headless / Autonomous Adapter:**
> - **No interactive side-doors:** Never invoke `AskUserQuestion`, human approval gates, mail, PR creation/commentary (`gh pr ...`, `--pr`), `Agent`/`Task` subagents, `ce-worktree`, `isolation: "worktree"`, `git branch -m` / `git checkout -b` / `git pull origin`, or `.compound-engineering/config.local.yaml`.
> - **Artifact root:** Write all artifacts under `{artifact_root}` (never `/tmp/compound-engineering/`).
> - **Single source of truth:** Respect `docs/REQUIREMENTS.md` (Rank 1) and obey the claimed step's artifact schema.

# Document Review

Help the author finish a sound planning document they can execute against. Find defects that would change the work's outcome or materially hinder execution, apply clearly authorized fixes, and return concise, evidence-backed findings. Judge the document by whether it guides correct work, not by how much detail it contains. An adequate document needs no changes.

Adapted from EveryInc's `compound-engineering` `ce-doc-review` for Gas City's self-contained pack runtime (no external plugin runtimes, no cross-model shell wrappers, no external web uploaders).

## Modes

- **Headless / non-interactive (`mode:headless` or `mode:non-interactive`, or inside any Gas City workflow worker):**
  - Never ask blocking questions or wait for user input.
  - Apply only `gated_auto` mechanical single-file Markdown fixes at confidence `75` or `100` with a concrete `suggested_fix` (e.g. typos, broken internal links, formatting/numbering drift derivable from authoritative text — never meaning-changing edits or new behavioral requirements).
  - Return the structured review summary ending with `Review complete` so `ce-plan` (`../ce-plan/references/plan-handoff.md`) can surface counts and continue.
- **Interactive (direct mayor/rig-owner invocation without `mode:headless` / `mode:non-interactive`):**
  - Present retained findings grouped by bucket (auto-applied fixes, proposed fixes, open decisions, FYI observations) and walk through decisions using the host's question tool (or a numbered list if no question tool is available).

## Phase 1: Intake & Verification

1. **Resolve and verify the path on disk.** If no path is provided in interactive mode, check the repo's `plans/` or `docs/plans/` directory for the most recent Markdown plan. If the target file is missing or unreadable on disk, stop and report the missing path without running reviewers.
2. **Format gate:** `ce-doc-review`'s mutation mechanics are Markdown-only. If the target is `.html`, do not mutate it; return `fixes_applied=0, proposed_fixes_count=0, decisions_count=0, fyi_count=0, skipped_reason="output_format_html"` and `Review complete`.
3. **Classify by content:**
   - Requirements / problem framing only → `requirements`
   - Contains implementation steps, file paths, or rollout plan → `plan`
4. **Populate reviewer context slots** (for `references/subagent-template.md`):
   - `Origin`: read `origin:` or `product_contract_source:` from the document's frontmatter if present; otherwise `none`.
   - `Settled decisions`: extract any `(session-settled: ...)` entries from the document; otherwise `none`.
   - `<prior-decisions>`: on round 1 (or whenever no prior-round dispositions exist in the current session), leave empty / omit. On round 2+ in the same session, list prior-round `Applied`, `Skipped`, and `Deferred` findings with their original quotes so unchanged rejections stay suppressed and applied fixes can be verified on disk.

## Phase 2: Select & Run Review Lenses

Always run the two core lenses, plus any conditional lens whose activation signal matches the document:

| Lens | Prompt file | When to activate |
|---|---|---|
| Coherence | `references/personas/coherence-reviewer.md` | **Always** |
| Feasibility | `references/personas/feasibility-reviewer.md` | **Always** |
| Scope Guardian | `references/personas/scope-guardian-reviewer.md` | Explicit scope boundaries, phases, or non-goals |
| Adversarial | `references/personas/adversarial-document-reviewer.md` | Non-trivial architectural bets, migrations, or rollout risk |
| Security | `references/personas/security-lens-reviewer.md` | Auth, credentials, external inputs, permissions, or untrusted data |
| Design | `references/personas/design-lens-reviewer.md` | User-facing UI/CLI interaction flows or state transitions |
| Product | `references/personas/product-lens-reviewer.md` | New user-facing features, product tradeoffs, or ambiguous goals |

**Execution (Gas City paradigm):**
- **Workflow workers (`ce-plan`, etc.) — worker policy always takes precedence over host tools:** Never dispatch provider-native subagents inside a Gas City workflow worker lane, even if the host exposes a subagent tool. Execute each selected persona lens sequentially in-process using the shared rubric in `references/subagent-template.md` and `references/findings-schema.json`.
- **Mayors and rig owners only (outside workflow worker lanes):** If your host exposes a native subagent tool, you may dispatch the selected personas with bounded parallelism using `references/subagent-template.md` and `references/findings-schema.json`; otherwise run them sequentially in-process.
- Never shell out to external plugin CLIs or cross-model wrapper scripts.

## Phase 3: Synthesize, Apply, and Report

1. **Verify every claim** against the actual document text and codebase on disk.
2. **Honor repeat-review dispositions (round 2+):** When prior-round dispositions are available in the current session, suppress findings whose title and evidence quote match a prior `Skipped`/`Deferred` item on unchanged text, and verify any prior `Applied` fix actually landed in the current file (re-surfacing only if the fix is missing). On round 1 or when no prior history exists, skip this step.
3. **Apply the confidence and autofix bucket mapping** (aligned with `references/subagent-template.md`):
   - `confidence: 0` or `25` → **drop silently**.
   - `confidence: 50` → **`fyi` only** (never auto-apply, never promote to `proposed_fix` or `decision`).
   - `confidence: 75` or `100` (actionable tier):
     - `gated_auto` with a concrete non-empty `suggested_fix` (strictly mechanical, single-file Markdown correction with one right answer that does not change meaning) → apply directly to the target Markdown file and re-read edited hunks to verify clean formatting.
     - `gated_auto` with a concrete non-empty `suggested_fix` (specific, verified fix that changes meaning to deliver the agreed outcome, such as resolving behavior contradictions or adding implied acceptance criteria) → **`proposed_fix`** (do not auto-apply silently; report for author approval).
     - `manual` (unresolved owner choice or missing information) → **`decision`** (report with concrete options).
     - Any `gated_auto` or `gated_auto` finding missing a concrete `suggested_fix` is downgraded to `decision` or dropped if unverified.
4. **Output summary:**
   - Report `fixes_applied`, `proposed_fixes_count`, `decisions_count`, `fyi_count`, and `p0_p1_count`, followed by concise bulleted findings (file/heading, severity, concrete impact, recommended change).
   - End headless/non-interactive runs with the literal line `Review complete`.

## References

- Prompt template & confidence rubric: `references/subagent-template.md`
- Structured findings schema: `references/findings-schema.json`
- Persona prompts: `references/personas/*.md`
