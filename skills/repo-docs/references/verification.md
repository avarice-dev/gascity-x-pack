# Verification gates

Run these checks before considering documentation work complete. They are
ordered cheapest-first.

## 1. Repo-native gates (discover and run first)

Before finishing, inspect the repository for existing documentation or lint
checks (for example in `Makefile`, `package.json`, `pyproject.toml`,
`.github/workflows/`, or `scripts/`) and run any that apply:

- Doc link checkers or markdown linters
- Schema/CLI/API doc freshness or regeneration checks (if you touched source
  comments or templates that feed generated docs)
- Diagram render commands (if the repo compiles diagram sources to SVG/PNG)
- Lightweight unit tests if you edited code snippets or examples backed by
  tested scripts

## 2. Universal checks (always run, even when no repo gate exists)

Even when a repo has no dedicated doc CI gate, verify all of the following on
every touched document:

- **Every relative link resolves on disk.** Check every `[text](path)` and
  `[text](path#anchor)` in touched files (outside fenced code blocks). Confirm
  the target file exists and any `#anchor` matches an actual heading in the
  target file.
- **No orphaned canonical docs.** Every document in `architecture/` (or the
  repo's canonical doc directories) is linked from `README.md` or the
  canonical overview (`architecture/overview.md`), and every archived doc is
  indexed in `docs/archive/README.md` if an archive exists.
- **Code and config fences parse.** Validate JSON, TOML, YAML, or other
  structured config fences where practical (e.g. `uv run python -c 'import tomllib...'`
  or `json.loads`). Don't ship a fence that would fail to parse.
- **Heading hierarchy is clean.** One `# H1` per standard Markdown document
  (or none if the repo uses frontmatter `title` as H1), no skipped levels, and
  scan fence-aware so `#` comments inside code blocks are not mistaken for
  headings.
- **Mermaid / image diagrams are valid.** Check Mermaid syntax for unquoted
  special characters in labels; for rendered image/SVG diagrams, inspect the
  rendered output visually and confirm descriptive `alt` text is present.
- **Archive boundary respected.** Confirm `docs/archive/` was not rewritten
  unless explicitly requested, and no canonical doc silently links to deleted
  paths.

## 3. Moving, merging, or archiving a document

Removing, renaming, or archiving a page breaks inbound links and code-comment
references. Do all of:

1. **Rewrite inbound links** — search the entire repo (`rg`) for the old path
   and update every link in canonical docs (`README.md`, `architecture/`,
   module `README.md`s, etc.).
2. **Update index pages** — update `README.md`, `architecture/overview.md`, and
   (if archiving) `docs/archive/README.md`.
3. **Fix link text** — if a link's label named the old title or section, update
   the label too, and deduplicate links that now point to the same target.
4. **Record a legacy-path mapping** — if inline source code comments or
   external notes still cite the old path, add an entry to the legacy-path
   mapping table in `docs/archive/README.md` (or the repo's archive index)
   rather than churning unrelated source files.
