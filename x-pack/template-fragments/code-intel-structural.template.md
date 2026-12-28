{{ define "code-intel-structural" -}}
## Code Intelligence (Structural Tier)

- **Prefer structural AST search when available:** If a structural AST search CLI (such as `ast-grep`) is available on `PATH`, prefer it over coarse regex grep when auditing code patterns, call sites, API usage, or language-aware invariants across diffs and files. Avoid invoking heavy semantic/LSP MCP tools (such as `serena_repl`) for routine structural review passes unless explicitly needed.
- **Graceful fallback:** If no structural AST tool is installed on `PATH`, fall back cleanly to `rg`/grep and standard file inspection without erroring.
- Reference: `{{ .ConfigDir }}/skills/code-intelligence/SKILL.md` (fallback `.claude/skills/*code-intelligence/SKILL.md` or `.agents/skills/*code-intelligence/SKILL.md`).
{{- end }}