## MANDATORY SKILL REQUIREMENT (READ FIRST)

Load `repo-docs` (`SKILL.md`, `references/simplification.md`, `references/terminology.md`) from `{{.ConfigDir}}/skills/`, `.claude/skills/{{binding_prefix}}repo-docs/`, or `.agents/skills/`.

## Task: Loss-check and `repo-docs` style/terminology review

1. Read `gc.context.artifact_root`, `gc.context.base_sha`, and `gc.context.worktree` from workflow root (plan lives at `$ARTIFACT_ROOT/sweep-plan.md`). Operate read-only inside `$SWEEP_WT`.
2. Walk `git diff "$BASE_SHA..HEAD"` across every touched doc file.
3. **Loss-check (H3, R5):**
   - **Intentional cut (do NOT flag as `Genuine loss`):** dead/stale claims contradicted by live code or `REQUIREMENTS.md`, provenance/workflow-ID/AI-chatter deletions, restatements, content moved to a cheaper carrier or owning doc with a link, terminology migration, or retired content.
   - **Genuine loss (`blocking`):** an accurate live-code fact, command, flag, caveat, or example dropped with no home elsewhere. Suggest restoring as a *sharpened clause*.
   - **Flag added bloat/provenance as `blocking`:** newly added bead/workflow/REQ IDs, AI chatter, or unsolicited archive hoarding.
4. Check layout preservation, `docs/archive/` immutability (unless `gc.var.include_archive == "true"`), prose doctrine, emphasis discipline, terminology (live-code literals untouched), and diff cleanliness (no reflow of untouched prose).
5. Bind the review to this attempt and commit; the frontmatter must carry `workflow_id` (workflow root ID), `attempt`, and `reviewed_sha` with these values:
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   ATTEMPT="$(python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er .attempt)" &&
   REVIEWED_SHA="$(git -C "$SWEEP_WT" rev-parse HEAD)" &&
   REVIEW_DIR="$ARTIFACT_ROOT/evidence/review/docs-sweep/attempt-$ATTEMPT" && mkdir -p "$REVIEW_DIR"
   ```
6. Write `$REVIEW_DIR/loss-and-style-check.md` with exact `docs-sweep.review.v1` YAML frontmatter (`stage: loss-and-style-check`, `verdict: pass|findings`, `blocking_count`, `non_blocking_count`, `findings[]`).
7. Close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Loss & style review complete"`.

Gated by `.gc-scripts/checks/docs-sweep-check.sh` (`stage: loss-and-style-check`).
