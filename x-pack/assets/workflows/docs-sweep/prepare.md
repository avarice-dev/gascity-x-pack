Prepare the documentation sweep baseline, inventory, deterministic `doc-prescan`, and `stale-refs --full`.

1. Resolve root and launcher directory safely (**NEVER** interpolate raw `{{var}}` inside bash commands; **never** use `$(pwd)` for durable paths!):
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   ROOT_ID="$("$S/workflow-meta" root-id)" &&
   ROOT_DUMP="$("$S/workflow-meta" dump)" &&
   LAUNCHER_ROOT="$(git -C "${GC_RIG_ROOT:-${GC_DIR:-.}}" rev-parse --show-toplevel)" &&
   SCOPE="$(printf '%s' "$ROOT_DUMP" | jq -r '.["gc.var.scope"] // "all"')" &&
   INCLUDE_ARCHIVE="$(printf '%s' "$ROOT_DUMP" | jq -r '.["gc.var.include_archive"] // "false"')" &&
   RAW_ART="$(printf '%s' "$ROOT_DUMP" | jq -r '.["gc.var.artifact_root"] // ""')" &&
   if [ -n "$RAW_ART" ]; then
     case "$RAW_ART" in /*) ARTIFACT_ROOT="$RAW_ART" ;; *) ARTIFACT_ROOT="$LAUNCHER_ROOT/$RAW_ART" ;; esac
   else
     ARTIFACT_ROOT="$LAUNCHER_ROOT/plans/docs-sweep-$ROOT_ID"
   fi &&
   mkdir -p "$ARTIFACT_ROOT"
   ```
2. Record baseline metadata (dual-writing `work_dir` = `gc.work_dir` = `$LAUNCHER_ROOT`):
   ```bash
   BASE_SHA="$(git -C "$LAUNCHER_ROOT" rev-parse HEAD)" &&
   BASE_BRANCH="$(git -C "$LAUNCHER_ROOT" symbolic-ref --quiet --short HEAD || true)" &&
   "$S/workflow-meta" set \
     "work_dir=$LAUNCHER_ROOT" \
     "gc.work_dir=$LAUNCHER_ROOT" \
     "gc.context.artifact_root=$ARTIFACT_ROOT" \
     "gc.context.base_sha=$BASE_SHA" \
     "gc.context.base_branch=$BASE_BRANCH"
   ```
3. Read the target/source bead (two-step `bd show`, never `2>/dev/null | jq`) if `gc.source_bead_id` / `gc.input_convoy_id` is set.
4. Run deterministic pre-scan and full stale-reference audit:
   ```bash
   PRESCAN_ARGS=()
   if [ "$INCLUDE_ARCHIVE" = "true" ]; then PRESCAN_ARGS=(--include-archive); fi
   python3 "$S/gc_ops.py" doc-prescan --repo "$LAUNCHER_ROOT" ${PRESCAN_ARGS[@]+"${PRESCAN_ARGS[@]}"} --output "$ARTIFACT_ROOT/pre-scan.json" --format json &&
   python3 "$S/gc_ops.py" stale-refs --repo "$LAUNCHER_ROOT" --full --output "$ARTIFACT_ROOT/stale-refs.json" --no-fail-on-findings
   ```
5. Inventory scoped `*.md` files (excluding `.git/`, `.beads/`, `.gc/`, `plans/`, `worktrees/`, `node_modules/`, `vendor/`, `.venv/`). **Exclude `docs/REQUIREMENTS.md` and root `REQUIREMENTS.md` from editable inventory** (authoritative read-only input, never scheduled for `EDIT-NN`!). Separate `docs/archive/` unless `INCLUDE_ARCHIVE == "true"`.
6. Write `$ARTIFACT_ROOT/inventory.md` with `## Target Bead Instructions`, editable docs table, `pre-scan.json` / `stale-refs.json` summary, and `discover-gates` output. Close via `"$S/finish-work" --outcome pass "Inventory and pre-scan written"`.
