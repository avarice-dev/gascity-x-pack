Verify the 1–2 file edit boundary and commit integrity, then close `<source-anchor-id>`.

1. Resolve `<source-anchor-id>` using the same rules as `prepare-worktree`.
2. Read `<source-anchor-id>` with `"${GC_BIN:-gc}" bd show <source-anchor-id> --json 2>/dev/null | jq '.[0]'` and extract `work_dir`, `owned_files`, `base_sha`, `commit_sha`, and `summary_path`.
3. Inside `work_dir`, verify:
   - `git status --porcelain` is clean (no uncommitted edits or untracked files).
   - `commit_sha` exists and is `HEAD` of `work_dir` (and differs from its parent).
   - **Every** commit in `base_sha..commit_sha` touches only `owned_files` (at most 2), including both sides of a rename. Hard-fail if this check fails:
     `uv run --no-project --script "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/checks/validate_docs_sweep.py" --schema docs-sweep.range --work-dir "$work_dir" --base-sha "$base_sha" --commit-sha "$commit_sha" --owned-files "<comma-separated owned_files>"`
   - `summary_path` exists and is non-empty.
4. Close `<source-anchor-id>` directly with `"${GC_BIN:-gc}" bd update` + `"${GC_BIN:-gc}" bd close` (**NEVER** call `finish-work` on `<source-anchor-id>` — `finish-work` only closes your own claimed step bead!):
   ```bash
   "${GC_BIN:-gc}" bd update "<source-anchor-id>" \
     --set-metadata 'gc.outcome=pass' \
     --set-metadata 'gc.work_outcome=shipped'
   "${GC_BIN:-gc}" bd close "<source-anchor-id>" --reason "Verified commit $commit_sha touching only $owned_files; summary at $summary_path"
   ```
   Verify `<source-anchor-id>` has `status=closed` and `gc.outcome=pass` via `"${GC_BIN:-gc}" bd show "<source-anchor-id>" --json 2>/dev/null | jq '.[0]'`.
5. Do NOT close the drain-unit convoy, parent convoy, or `docs-sweep` workflow root from this step.
6. Close THIS claimed step bead:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Verified 1-2 file commit $commit_sha and closed edit anchor <source-anchor-id>"
   ```
