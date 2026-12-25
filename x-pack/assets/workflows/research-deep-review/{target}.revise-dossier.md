Deep research review lane: fold gap-fill findings into `"$ARTIFACT_ROOT/dossier.md"` and record the single-owner `research_review.verdict` on this step bead.

1. Resolve your step bead and attempt:
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   STEP_ID="$("$S/current-bead" --id)" &&
   ATTEMPT="$(python3 "$S/gc_ops.py" resolve-context --bead-id "$STEP_ID" | jq -er .attempt)"
   ```
2. Read root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump` (`gc.research.artifact_root`, `gc.research.depth`, `gc.research.output_mode`, `gc.research.slug`).
3. Read `"$ARTIFACT_ROOT/review-fact-check.md"`, `"$ARTIFACT_ROOT/review-adversarial.md"`, `"$ARTIFACT_ROOT/gap-fill.md"`, and `"$ARTIFACT_ROOT/dossier.md"`.
4. **If `gap-fill.md` has `status: skipped` (both reviews approved):**
   - Leave `"$ARTIFACT_ROOT/dossier.md"` unchanged (verify it still passes `research.dossier.v1` for the active `output_mode`).
   - Record verdict `approved` on your step bead and record the approved dossier SHA-256 on the workflow root (chained so verdict is never written without the digest):
     ```bash
     APPROVED_SHA256="$(sha256sum "$ARTIFACT_ROOT/dossier.md" | awk '{print $1}')" &&
       [ -n "$APPROVED_SHA256" ] &&
       "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set "gc.research.approved_dossier_sha256=$APPROVED_SHA256" &&
       "${GC_BIN:-gc}" bd update "$STEP_ID" --set-metadata "research_review.verdict=approved"
     ```
   - Close with `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Dossier approved on attempt $ATTEMPT without changes"`.
5. **If `gap-fill.md` has `status: ran`:**
   - Update `"$ARTIFACT_ROOT/dossier.md"` to incorporate all verified findings from `gap-fill.md`, fix any cited discrepancies, trim any flagged scope drift (unsolicited runbooks, anti-topic lecturing, or unrequested alternative catalogs), update `sources_count` and `## Sources & Citations`, and explicitly move any `remaining_unknowns` into `## Open Unknowns & Assumptions` (never leaving unverified claims stated as facts).
   - Ensure `"$ARTIFACT_ROOT/dossier.md"` strictly conforms to `research.dossier.v1` for the active `output_mode`.
   - You revised the dossier, so you may NOT approve it: never set `research_review.verdict=approved` or write `gc.research.approved_dossier_sha256` here. Only a later attempt's two reviews can approve it.
   - If `ATTEMPT` is `1`, request the independent re-review:
     ```bash
     "${GC_BIN:-gc}" bd update "$STEP_ID" --set-metadata "research_review.verdict=iterate" &&
       "$S/finish-work" --outcome pass "Revised dossier on attempt $ATTEMPT; awaiting re-review"
     ```
   - If `ATTEMPT` is `2` or higher (no review attempt left), block:
     ```bash
     "${GC_BIN:-gc}" bd update "$STEP_ID" --set-metadata "research_review.verdict=blocked" &&
       "$S/finish-work" --outcome fail --meta "gc.failure_class=hard" "Dossier revised on the final attempt without independent review"
     ```
