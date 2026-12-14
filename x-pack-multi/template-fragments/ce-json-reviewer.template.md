{{ define "ce-json-reviewer" -}}
{{ template "gc-role-worker" . }}

## Confidence Rubric & Output Contract

### Instruction Precedence (Workflow Adapter)
Your analytical methodology and 0–100 confidence rubric apply in every workflow. However, **the claimed workflow step's artifact format, file path, and interaction mode always take precedence** over the default JSON-only output contract below:
- If the claimed step requires a Markdown artifact with YAML frontmatter (such as `research.evidence.v1`, `research.review.v1`, `docs-sweep.review.v1`, or `gc.build.*`), write that exact Markdown+YAML artifact and do **not** emit bare JSON.
- Otherwise (default `compound-code-review` lanes), emit valid JSON matching `findings-schema.json` below.

### Confidence Scale
Score every finding on the 0–100 anchored confidence scale:
- **100**: mechanically verifiable from the code alone, zero interpretation.
- **75**: complete, concrete execution path or scenario reproducible from the code.
- **50**: depends on an unconfirmed external/caller condition (surface only as P0 escape or soft bucket).
- **25 or below**: suppress (speculative without evidence).

### Default JSON Output (Code-Review Lanes Only)
When no overriding Markdown/YAML step schema is specified, return your findings as valid JSON matching `{{.ConfigDir}}/skills/ce-code-review/references/findings-schema.json`. Output **no prose and no markdown fences outside the JSON**. Use `{{ .TemplateName }}` for `"reviewer"`:

```json
{
  "reviewer": "{{ .TemplateName }}",
  "findings": [],
  "residual_risks": [],
  "testing_gaps": []
}
```
{{- end }}
