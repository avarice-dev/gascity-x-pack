Verify and publish the completed `simplify-sweep` branch per `gc.var.publish_mode` (`branch` | `ff_local` | `push`), or record clean `noop` when `gc.simplify_sweep.no_changes == "true"`. Zero PR creation, zero mail.

Run the deterministic publish helper from the launcher checkout:

```bash
S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
ROOT_ID="$("$S/workflow-meta" root-id)"
for TRY in 1 2 3; do
  RC=0; python3 "$S/gc_ops.py" publish --kind simplify-sweep --root-id "$ROOT_ID" || RC=$?
  [ "$RC" -eq 75 ] && [ "$TRY" -lt 3 ] || break
  sleep 30
done
if [ "$RC" -eq 0 ]; then
  "$S/finish-work" --outcome pass "Published simplify-sweep result"
else
  "$S/finish-work" --allow-dirty --outcome fail "simplify-sweep publish failed (see gc.simplify_sweep.publish_error)"
fi
```

Exit 75 is transient and rerunning is safe; the helper verifies the latest `simplify-sweep` approval record, clean worktree, and `diff-guard`, and never force-pushes. Clean worktree removal runs in post-settlement `teardown`.
