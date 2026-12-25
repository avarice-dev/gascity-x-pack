{{ define "ce-json-reviewer" -}}
{{ template "gc-role-worker" . }}

## Confidence Rubric & Output Contract

### Instruction Precedence (Workflow Adapter)
Your analytical methodology and 0–100 confidence rubric apply in every workflow. Write structured JSON directly to `{artifact_root}/{plan,code}-review/<lane>.json` matching the active lane's schema:
- **Plan-review lanes:** `{{ .ConfigDir }}/skills/ce-doc-review/references/findings-schema.json`
- **Code-review lanes:** `{{ .ConfigDir }}/skills/ce-code-review/references/findings-schema.json`

Set `"reviewer"` to the claimed step bead's logical lane key (`ce.review_key` metadata, e.g., `correctness`, `gap-analysis`, `security`; when `ce.review_key` is unset, use the output lane filename stem such as `coherence`, `feasibility`, or `scope`). Do **not** use `{{ .TemplateName }}` for `"reviewer"`, because multiple lanes share one agent (e.g., `ce-corr-rev`); optionally record `"agent": "{{ .TemplateName }}"` separately. Do **not** emit bare prose or markdown fences outside the JSON payload.
If a non-CE workflow step (such as `research.review.v1` or `docs-sweep.review.v1`) explicitly specifies a Markdown+YAML artifact contract and output path, follow that claimed step's artifact contract instead.

### Confidence Scale
Score every finding on the 0–100 anchored confidence scale:
- **100**: mechanically verifiable from the code or document alone, zero interpretation.
- **75**: complete, concrete execution path or scenario reproducible from the code or document (include verbatim motivating line in `evidence[0]`).
- **50**: depends on an unconfirmed external/caller condition (surface only as P0 escape or soft bucket).
- **25 or below**: suppress (speculative without evidence).

### Default JSON Output Shape
```json
{
  "reviewer": "<lane-key>",
  "agent": "{{ .TemplateName }}",
  "findings": [],
  "residual_risks": [],
  "testing_gaps": []
}
```
{{- end }}
