Prepare the research workflow baseline and validate all launch inputs.

1. Read root ID, metadata, and launcher root safely (**NEVER** interpolate raw `{{var}}` into bash commands; **never** use `$(pwd)` for durable paths!):
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   ROOT_ID="$("$S/workflow-meta" root-id)" &&
   ROOT_DUMP="$("$S/workflow-meta" dump)" &&
   LAUNCHER_ROOT="$(git -C "${GC_RIG_ROOT:-${GC_DIR:-.}}" rev-parse --show-toplevel)"
   ```
   Read `TOPIC` (`gc.var.topic`), `DEPTH` (`gc.var.depth`), `OUTPUT_MODE` (`gc.var.output_mode`), `RUN_SPIKE` (`gc.var.run_spike`), `PUBLISH_MODE` (`gc.var.publish_mode`, default `ff_local`), `SLUG` (`gc.var.slug`), `OUTPUT_PATH` (`gc.var.output_path`), `RAW_ART` (`gc.var.artifact_root`), and `RAW_CTX` (`gc.var.context_path`) from `$ROOT_DUMP` via `jq`.
2. Validate inputs (fail fast via `"$S/block-work" "<reason>"; exit 0`):
   - `DEPTH` in `light|deep`; `OUTPUT_MODE` in `report|grill-me`; `RUN_SPIKE` in `auto|always|never`; `PUBLISH_MODE` in `branch|ff_local|push`.
   - Reject `DEPTH == "light"` with `RUN_SPIKE == "always"`.
   - Require non-detached `BASE_BRANCH`, clean staged index (`git -C "$LAUNCHER_ROOT" diff --cached --quiet`), and record `BASE_SHA="$(git -C "$LAUNCHER_ROOT" rev-parse HEAD)"` and `HAS_ORIGIN` (`true|false`).
3. Derive/validate `SLUG` (`^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$`) and `OUTPUT_PATH` (relative, under `docs/research/`, ends with `.md`, no `..` or `.git/`).
4. Resolve `ARTIFACT_ROOT` (`$RAW_ART` anchored to `$LAUNCHER_ROOT`, else `$LAUNCHER_ROOT/plans/research-${ROOT_ID}`) and `mkdir -p "$ARTIFACT_ROOT"`.
5. If `RAW_CTX` is non-empty, resolve relative paths against `$LAUNCHER_ROOT` (never `$(pwd)`), verify regular readable file, and copy to `$ARTIFACT_ROOT/context-input.md`.
6. Persist baseline metadata (dual-writing `work_dir` = `gc.work_dir` = `$LAUNCHER_ROOT`):
   ```bash
   "$S/workflow-meta" set \
     "work_dir=$LAUNCHER_ROOT" \
     "gc.work_dir=$LAUNCHER_ROOT" \
     "gc.research.artifact_root=$ARTIFACT_ROOT" \
     "gc.research.topic=$TOPIC" \
     "gc.research.depth=$DEPTH" \
     "gc.research.output_mode=$OUTPUT_MODE" \
     "gc.research.slug=$SLUG" \
     "gc.research.output_path=$OUTPUT_PATH" \
     "gc.research.run_spike=$RUN_SPIKE" \
     "gc.research.base_sha=$BASE_SHA" \
     "gc.research.base_branch=$BASE_BRANCH" \
     "gc.research.has_origin=$HAS_ORIGIN" \
     "gc.research.publish_mode=$PUBLISH_MODE" \
     "gc.research.context_path=$CONTEXT_COPY"
   ```
7. Close via `"$S/finish-work" --outcome pass "Prepared research baseline (depth=$DEPTH, publish_mode=$PUBLISH_MODE, slug=$SLUG)"`.
