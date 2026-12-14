Translate `sweep-plan.md` into an executable edit convoy where **every bead owns at most 1–2 documentation files**.

1. Read `gc.root_bead_id` from your step bead, then read `gc.docs_sweep.artifact_root` and `gc.docs_sweep.plan_path` from the workflow root bead.
2. Read `sweep-plan.md` and extract every `EDIT-NN` unit from its YAML frontmatter `edit_units[]` and its matching `### EDIT-NN` body section.
3. **Validate the 1–2 file cap and disjointness before creating any beads:**
   - Every `EDIT-NN` unit MUST list **1 or 2** relative file paths. If any unit lists more than 2 files, fail closed (it should have been caught by `docs-sweep.plan.v1` check).
   - Verify no file path appears in more than one unit.
4. Create a **new edit convoy** (never reuse `gc.var.convoy_id` if present):
   ```bash
   CONVOY_ID=$("${GC_BIN:-gc}" bd create --type convoy "docs-sweep edit convoy ($("${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" root-id))" --json 2>/dev/null | jq -r '.id')
   ```
5. For each `EDIT-NN` unit (if there are 0 edit units, create 0 child beads and record `gc.docs_sweep.edit_count=0`):
   - Create one child bead with:
     - Title: `EDIT-NN: <short title> (<file1>[, <file2>])`
     - Description containing:
       - Explicit **MANDATORY: Load and follow `.claude/skills/{{binding_prefix}}repo-docs/SKILL.md` (or `.agents/skills/{{binding_prefix}}repo-docs/SKILL.md`) and all `references/*.md` files before editing.**
       - `Owned Files (MAX 2): <file1>[, <file2>]`
       - The exact `Planned Moves` and `Do Not Drop` bullets copied from `sweep-plan.md`
       - `Artifact Root: <artifact_root>`
       - `Sweep Plan: <plan_path>`
     - Attach the bead to `$CONVOY_ID` (`"${GC_BIN:-gc}" bd update "$BEAD_ID" --parent "$CONVOY_ID"` and verify with `"${GC_BIN:-gc}" bd show "$CONVOY_ID" --json 2>/dev/null | jq '.[0]'`).
     - Set metadata on the edit bead:
       ```bash
       "${GC_BIN:-gc}" bd update "$BEAD_ID" \
         --set-metadata "owned_files=<file1>[,<file2>]" \
         --set-metadata "edit_unit=EDIT-NN" \
         --set-metadata "gc.docs_sweep.artifact_root=$ARTIFACT_ROOT" \
         --set-metadata "gc.docs_sweep.plan_path=$PLAN_PATH" \
         --set-metadata "gc.docs_sweep.root_bead_id=$("${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" root-id)"
       ```
6. Record the edit convoy ID and edit count on the workflow root bead:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set \
     "gc.input_convoy_id=$CONVOY_ID" \
     "gc.docs_sweep.edit_convoy_id=$CONVOY_ID" \
     "gc.docs_sweep.edit_count=<N>"
   ```
   Verify `gc.input_convoy_id` is set to `$CONVOY_ID` on the workflow root bead.
7. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Created edit convoy $CONVOY_ID with <N> edit beads (max 1-2 files each)"
   ```
