## MANDATORY SKILL REQUIREMENT (READ FIRST — DO NOT SKIP)

**Before synthesizing review findings, you MUST load and read the `repo-docs` skill:**
1. `.claude/skills/{{binding_prefix}}repo-docs/SKILL.md` (or `.agents/skills/{{binding_prefix}}repo-docs/SKILL.md`)
2. `.claude/skills/{{binding_prefix}}repo-docs/references/simplification.md` (or `.agents/skills/{{binding_prefix}}repo-docs/references/simplification.md`)

---

## Task: Synthesize review reports and filter false positives

1. Read `gc.root_bead_id` from your step bead, then read `gc.docs_sweep.artifact_root`, `gc.docs_sweep.worktree`, `gc.docs_sweep.fact_check_path`, `gc.docs_sweep.loss_style_path`, and `gc.docs_sweep.plan_path` from the workflow root bead.
2. Read both `fact-check.md` and `loss-and-style-check.md` in full.
3. **Confirm pass — judge intent and verify against the corpus/code (`references/simplification.md`):**
   - For every loss-check finding, verify against the whole canonical doc corpus inside `$SWEEP_WT` AND judge *intent* (filter out false positives where a cut was intentional dead-load/restatement removal, relocation with a link, or terminology cleanup).
   - For every fact-check finding, verify the cited `file:line` in `$SWEEP_WT` to eliminate false positives.
   - Deduplicate overlapping findings between the two reports.
4. Classify remaining confirmed findings into:
   - **`blocking`** (must be fixed before finalize): factual errors, broken links/anchors, invalid config/code fences, orphaned canonical docs, genuine unpreserved fact losses, accidental archive rewrites, or clear terminology literal-mangling.
   - **`non-blocking`** (informational / follow-up): minor style polish or code-side follow-ups outside docs-only scope.
5. Determine overall verdict:
   - `pass` if `blocking_count == 0`.
   - `needs-fixes` if `blocking_count > 0`.
6. Write `"$ARTIFACT_ROOT/review-synthesis.md"` starting with this exact YAML frontmatter (`schema: docs-sweep.review.v1`):
   ```yaml
   ---
   schema: docs-sweep.review.v1
   stage: synthesize-review
   verdict: pass # pass | needs-fixes
   blocking_count: 0
   non_blocking_count: 0
   findings: []
   ---
   ```
   *(Each item in `findings` must have `id`, `file`, `severity` (`blocking` or `non-blocking`), and `summary`. `blocking_count` and `non_blocking_count` must match the list exactly.)*
   In the Markdown body, group confirmed `blocking` findings by file with exact `File:Line` and concrete fix instructions (for loss restorations, specify a *sharpened clause*, not bulk restoration), list filtered false positives with one-line reasons, and note non-blocking follow-ups.
7. Record on the workflow root bead:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set \
     "gc.docs_sweep.review_synthesis_path=$ARTIFACT_ROOT/review-synthesis.md" \
     "gc.docs_sweep.review_verdict=<pass|needs-fixes>"
   ```
8. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Review synthesis complete with verdict=<pass|needs-fixes>"
   ```

**Schema validation:** This step is gated by `.gc-scripts/checks/docs-sweep-check.sh` (`schema: docs-sweep.review.v1`, `stage: synthesize-review`), which also verifies `gc.docs_sweep.review_verdict` matches the artifact frontmatter. On repair attempts (`gc.attempt > 1`), read errors from `gc.attempt_log` on the check control bead and repair in place.
