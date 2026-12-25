## MANDATORY SKILL REQUIREMENT (READ FIRST)

Load `repo-docs` (`SKILL.md`, `references/simplification.md`) from `{{.ConfigDir}}/skills/`, `.claude/skills/{{binding_prefix}}repo-docs/`, or `.agents/skills/`.

## Task: Synthesize review reports and filter false positives

1. Read `gc.docs_sweep.artifact_root`, `gc.docs_sweep.worktree`, `gc.docs_sweep.fact_check_path`, `gc.docs_sweep.loss_style_path`, and `gc.docs_sweep.plan_path`.
2. Read `fact-check.md` and `loss-and-style-check.md` (the recorded paths) in full; both must name this `attempt` and `reviewed_sha`, or the step fails. Verify cited `file:line` in `$SWEEP_WT` and filter false positives (especially any loss-check finding that wrongly flags deletion of stale/contradicted/provenance prose). Deduplicate overlaps.
3. Classify confirmed findings as `blocking` or `non-blocking`. **Any confirmed factual inaccuracy** (wrong path, symbol, flag, constant, behavior, or omitted required test/step) MUST be `blocking` — never pass with known factual errors downgraded to `non-blocking`. Reserve `non-blocking` strictly for minor style/phrasing nits. Determine overall verdict:
   - `pass` if `blocking_count == 0` (satisfies the `review-loop` check immediately).
   - `needs-fixes` if `blocking_count > 0`.
4. Bind the review to this attempt and commit; the frontmatter must carry `workflow_id` (workflow root ID), `attempt`, and `reviewed_sha` with these values:
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   ATTEMPT="$(python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er .attempt)" &&
   REVIEWED_SHA="$(git -C "$SWEEP_WT" rev-parse HEAD)" &&
   REVIEW_DIR="$ARTIFACT_ROOT/evidence/review/docs-sweep/attempt-$ATTEMPT" && mkdir -p "$REVIEW_DIR"
   ```
5. Write `$REVIEW_DIR/review-synthesis.md` with exact `docs-sweep.review.v1` YAML frontmatter (`stage: synthesize-review`, `verdict: pass|needs-fixes`, `blocking_count`, `non_blocking_count`, `findings[]`).
6. Record on workflow root:
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   REVIEWED_SHA="$(git -C "$SWEEP_WT" rev-parse HEAD)"
   "$S/workflow-meta" set \
     "gc.docs_sweep.review_synthesis_path=$REVIEW_DIR/review-synthesis.md" \
     "gc.docs_sweep.review_verdict=<pass|needs-fixes>" \
     "gc.docs_sweep.reviewed_sha=$REVIEWED_SHA"
   ```
7. Close via `"$S/finish-work" --outcome pass --meta "gc.docs_sweep.review_verdict=<pass|needs-fixes>" "Review synthesis complete (verdict=<pass|needs-fixes>)"`.

Gated by `.gc-scripts/checks/transition.sh` (pre-check: `docs-sweep-check.sh`, `stage: synthesize-review`, then `skip-on-verdict` for `fix-findings`).
