## MANDATORY SKILL REQUIREMENT (READ FIRST — DO NOT SKIP)

**Before making any fix, you MUST load and read the `repo-docs` skill:**
1. `.claude/skills/{{binding_prefix}}repo-docs/SKILL.md` (or `.agents/skills/{{binding_prefix}}repo-docs/SKILL.md`)
2. `.claude/skills/{{binding_prefix}}repo-docs/references/simplification.md` (or `.agents/skills/{{binding_prefix}}repo-docs/references/simplification.md`)
3. `.claude/skills/{{binding_prefix}}repo-docs/references/verification.md` (or `.agents/skills/{{binding_prefix}}repo-docs/references/verification.md`)

---

## Task: Fix blocking review findings on the sweep branch

1. Read `gc.root_bead_id` from your step bead, then read `gc.docs_sweep.artifact_root`, `gc.docs_sweep.worktree`, `gc.docs_sweep.review_synthesis_path`, and `gc.docs_sweep.review_verdict` from the workflow root bead.
2. If `gc.docs_sweep.review_verdict` is `pass` (0 blocking findings):
   - Write `"$ARTIFACT_ROOT/fix-summary.md"` noting 0 blocking findings and no edits required.
   - Close this step:
     ```bash
     "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass --allow-dirty "No blocking review findings to fix on sweep branch"
     ```
3. Otherwise, `cd "$SWEEP_WT"` (`gc.docs_sweep.worktree`). Never edit in the launcher checkout.
4. Read `review-synthesis.md` and fix every confirmed `blocking` finding:
   - For genuine fact losses, restore them as **sharpened clauses**, not restored bulk (`references/simplification.md`).
   - For factual drift, match the verified `file:line` source code.
   - For broken links, anchors, or invalid fences, fix and re-verify.
   - **Never reflow untouched prose.**
   - **Small commits (max 1–2 files per commit):** commit fixes in focused batches of at most 1–2 doc files per commit (`git add <1-2 files> && git commit -m "docs: fix review findings in <file(s)>"`).
5. Re-run mechanical link/anchor/fence checks and any repo-native doc gates inside `$SWEEP_WT`.
6. Confirm `$SWEEP_WT` has a clean working tree (`git status --porcelain` is empty).
7. Write `"$ARTIFACT_ROOT/fix-summary.md"` listing every blocking finding fixed, the commit hash(es), and verification output.
8. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Fixed all blocking review findings on sweep branch"
   ```
