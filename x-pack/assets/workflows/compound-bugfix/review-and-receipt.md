Review the bugfix diff for correctness and reproducer integrity. Do not run repo-guard, merge, push, or generate receipts here — `review-approved.sh`, `publish`, and post-settlement `teardown` handle approval, landing, and receipts deterministically.

1. Read `gc.context.{worktree,base_sha,head_sha,artifact_root}` and `gc.verify.{repro_file,repro_sha256}` from workflow root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump`.
2. Perform a focused 2-aspect review of `git -C "$WORKTREE" diff "$BASE_SHA..$HEAD_SHA"`:
   - **Correctness:** root cause fixed cleanly without regressions, hidden assumptions, or scope creep.
   - **Reproducer & Gate integrity:** `repro_file` SHA-256 still equals `gc.verify.repro_sha256`, `$ARTIFACT_ROOT/fix-summary.md` lists any `UNCOVERED` gate categories explicitly, and zero leaked bead/workflow IDs or hack-justifying comments appear in the diff.
3. If a blocking defect is found, fail closed via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome fail --meta "gc.failure_reason=<blocking defect>" "<summary>"`.
4. Otherwise close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Bugfix review passed for $HEAD_SHA"`.

Gated by `.gc-scripts/checks/review-approved.sh` (`gc.review.kind = "bugfix"`).
