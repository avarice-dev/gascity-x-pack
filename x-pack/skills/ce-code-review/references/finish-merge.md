# Finish-Merge & Convergence Rules

Merge bar and convergence safeguards for synthesizing code-review lane outputs:

## Merge Bar

Review comments should **improve overall code health, not demand perfection**. Approve once no verified blocking defects remain.

## Blocking Gate

- **Blocking (`changes_required` / `iterate`):** ONLY `P0` (`confidence >= 50`), `P1` (`confidence >= 75`), or a verified broken behavior / Rank 1 `REQUIREMENTS.md` contradiction.
- **Non-blocking:** All `P2`/`P3` findings and any finding with `confidence <= 50` route to `residual_risks` or `testing_gaps`.

## R29 / R30 Later-Round Rules (Attempt `>= 2`)

- **R29 (Suppression):** Suppress findings matching prior rejected or deferred entries in `findings-ledger.json` unless concrete new evidence changed.
- **R30 (Fix verification):** Verify only prior blocking fixes and newly modified hunks (`delta.diff`).
- **`session-settled:` protection:** Do not re-open decisions explicitly marked `(session-settled: ...)` unless a concrete P0/P1 regression is proven.

## Step 6b Soft-Bucket Demotion

Demote `advisory` P2/P3 findings from `testing`, `maintainability`, `reliability`, and `adversarial` into non-blocking `testing_gaps` or `residual_risks`.

## Persona Conflict Tie-Breaker

When one reviewer asks for an unrequested guard/abstraction and `maintainability` or `scope` flags it as speculative bloat, keep the simpler design unless a concrete reachable `P0`/`P1` (`confidence >= 75`) failure path is proven.

## Autonomous Boundary

Never pause for a human approval prompt inside review synthesis. Escalate only genuinely broken city/rig/formula setups or exhausted loops via bead state.
