{{ define "code-intel-structural" -}}
## Code Intelligence (Structural Tier)

- **Prefer structural AST search when available:** If a structural AST search CLI (such as `ast-grep`) is available on `PATH`, prefer it over coarse regex grep when auditing code patterns, call sites, API usage, or language-aware invariants across diffs and files. Avoid invoking heavy semantic/LSP MCP tools (such as `serena_repl`) for routine structural review passes unless explicitly needed.
- **Avoid false-negative traps:** Always confirm any **zero-match** `ast-grep` result with `rg`/grep before concluding a pattern is absent. In **Go**, bare call-pattern shorthand (e.g., `$X.Update($M)`, `fmt.Sprintf($$$A)`, `pkg.New($A)`) can silently match 0 results — use the YAML/inline rule form for Go call expressions. Note that `ast-grep` is untyped and does not parse assembly files.
- **Graceful fallback:** If no structural AST tool is installed on `PATH`, fall back cleanly to `rg`/grep and standard file inspection without erroring.
- Reference: `{{ .ConfigDir }}/skills/code-intelligence/SKILL.md` (fallback `.claude/skills/*code-intelligence/SKILL.md` or `.agents/skills/*code-intelligence/SKILL.md`).
{{- end }}