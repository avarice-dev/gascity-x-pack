Prepare the simplify-sweep baseline, repo map, and discovered quality gates.

1. Resolve root and launcher directory safely (**never** interpolate raw `{{var}}` inside bash commands; **never** use `$(pwd)` for durable paths):
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   ROOT_ID="$("$S/workflow-meta" root-id)" &&
   ROOT_DUMP="$("$S/workflow-meta" dump)" &&
   LAUNCHER_ROOT="$(git -C "${GC_RIG_ROOT:-${GC_DIR:-.}}" rev-parse --show-toplevel)" &&
   SWEEP_MODE="$(printf '%s' "$ROOT_DUMP" | jq -r '.["gc.var.mode"] // "sweep"')" &&
   SCOPE="$(printf '%s' "$ROOT_DUMP" | jq -r '.["gc.var.scope"] // "all"')" &&
   COMPARE_REF="$(printf '%s' "$ROOT_DUMP" | jq -r '.["gc.var.compare_ref"] // ""')" &&
   BASE_REF="$(printf '%s' "$ROOT_DUMP" | jq -r '.["gc.var.base_ref"] // "HEAD"')" &&
   PUBLISH_MODE="$(printf '%s' "$ROOT_DUMP" | jq -r '.["gc.var.publish_mode"] // "branch"')" &&
   MAX_ITEMS="$(printf '%s' "$ROOT_DUMP" | jq -r '.["gc.var.max_items"] // "5"')" &&
   RAW_ART="$(printf '%s' "$ROOT_DUMP" | jq -r '.["gc.var.artifact_root"] // ""')" &&
   if [ -n "$RAW_ART" ]; then
     case "$RAW_ART" in /*) ARTIFACT_ROOT="$RAW_ART" ;; *) ARTIFACT_ROOT="$LAUNCHER_ROOT/$RAW_ART" ;; esac
   else
     ARTIFACT_ROOT="$LAUNCHER_ROOT/plans/simplify-sweep-$ROOT_ID"
   fi &&
   mkdir -p "$ARTIFACT_ROOT"
   ```
2. Validate `base_ref`, `mode`, `compare_ref`, and `publish_mode`, capture `scope-diff.txt` when `compare_ref` is set, and record baseline metadata (dual-writing `work_dir` = `gc.work_dir` = `$LAUNCHER_ROOT`):
   ```bash
   PREP_JSON="$(python3 "$S/gc_ops.py" prepare-sweep \
     --repo "$LAUNCHER_ROOT" --base-ref "$BASE_REF" --mode "$SWEEP_MODE" \
     --compare-ref "$COMPARE_REF" --publish-mode "$PUBLISH_MODE" \
     --scope-diff-output "$ARTIFACT_ROOT/scope-diff.txt")" || {
     "$S/finish-work" --allow-dirty --outcome fail "simplify-sweep prepare validation failed"
     exit 0
   }
   BASE_SHA="$(printf '%s' "$PREP_JSON" | jq -er '.base_sha')" &&
   BASE_BRANCH="$(printf '%s' "$PREP_JSON" | jq -r '.base_branch // ""')" &&
   "$S/workflow-meta" set \
     "work_dir=$LAUNCHER_ROOT" "gc.work_dir=$LAUNCHER_ROOT" \
     "gc.simplify_sweep.artifact_root=$ARTIFACT_ROOT" "gc.simplify_sweep.base_sha=$BASE_SHA" \
     "gc.simplify_sweep.base_branch=$BASE_BRANCH" "gc.simplify_sweep.mode=$SWEEP_MODE" \
     "gc.simplify_sweep.scope=$SCOPE" "gc.simplify_sweep.compare_ref=$COMPARE_REF" \
     "gc.simplify_sweep.max_items=$MAX_ITEMS"
   ```
3. Generate the repo map and discover quality gates:
   ```bash
   python3 "$S/gc_ops.py" repo-map --repo "$LAUNCHER_ROOT" --output "$ARTIFACT_ROOT/repo-map.md" &&
   python3 "$S/gc_ops.py" discover-gates --repo "$LAUNCHER_ROOT" --format yaml > "$ARTIFACT_ROOT/gates.yaml"
   ```
4. Close via `"$S/finish-work" --outcome pass "Baseline, repo-map, and gates captured"`.
