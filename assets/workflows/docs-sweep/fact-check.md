## MANDATORY SKILL REQUIREMENT (READ FIRST — DO NOT SKIP)

**Before reviewing anything, you MUST load and read the `repo-docs` skill and its verification/simplification references:**
1. `.claude/skills/{{binding_prefix}}repo-docs/SKILL.md` (or `.agents/skills/{{binding_prefix}}repo-docs/SKILL.md`)
2. `.claude/skills/{{binding_prefix}}repo-docs/references/verification.md` (or `.agents/skills/{{binding_prefix}}repo-docs/references/verification.md`)
3. `.claude/skills/{{binding_prefix}}repo-docs/references/simplification.md` (or `.agents/skills/{{binding_prefix}}repo-docs/references/simplification.md` — specifically the **Fact-check** section)

---

## Task: Diff-scoped doc fact-check and mechanical gate verification

**SCOPE BOUNDARY — DOCS REVIEW ONLY (NOT A CODE AUDIT):**
- You are reviewing **documentation diffs**, NOT auditing source code. Ignore any generic code-review persona instructions (off-by-one bugs, null checks, race conditions, runtime execution tracing, etc.).
- **Do NOT** read entire source directories or batches of implementation scripts, dig through `git log` history, run `docker`, or run application test suites.
- Only spot-check a specific `file:line` in source when a **line added or modified in the doc diff** makes a concrete checkable claim (a path, CLI command/flag, config key, or numeric constant) that needs quick verification.

1. Read `gc.root_bead_id` from your step bead, then read `gc.docs_sweep.artifact_root`, `gc.docs_sweep.base_sha`, `gc.docs_sweep.worktree`, and `gc.docs_sweep.inventory_path` from the workflow root bead.
2. Operate read-only inside `$SWEEP_WT` (`gc.docs_sweep.worktree`). Do NOT edit repo files in this step.
3. Inspect `git diff "$BASE_SHA..HEAD"` to see the exact documentation changes made by this sweep.
4. **Diff-scoped fact-check:**
   - Check only concrete claims **added or modified in `git diff "$BASE_SHA..HEAD"`** (file/directory paths, CLI commands/flags, config keys/env vars, numeric constants).
   - Do **not** re-audit pre-existing untouched claims or read unrelated source files.
   - Skip generated reference docs (`repo-docs` §8) if any exist; note them as exempt.
5. **Mechanical verification gates (`references/verification.md`):**
   - Run any lightweight repo-native doc/lint/link checks listed in `inventory.md` (if any).
   - Verify every relative link `[text](path)` and `[text](path#anchor)` in touched doc files (fence-aware) resolves on disk and matches an actual heading.
   - Verify every structured code/config fence (`json`, `toml`, `yaml`, etc.) in touched doc files parses cleanly.
   - Verify heading hierarchy (fence-aware) and check that no canonical doc is orphaned from its parent index (`README.md`, `architecture/overview.md`, etc.).
   - Check Mermaid fences for syntax issues (e.g., unquoted parentheses/brackets in node labels).
6. Write `"$ARTIFACT_ROOT/fact-check.md"` starting with this exact YAML frontmatter (`schema: docs-sweep.review.v1`):
   ```yaml
   ---
   schema: docs-sweep.review.v1
   stage: fact-check
   verdict: pass # pass | findings
   blocking_count: 0
   non_blocking_count: 0
   findings: []
   ---
   ```
   *(Each item in `findings` must have `id`, `file`, `severity` (`blocking` or `non-blocking`), and `summary`. `blocking_count` and `non_blocking_count` must match the list exactly, and `verdict` cannot be `pass` when `blocking_count > 0`.)*
   In the Markdown body, include mechanical gate results and detailed `File:Line` / `Code Evidence` / `Exact Fix` notes for each finding.
7. Record `gc.docs_sweep.fact_check_path=$ARTIFACT_ROOT/fact-check.md` on the workflow root bead, then close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Fact-check report written to $ARTIFACT_ROOT/fact-check.md"
   ```

**Schema validation:** This step is gated by `.gc-scripts/checks/docs-sweep-check.sh` (`schema: docs-sweep.review.v1`, `stage: fact-check`). On repair attempts (`gc.attempt > 1`), read errors from `gc.attempt_log` on the check control bead and repair `fact-check.md` in place.
