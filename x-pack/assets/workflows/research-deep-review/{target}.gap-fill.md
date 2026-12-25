Deep research review lane: perform targeted gap-fill investigation ONLY when `fact-check` or `adversarial-critique` flagged blocking gaps or unverified claims.

1. Read root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump` (`gc.research.artifact_root`).
2. If `"$ARTIFACT_ROOT/gap-fill.md"` already exists from an earlier loop attempt, archive it first (`cp "$ARTIFACT_ROOT/gap-fill.md" "$ARTIFACT_ROOT/gap-fill.prev.md"`).
3. Read `"$ARTIFACT_ROOT/review-fact-check.md"` and `"$ARTIFACT_ROOT/review-adversarial.md"`.
`workflow_id` is the workflow root ID and `attempt` is the integer from `python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er .attempt` (`S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"`); the step check rejects any other value. A review from another attempt or dossier digest does not count.
4. **If BOTH reviews have `status: approved` with empty `blocking_gaps` and `unverified_claims`:**
   - Write `"$ARTIFACT_ROOT/gap-fill.md"` conforming strictly to `research.gap_fill.v1`:
     ```yaml
     ---
     schema: research.gap_fill.v1
     workflow_id: <ROOT_ID>
     attempt: <ATTEMPT>
     status: skipped
     gaps_addressed: []
     claims: []
     remaining_unknowns: []
     ---
     Skipped gap-fill because both fact-check and adversarial-critique returned `status: approved`.
     ```
   - Do NOT write `research_review.verdict` (verdict is owned exclusively by `revise-dossier`).
   - Close with `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Gap-fill skipped (both reviews approved)"`.
5. **If EITHER review has `status: gaps_found`:**
   - Perform focused repo + web verification targeting ONLY the listed `blocking_gaps` and `unverified_claims`. Do NOT modify tracked repository files.
   - Write `"$ARTIFACT_ROOT/gap-fill.md"` conforming strictly to `research.gap_fill.v1`:
     ```yaml
     ---
     schema: research.gap_fill.v1
     workflow_id: <ROOT_ID>
     attempt: <ATTEMPT>
     status: ran
     gaps_addressed:
       - "Concrete gap addressed"
     claims:
       - claim: "Newly verified finding closing the gap"
         confidence: high # high | medium | low
         source: "path/to/file.ext:10" # or "https://..." or "commit abc1234"
     remaining_unknowns:
       - "Any gap that could not be verified empirically and must be demoted to Open Unknowns"
     ---
     ```
     Follow with concise markdown (`>= 20` chars) detailing the targeted verification results.
   - Do NOT write `research_review.verdict` (verdict is owned exclusively by `revise-dossier`).
   - Close with `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Completed targeted gap-fill in $ARTIFACT_ROOT/gap-fill.md"`.
