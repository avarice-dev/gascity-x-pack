Integrate simplified per-item commits onto the `simplify-sweep` branch.

1. Run (never cherry-pick by hand, never modify the launcher checkout):
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" &&
   ROOT_ID="$("$S/workflow-meta" root-id)" &&
   python3 "$S/gc_ops.py" integrate-code --root "$ROOT_ID"
   ```
   It verifies every item anchor is closed with `gc.outcome=pass` and a valid `disposition` (`simplified` | `unnecessary` | `deferred`), cherry-picks `simplified` commits in plan order onto `simplify-sweep/$ROOT_ID` in `<git-common-dir>/gc-worktrees/simplify-sweep-$ROOT_ID`, runs `diff-guard`, records `gc.simplify_sweep.{branch,worktree,final_sha,no_changes}`, and writes `combined.diff` + `integration-summary.md` (or sets `gc.simplify_sweep.no_changes=true` when 0 items were simplified). Safe to rerun; item worktrees are left for teardown.
2. Exit `0`: close via `"$S/finish-work" --outcome pass "Integrated simplified simplify-sweep commits"`. Exit `75`: transient, retry. Exit `1`: do not work around it; close with `--outcome fail` and quote the error.
