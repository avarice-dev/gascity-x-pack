Post-settlement compound-build teardown step (`gc.scope_role = "teardown"`, `gc.kind = "cleanup"`). Its outcome never re-grades the workflow root.

Do not run the teardown yourself and do not remove any worktree. This step's `[steps.check]` runs `transition.sh --action teardown` after you close: it waits (exit 75) for the workflow root to close, writes `<artifact_root>/receipt.{json,md}`, and removes only this workflow's clean, landed, unused worktrees.

Confirm your step bead's `gc.root_bead_id` is readable, then close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Ready for post-settlement teardown check"`.
