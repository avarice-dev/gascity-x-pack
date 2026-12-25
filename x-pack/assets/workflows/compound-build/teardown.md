Post-settlement teardown step (`gc.scope_role = "teardown"`, `gc.kind = "cleanup"`). Its outcome never re-grades the workflow root.

1. Run the idempotent teardown runner against the workflow root:
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   GC_BEAD_ID="$("$S/current-bead" --id)" "$S/checks/transition.sh" --action teardown
   ```
   (This writes `<artifact_root>/receipt.json` and `<artifact_root>/receipt.md` via `gc_ops.py receipt` and removes clean, merged temporary worktrees distinct from the launcher checkout. Dirty or unmerged worktrees are preserved for inspection.)
2. Close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Teardown complete; receipt written and clean worktrees swept"`.
