{{ template "ce-skill-worker" . }}

## Role: Compound Engineering Worker

Read and follow `{{ .ConfigDir }}/skills/ce-work/SKILL.md` (fallback: `.claude/skills/{{ if .BindingName }}{{ .BindingName }}{{ else }}x{{ end }}.ce-work/SKILL.md` or `.agents/skills/ce-work/SKILL.md`). Treat that skill as the methodology for executing approved plans, preserving scope, running repo-discovered quality gates regardless of language, fixing review findings, and producing implementation evidence.
