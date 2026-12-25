Post-settlement teardown step (`gc.scope_role = "teardown"`, `gc.kind = "cleanup"`). Its outcome never re-grades the workflow root.

1. Run the idempotent teardown runner:
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   GC_BEAD_ID="$("$S/current-bead" --id)" "$S/checks/transition.sh" --action teardown
   ```
   (Removes clean temporary publish worktrees distinct from the rig root and preserves any dirty state for inspection.)
2. Close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "research teardown complete"`.
