---
name: code-simplification
description: Simplify existing code while preserving observable behavior. Use for a simplification pass, a readability refactor, or a review focused on unnecessary branching, state, duplication, or indirection in a change or codebase.
license: Apache-2.0
---

# Code simplification

Make it easier to predict what the code will do and to find where a rule should change. Judge the result by how much the reader must keep in mind. A few extra lines can be worthwhile if they make a decision explicit.

## Establish the boundary

- For a review or plan, recommend changes without editing. For an implementation request or simplification pass, apply the changes you can justify.
- Use the supplied scope. If the task refers to recent work, identify the relevant changes and preserve unrelated edits. Read beyond the target as needed to understand it. If no target can be inferred, ask for one.
- Follow project guidance and nearby conventions. Trace the affected paths through callers, tests, and documentation. Treat current behavior, including the intended effects of work in progress, as the baseline. Flag suspected bugs separately.

## Find what makes the code hard to follow

Pick a concrete question that is harder to answer than it should be. Start where a small change can eliminate a decision, a piece of mutable state, or a detour through other code. For large scopes, work in increments you can verify independently.

| Question | What to try | What to protect |
| --- | --- | --- |
| Which path runs? | Flatten nesting with guards, give a condition a meaningful name, or merge identical branches. | Rule precedence, short-circuiting, cleanup on every exit. |
| Where did this value come from? | Compute it once near use, narrow its lifetime, or replace coordinated flags with one explicit state. | Distinct values such as missing, empty, zero, and false. |
| Where does this rule live? | Consolidate copies that must change together. | Similar-looking rules owned by different policies. |
| Why do I need to open so many files? | Inline a pass-through layer or keep related steps together. | Boundaries that enforce policy, isolate dependencies, or support external callers. |
| What is this block trying to do? | Use the vocabulary of the problem or extract a coherent operation with clear inputs and outputs. | A sequence that is easier to follow in one place. |

For example, if an empty override disables a default, keep the explicit test for absence. Testing whether the value is truthy could silently re-enable the default. If fetching the default performs I/O, fetch it only when the override is absent.

## Verify the simplification

In a review, use these checks to evaluate proposals. When editing, work through them as you go.

1. Identify what could distinguish the old and new versions. For subtle behavior, run a focused check against the original first. A small example that records the result and ordered effects can expose gaps in existing tests.
2. Make the smallest coherent change. Check indirect consumers before removing an apparently unused entry point. Keep explanations of non-obvious constraints. Avoid unrelated formatting or speculative generalization.
3. Run relevant project checks and exercise the paths affected by the rewrite. Compare results, errors, and effects, including their order and frequency. Where relevant, check resource lifetime, concurrency, and performance costs. Preserve the strength of existing tests.
4. Read the result as a caller and a maintainer. Can you answer the original question more easily? If the change only moved complexity or you cannot justify that behavior is preserved, narrow or undo your edit. Preserve others' work. When two versions are equally clear, keep the existing one. A pass can legitimately yield no changes.

## Report the outcome

Lead with what became easier to understand and where. For a review, rank concrete recommendations by impact and show a small before-and-after example when it clarifies the tradeoff. For edits, state what you verified and any gaps. If nothing merits changing, briefly explain why.

---

Adapted from [sammcj/agentic-coding](https://github.com/sammcj/agentic-coding/blob/47bbe91ef324994053d811365cfcfa7a4202b682/Skills/code-simplification/SKILL.md) under [Apache 2.0](LICENSE). Rewritten for general use with scope, decision, and verification guidance.
