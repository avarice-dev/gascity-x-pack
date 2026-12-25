---
name: boring-engineering
description: Choose the simplest design that meets current requirements. Use when planning, implementing, refactoring, or reviewing software to decide what to reuse, what to build, and whether an abstraction, dependency, configuration option, or service is justified.
license: MIT
---

# Boring engineering

Start with the most direct solution that satisfies the whole contract. For each additional moving part, ask **what would break or become harder to maintain if we left this out?** Look for a concrete answer in the task, callers, tests, or operating constraints.

Use these checks as design decisions arise. For a plan or review, give recommendations without editing. When asked to implement, carry the chosen design through verification.

## Define the required behavior

Identify who needs the change, what they must be able to do, and what must keep working. Trace one representative success and the most consequential failure. Include implied requirements such as preserving access checks, accessible interaction, data integrity, and recovery after partial failure where relevant.

Honor explicit design constraints. Separate them from guesses about future consumers. Spend extra attention on decisions that are expensive to reverse, such as public interfaces, stored formats, and deployment boundaries. Keep reversible implementation choices local.

## Check what already fits

Inspect the closest working example, its callers, and relevant tests. Check existing project utilities, platform features, and maintained dependencies before adding code.

- Reuse a solution when its semantics fit. Check defaults, error handling, side effects, and supported environments. A helper that silently skips invalid records cannot satisfy an all-or-nothing import.
- Extend an existing component when it owns the rule and the change makes sense for its callers. If reuse would mix independent policies, share only the common operation.
- Compare the cost of maintaining custom code with the cost of adopting and operating a dependency. Prefer a proven implementation for subtle or high-consequence behavior.

For example, a CSV export may need every member in input order, including inactive members. Reuse the display name formatter, skip the listing helper that filters inactive members, and let a CSV writer handle quoting and embedded newlines.

## Choose the simplest complete design

Compare the direct approach with the proposed extra structure on the same requirements. Consider how a maintainer would trace a failure, change a rule, test the result, and operate the system. Follow established project boundaries.

| Proposed addition | When to consider it | Simpler starting point |
| --- | --- | --- |
| Shared abstraction | A change to one rule must reach every consumer | Keep independent policies local |
| Interface or adapter | Isolates an external contract, translates errors, or enforces a boundary | Call the existing operation directly |
| Configuration | A real operator or caller must choose between supported behaviors | Pick a clear default in the owning module |
| Durable queue | Work must survive interruption and can be retried safely | Complete the work in the request |
| Separate service | A component needs independent deployment, scaling, or isolation | Keep a module in the existing process |
| Cache | Measurements show repeated reads are too costly and the caller can specify acceptable staleness | Read from the source of truth |

## Test the abstraction

Imagine one concrete change to the rule. Which callers **must** change together? An invoice and a quote may share currency formatting while following different rounding policies. Share the formatter and leave rounding with each policy.

One caller can justify a boundary that guarantees cleanup or makes a subtle invariant explicit. Many callers can still represent unrelated rules. If a helper needs a growing list of flags to identify its callers, reconsider what they actually share.

## Check the result

Verify the requested interface, normal outcome, and relevant failure cases with focused tests and project checks. For refactors, compare observable behavior before and after. Inspect the diff for unused options, duplicate implementations, new operational burdens, and unrelated edits. Remove speculative additions you introduced. Preserve existing contracts and safeguards.

For a plan, describe the smallest complete change and how to verify it. For a review, identify the specific cost, propose a smaller alternative, and explain what requirement would tip the decision. If the current design is justified, say so. For implementation, report the outcome, meaningful tradeoffs, and any verification gaps. Skip routine design narration.

---

Adapted from [Alvin de Mesa's Boring Engineering](https://github.com/alvindemesadev/boring-engineering/tree/34dae8cd569039f544c34f9553ff33a45a6ce70f) under the [MIT License](LICENSE).
