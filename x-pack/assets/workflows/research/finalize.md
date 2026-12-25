Validate the final research dossier, publish it to the canonical `docs/research/<slug>.md` path as one commit above `BASE_SHA`, and land according to `gc.var.publish_mode` (`branch` | `ff_local` | `push`).

Run the deterministic publish helper from the launcher checkout:

```bash
S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
for TRY in 1 2 3; do
  RC=0; "$S/publish-research.sh" || RC=$?
  [ "$RC" -eq 75 ] && [ "$TRY" -lt 3 ] || break
  sleep 30
done
if [ "$RC" -eq 0 ]; then
  "$S/finish-work" --outcome pass "Published the research dossier"
else
  "$S/finish-work" --allow-dirty --outcome fail "research publish failed (see gc.research.publish_error)"
fi
```

Exit 75 is transient and rerunning is safe: a destination already at the approved SHA is left alone. The helper never force-pushes.

What the helper enforces:
1. Requires this workflow's `approved` research approval record, and `"$ARTIFACT_ROOT/dossier.md"` matching its `approved_blob_sha256`.
2. Commits only `OUTPUT_PATH` as a single commit above `BASE_SHA`, in a temporary worktree outside the launcher checkout; rejects symlink escapes; runs `diff-guard`. A rerun reuses the commit.
3. Honors `publish_mode` (`branch` preserves `research/<slug>-<ROOT_ID>`, `ff_local` fast-forwards the clean target branch, `push` pushes to the target branch only if `origin` is still at `BASE_SHA`). Never creates PRs or sends mail.
4. Records `gc.research.{committed,pushed,ff_local,final_sha,final_output_path}` or `gc.research.publish_error`.
