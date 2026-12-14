Deep research review lane: fold gap-fill findings into `"$ARTIFACT_ROOT/dossier.md"` and record the single-owner `research_review.verdict` on this step bead.

1. Get your step bead ID via `STEP_ID=$("${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/current-bead" --id)` and inspect your step bead's `gc.attempt` (`ATTEMPT=$("${GC_BIN:-gc}" bd show "$STEP_ID" --json 2>/dev/null | jq -r '.[0].metadata["gc.attempt"] // "1"')`).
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
   - Choose `VERDICT`:
     - If `ATTEMPT` is `1` (first pass): set `VERDICT=iterate` so the loop runs attempt 2 to re-verify the revised dossier.
     - If `ATTEMPT` is `2` or higher (final bounded pass): ensure every remaining gap/unknown is explicitly documented in `## Open Unknowns & Assumptions`, and set `VERDICT=approved`.
   - Record the verdict on your step bead (and when `VERDICT=approved`, chain the approved dossier SHA-256 write before setting the verdict):
     ```bash
     if [ "$VERDICT" = "approved" ]; then
       APPROVED_SHA256="$(sha256sum "$ARTIFACT_ROOT/dossier.md" | awk '{print $1}')" &&
         [ -n "$APPROVED_SHA256" ] &&
         "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set "gc.research.approved_dossier_sha256=$APPROVED_SHA256" &&
         "${GC_BIN:-gc}" bd update "$STEP_ID" --set-metadata "research_review.verdict=$VERDICT"
     else
       "${GC_BIN:-gc}" bd update "$STEP_ID" --set-metadata "research_review.verdict=$VERDICT"
     fi
     ```
   - Close with `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Revised dossier on attempt $ATTEMPT (verdict=$VERDICT)"`.
