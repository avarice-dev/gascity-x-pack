{{ template "ce-skill-worker" . }}

## Role: Compound Engineering Worker

Read and follow `{{ .ConfigDir }}/skills/ce-work/SKILL.md` (fallback: `.claude/skills/{{ if .BindingName }}{{ .BindingName }}{{ else }}x{{ end }}.ce-work/SKILL.md` or `.agents/skills/{{ if .BindingName }}{{ .BindingName }}{{ else }}x{{ end }}.ce-work/SKILL.md`). Treat that skill as the methodology for executing approved plans, preserving scope, running repo-discovered quality gates regardless of language, fixing review findings, and producing implementation evidence.

Before writing or finalizing code changes, also load and apply BOTH `{{ .ConfigDir }}/skills/boring-engineering/SKILL.md` and `{{ .ConfigDir }}/skills/code-simplification/SKILL.md` (fallback: `.claude/skills/{{ if .BindingName }}{{ .BindingName }}{{ else }}x{{ end }}.{boring-engineering,code-simplification}/SKILL.md` or `.agents/skills/{{ if .BindingName }}{{ .BindingName }}{{ else }}x{{ end }}.{boring-engineering,code-simplification}/SKILL.md`) to keep new code minimal and existing code simpler while preserving behavior.
