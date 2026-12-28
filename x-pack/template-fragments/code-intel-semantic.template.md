{{ define "code-intel-semantic" -}}
## Code Intelligence (Semantic Tier)

- **Prefer semantic/LSP tools when available:** If a semantic code-intelligence tool (such as Serena REPL or another LSP/symbol-graph MCP server) is configured in this session, prefer it over coarse grep for symbol definitions, find-all-references, call/impact tracing, and targeted symbol-level edits.
- **Worktree discipline:** Before querying or editing symbols, explicitly activate/switch the semantic tool's active project root to your exact working directory (e.g., `$WORKTREE` for isolated worktree tasks, or `<rig>` for baseline checkout tasks) — never query or edit the launcher/main checkout from a worktree task, and do not commit tool caches (e.g., `.serena/`) to project repos.
- **Graceful fallback:** If no semantic tool is available or a language server cannot index the repo, fall back cleanly to structural search (`ast-grep` if on `PATH`) and standard file read/search tools.
- Reference: `{{ .ConfigDir }}/skills/code-intelligence/SKILL.md` (fallback `.claude/skills/*code-intelligence/SKILL.md` or `.agents/skills/*code-intelligence/SKILL.md`).
{{- end }}