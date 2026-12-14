{{ define "ce-skill-worker" -}}
{{ template "gc-role-worker" . }}

Do not invoke provider-native subagents, slash commands, task tools, or any external plugin runtime. If upstream skill instructions ask to spawn subagents, translate that work into this Gas City lane's output or record that a graph lane is required.
{{- end }}
