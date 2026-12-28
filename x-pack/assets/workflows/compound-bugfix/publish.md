Publish the approved `compound-bugfix` result according to `gc.var.publish_mode` (`branch` | `ff_local` | `push`). Zero PR creation, zero mail.

Run the deterministic publish helper from the launcher checkout:

```bash
S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
ROOT_ID="$("$S/workflow-meta" root-id)"
for TRY in 1 2 3; do
  RC=0; python3 "$S/gc_ops.py" publish --kind bugfix --root-id "$ROOT_ID" || RC=$?
  [ "$RC" -eq 75 ] && [ "$TRY" -lt 3 ] || break
  sleep 30
done
if [ "$RC" -eq 0 ]; then
  "$S/finish-work" --outcome pass "Published compound-bugfix result"
else
  "$S/finish-work" --allow-dirty --outcome fail "bugfix publish failed (see gc.publish.error)"
fi
```

Exit 75 is transient and rerunning is safe: a destination already at the approved SHA is left alone. The helper never force-pushes.
