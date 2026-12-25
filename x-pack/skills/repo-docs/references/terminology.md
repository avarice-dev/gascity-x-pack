# Renaming a concept across the docs

When a project's name for a concept changes (e.g., renaming a domain term,
subsystem label, or user-facing concept), the rule is: **rename the concept in
prose; preserve every literal that reflects the actual program.** The code and
its output are the source of truth — if the docs rename a string the code still
prints or expects, the docs now lie.

## The discipline

1. **Survey first.** Search occurrences across canonical docs (`README.md`,
   `architecture/`, module `README.md`s, `docs/` excluding `docs/archive/`) and
   source code. Read enough context to distinguish *prose* (the concept) from
   *literals*.
2. **Rename prose only**, with judgment per occurrence — fix articles,
   capitalization, and grammar so it reads naturally (e.g. "an X" → "a Y").
3. **Preserve literals (only while they still exist in source code; delete references to removed literals):**
   - Real program output inside a code fence (verify against source code; if
     the program prints it, the doc must match).
   - JSON/API field names, config keys, CLI flags, environment variables, file
     paths, and any backticked code identifier.
   - A *different* concept that happens to share the same word (e.g. a
     third-party library's terminology).
   - **Generated files:** never hand-edit. If the term must change there,
     update the source comments/templates and re-run the generator.
   - **Historical archives (`docs/archive/`):** do not rewrite historical
     records to use newer terminology; they document what was true at the time.
4. **Don't touch source code or internal identifiers** as part of a docs-only
   rename unless explicitly asked. Renaming CLI output strings, config keys, or
   code symbols is a separate code change (with test updates) — flag it as a
   follow-up in your summary so code and docs can align later.
5. **Watch for collateral words.** A word-boundary match for a renamed term
   must not mangle compound terms, adjacent components, or unrelated phrases.
6. **Verify after:** audit every remaining occurrence of the old term in
   canonical docs (outside generated files and `docs/archive/`) and classify
   each as either `"literal (correct)"` or `"missed prose (fix)"`.
