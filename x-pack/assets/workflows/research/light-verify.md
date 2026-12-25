Perform fact-checking, citation verification, and topic-fidelity review of the light research dossier.

1. Read root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump` (`gc.research.artifact_root`, `gc.research.output_mode`).
2. Read `"$ARTIFACT_ROOT/scope.md"`, `"$ARTIFACT_ROOT/evidence-light.md"`, and `"$ARTIFACT_ROOT/dossier.md"`.
3. Verify:
   - Every factual claim in `dossier.md` is backed by cited repo files (spot-check key paths on disk) or cited evidence in `evidence-light.md`.
   - `sources_count` matches the distinct sources in `## Sources & Citations`.
   - **Topic fidelity:** The write-up stays anchored to `topic` — trim or rewrite any unsolicited implementation runbooks, "why not to use X" lecturing, or unrequested alternative catalogs that drifted outside the scope.
   - If `output_mode == "grill-me"`: every `decision_points` entry in frontmatter matches `## Decision Matrix` with concrete options, trade-offs, and a clear recommendation.
   - If `output_mode == "report"`: verify the six report sections (`Executive Summary`, `Verified Findings & Evidence`, `Analysis & Synthesis`, `Caveats, Limitations & Related Context`, `Open Unknowns & Assumptions`, `Sources & Citations`) are present and grounded.
4. If you find factual errors, broken/missing citations, unsupported claims, or scope drift:
   - Fix verifiable errors and trim scope drift directly in `"$ARTIFACT_ROOT/dossier.md"`.
   - Demote any claim that cannot be verified from available evidence explicitly into `## Open Unknowns & Assumptions` (never leave unverified claims stated as facts).
   - Ensure `"$ARTIFACT_ROOT/dossier.md"` still conforms strictly to `research.dossier.v1` for the active `output_mode`.
5. Compute the SHA-256 of the final `"$ARTIFACT_ROOT/dossier.md"`:
   ```bash
   DOSSIER_SHA=$(sha256sum "$ARTIFACT_ROOT/dossier.md" | awk '{print $1}')
   ```
6. Write `"$ARTIFACT_ROOT/review-light.md"` with exact `research.review.v1` frontmatter (`status: approved` with empty `blocking_gaps: []` and `unverified_claims: []`, since any unresolvable items must have been demoted to `Open Unknowns & Assumptions`):
   ```yaml
   ---
   schema: research.review.v1
   workflow_id: <ROOT_ID>
   attempt: <ATTEMPT>
   stage: light-verify
   status: approved
   dossier_sha256: "<64-char sha256>"
   blocking_gaps: []
   unverified_claims: []
   ---
   ```
   Follow with concise markdown (`>= 20` chars) summarizing what was spot-checked and any corrections or demotions applied.
`workflow_id` is the workflow root ID; `attempt` is `python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er .attempt` (`S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"`). This single-pass review is exempt from two-reviewer separation; the step check records `evidence/review/research/attempt-1/approval.json`.

7. Persist the approved dossier SHA-256 on the workflow root and close this step:
   ```bash
   [ -n "$DOSSIER_SHA" ] &&
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set "gc.research.approved_dossier_sha256=$DOSSIER_SHA" &&
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Verified light dossier (sha256=$DOSSIER_SHA) and wrote $ARTIFACT_ROOT/review-light.md"
   ```
