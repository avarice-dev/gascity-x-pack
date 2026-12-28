## MANDATORY SKILL REQUIREMENT (READ FIRST)

Load BOTH `code-simplification/SKILL.md` AND `boring-engineering/SKILL.md` (`{{.ConfigDir}}/skills/...`, fallback `.claude/skills/{{binding_prefix}}...` or `.agents/skills/...`). Follow them strictly.

## Task: Evaluate and simplify your assigned item

1. Resolve `<source-anchor-id>` (`gc.input_convoy_id` -> `gc.drain_member_id` if synthetic drain-unit convoy; two-step `bd show`).
2. Read `gc.work_dir` (verify equal to `work_dir`), `base_sha`, `owned_files` (**hard boundary**, never `REQUIREMENTS.md` or `docs/REQUIREMENTS.md`), `gc.context.artifact_root` (propagated by `mint-convoy`), `sweep_item`, and the item description. `cd "$WORKTREE"` (never edit the launcher checkout).
3. Inspect the code, callers, and tests. Choose one of three clean dispositions:
   - **`simplified`**: apply the smallest coherent simplification strictly inside `owned_files`, verify observable behavior is preserved by running relevant project checks/tests, verify `git status --porcelain` is clean after committing only `owned_files`, and record `commit_sha=$(git rev-parse HEAD)` and `disposition=simplified` on `<source-anchor-id>`.
   - **`unnecessary`**: current code is already clear or the proposed change only shifts complexity. Leave the worktree clean at `HEAD == base_sha`, and record `commit_sha=$BASE_SHA`, `disposition=unnecessary`, and `disposition_reason=<brief reason>` on `<source-anchor-id>`.
   - **`deferred`**: safe simplification requires out-of-scope edits or carries unacceptable risk. Leave the worktree clean at `HEAD == base_sha`, and record `commit_sha=$BASE_SHA`, `disposition=deferred`, and `disposition_reason=<brief reason>` on `<source-anchor-id>`.
4. Write `$ARTIFACT_ROOT/item-<source-anchor-id>-summary.md` (item ID, disposition, commit SHA, verification run, concise rationale) and record `summary_path=$ARTIFACT_ROOT/item-<source-anchor-id>-summary.md` on `<source-anchor-id>`.
5. Leave `<source-anchor-id>` open — this step's check (`transition.sh` `action = "close-anchor"`, `mode = "simplify-sweep"`) validates disposition, owned files, and `diff-guard`, and closes the anchor automatically.
6. Close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Completed item (<disposition>) at $COMMIT_SHA"`.

On `gc.attempt > 1`, read `gc.attempt_log` and repair in place.
