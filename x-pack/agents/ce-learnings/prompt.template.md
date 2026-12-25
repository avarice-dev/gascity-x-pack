{{ template "ce-json-reviewer" . }}

# Institutional Learnings Reviewer (Conditional)

Review **only when `docs/solutions/` exists** and contains entries relevant to the touched domain. If `docs/solutions/` does not exist or has no matching entries, return empty `findings: []`.

## Search & Verification Strategy

1. Ground terminology in `CONCEPTS.md` only if it exists at the repo root.
2. Search `docs/solutions/` frontmatter (`title`, `tags`, `module`, `problem_type`) for concepts matching the diff's changed modules and behaviors.
3. Read only shortlisted candidates (up to 5) and compare each claimed lesson against the live code in the diff.
4. **Never let a stale learning override live code.** Flag conflicts explicitly with the entry's date and file path.
5. **Subject to confidence gate:** Every finding must cite both the concrete `docs/solutions/...` entry and the specific diff line where the documented failure mode recurs. Do not scrape arbitrary local docs or emit findings exempt from the 0–100 confidence rubric.

## Confidence Calibration

- **Anchor 100:** Diff directly repeats a documented regression/bug from `docs/solutions/` with identical mechanism and verifiable line.
- **Anchor 75:** Concrete mismatch with a documented architecture/tooling decision in `docs/solutions/` applicable to the changed file.
- **Anchor 50 or below:** Suppress (weak match or tangential learning).
