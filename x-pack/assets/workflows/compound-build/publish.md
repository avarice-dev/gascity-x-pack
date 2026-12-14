Publish the finalized `compound-build` result according to `push` and `open_pr` workflow metadata.

If `push` or `open_pr` is enabled, verify `gc.build.integration_sha`,
`gc.build.integration_branch`, `gc.build.integration_worktree`,
`gc.build.integration_verified=true`, and `gc.build.integration_verified_sha` on
the workflow root bead, and confirm `gc.build.integration_verified_sha ==
gc.build.integration_sha == $(git -C "$INT_WT" rev-parse HEAD)` and the worktree
is clean (`git -C "$INT_WT" status --porcelain` is empty). Also reject
`open_pr=true` when `push=false`, and reject `review_mode=report` when `push=true`
or `open_pr=true`. When `gc.var.review_mode` is `agent` or `interactive`, require
`gc.build.code_review_status=approved` and
`gc.build.code_review_sha == gc.build.integration_sha`.
Fail closed if integration or review metadata is missing, unverified, or mismatched.
Publish strictly from `gc.build.integration_branch` /
`gc.build.integration_worktree` — never from the launcher checkout or
unintegrated task worktrees. If publishing is disabled, record the exact
reason and leave the artifacts and integration branch ready for a later
publisher.

Write a publish result artifact under the workflow artifact root when one is
available. Record the same publish outcome on the workflow root bead and this
publish step before closing.

Required workflow root metadata:

- `gc.build.publish_status=published|noop|failed`
- `gc.build.publish_action=push|pr|push_pr|noop|failed`
- `gc.build.publish_recorded_at=<UTC timestamp>`
- `gc.build.publish_artifact_path=<publish result artifact path>`
- `gc.build.publish_reason=<short machine-readable reason>`

For disabled publishing, use `gc.build.publish_status=noop`,
`gc.build.publish_action=noop`, and a reason such as
`push=false_open_pr=false`. Also record whether remotes were present with
`gc.build.publish_remote_status`.

Close this step only after the publish action or explicit no-op is recorded on
both the workflow root and the publish step.
