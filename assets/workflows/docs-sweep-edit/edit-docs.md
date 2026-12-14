## MANDATORY SKILL REQUIREMENT (READ FIRST — DO NOT SKIP)

**Before reading or editing any documentation file, you MUST load and read the `repo-docs` skill and ALL THREE of its reference files:**
1. `.claude/skills/{{binding_prefix}}repo-docs/SKILL.md` (or `.agents/skills/{{binding_prefix}}repo-docs/SKILL.md`)
2. `.claude/skills/{{binding_prefix}}repo-docs/references/simplification.md` (or `.agents/skills/{{binding_prefix}}repo-docs/references/simplification.md`)
3. `.claude/skills/{{binding_prefix}}repo-docs/references/terminology.md` (or `.agents/skills/{{binding_prefix}}repo-docs/references/terminology.md`)
4. `.claude/skills/{{binding_prefix}}repo-docs/references/verification.md` (or `.agents/skills/{{binding_prefix}}repo-docs/references/verification.md`)

**Do NOT start editing until you have read these files.** Follow `repo-docs` strictly:
- Preserve the repository's existing documentation layout unless your edit unit's `Planned Moves` explicitly specifies a new or split file requested by the sweep plan (for newly created files, record `before: 0` in `word_counts`).
- Never hand-edit generated docs (`repo-docs` §8).
- Never reflow prose you are not simplifying.
- Rename concepts in prose only; preserve literal CLI output, config keys, JSON/API fields, flags, and code identifiers (`references/terminology.md`).

---

## Task: Edit your assigned 1–2 documentation files

1. Resolve `<source-anchor-id>` (from your `docs-sweep-edit` root bead's `gc.input_convoy_id` → `gc.drain_member_id` if synthetic drain-unit convoy).
2. Read `<source-anchor-id>` with `"${GC_BIN:-gc}" bd show <source-anchor-id> --json 2>/dev/null | jq '.[0]'`. Extract:
   - `work_dir` — validate it is an absolute existing git worktree (NOT the launcher checkout), then `cd "$WORKTREE"`.
   - `owned_files` — **HARD BOUNDARY: you may edit ONLY these 1–2 files.** Never modify any other file in the worktree.
   - `gc.docs_sweep.artifact_root`, `gc.docs_sweep.plan_path`, `edit_unit`, and the bead's description (`Planned Moves` and `Do Not Drop`).
3. Measure baseline word count (`wc -w`) for each owned file.
4. Apply the planned edits carefully inside `$WORKTREE` following the per-page loop in `references/simplification.md`:
   - Verify every factual claim you add or keep against the codebase inside `$WORKTREE`.
   - Apply carrier conversions (`dedup-by-link`, `prose→table`, `prose→<details>`, diagrams) and dead-load deletions in the page's own voice.
   - Ensure every item in `Do Not Drop` survives (either in this file or verified in a linked owning doc).
5. Run per-file self-checks inside `$WORKTREE`:
   - **Loss-check:** inspect `git diff` and verify no important fact, command, flag, config key, caveat, or worked example disappeared without a home elsewhere.
   - **Link & anchor check:** verify every relative link and `#anchor` in your owned file(s) resolves on disk.
   - **Fence check:** verify every structured code/config fence (`json`, `toml`, `yaml`, `mermaid`) is valid.
   - **Boundary check:** run `git status --porcelain` and confirm ONLY your 1–2 `owned_files` are modified.
6. Commit your changes in `$WORKTREE`:
   ```bash
   git add <owned_file_1> [<owned_file_2>]
   git commit -m "docs: <concise summary of edit unit>"
   COMMIT_SHA=$(git rev-parse HEAD)
   ```
7. Write a per-item summary to `"$ARTIFACT_ROOT/edit-<source-anchor-id>-summary.md"` starting with this exact YAML frontmatter (`schema: docs-sweep.edit.v1`):
   ```yaml
   ---
   schema: docs-sweep.edit.v1
   edit_unit: EDIT-NN
   commit_sha: <full-commit-sha>
   owned_files:
     - <relative/path/1.md>
   word_counts:
     <relative/path/1.md>:
       before: 1200
       after: 980
   checks:
     loss_check: pass
     fact_check: pass
     links_and_fences: pass
   ---
   ```
   Followed by a concise body summarizing the moves applied and self-check results.
8. Record metadata on `<source-anchor-id>`:
   ```bash
   "${GC_BIN:-gc}" bd update "<source-anchor-id>" \
     --set-metadata "commit_sha=$COMMIT_SHA" \
     --set-metadata "summary_path=$ARTIFACT_ROOT/edit-<source-anchor-id>-summary.md"
   ```
9. Leave `<source-anchor-id>` open for `close-edit-anchor`. Close THIS step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Edited and committed owned doc(s) at $COMMIT_SHA"
   ```

**Schema & boundary validation:** This step is gated by `.gc-scripts/checks/docs-sweep-check.sh` (`schema: docs-sweep.edit.v1`), which deterministically verifies the clean worktree, `commit_sha == HEAD`, `1 <= changed files <= 2` subset of `owned_files`, and summary frontmatter. On repair attempts (`gc.attempt > 1`), read errors from `gc.attempt_log` on the check control bead and repair in place.
