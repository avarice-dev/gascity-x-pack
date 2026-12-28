Prepare the research workflow baseline and validate all launch inputs.

1. Read root ID, metadata, and launcher root safely (**NEVER** interpolate raw `{{var}}` into bash commands; **never** use `$(pwd)` for durable paths!):
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   ROOT_ID="$("$S/workflow-meta" root-id)" &&
   ROOT_DUMP="$("$S/workflow-meta" dump)" &&
   LAUNCHER_ROOT="$(git -C "${GC_RIG_ROOT:-${GC_DIR:-.}}" rev-parse --show-toplevel)"
   ```
   Read `TOPIC` (`gc.var.topic`), `DEPTH` (`gc.var.depth`), `OUTPUT_MODE` (`gc.var.output_mode`, default `report`), `RUN_SPIKE` (`gc.var.run_spike`, default `auto`), `SLUG` (`gc.var.slug`), `RAW_ART` (`gc.var.artifact_root`), and `RAW_CTX` (`gc.var.context_path`) from `$ROOT_DUMP` via `jq`.
2. Validate inputs (fail fast via `"$S/block-work" "<reason>"; exit 0`):
   - `DEPTH` in `light|deep`; `OUTPUT_MODE` in `report|grill-me`; `RUN_SPIKE` in `auto|always|never`.
   - Reject `DEPTH == "light"` with `RUN_SPIKE == "always"`.
   - Record `BASE_SHA="$(git -C "$LAUNCHER_ROOT" rev-parse HEAD)"` (detached `HEAD` is allowed because `research` never commits or merges in git).
3. Derive/validate `SLUG` (`^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$`).
4. Resolve `ARTIFACT_ROOT` (`$RAW_ART` anchored to `$LAUNCHER_ROOT`, else `$LAUNCHER_ROOT/plans/research-${ROOT_ID}`) and `mkdir -p "$ARTIFACT_ROOT"`.
5. If `RAW_CTX` is non-empty, resolve relative paths against `$LAUNCHER_ROOT` (never `$(pwd)`), verify regular readable file, and copy to `$ARTIFACT_ROOT/context-input.md`.
6. Persist baseline metadata (dual-writing `work_dir` = `gc.work_dir` = `$LAUNCHER_ROOT`; `research` outputs `<artifact_root>/dossier.md` without committing or publishing in git, so `gc.context.head_sha` equals `gc.context.base_sha` and `gc.publish.outcome` is `skipped`):
   ```bash
   "$S/workflow-meta" set \
     "work_dir=$LAUNCHER_ROOT" \
     "gc.work_dir=$LAUNCHER_ROOT" \
     "gc.context.artifact_root=$ARTIFACT_ROOT" \
     "gc.context.base_sha=$BASE_SHA" \
     "gc.context.head_sha=$BASE_SHA" \
     "gc.context.slug=$SLUG" \
     "gc.publish.outcome=skipped"
   ```
7. Close via `"$S/finish-work" --outcome pass "Prepared research baseline (depth=$DEPTH, slug=$SLUG)"`.
