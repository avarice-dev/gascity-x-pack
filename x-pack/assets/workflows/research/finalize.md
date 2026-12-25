Validate the final research dossier, publish it to the canonical `docs/research/<slug>.md` path from a clean dedicated detached worktree pinned to `BASE_SHA`, and land according to `gc.var.publish_mode` (`branch` | `ff_local` | `push`).

Run the deterministic publish helper from the launcher checkout:

```bash
"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/publish-research.sh"
```

What the helper enforces:
1. Validates `"$ARTIFACT_ROOT/dossier.md"` against `research.dossier.v1` and verifies `gc.research.approved_dossier_sha256` when recorded by review.
2. Resolves `PUB_WT` from `gc.work_dir` / `resolve_rig_root()` (never `$(pwd -P)`), rejects symlink escapes along `OUTPUT_PATH`, and commits only `OUTPUT_PATH` as a single commit above `BASE_SHA`.
3. Honors `publish_mode` (`branch` preserves `research/<slug>-<ROOT_ID>` via compare-and-swap `git update-ref`, `ff_local` fast-forwards the clean target branch, `push` pushes idempotently when `has_origin=true`). Never creates PRs or sends mail.
4. Records `gc.research.{committed,pushed,final_sha,final_output_path}` and closes via `finish-work` (or blocks cleanly via `block-work` on guard failure).
