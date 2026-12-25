## MANDATORY SKILL REQUIREMENT (READ FIRST)

Load `repo-docs` (`SKILL.md`, `references/simplification.md`, `references/terminology.md`, `references/verification.md`) from `{{.ConfigDir}}/skills/`, `.claude/skills/{{binding_prefix}}repo-docs/`, or `.agents/skills/`. Follow `repo-docs` strictly (preserve layout unless planned, never edit generated docs or `REQUIREMENTS.md`, never reflow untouched prose, preserve live-code literals).

## Task: Edit your assigned 1–2 documentation files

1. Resolve `<source-anchor-id>` (`gc.input_convoy_id` -> `gc.drain_member_id` if synthetic drain-unit convoy; two-step `bd show`).
2. Read `gc.work_dir` (verify equal to `work_dir`), `owned_files` (**hard boundary: 1–2 files max**, never `REQUIREMENTS.md`), `gc.docs_sweep.artifact_root`, `edit_unit`, `Planned Moves`, and `Do Not Drop`. `cd "$WORKTREE"` (never edit launcher checkout).
3. Measure baseline `wc -w`, apply planned edits verified against live code, keep every live-code `Do Not Drop` item (delete stale/dead/provenance prose cleanly), and run per-file loss, link/anchor, fence, and `git status --porcelain` boundary checks. If while verifying your `owned_files` against live code you discover an additional confirmed factual error or omission inside your `owned_files`, fix it in the same commit and note it in your summary — never leave a confirmed factual error in an owned file unfixed just because it was not listed in `Planned Moves`.
4. Commit only owned files in `$WORKTREE`:
   `git add <owned_file_1> [<owned_file_2>] && git commit -m "docs: <concise summary>" && COMMIT_SHA="$(git rev-parse HEAD)"`
5. Write `$ARTIFACT_ROOT/edit-<source-anchor-id>-summary.md` (`schema: docs-sweep.edit.v1`, `edit_unit`, `commit_sha`, `owned_files`, `word_counts`, `checks: {loss_check, fact_check, links_and_fences}`).
6. Record `commit_sha=$COMMIT_SHA` and `summary_path=$ARTIFACT_ROOT/edit-<source-anchor-id>-summary.md` on `<source-anchor-id>`.
7. Leave `<source-anchor-id>` open — this step's check (`transition.sh` with `pre_checks = "docs-sweep-check.sh,repo-guard-check.sh"` and `action = "close-anchor"`) verifies schema/boundary/hygiene and closes the anchor automatically.
8. Close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Edited and committed owned doc(s) at $COMMIT_SHA"`.

On `gc.attempt > 1`, read `gc.attempt_log` and repair in place.
