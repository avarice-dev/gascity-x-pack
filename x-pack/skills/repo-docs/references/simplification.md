# Running a simplification pass

Read this when trimming or tightening a document or an entire documentation
corpus — "simplify the docs", "this page is a wall of text", "cut redundancy",
or during a `docs-sweep`. `SKILL.md` §5–§7 define the *moves* (convert to a
cheaper carrier, delete dead load, emphasis, diagrams). This file is the
*process*: how to run those moves across real pages without dropping facts or
drifting from the code.

## The goal

Remove **redundancy, stale claims, and unnecessary words**, and make the point *sharper*, not
thinner. **Word count is the output, not the target** — never trim toward a
number. Delete dead/stale/redundant/untrackable claims outright, move dense
material to a cheaper carrier (a table, a `<details>` block, a diagram, or a
link to the page that already owns it), and delete what was only restatement. A
reader should land on a leaner page and understand *more*, faster.

How much a page sheds depends entirely on how much *genuine redundancy* it
carries — not on a target percentage:

- A page that **restates what a sibling page owns** sheds a lot via
  dedup-by-link.
- A page whose length is **earned teaching** (worked examples plus the runtime
  behavior they illustrate) barely moves — forcing it toward a number guts the
  teaching. Remove its real redundancy and stop.
- A page that is **already lean** gets left alone entirely.

Two corollaries that bite if you forget them:

- **Tables and `<details>` blocks fold content for scannability without
  deleting words.** A page can read dramatically lighter with almost no
  word-count change. Don't measure that work by the word delta, and don't reach
  for aggressive cuts just because the number didn't move.
- **A close trim surfaces stale facts.** Reading every line to decide what's
  redundant is also a fact-check — expect to find code/config drift that
  earlier passes missed. Fix verified drift as you go.

## The per-page loop

1. **Measure.** Run `wc -w <page>` and note the baseline word count (for
   reporting only, not a quota).
2. **Find opportunities, by carrier.** Read the page and tag each heavy passage
   with the move that fits:
   - **dedup-by-link** — prose that re-teaches what a linked overview,
     glossary, or subsystem doc already owns. Replace the restatement with one
     sharp sentence + the link. Keep a fact when the page is *applying* it to a
     decision; cut it when the page is *re-teaching* it.
   - **prose→table** — a set of parallel options, fields, commands, or
     comparisons.
   - **prose→`<details>`** — deep mechanics, power-user edge cases, or long
     digressions. Keep the 80% inline; fold the 20% (or move to a subsystem
     doc).
   - **add / reuse a diagram** — a relationship or flow asserted in prose two
     or more times with no picture. Reuse an existing diagram before authoring a
     new one (`SKILL.md` §7).
   - **delete** — throat-clearing openers, hedge chains,
     said-then-explained-then-summarized restatement, narration of an artifact
     a snippet or table already shows.
3. **Apply** the moves in the page's own voice. Never reflow prose you are
   *not* simplifying — it buries the real change in the diff.
4. **Loss-check** (below) — did you drop anything important?
5. **Fact-check** (below) — does everything you kept or rewrote still match the
   code?
6. **Gates** (`SKILL.md` §9 & [verification.md](verification.md)) — repo doc
   checks, link/anchor/orphan check, config/code fence syntax; inspect any
   rendered diagram you added.
7. **Review, then commit.** Keep each batch to **1–2 docs** so diffs stay
   reviewable and easy to steer before the next batch.

## Loss-check: simplification must not lose facts

Trimming is where real details quietly disappear. After a pass, diff the page
against its pre-trim version (`git diff <base> -- <files>`) and walk the
removed lines:

> For each removed block: is it an important **fact, command, flag, config key,
> caveat, behavior, or worked example** — and is it **preserved nowhere else**
> (`rg` across the canonical docs to check for relocation)?

Most removals are *not* losses. Separate them honestly:

- **Intentional cuts** (leave them gone): terminology migration,
  hedge/restatement deletion, content relocated to a better carrier or owning
  doc (with a link), deliberately retired content, and **removing any claim
  whose symbol, flag, config key, env var, or file path no longer exists in
  source code**. Keeping dead symbols alive via `"deprecated"` / `"legacy"` /
  `"formerly"` hedging in canonical docs violates the current-system doctrine.
- **Genuine losses** (restore): a real detail dropped with no home elsewhere.

Restore a genuine loss as a **sharpened clause, not restored bulk** — fold the
missing *why* back into a sentence you kept rather than re-adding the paragraph
you cut. Condensing a three-term distinction into a two-row table is good; if
the table drops *the reason the distinction matters*, put that reason back in
the lead sentence, not the table.

At corpus scale, run the loss-check independently from the author and have a
synthesis pass re-check each flag against the whole corpus to kill false
positives. **Tell the confirm pass to judge *intent*, not just absence** — a
checker that only asks "is it absent from this file?" will re-flag every
intentional cut as a loss.

## Fact-check: simplified prose drifts from code

Authoring and trimming both introduce drift — a version number goes stale, a
renamed flag survives in prose, a rewritten sentence overstates the
implementation. Before finalizing, verify every **checkable claim** on the
touched pages against the current code:

- CLI commands, subcommands, scripts, and flags
- Config keys, file names, environment variables, and defaults
- File and directory paths
- API endpoints, schemas, data structures, and error strings
- Numeric constants, limits, and test counts/behavior

This is not optional polish. In practice, carefully authored doc prose is wrong
often enough that a verification pass routinely catches several errors per
rewrite. Verify **adversarially**: try to prove each claim *false* against a
specific `file:line`, defaulting to "unverified" rather than "fine". Generated
reference docs are exempt — they are verified by regeneration (`SKILL.md` §8),
not by reading.

## Cadence

**1–2 docs per batch:** simplify → loss-check → fact-check → gates → commit →
next. Resist rewriting an entire corpus in one giant commit; small batches keep
every edit focused, isolate risk, and make review fast.
