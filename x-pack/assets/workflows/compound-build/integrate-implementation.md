Assemble all implementation commits in dependency order into a dedicated integration worktree and run combined verification.

This stage is mandatory before summarization, code review, and publication. Never modify the launcher checkout directly.

1. Read workflow root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump`:
   - `ROOT_ID="$("${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" root-id)"`
   - `ARTIFACT_ROOT` (`gc.var.artifact_root` or `gc.build.artifact_root`)
   - `BASE_SHA` (`gc.build.base_sha`), `gc.var.drain_policy`, and
     `gc.build.implementation_convoy_id`. Require the frozen base from prepare.
2. Collect the passing, closed source anchors from the implementation convoy
   in the drain manifest order. For each, require the recorded `work_dir`,
   `gc.implementation.base_sha`, and `gc.implementation.head_sha`. Verify
   that each worktree belongs to this repository, is clean, and that the
   recorded base is an ancestor of the recorded head. An empty range requires
   an explicitly recorded, verified no-op.
3. Assemble or verify the integration branch for the drain policy:
   - **Separate:** Create `compound-build/$ROOT_ID` in a dedicated worktree
     (`INT_WT="$(pwd)/worktrees/compound-build-$ROOT_ID"`) at `BASE_SHA`.
     Verify each item worktree still points to its recorded head and its
     base matches the frozen build base. Cherry-pick each nonempty
     `<item-base>..<item-head>` range in drain order. If reusing an existing
     integration worktree, verify its repository and branch and reconcile
     previously applied commits before continuing. Resolve cherry-pick
     conflicts and verify the result, or close the step with a failed outcome.
   - **Same-session:** Use `gc.build.shared_worktree` as `INT_WT` and
     `gc.build.shared_branch` as `BRANCH`. Verify the branch and confirm
     that all anchors refer to this worktree. Walk the ranges in order:
     the first item base must equal `BASE_SHA`, each next base must equal
     the previous head, and the final head must equal the worktree HEAD.
     The item commits are already integrated on this branch.
4. Run combined verification inside `$INT_WT`:
   - Follow the rig's `AGENTS.md` and `docker-tools` policy to run the combined build, lint, and test suite against the integrated tree.
   - If combined verification fails, fix integration-level regressions in `$INT_WT` and commit the integration fix, or fail closed with `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome fail "<verification failure>"` if unfixable.
   - Confirm `$INT_WT` has a clean working tree (`git -C "$INT_WT" status --porcelain` is empty).
5. Capture the immutable integration SHA and write evidence artifacts:
   - `INTEGRATION_SHA="$(git -C "$INT_WT" rev-parse HEAD)"`
   - `git -C "$INT_WT" diff "$BASE_SHA..$INTEGRATION_SHA" > "$ARTIFACT_ROOT/integration.diff"`
   - Write `"$ARTIFACT_ROOT/integration-verification.md"` recording `base_sha`, `integration_branch`, `integration_worktree`, `integration_sha`, integrated source anchors and commit SHAs in order, combined verification commands, and observed pass/fail outputs.
6. Persist the immutable integration metadata on the workflow root bead:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set \
     "gc.build.base_sha=$BASE_SHA" \
     "gc.build.integration_branch=$BRANCH" \
     "gc.build.integration_worktree=$INT_WT" \
     "gc.build.integration_sha=$INTEGRATION_SHA" \
     "gc.build.integration_verified=true" \
     "gc.build.integration_verified_sha=$INTEGRATION_SHA" \
     "gc.build.integration_verification_path=$ARTIFACT_ROOT/integration-verification.md"
   ```
7. Close this step via:
   `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Integrated implementation commits onto $BRANCH at $INTEGRATION_SHA with combined verification passing"`
