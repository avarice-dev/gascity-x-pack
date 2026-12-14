## MANDATORY SKILL REQUIREMENT (READ FIRST — DO NOT SKIP)

**Before auditing or planning anything, you MUST load and read the `repo-docs` skill and all of its reference files:**
1. `.claude/skills/{{binding_prefix}}repo-docs/SKILL.md` (or `.agents/skills/{{binding_prefix}}repo-docs/SKILL.md`)
2. `.claude/skills/{{binding_prefix}}repo-docs/references/simplification.md` (or `.agents/skills/{{binding_prefix}}repo-docs/references/simplification.md`)
3. `.claude/skills/{{binding_prefix}}repo-docs/references/terminology.md` (or `.agents/skills/{{binding_prefix}}repo-docs/references/terminology.md`)
4. `.claude/skills/{{binding_prefix}}repo-docs/references/verification.md` (or `.agents/skills/{{binding_prefix}}repo-docs/references/verification.md`)

Follow the `repo-docs` skill strictly. **Unless the target bead in `inventory.md` explicitly requests a specific layout change or new file (in which case set `allow_new_files: true` on that edit unit), do NOT reorganize the repository's existing documentation layout** (e.g., `README.md`, `architecture/`, module `README.md`s, `docs/`, `docs/evidence/`, `docs/archive/`) or create unsolicited folders/frameworks.

---

## Task: Audit docs and produce a batched sweep plan

1. Read `gc.root_bead_id` from your step bead, then read `gc.docs_sweep.artifact_root` and `gc.docs_sweep.inventory_path` from the workflow root bead.
2. Read `inventory.md` — including `## Target Bead Instructions`. Treat any explicit scope, exclusions, content requirements, file splits, or new-file directives in the target bead as **authoritative**.
3. Audit every scoped document against both the **current codebase** and the **`repo-docs` skill** according to `mode={{mode}}`:
   - **`full`**: factual drift vs code/commands/paths/configs, prose simplification opportunities (`dedup-by-link`, `prose→table`, `prose→<details>`, `add/reuse diagram`, `delete` dead load), terminology consistency (prose vs literals), emphasis/formatting, broken relative links/anchors, and index accuracy (`README.md`, `architecture/overview.md`, etc.).
   - **`fact-check`**: factual drift against code/commands/paths/configs, broken links/anchors, code/config fence validity, and index accuracy only (no prose simplification rewrites).
   - **`simplify`**: prose tightening per `references/simplification.md` plus any factual drift surfaced while reading closely.
   - Respect `include_archive={{include_archive}}`: never schedule rewrites of `docs/archive/` unless `include_archive=true` (you may only update `docs/archive/README.md` if an index link is broken or a legacy-path mapping entry is needed).
   - Never schedule hand-edits to generated files (`repo-docs` §8); flag them as source-generator follow-ups instead.
4. **HARD CONSTRAINT — Batch size cap (1–2 docs per edit unit):**
   - Group planned edits into discrete **Edit Units** (`EDIT-01`, `EDIT-02`, ...).
   - **Each Edit Unit MUST own NO MORE THAN 1–2 documentation files.**
   - Prefer **1 file per unit** for large, dense, or high-churn documents.
   - **No file may appear in more than one Edit Unit** (disjoint ownership).
   - Skip files that are already accurate and lean — list them under `no_edits_needed`.
5. Write `"$ARTIFACT_ROOT/sweep-plan.md"` starting with this exact YAML frontmatter (`schema: docs-sweep.plan.v1`):
   ```yaml
   ---
   schema: docs-sweep.plan.v1
   scope: "{{scope}}"
   mode: "{{mode}}"
   edit_units:
     - id: EDIT-01
       title: Concise edit unit title
       files:
         - relative/path/to/doc1.md
     - id: EDIT-02
       title: Concise paired edit title
       allow_new_files: true   # include ONLY when creating a new file explicitly requested by the target bead
       files:
         - relative/path/to/doc2.md
         - relative/path/to/new-doc.md
   no_edits_needed:
     - docs/archive/README.md
   ---
   ```
   *(If 0 edits are needed, set `edit_units: []`.)*
   In the Markdown body, include:
   - Summary of audit findings
   - One `### EDIT-NN: <title>` section for **every** `id` in `edit_units`, containing `Files:`, `Baseline Words:`, `Planned Moves:` (with `file:line` code evidence), and `Do Not Drop:`
   - "Follow-ups Outside Docs-Only Scope" (if any)
6. Record `gc.docs_sweep.plan_path=$ARTIFACT_ROOT/sweep-plan.md` on the workflow root bead.
7. Do NOT edit repository documentation files in this step. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Audit complete; schema-compliant sweep-plan.md written with 1-2 file edit units"
   ```

**Schema validation:** This step is gated by `.gc-scripts/checks/docs-sweep-check.sh` (`schema: docs-sweep.plan.v1`), which validates YAML frontmatter, `1 <= len(files) <= 2` per unit, disjoint file paths, archive/plans exclusions, file existence, and matching `### EDIT-NN` sections. On repair attempts (`gc.attempt > 1`), read errors from `gc.attempt_log` on the check control bead and repair `sweep-plan.md` in place.
