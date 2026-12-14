
Resolve and publish the isolated worktree for this item. This is infrastructure
setup only. Do not edit source files in the launcher checkout.

1. Read the compound-work root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump` (hard-fail if `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" root-id` fails).
2. Resolve `<source-anchor-id>` from the compound-work root (`compound-work` is an internal drain-only formula; standalone invocation is unsupported):
   - read `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" get gc.input_convoy_id` (hard-fail if missing) and verify it matches rendered runtime convoy `{{convoy_id}}`
   - read that input convoy via `"${GC_BIN:-gc}" bd show <input-convoy-id> --json 2>/dev/null | jq '.[0]'`
   - require input convoy metadata `gc.synthetic_kind=drain-unit-convoy` and non-empty `gc.drain_member_id`; fail closed via `block-work` (never fall back to `<input-convoy-id>` or any convoy bead) if `gc.synthetic_kind != drain-unit-convoy`, if `gc.drain_member_id` is empty, or if `gc.drain_member_id == <input-convoy-id>`
   - if root metadata also has `gc.drain_member_id`, it must match the selected drain member
   - read `<source-anchor-id>` via `"${GC_BIN:-gc}" bd show <source-anchor-id> --json 2>/dev/null | jq '.[0]'` and fail closed if its `issue_type`/`type` is `convoy`
3. Validate context path {{context_path}}, files ownership, and verification
   policy for the resolved source anchor.
4. Resolve the exact starting commit. For a drained item, read the control bead
   identified by the child root's `gc.drain_control_id` and follow the control's
   `gc.root_bead_id` to the parent build root. Use its frozen
   `gc.build.base_sha` when present. A standalone run can use a frozen base
   from its own root. If neither supplies a base, read the optional base ref
   from workflow metadata (`BASE_REF=$("${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump | jq -r '.["gc.var.base_ref"] // ""')`),
   run `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/resolve-base" "$BASE_REF"`
   from the launcher checkout, and use the commit SHA it prints last. It takes
   the explicit base ref, else origin's default branch, else (with no origin)
   the local default branch. Fail closed if it fails.
5. Set `WORKTREE="$(pwd)/worktrees/<source-anchor-id>"`. For a new worktree,
   pin the resolved `BASE_SHA` and path on the source anchor before creating
   it with `git worktree add "$WORKTREE" --detach "$BASE_SHA"`. On retry reuse
   the recorded base even if the remote advanced. For an existing worktree,
   verify the repository, recorded path and base, and that the recorded base
   is an ancestor of HEAD. Fail closed if provenance is missing or invalid.
6. Persist and read back both values on the source anchor (the original member
   for a synthetic drain-unit convoy):
   `"${GC_BIN:-gc}" bd update <source-anchor-id> --set-metadata "work_dir=$WORKTREE" --set-metadata "gc.implementation.base_sha=$BASE_SHA"`
   Then close with `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Prepared isolated worktree $WORKTREE at $BASE_SHA"`.
