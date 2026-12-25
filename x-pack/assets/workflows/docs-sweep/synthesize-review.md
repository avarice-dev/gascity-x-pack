## MANDATORY SKILL REQUIREMENT (READ FIRST)

Load `repo-docs` (`SKILL.md`, `references/simplification.md`) from `{{.ConfigDir}}/skills/`, `.claude/skills/{{binding_prefix}}repo-docs/`, or `.agents/skills/`.

## Task: Synthesize review reports and filter false positives

1. Read `gc.docs_sweep.artifact_root`, `gc.docs_sweep.worktree`, `gc.docs_sweep.fact_check_path`, `gc.docs_sweep.loss_style_path`, and `gc.docs_sweep.plan_path`.
2. Read `fact-check.md` and `loss-and-style-check.md` in full. Verify cited `file:line` in `$SWEEP_WT` and filter false positives (especially any loss-check finding that wrongly flags deletion of stale/contradicted/provenance prose). Deduplicate overlaps.
3. Classify confirmed findings as `blocking` or `non-blocking`. Determine overall verdict:
   - `pass` if `blocking_count == 0` (satisfies the `review-loop` check immediately).
   - `needs-fixes` if `blocking_count > 0`.
4. Write `$ARTIFACT_ROOT/review-synthesis.md` with exact `docs-sweep.review.v1` YAML frontmatter (`stage: synthesize-review`, `verdict: pass|needs-fixes`, `reviewed_sha: <git -C "$SWEEP_WT" rev-parse HEAD>`, `blocking_count`, `non_blocking_count`, `findings[]`).
5. Record on workflow root:
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   REVIEWED_SHA="$(git -C "$SWEEP_WT" rev-parse HEAD)"
   "$S/workflow-meta" set \
     "gc.docs_sweep.review_synthesis_path=$ARTIFACT_ROOT/review-synthesis.md" \
     "gc.docs_sweep.review_verdict=<pass|needs-fixes>" \
     "gc.docs_sweep.reviewed_sha=$REVIEWED_SHA"
   ```
6. Close via `"$S/finish-work" --outcome pass --meta "gc.docs_sweep.review_verdict=<pass|needs-fixes>" "Review synthesis complete (verdict=<pass|needs-fixes>)"`.

Gated by `.gc-scripts/checks/transition.sh` (pre-check: `docs-sweep-check.sh`, `stage: synthesize-review`, then `skip-on-verdict` for `fix-findings`).
