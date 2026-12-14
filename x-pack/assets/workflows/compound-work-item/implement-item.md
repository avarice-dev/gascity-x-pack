Implement this Compound Engineering shared-drain item with {{binding_prefix}}{{implementation_target}}.

1. Resolve the source anchor from the child root's `gc.drain_member_id`.
   Read its `gc.drain_control_id` bead and follow that control bead's
   `gc.root_bead_id` to the parent build root. Verify those relationships.
   Read the parent build's frozen `gc.build.base_sha` and launcher root
   `gc.work_dir` (both recorded by the prepare stage). Fail closed if either is
   missing or `gc.work_dir` is not a git checkout; `<launcher-root>` below is
   that path.
2. Use the dedicated branch `compound-build/<build-root-id>` and worktree
   `<launcher-root>/worktrees/compound-build-<build-root-id>`. The first item
   creates them with `git worktree add -b "$BRANCH" "$WORKTREE" "$BUILD_BASE"`
   from the launcher repository. Before reusing them, verify that the worktree
   belongs to the same repository, has the expected branch checked out, is
   clean, and descends from the frozen build base. Record the absolute path
   and branch on the **parent** build root as `gc.build.shared_worktree` and
   `gc.build.shared_branch` via `gc bd update`.
3. Before editing, record the worktree path (`work_dir`) and its current HEAD
   (`gc.implementation.base_sha`) on the source anchor. Reuse that exact
   item base on retries and verify it is an ancestor of HEAD. For a new item,
   verify that HEAD matches the previous completed item's recorded head
   (or the frozen build base for the first item).
4. Work from the shared worktree and within the anchor's ownership boundary.
   Validate the context path, implement the item, run focused verification,
   and commit the changes. Verify that the worktree is clean and record its
   HEAD as `gc.implementation.head_sha` on the source anchor. An unchanged
   HEAD requires an explicitly documented, verified no-op.
5. Resolve the artifact root (anchoring any relative path to `${GC_RIG_ROOT:-${GC_DIR}}`) and write
   `<artifact-root>/task-<source-anchor-id>-summary.md`. Record the absolute
   `gc.implementation.summary_path` on the child workflow root via
   `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set` and on the source anchor alongside the changed files
   and verification results. Leave the source anchor open for the downstream
   `close-source-anchor` step so it is only closed after summary validation passes.
6. Close the step via
   `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass --meta "gc.implementation.summary_path=<abs-path>" "<summary>"`.

Do not invoke provider-native subagents. This Gas City lane is the work
delegation mechanism for ce-work.

Artifact validation: this step is gated by `.gc-scripts/checks/build-artifact-valid.sh`, which validates the summary recorded at `gc.implementation.summary_path` (fallbacks `gc.build.implementation_summary_path`, then `gc.var.summary_path`) against schema `gc.build.implementation-summary.v1`. On repair attempts (`gc.attempt` greater than 1), read the validator errors from `gc.attempt_log` on the validation loop control bead (the dependent of this step bead) and repair the summary in place instead of rewriting it. Two bounded repair attempts follow the first failure; exhausting them closes this stage with `gc.outcome=fail` and machine-readable validation errors that block downstream stages. Never ask questions in headless mode; record unresolved ambiguity inside the summary.
