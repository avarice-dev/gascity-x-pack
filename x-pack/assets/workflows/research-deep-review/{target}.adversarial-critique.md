Deep research review lane: audit `"$ARTIFACT_ROOT/dossier.md"` for topic fidelity, depth, accuracy, blind spots, and mode conformance.

1. Read root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump` (`gc.research.artifact_root`, `gc.research.output_mode`).
2. If `"$ARTIFACT_ROOT/review-adversarial.md"` already exists from an earlier loop attempt, archive it first (`cp "$ARTIFACT_ROOT/review-adversarial.md" "$ARTIFACT_ROOT/review-adversarial.prev.md"`).
3. Read `"$ARTIFACT_ROOT/dossier.md"`, `"$ARTIFACT_ROOT/scope.md"`, and `"$ARTIFACT_ROOT/evidence-risks.md"`.
4. Audit the dossier critically:
   - **Topic fidelity & scope discipline (check first):**
     - Are all scoped questions answered thoroughly and directly?
     - Flag **scope drift** as a blocking gap if the dossier strayed into unsolicited implementation runbooks/migration checklists, turned a discovery request into a "why X isn't worth it" lecture, or padded the report with unrequested lists of competing alternatives when `topic` did not ask for a comparison.
   - **Depth & blind spots:**
     - Are concrete technical limitations, gotchas, or key caveats from `evidence-risks.md` omitted or glossed over?
     - Are any major nuances of the requested topic left unexplained or hand-waved?
   - **Mode-specific checks:**
     - In `report` mode: do NOT demand competing alternatives, decision matrices, or implementation plans. Confirm the write-up stands cleanly as a discovery and understanding report.
     - In `grill-me` mode: verify options in `## Decision Matrix` are not strawmanned, viable options are covered, and a human running `/grill-me` has concrete trade-offs and "what changes if we pick X vs Y" clarity.
   - Do NOT modify `dossier.md` or tracked repository files.
5. Compute the SHA-256 of `"$ARTIFACT_ROOT/dossier.md"`:
   ```bash
   DOSSIER_SHA=$(sha256sum "$ARTIFACT_ROOT/dossier.md" | awk '{print $1}')
   ```
6. Write `"$ARTIFACT_ROOT/review-adversarial.md"` conforming strictly to `research.review.v1`. `workflow_id` is the workflow root ID and `attempt` is the integer from `python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er .attempt` (`S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"`); the step check rejects any other value.
   ```yaml
   ---
   schema: research.review.v1
   workflow_id: <ROOT_ID>
   attempt: <ATTEMPT>
   stage: adversarial-critique
   status: approved # or gaps_found
   dossier_sha256: "<64-char sha256>"
   blocking_gaps: [] # required non-empty (or unverified_claims non-empty) if gaps_found; MUST be [] if approved
   unverified_claims: []
   ---
   ```
   Follow with concise markdown (`>= 20` chars) detailing concrete gaps or confirming the dossier is thorough, accurate, and topic-faithful.
7. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Completed scope and quality critique (status=<approved|gaps_found>) in $ARTIFACT_ROOT/review-adversarial.md"
   ```
