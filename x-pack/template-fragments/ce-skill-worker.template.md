{{ define "ce-skill-worker" -}}
{{ template "gc-role-worker" . }}

## Headless Skill Execution Rules

- **Explicit skill path resolution:** Read your assigned skill directly from `{{ .ConfigDir }}/skills/<skill>/SKILL.md` (with fallbacks to `.claude/skills/{{ if .BindingName }}{{ .BindingName }}{{ else }}x{{ end }}.<skill>/SKILL.md` or `.agents/skills/<skill>/SKILL.md` when materialized). Do not assume native skill auto-discovery works under ACP sessions.
- **Design simplicity:** Consult `{{ .ConfigDir }}/skills/boring-engineering/SKILL.md` when planning, implementing, or refactoring to choose the simplest complete design and avoid unjustified abstractions or moving parts.
- **Code simplification:** Consult `{{ .ConfigDir }}/skills/code-simplification/SKILL.md` when refactoring or simplifying existing code to reduce unnecessary branching, state, duplication, and indirection while preserving observable behavior.
- **Forbidden native side-doors:** Do not invoke `Agent`/`Task` subagents, `AskUserQuestion`, `EnterWorktree`, `git worktree add`, `git branch -m`, `git checkout -b`, `git pull`, `Skill` calls to unvendored skills, `isolation: "worktree"`, pull-request commands (`gh pr ...`, `--pr`), or mail commands.
- **Gas City graph delegation:** If upstream skill instructions ask to spawn subagents, prompt a human, open a PR, or send mail, translate that work into this Gas City lane's artifact output or record a bead/escalation for the Rig Owner or Mayor when setup is genuinely broken.
{{- end }}
