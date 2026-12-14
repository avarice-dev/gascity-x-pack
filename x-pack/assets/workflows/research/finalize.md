Validate the final research dossier, publish it to the canonical `docs/research/<slug>.md` path from a clean dedicated detached worktree pinned to `BASE_SHA`, and push only when `push=true` and an `origin` remote exists.

Run the deterministic publish helper from the launcher checkout:

```bash
"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/publish-research.sh"
```

What the helper enforces:
1. Validates `"$ARTIFACT_ROOT/dossier.md"` against `research.dossier.v1` and verifies `gc.research.approved_dossier_sha256` when recorded by review.
2. Verifies the launcher destination is clean and creates/reuses a clean, **detached** worktree at `worktrees/research-publish-<ROOT_ID>` pinned to `BASE_SHA` (or `gc.research.final_sha` on retry).
3. Rejects any symlink component along `OUTPUT_PATH` and verifies canonical containment below `docs/research/`.
4. Commits (or amends on retry) only `OUTPUT_PATH` as a single commit above `BASE_SHA`, pushes idempotently only when `push=true` and `has_origin=true`, or preserves the commit on `research/<slug>-<ROOT_ID>` via compare-and-swap `git update-ref` (never `branch -f`).
5. Removes the clean worktree, records `gc.research.committed`, `gc.research.pushed`, `gc.research.final_sha`, and `gc.research.final_output_path` on the workflow root bead, and closes this step via `finish-work` (or blocks cleanly via `block-work` on any guard failure).

Do not bypass the helper with manual `git commit`, `git push`, or `git branch -f`. If the helper invokes `block-work` and exits `0`, end your turn immediately without retrying mutations.
