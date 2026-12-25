# Later-Round Synthesis Rules (R29 / R30)

Applies on plan-review and doc-review attempt `>= 2` so loops converge instead of oscillating or re-raising rejected items.

## R29 — Prior Disposition Suppression

When `<prior-decisions>` or the prior iteration ledger records a finding as **rejected**, **deferred**, or **advisory/non-blocking**, suppress any re-emission of the same finding unless **concrete new evidence** changed (the referenced section changed materially, or a new failure trace disproves the prior rejection).

## R30 — Fix-Landed Verification

For each prior blocking finding (`P0` at `confidence >= 50` or `P1` at `confidence >= 75`):
1. Read the current target section on disk.
2. Verify whether the fix landed cleanly.
3. Re-raise the finding **only** if the fix is missing or incomplete.
4. Do not widen the review into unrelated, untouched sections solely because a new attempt started.

## Blocking Gate

Only `P0` (`confidence >= 50`), `P1` (`confidence >= 75`), or a verified contradiction with Rank 1 `docs/REQUIREMENTS.md` blocks approval (`changes_required` / `iterate`). All `P2`/`P3` and `confidence <= 50` findings route to non-blocking `residual_risks` or `deferred_questions`.
