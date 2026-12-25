Deep research review lane: fact-check claims, citations, and internal consistency of `"$ARTIFACT_ROOT/dossier.md"`.

1. Read root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump` (`gc.research.artifact_root`).
2. If `"$ARTIFACT_ROOT/review-fact-check.md"` already exists from an earlier loop attempt, archive it first (`cp "$ARTIFACT_ROOT/review-fact-check.md" "$ARTIFACT_ROOT/review-fact-check.prev.md"`).
3. Read `"$ARTIFACT_ROOT/dossier.md"` along with `"$ARTIFACT_ROOT/scope.md"`, `"$ARTIFACT_ROOT/evidence-repo.md"`, `"$ARTIFACT_ROOT/evidence-web.md"`, `"$ARTIFACT_ROOT/evidence-risks.md"`, and `"$ARTIFACT_ROOT/spike.md"`.
4. Spot-check repository file citations directly on disk, check that `sources_count` matches `## Sources & Citations`, and verify that every headline claim in `dossier.md` is genuinely supported by cited evidence (never invented or overstated). Do NOT modify `dossier.md` or tracked repository files.
5. Compute the SHA-256 of `"$ARTIFACT_ROOT/dossier.md"`:
   ```bash
   DOSSIER_SHA=$(sha256sum "$ARTIFACT_ROOT/dossier.md" | awk '{print $1}')
   ```
6. Write `"$ARTIFACT_ROOT/review-fact-check.md"` conforming strictly to `research.review.v1`. `workflow_id` is the workflow root ID and `attempt` is the integer from `python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er .attempt` (`S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"`); the step check rejects any other value. **Severity rule:** any confirmed factual discrepancy, broken citation, or unsupported claim MUST be listed in `blocking_gaps` or `unverified_claims` with `status: gaps_found` — never set `status: approved` while noting a known factual error in prose.
   ```yaml
   ---
   schema: research.review.v1
   workflow_id: <ROOT_ID>
   attempt: <ATTEMPT>
   stage: fact-check
   status: approved # or gaps_found
   dossier_sha256: "<64-char sha256>"
   blocking_gaps: [] # required non-empty (or unverified_claims non-empty) if gaps_found; MUST be [] if approved
   unverified_claims: []
   ---
   ```
   Follow with concise markdown (`>= 20` chars) listing verified checks and any concrete factual discrepancies or missing citations.
7. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Completed fact-check review (status=<approved|gaps_found>) in $ARTIFACT_ROOT/review-fact-check.md"
   ```
