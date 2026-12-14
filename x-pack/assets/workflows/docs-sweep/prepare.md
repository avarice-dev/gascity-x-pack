Prepare the documentation sweep baseline and inventory.

1. Get the workflow root bead ID via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" root-id` (hard-fail if missing) and inspect root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump`.
2. Resolve `artifact_root`:
   - Use `{{artifact_root}}` if non-empty.
   - Otherwise default to `$(pwd)/plans/docs-sweep-$("${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" root-id)`.
   - Convert to an absolute path and create the directory (`mkdir -p "$ARTIFACT_ROOT"`).
3. Read launch inputs safely without interpolating free-form `{{scope}}` into double-quoted shell strings:
   - Read `SCOPE` from `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" get gc.var.scope` (fallback to single-quoted heredoc `SCOPE=$(cat <<'__GC_SCOPE__' ... __GC_SCOPE__)`).
   - Record baseline metadata on the workflow root bead:
     - `BASE_SHA=$(git rev-parse HEAD)`
     - `BASE_BRANCH=$(git rev-parse --abbrev-ref HEAD)`
     - Run:
       ```bash
       "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set \
         "gc.docs_sweep.artifact_root=$ARTIFACT_ROOT" \
         "gc.docs_sweep.base_sha=$BASE_SHA" \
         "gc.docs_sweep.base_branch=$BASE_BRANCH" \
         "gc.docs_sweep.scope=$SCOPE" \
         "gc.docs_sweep.mode={{mode}}" \
         "gc.docs_sweep.include_archive={{include_archive}}"
       ```
4. Read the target/source bead's instructions (if present) so downstream planning honors explicit user directives:
   - Check root metadata for `gc.source_bead_id`; if absent and `gc.input_convoy_id` is set, inspect that convoy (`gc bd show <convoy-id> --json`) and unwrap its `gc.source_bead_id` / `gc.drain_member_id` (or its single tracked member via `gc bd dep list <convoy-id> --type tracks --json` when `gc.synthetic=true`).
   - Read the resolved source bead via `"${GC_BIN:-gc}" bd show <source-id> --json 2>/dev/null | jq '.[0]'` and capture its `id`, `title`, `description`, `notes`, and `acceptance_criteria`.
5. Inventory documentation files in the repository:
   - If `{{scope}}` is `all`, find all `*.md` files excluding `.git/`, `.beads/`, `.gc/`, `plans/`, `worktrees/`, `node_modules/`, `vendor/`, `.venv/`.
   - Separate `docs/archive/` files into a **Historical Archive (excluded by default)** section unless `{{include_archive}}` is `true`.
   - If `{{scope}}` is specific paths/globs, inventory only those paths (verify existing files; if a path is explicitly requested as a new file in the target bead, note it as a planned new file rather than failing).
   - For every inventoried doc, record its relative path, word count (`wc -w`), and category (`root-readme`, `architecture`, `module-readme`, `docs-reference`, `docs-evidence`, `docs-archive`, or `other`).
6. Detect any repo-native doc/lint/link check commands (inspect `Makefile`, `package.json`, `pyproject.toml`, `.github/workflows/`, `scripts/`) and note them in the inventory.
7. Write the inventory to `"$ARTIFACT_ROOT/inventory.md"` — starting with a `## Target Bead Instructions` section containing the full `title`, `description`, `notes`, and `acceptance_criteria` of the resolved source bead — and record `gc.docs_sweep.inventory_path=$ARTIFACT_ROOT/inventory.md` on the workflow root bead.
8. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Inventory written to $ARTIFACT_ROOT/inventory.md"
   ```
