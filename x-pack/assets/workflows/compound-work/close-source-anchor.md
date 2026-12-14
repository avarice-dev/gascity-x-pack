
Resolve `<source-anchor-id>` using the same rules as `prepare-worktree`. Read `work_dir` from the source anchor and verify the implementation commit and
summary evidence are present in that worktree. Write per-item summary to
{{summary_path}} when set. If `summary_path` is not set, first use
`gc.implementation.summary_path` from the preceding implementation step when it
is present; otherwise use `{{artifact_root}}/task-<source-anchor-id>-summary.md`.

Read the source anchor via `"${GC_BIN:-gc}" bd show <source-anchor-id> --json 2>/dev/null | jq '.[0]'`. Verify `<source-anchor-id>` is NOT a `convoy` (`issue_type`/`type != "convoy"`) — NEVER close a convoy from this step. `gc.work_dir` is the launcher rig root, not the implementation worktree. If the source anchor is a convoy, or its `work_dir` is missing, equals the launcher root, or points at a worktree without the implementation commit, close this step as failed via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome fail "<reason>"` instead of closing the source anchor.

Require `gc.implementation.base_sha` from the source anchor and resolve
`HEAD_SHA="$(git -C "$WORK_DIR" rev-parse HEAD)"`. Verify a clean worktree
and `git -C "$WORK_DIR" merge-base --is-ancestor "$BASE_SHA" "$HEAD_SHA"`.
Require a nonempty range unless the item records a verified no-op. Fail the
step if any check fails. Record the exact SHAs and close only the source anchor:
- `"${GC_BIN:-gc}" bd update <source-anchor-id> --set-metadata 'gc.outcome=pass' --set-metadata "gc.implementation.base_sha=$BASE_SHA" --set-metadata "gc.implementation.head_sha=$HEAD_SHA" --set-metadata "gc.implementation.summary_path=$SUMMARY_PATH"`
- `"${GC_BIN:-gc}" bd close <source-anchor-id> --reason "Verified commit $HEAD_SHA; summary at $SUMMARY_PATH"`
- Read back with `"${GC_BIN:-gc}" bd show <source-anchor-id> --json 2>/dev/null | jq '.[0] | {status, outcome: .metadata["gc.outcome"], head_sha: .metadata["gc.implementation.head_sha"]}'` and confirm `status=closed`, `outcome=pass`, and `head_sha` is a real 40-char commit SHA.

Only after `<source-anchor-id>` is confirmed closed, close this step via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Verified commit and closed source anchor <source-anchor-id>"`. Do not close the drain-unit convoy, parent convoy, or workflow root.
