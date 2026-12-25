Review the bugfix diff for correctness and reproducer integrity, generate the local receipt (`receipt.json` + `receipt.md`), and land according to `publish_mode` (`branch` | `ff_local` | `push`).

1. Read `gc.work_dir`, `gc.bugfix.base_sha`, `gc.bugfix.head_sha`, `gc.bugfix.branch`, `gc.bugfix.repro_file`, `gc.bugfix.repro_sha256`, `gc.bugfix.artifact_root`, and `gc.var.publish_mode` from workflow root metadata.
2. Perform a focused 2-aspect review of `git -C "$WORKTREE" diff "$BASE_SHA..$HEAD_SHA"`:
   - **Correctness:** root cause fixed cleanly without regressions, hidden assumptions, or scope creep.
   - **Reproducer & Gate integrity:** `repro_file` SHA-256 still equals `gc.bugfix.repro_sha256`, `fix-summary.md` lists any `UNCOVERED` gate categories explicitly, zero leaked bead/workflow IDs or hack-justifying comments in diff.
   If a blocking defect is found, fail closed via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome fail --meta "gc.failure_reason=<blocking defect>" "<summary>"`.
3. Run the deterministic repo guard BEFORE landing (`branch` / `ff_local` / `push`) so unapproved mutations or provenance leaks abort before any branch/main update:
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   "$S/checks/repo-guard-check.sh" --mode gate --bundle work --repo "$WORKTREE" --base-sha "$BASE_SHA" --head-sha "$HEAD_SHA" --artifact-root "$ARTIFACT_ROOT"
   ```
4. Handle `publish_mode` (no PR creation, no mail), set `PUBLISH_OUTCOME` (`landed` | `retained` | `failed`), and persist `gc.publish.outcome=$PUBLISH_OUTCOME` via `"$S/workflow-meta" set "gc.publish.outcome=$PUBLISH_OUTCOME"`:
   - `branch`: leave `$BRANCH` ready locally (`PUBLISH_OUTCOME=retained`).
   - `ff_local`: fast-forward the launcher checkout's target branch (`git -C "$LAUNCHER_ROOT" merge --ff-only "$HEAD_SHA"`) if clean and fast-forwardable (`PUBLISH_OUTCOME=landed`); otherwise record `PUBLISH_OUTCOME=failed` and fail closed.
   - `push`: push `$HEAD_SHA` to `origin/$BRANCH` (`git -C "$WORKTREE" push -u origin "$HEAD_SHA:refs/heads/$BRANCH"`, `PUBLISH_OUTCOME=landed`; on failure record `PUBLISH_OUTCOME=failed` and fail closed).
5. Generate deterministic local receipt artifacts (recording observed publish outcome and verification JSON):
   ```bash
   python3 "$S/gc_ops.py" receipt \
     --repo "$WORKTREE" \
     --artifact-root "$ARTIFACT_ROOT" \
     --base-sha "$BASE_SHA" \
     --head-sha "$HEAD_SHA" \
     --verify-json "$ARTIFACT_ROOT/checks/verify-fix-green.json" \
     --tier tiny \
     --publish-mode "$PUBLISH_MODE" \
     --publish-outcome "$PUBLISH_OUTCOME" \
     --workflow-id "$ROOT_ID"
   ```
6. Close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Bugfix review passed and receipt generated (publish_mode=$PUBLISH_MODE)"`.

Gated by `.gc-scripts/checks/repo-guard-check.sh` (`gc.guard.bundle = "work"`).
