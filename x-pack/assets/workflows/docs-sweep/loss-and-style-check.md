## MANDATORY SKILL REQUIREMENT (READ FIRST)

Load `repo-docs` (`SKILL.md`, `references/simplification.md`, `references/terminology.md`) from `{{.ConfigDir}}/skills/`, `.claude/skills/{{binding_prefix}}repo-docs/`, or `.agents/skills/`.

## Task: Loss-check and `repo-docs` style/terminology review

1. Read `gc.docs_sweep.artifact_root`, `gc.docs_sweep.base_sha`, `gc.docs_sweep.worktree`, and `gc.docs_sweep.plan_path` from workflow root. Operate read-only inside `$SWEEP_WT`.
2. Walk `git diff "$BASE_SHA..HEAD"` across every touched doc file.
3. **Loss-check (H3, R5):**
   - **Intentional cut (do NOT flag as `Genuine loss`):** dead/stale claims contradicted by live code or `REQUIREMENTS.md`, provenance/workflow-ID/AI-chatter deletions, restatements, content moved to a cheaper carrier or owning doc with a link, terminology migration, or retired content.
   - **Genuine loss (`blocking`):** an accurate live-code fact, command, flag, caveat, or example dropped with no home elsewhere. Suggest restoring as a *sharpened clause*.
   - **Flag added bloat/provenance as `blocking`:** newly added bead/workflow/REQ IDs, AI chatter, or unsolicited archive hoarding.
4. Check layout preservation, `docs/archive/` immutability, prose doctrine, emphasis discipline, terminology (live-code literals untouched), and diff cleanliness (no reflow of untouched prose).
5. Write `$ARTIFACT_ROOT/loss-and-style-check.md` with exact `docs-sweep.review.v1` YAML frontmatter (`stage: loss-and-style-check`, `verdict: pass|findings`, `blocking_count`, `non_blocking_count`, `findings[]`).
6. Record `gc.docs_sweep.loss_style_path=$ARTIFACT_ROOT/loss-and-style-check.md` on workflow root and close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Loss & style review complete"`.

Gated by `.gc-scripts/checks/docs-sweep-check.sh` (`stage: loss-and-style-check`).
