---
name: repo-docs
description: >-
  House style and workflow conventions for writing, editing, simplifying,
  restructuring, or reviewing repository documentation. Use this whenever you
  create, edit, audit, or review README files, architecture docs, module guides,
  reference docs, or supporting docs — including requests like "fix the docs",
  "simplify the docs", "sweep the docs", "rename X across the docs", or
  "update documentation". Defines prose doctrine, terminology consistency,
  emphasis and diagram standards, respect for the repository's existing
  documentation structure, the rule that generated docs are edited at their
  source, and the verification gates (loss-check, fact-check, link/fence checks)
  required before docs work is done.
---

# Writing and maintaining repository docs

This is the house style for repository documentation. The goal is docs that
motivate before they jargon, say the same thing the same way everywhere, show
concepts as pictures, tables, and snippets instead of walls of prose, preserve
the repository's established structure, and never drift from the code. Apply it
to any document you create, edit, or review.

## 1. Canonical model and glossary

Every repository should have **one authoritative overview** (typically
`architecture/overview.md`, or the repo's designated overview document) that
introduces the core concepts, shared glossary, and how the parts connect.

- Define shared domain terms once in the glossary and use them consistently
  across all canonical documents.
- Other pages **link to the canonical overview** rather than re-deriving the
  whole model or re-defining shared terms.
- State the high-level relationship backbone only where it helps orient the
  reader; don't repeat it on every page.

## 2. Terminology consistency

Settled project terms must be used the same way everywhere in canonical docs.
Before editing, check the repository's overview/glossary and existing canonical
docs for established terms.

- Keep prose terms consistent (don't alternate between synonyms for the same
  concept on the same page or across sibling docs).
- Avoid internal shorthand, unexplained acronyms, or insider jargon in
  user-facing or architecture prose — keep the plain principle, drop the
  acronym, or define it in the glossary.
- When you **rename a concept across the corpus**, follow
  [references/terminology.md](references/terminology.md) for the
  prose-vs-literal discipline: rename the concept in prose, and preserve literal
  program output, JSON/API fields, config keys, CLI flags, code identifiers,
  and generated files.

## 3. Content stance

- **Docs describe the current system, not the project's history.** Keep
  development archaeology, dated reviews, design rounds, and superseded briefs
  out of canonical docs. Delete obsolete drafts outright rather than hoarding
  them under unsolicited `docs/archive/` directories; keep an archive only when
  the repository explicitly maintains one. Only include migration or historical
  framing when the page's explicit purpose is migration or post-mortem history.
- **Remediation runbook:** For bringing an existing repository back to a
  verified baseline grounded in `docs/REQUIREMENTS.md`, see
  [references/remediation-playbook.md](references/remediation-playbook.md).
- **Motivate before you mechanize.** Lead a page or section with the problem it
  solves and the outcome, then the solution, then the mechanics. Don't open on
  vocabulary.
- **Lead with concrete facts.** State what the system actually does, its real
  trade-offs, and its verified limits rather than vague positioning or hedge
  claims.
- **One concrete example beats three abstract sentences.** Where you assert a
  behavior or capability, show a tangible instance, command, or diagram.

## 4. Information architecture and repository structure

**Respect the repository's existing documentation layout.** Do not reorganize
directories or impose an external documentation framework (such as Mintlify,
Docusaurus, or Sphinx) unless the repository already uses it or the user
explicitly asks to migrate.

The standard repository layout (default for new projects and preserved where
already established) separates current canonical docs from supporting material
and historical archives:

| Location | Role | Maintenance rule |
|---|---|---|
| `README.md` (repo root) | Entry point: what the project is, current status/outcome, links to canonical docs, repository layout table, local-only/environment notes, and quick start. | Keep concise and current; link into `architecture/` and module READMEs for depth. |
| `architecture/` | Canonical architecture and subsystem documents — `overview.md` (concepts, glossary, high-level diagram, reading order, known limitations) plus one focused doc per major subsystem. | Primary source of truth for how the system works. Keep tightly aligned with the code. |
| `<module>/README.md` | Module-local usage, commands, configuration, and test instructions for a self-contained package or subsystem. | Keep focused on operating/testing that module; link to `architecture/` for cross-cutting design. |
| `docs/` | Supporting reference material: external specs/manuals, read-only non-Markdown reference inputs (`*.pdf`, `docs/specs/*`), `docs/evidence/` (study notes and measurements cited by code/docs), and `docs/archive/` (dated historical designs, reviews, and briefs). | Treat non-Markdown specs/binaries (`*.pdf`, `docs/specs/*`) as read-only inputs. `docs/archive/` is **historical record** — clearly label it as non-canonical, keep `docs/archive/README.md` indexed (with a legacy-path mapping if files moved), and do not rewrite archived history to match later code. |
| `plans/` (or workflow artifact dirs) | Per-initiative planning, decomposition, and review artifacts. | Not canonical documentation; exclude from routine doc sweeps unless explicitly requested. |

Structural rules across all canonical docs:

- **Every index page stays accurate.** `README.md`, `architecture/overview.md`,
  and `docs/archive/README.md` (or any section index) must list every sibling
  or child doc with an accurate one-line summary and working relative link.
- **One document, one purpose.** A page that tries to be both a quick start and
  an exhaustive specification does neither — split or link to the owning doc.
- **Keep the repository layout map in `README.md`** (and summarized in
  `architecture/overview.md` if needed), not duplicated across every subsystem
  doc.

## 5. Prose doctrine — cut words, sharpen points

Most bloat is information stored in the wrong medium. Move it to a cheaper
carrier, then delete what isn't pulling weight. Every canonical page should
**stand alone** — a reader landing cold needs no previous page.

**Convert** (move load off prose):
- A relationship, architecture, or sequence → a **diagram** (reuse an existing
  one or author a concise new one — see §7).
- A set of parallel options, fields, commands, or comparisons → a **table**.
- "You do X, which does Y" narration → an **annotated code, CLI, or config
  snippet** (show the artifact, comment it).
- Edge cases and deep mechanics → a native Markdown `<details>` block, or move
  them to a dedicated subsystem/reference doc and link to it. Keep the 80%
  inline.

**Delete** (the load was fake):
- Throat-clearing openers ("In this section we'll…", "This document aims to…").
- Hedge chains ("generally / typically / in most cases").
- Restatement (said → explained → summarized: keep the sharpest version).
- Narrating an artifact that a snippet or table immediately below already shows.
- Adjectives standing in for evidence.

**Write for the reader, not about the edit.** No meta-commentary, no asides
signposts; use a positive invitation instead ("For usage and test commands, see
[module/README.md](module/README.md)").

**Standalone, not sequential.** Use consistent examples across docs, but never
depend on reading order — give each page a one-line self-contained framing, and
deduplicate shared concepts by **linking** to the owning document instead of
re-explaining them.

When running a deliberate **simplification pass** over a doc or the whole
corpus, follow [references/simplification.md](references/simplification.md):
the per-page loop (measure → convert/delete → verify) and the two guardrails
that keep a trim honest — a **loss-check** (don't drop a fact that lives
nowhere else) and a **fact-check** (don't let trimmed or rewritten prose drift
from the code).

## 6. Emphasis and formatting

- **Bold** *names a term* on first mention only — the anchor the reader should
  catch. *Italic* marks a *property or contrast*. Keep emphasis to ~1–2 marks
  per paragraph, never apply both bold and italic to the same phrase, and never
  re-emphasize a term already introduced.
- Use standard GitHub-Flavored Markdown (`.md`) unless the repository uses a
  different format:
  - One `# H1` title at the top of each Markdown document, followed by `##` /
    `###` hierarchy (no skipped heading levels). If a repo uses frontmatter
    `title` as its H1 (e.g. a static doc site), follow that repo's convention
    and omit body `# H1`.
  - Relative links with explicit file paths that resolve on disk (e.g.
    `[Overview](architecture/overview.md)` or `[overview.md](overview.md)`).
  - Fenced code blocks always carry a language tag (`bash`, `python`, `json`,
    `toml`, `yaml`, `mermaid`, etc.).
  - Use blockquotes (`>`) and `<details>` sparingly so callouts keep their
    weight.

## 7. Diagrams

- Prefer **Mermaid** (` ```mermaid `) for architecture, data flow, and
  workflow diagrams in Markdown repos — it stays diffable, versioned, and
  renders natively in GitHub and most viewers. If the repository already uses
  another diagram tool (e.g. Excalidraw, Graphviz, PlantUML), follow the repo's
  existing convention and commit both source and rendered output.
- **Keep labels short and let them fit.** A two-line `"Name / role"` beats a
  sentence crammed into a node. Quote Mermaid labels that contain parentheses,
  brackets, or punctuation.
- For rendered image/SVG diagrams, **rasterize and visually inspect them**
  (text overflow and clipping are invisible in a text diff) and always include
  descriptive `alt` text.
- Prefer reusing or updating an existing diagram over adding a duplicate one.

## 8. Generated content is edited at its source

Never hand-edit a generated documentation file (auto-generated CLI references,
OpenAPI/JSON schemas, config tables, or API docs emitted from code comments).
Instead, edit the source comments/templates, re-run the repository's generator
command, and commit the source and regenerated output together.

## 9. Verify before you call it done

Run the checks in [references/verification.md](references/verification.md):

- Run any repo-native documentation, link, schema, or lint gates (check
  `Makefile`, `package.json`, `pyproject.toml`, CI workflows, or scripts).
- Confirm every relative link and `#anchor` resolves on disk.
- Confirm every code/config fence (`json`, `toml`, `yaml`, etc.) is syntactically
  valid and every cited command/flag/path matches the current codebase.
- Confirm no canonical doc is orphaned from its parent index (`README.md`,
  `architecture/overview.md`, etc.).
- When moving or archiving a doc, rewrite all inbound links across canonical
  docs, update index pages, and record a legacy-path mapping if code comments
  or external references still cite the old path.

## 10. Review and commit discipline

- **Small, reviewable batches.** Edit **1–2 docs per commit/unit** so diffs
  stay easy to review and steer. Never reflow untouched prose — it buries the
  real change in the diff.
- **Separate concerns.** Keep documentation-only commits separate from code
  changes, and keep archive/move commits separate from prose rewrites where
  practical.
- **Review before push.** Present diffs (and any rendered diagrams) for review;
  do not push or merge to the default branch without explicit approval.
