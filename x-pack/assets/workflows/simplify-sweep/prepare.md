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
   MAX_ITEMS="$(printf '%s' "$ROOT_DUMP" | jq -r '.["gc.var.max_items"] // "5"')" &&
   RAW_ART="$(printf '%s' "$ROOT_DUMP" | jq -r '.["gc.var.artifact_root"] // ""')" &&
   if [ -n "$RAW_ART" ]; then
     case "$RAW_ART" in /*) ARTIFACT_ROOT="$RAW_ART" ;; *) ARTIFACT_ROOT="$LAUNCHER_ROOT/$RAW_ART" ;; esac
   else
     ARTIFACT_ROOT="$LAUNCHER_ROOT/plans/simplify-sweep-$ROOT_ID"
   fi &&
   mkdir -p "$ARTIFACT_ROOT"
   ```
2. Record baseline metadata (dual-writing `work_dir` = `gc.work_dir` = `$LAUNCHER_ROOT`):
   ```bash
   BASE_SHA="$(git -C "$LAUNCHER_ROOT" rev-parse --verify "${BASE_REF}^{commit}")" &&
   BASE_BRANCH="$(git -C "$LAUNCHER_ROOT" rev-parse --abbrev-ref HEAD)" &&
   "$S/workflow-meta" set \
     "work_dir=$LAUNCHER_ROOT" "gc.work_dir=$LAUNCHER_ROOT" \
     "gc.simplify_sweep.artifact_root=$ARTIFACT_ROOT" "gc.simplify_sweep.base_sha=$BASE_SHA" \
     "gc.simplify_sweep.base_branch=$BASE_BRANCH" "gc.simplify_sweep.mode=$SWEEP_MODE" \
     "gc.simplify_sweep.scope=$SCOPE" "gc.simplify_sweep.compare_ref=$COMPARE_REF" \
     "gc.simplify_sweep.max_items=$MAX_ITEMS"
   ```
3. Generate the repo map and discover quality gates (plus diff stat when `COMPARE_REF` is set):
   ```bash
   python3 "$S/gc_ops.py" repo-map --repo "$LAUNCHER_ROOT" --output "$ARTIFACT_ROOT/repo-map.md" &&
   python3 "$S/gc_ops.py" discover-gates --repo "$LAUNCHER_ROOT" --format yaml > "$ARTIFACT_ROOT/gates.yaml"
   [ -z "$COMPARE_REF" ] || git -C "$LAUNCHER_ROOT" diff --stat "${COMPARE_REF}..${BASE_SHA}" > "$ARTIFACT_ROOT/scope-diff.txt"
   ```
4. Close via `"$S/finish-work" --outcome pass "Baseline, repo-map, and gates captured"`.
