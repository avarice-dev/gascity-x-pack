Prepare the `compound-build` workflow run: validate inputs and record canonical artifact paths on the workflow root bead.

Launch inputs:

- artifact_root: {{artifact_root}}
- base_ref: {{base_ref}}
- context_path: {{context_path}}
- requirements_path: {{requirements_path}}
- plan_path: {{plan_path}}
- decomposition_path: {{decomposition_path}}
- drain_policy: {{drain_policy}}
- interaction_mode: {{interaction_mode}}
- review_mode: {{review_mode}}
- implementation_target: {{binding_prefix}}{{implementation_target}}
- push: {{push}}
- open_pr: {{open_pr}}

Validate the target, artifact root, and optional context inputs. Record the normalized artifact paths on the workflow root bead so later stages can reuse them without inventing new locations.

Validate mode inputs against the methodology vocabulary before any stage runs:
`interaction_mode` must be `interactive`, `autonomous`, or `headless`;
`review_mode` must be `report`, `agent`, or `interactive`; `drain_policy` must
be `separate` or `same-session`. The running formula's
`[metadata.gc.methodology]` declares which of those values it supports. If a
requested value is outside the vocabulary or unsupported by the formula's
declared metadata, stop this workflow as blocked instead of starting work:
record `gc.build.status=blocked` and a machine-readable
`gc.blocked_reason` (for example `unsupported-interaction-mode:headless`) on
the workflow root, then close this step with `gc.outcome=fail` and
`gc.failure_class=methodology_incompatible`. In `headless` interaction mode,
never ask questions; treat missing required input as the same blocked outcome.
Also reject invalid publish flag combinations up front with the same blocked
outcome: `open_pr=true` requires `push=true`, and `review_mode=report` cannot
be combined with `push=true` or `open_pr=true`.

To read the running formula's methodology metadata, derive the running formula from the claimed step bead's `gc.step_ref` prefix before `.prepare` (for example `compound-build.prepare` means `compound-build`), then run `"${GC_BIN:-gc}" formula show <running-formula> --json` and inspect `metadata.gc.methodology` in that output. Do not inspect pack source directories, repository files, `.beads/config.yaml`, session logs, or runtime state to discover methodology metadata.

Persist the normalized values on the workflow root bead using `gc.var.<name>` for each launch input and `gc.build.<artifact>_path` for resolved artifact paths. Record `gc.build.artifact_root` as an absolute path (resolve a relative `artifact_root` against `$GC_RIG_ROOT`) and derive every artifact path from it. If an optional path input is blank, derive it under the resolved artifact root and record the derived absolute path.

Build artifacts are Markdown files with YAML front matter, not JSON. When a
path input is blank, derive these canonical filenames under the artifact root:

- `requirements.md` for `gc.build.requirements_path`
- `implementation-plan.md` for `gc.build.plan_path`
- `decomposition.md` for `gc.build.decomposition_path`
- `implementation-summary.md` for `gc.build.implementation_summary_path`
- `review-report.md` for `gc.build.review_report_path`
- `factory-run.md` for `gc.build.final_report_path`

Resolved artifact path keys recorded on the workflow root are
`gc.build.requirements_path`, `gc.build.plan_path`,
`gc.build.decomposition_path`, `gc.build.implementation_summary_path`,
`gc.build.review_report_path`, and `gc.build.final_report_path`. Producer-stage
validation gates read these keys, so record every derived path even when the
matching launch input was blank.

Record the launcher root and freeze the build base commit on the workflow root
bead, so later stages share one checkout and one immutable base SHA:

```bash
S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
LAUNCHER_ROOT=$(git -C "${GC_RIG_ROOT:-${GC_DIR:-.}}" rev-parse --show-toplevel) &&
  ROOT_DUMP=$("$S/workflow-meta" dump) &&
  BASE_REF=$(printf '%s' "$ROOT_DUMP" | jq -r '.["gc.var.base_ref"] // ""') &&
  BASE=$(cd "$LAUNCHER_ROOT" && "$S/resolve-base" "$BASE_REF") &&
  "$S/workflow-meta" set "gc.work_dir=$LAUNCHER_ROOT" \
    "gc.build.default_branch=${BASE% *}" "gc.build.base_sha=${BASE##* }"
```

If either command fails, run `"$S/block-work" "<error>"` and stop; never
substitute local `HEAD`. On retry keep an already recorded `gc.build.base_sha`.

When updating metadata on the workflow root, store plain scalar strings without embedded quote characters using `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set key=value ...` (never literal double quotes around `"false"` or `"10"`).

Before finishing this step, close it with:
`"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "<concise reason>"`
(or `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome fail --meta gc.failure_class=methodology_incompatible "<reason>"` if mode validation fails). Do not pass a bead ID to `finish-work` and do not use `gc.outcome=success`; successful workflow stages use `gc.outcome=pass`.

Do not edit source files. Close this step only after the required paths and input assumptions are explicit.
