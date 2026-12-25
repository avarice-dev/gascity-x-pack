Integrate the per-bead documentation commits onto the sweep branch.

1. Run (never cherry-pick by hand, never modify the launcher checkout):
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" &&
   ROOT_ID="$("$S/workflow-meta" root-id)" &&
   python3 "$S/gc_ops.py" integrate-docs --root "$ROOT_ID"
   ```
   It requires every edit bead to be closed with `gc.outcome=pass`, checks each commit against the bead's `owned_files` and the sweep path rule, and cherry-picks onto `docs-sweep/$ROOT_ID` in `<git-common-dir>/gc-worktrees/docs-sweep-$ROOT_ID`. It records `gc.docs_sweep.{branch,worktree,final_sha}`, writes `combined.diff` and `integration-summary.md`, and is safe to rerun. Item worktrees are left for teardown.
2. Exit `0`: close via `"$S/finish-work" --outcome pass "Integrated doc edit commits onto the sweep branch"`. Exit `75`: transient, run it again. Exit `1`: do not work around it; close with `--outcome fail` and quote the error.
