## MANDATORY SKILL REQUIREMENT (READ FIRST — DO NOT SKIP)

**Before reviewing anything, you MUST load and read the `repo-docs` skill and its simplification/terminology references:**
1. `.claude/skills/{{binding_prefix}}repo-docs/SKILL.md` (or `.agents/skills/{{binding_prefix}}repo-docs/SKILL.md`)
2. `.claude/skills/{{binding_prefix}}repo-docs/references/simplification.md` (or `.agents/skills/{{binding_prefix}}repo-docs/references/simplification.md` — specifically the **Loss-check** section)
3. `.claude/skills/{{binding_prefix}}repo-docs/references/terminology.md` (or `.agents/skills/{{binding_prefix}}repo-docs/references/terminology.md`)

---

## Task: Loss-check and `repo-docs` style/terminology review

1. Read `gc.root_bead_id` from your step bead, then read `gc.docs_sweep.artifact_root`, `gc.docs_sweep.base_sha`, `gc.docs_sweep.worktree`, and `gc.docs_sweep.plan_path` from the workflow root bead.
2. Operate read-only inside `$SWEEP_WT` (`gc.docs_sweep.worktree`). Do NOT edit repo files in this step.
3. Walk `git diff "$BASE_SHA..HEAD"` across every touched doc file.
4. **Loss-check (`references/simplification.md`):**
   - For every removed block of content, ask:
     > Is this an important **fact, command, flag, config key, caveat, behavior, or worked example** — and is it **preserved nowhere else** (`rg` across canonical docs)?
   - Classify each removal honestly:
     - **Intentional cut** (do NOT flag): restatement/dead-load deletion, content moved to a cheaper carrier (table/`<details>`/diagram) or owning doc with a link, terminology migration, or retired content.
     - **Genuine loss** (flag as `blocking`): a real detail dropped with no home elsewhere. Suggest restoring it as a **sharpened clause**, not restored bulk.
5. **Style, terminology, and structure check (`repo-docs` SKILL.md):**
   - Check that the repository's existing documentation layout (`README.md`, `architecture/`, module `README.md`s, `docs/`, `docs/archive/`) was preserved and not reorganized.
   - Check that `docs/archive/` was not rewritten unless `include_archive=true`.
   - Check prose doctrine: no throat-clearing, hedge chains, meta-commentary, or negative "this is not X" signposts; every page stands alone.
   - Check emphasis discipline: bold on first mention only, italic for property/contrast, ~1–2 marks per paragraph, never both on the same phrase.
   - Check terminology discipline (`references/terminology.md`): prose terms consistent while literal program output, config keys, flags, and code identifiers remain untouched.
   - Check diff cleanliness: untouched prose was not unnecessarily reflowed.
6. Write `"$ARTIFACT_ROOT/loss-and-style-check.md"` starting with this exact YAML frontmatter (`schema: docs-sweep.review.v1`):
   ```yaml
   ---
   schema: docs-sweep.review.v1
   stage: loss-and-style-check
   verdict: pass # pass | findings
   blocking_count: 0
   non_blocking_count: 0
   findings: []
   ---
   ```
   *(Each item in `findings` must have `id`, `file`, `severity` (`blocking` or `non-blocking`), and `summary`. `blocking_count` and `non_blocking_count` must match the list exactly, and `verdict` cannot be `pass` when `blocking_count > 0`.)*
   In the Markdown body, include detailed loss-check and style/terminology notes.
7. Record `gc.docs_sweep.loss_style_path=$ARTIFACT_ROOT/loss-and-style-check.md` on the workflow root bead, then close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Loss & style review written to $ARTIFACT_ROOT/loss-and-style-check.md"
   ```

**Schema validation:** This step is gated by `.gc-scripts/checks/docs-sweep-check.sh` (`schema: docs-sweep.review.v1`, `stage: loss-and-style-check`). On repair attempts (`gc.attempt > 1`), read errors from `gc.attempt_log` on the check control bead and repair `loss-and-style-check.md` in place.
