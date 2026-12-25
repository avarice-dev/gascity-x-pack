Review the bugfix diff for correctness and reproducer integrity, generate the local receipt (`receipt.json` + `receipt.md`), and land according to `publish_mode` (`branch` | `ff_local` | `push`).

1. Read `gc.work_dir`, `gc.bugfix.base_sha`, `gc.bugfix.head_sha`, `gc.bugfix.branch`, `gc.bugfix.repro_file`, `gc.bugfix.repro_sha256`, `gc.bugfix.artifact_root`, and `gc.var.publish_mode` from workflow root metadata.
2. Perform a focused 2-aspect review of `git -C "$WORKTREE" diff "$BASE_SHA..$HEAD_SHA"`:
   - **Correctness:** root cause fixed cleanly without regressions, hidden assumptions, or scope creep.
   - **Reproducer & Gate integrity:** `repro_file` SHA-256 still equals `gc.bugfix.repro_sha256`, `fix-summary.md` lists any `UNCOVERED` gate categories explicitly, zero leaked bead/workflow IDs or hack-justifying comments in diff.
   If a blocking defect is found, fail closed via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome fail --meta "gc.failure_reason=<blocking defect>" "<summary>"`.
3. Generate deterministic local receipt artifacts:
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   python3 "$S/gc_ops.py" receipt \
     --repo "$WORKTREE" \
     --artifact-root "$ARTIFACT_ROOT" \
     --base-sha "$BASE_SHA" \
     --head-sha "$HEAD_SHA" \
     --tier tiny \
     --publish-mode "$PUBLISH_MODE" \
     --workflow-id "$ROOT_ID"
   ```
4. Handle `publish_mode` (no PR creation, no mail):
   - `branch`: leave `$BRANCH` ready locally.
   - `ff_local`: fast-forward the launcher checkout's target branch (`git -C "$LAUNCHER_ROOT" merge --ff-only "$HEAD_SHA"`) if clean and fast-forwardable; fail closed otherwise.
   - `push`: push `$HEAD_SHA` to `origin/$BRANCH` (`git -C "$WORKTREE" push -u origin "$HEAD_SHA:refs/heads/$BRANCH"`).
5. Close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Bugfix review passed and receipt generated (publish_mode=$PUBLISH_MODE)"`.

Gated by `.gc-scripts/checks/repo-guard-check.sh` (`gc.guard.bundle = "work"`).
