Prepare an isolated git worktree for this single documentation edit bead (1–2 files max). Infrastructure setup only — do NOT edit documentation files here.

1. Get the `docs-sweep-edit` root bead ID via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" root-id` (hard-fail if missing) and inspect root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump`.
2. Resolve `<source-anchor-id>` from the `docs-sweep-edit` root:
   - Read root metadata `gc.input_convoy_id`; hard-fail if missing.
   - Read that input convoy with `"${GC_BIN:-gc}" bd show <input-convoy-id> --json 2>/dev/null | jq '.[0]'`.
   - If input convoy metadata has `gc.synthetic_kind=drain-unit-convoy`, use `gc.drain_member_id` as `<source-anchor-id>` (never use the synthetic convoy ID itself).
   - Otherwise use `<input-convoy-id>` as `<source-anchor-id>`.
3. Read `<source-anchor-id>` with `"${GC_BIN:-gc}" bd show <source-anchor-id> --json 2>/dev/null | jq '.[0]'` and verify `owned_files` is present and lists **at most 2 files**. Hard-fail if `owned_files` is missing or contains more than 2 files.
4. Determine the base commit. Use the anchor's recorded `base_sha` on retry.
   Otherwise follow its `gc.docs_sweep.root_bead_id` and read
   `gc.docs_sweep.base_sha` from the parent sweep. Require a resolvable
   commit and fail closed if the frozen base is missing.
5. Create or reuse a deterministic git worktree at `WORKTREE="$(pwd)/worktrees/<source-anchor-id>"`:
   - If missing, run `git worktree add "$WORKTREE" --detach "$BASE_SHA"`.
   - If present, verify it is a worktree for this repository and the selected base is an ancestor of its HEAD. Fail closed otherwise.
6. Persist the exact base and absolute worktree path on `<source-anchor-id>`:
   ```bash
   "${GC_BIN:-gc}" bd update "<source-anchor-id>" --set-metadata "work_dir=$WORKTREE" --set-metadata "base_sha=$BASE_SHA"
   ```
   Verify `<source-anchor-id>` now has both `work_dir` and `base_sha` set to these values.
7. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Prepared isolated worktree $WORKTREE for <source-anchor-id>"
   ```
