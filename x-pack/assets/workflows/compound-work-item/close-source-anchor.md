Resolve `<source-anchor-id>` from `gc.drain_member_id` on the child workflow root. Read `work_dir`, `gc.implementation.base_sha`, and `gc.implementation.summary_path` from the source anchor (falling back to `gc.implementation.summary_path` on the child workflow root).

Read the source anchor via `"${GC_BIN:-gc}" bd show <source-anchor-id> --json 2>/dev/null | jq '.[0]'`. Verify that `work_dir` is an existing git worktree (not the launcher checkout), is clean (`git -C "$WORK_DIR" status --porcelain` is empty), and that `HEAD_SHA="$(git -C "$WORK_DIR" rev-parse HEAD)"` descends from `gc.implementation.base_sha` (`git -C "$WORK_DIR" merge-base --is-ancestor "$BASE_SHA" "$HEAD_SHA"`). Require a nonempty commit range unless the validated summary records an explicit verified no-op. If any check fails, close this step as failed via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome fail "<reason>"` instead of closing the source anchor.

Record the verified SHAs and close only the source anchor:
- `"${GC_BIN:-gc}" bd update <source-anchor-id> --set-metadata 'gc.outcome=pass' --set-metadata "gc.implementation.base_sha=$BASE_SHA" --set-metadata "gc.implementation.head_sha=$HEAD_SHA" --set-metadata "gc.implementation.summary_path=$SUMMARY_PATH"`
- `"${GC_BIN:-gc}" bd close <source-anchor-id> --reason "Verified commit $HEAD_SHA; summary at $SUMMARY_PATH"`
- Read back with `"${GC_BIN:-gc}" bd show <source-anchor-id> --json 2>/dev/null | jq '.[0] | {status, outcome: .metadata["gc.outcome"], head_sha: .metadata["gc.implementation.head_sha"]}'` and confirm `status=closed`, `outcome=pass`, and `head_sha` is a 40-char commit SHA.

Only after `<source-anchor-id>` is confirmed closed, close this step via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Verified commit and closed source anchor <source-anchor-id>"`. Do not close the drain-unit convoy, parent convoy, or workflow root.
