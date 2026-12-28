Resolve and publish the isolated worktree for this item. Infrastructure setup only — do not edit source files in the launcher checkout.

1. Read root metadata via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && "$S/workflow-meta" dump` (hard-fail if `root-id` fails).
2. Resolve `<source-anchor-id>` from the root (`compound-work` is drain-only; standalone invocation is unsupported):
   - Read `gc.input_convoy_id` (hard-fail if missing) and verify it matches rendered `{{convoy_id}}`.
   - Two-step `bd show`: `CONVOY_RAW="$("${GC_BIN:-gc}" bd show "$INPUT_CONVOY" --json)" && ...` (never `2>/dev/null | jq`).
   - Require `gc.synthetic_kind=drain-unit-convoy` and non-empty `gc.drain_member_id` (fail closed via `block-work` otherwise).
   - Read `<source-anchor-id>` and fail closed if `issue_type`/`type` is `convoy`.
3. Resolve `LAUNCHER_ROOT` (`git -C "${GC_RIG_ROOT:-${GC_DIR:-.}}" rev-parse --show-toplevel` — **never** use `$(pwd)` for durable paths!) and frozen `BASE_SHA` from the parent build root's `gc.context.base_sha` (or `resolve-base "$BASE_REF"` when standalone).
4. Set `WORKTREE="$(git -C "$LAUNCHER_ROOT" rev-parse --path-format=absolute --git-common-dir)/gc-worktrees/compound-work-<source-anchor-id>"`. Create with `git -C "$LAUNCHER_ROOT" worktree add "$WORKTREE" --detach "$BASE_SHA"` if missing; on retry verify repository, recorded path, base, and ancestry.
5. **Dual-write `work_dir` and `gc.work_dir` identically on `<source-anchor-id>` ONLY** (never overwrite the child workflow root's `gc.work_dir`, matching `docs-sweep-edit` and `simplify-sweep-item`):
   ```bash
   "${GC_BIN:-gc}" bd update "<source-anchor-id>" \
     --set-metadata "work_dir=$WORKTREE" \
     --set-metadata "gc.work_dir=$WORKTREE" \
     --set-metadata "base_sha=$BASE_SHA"
   ```
6. Close via `"$S/finish-work" --outcome pass "Prepared isolated worktree $WORKTREE at $BASE_SHA"`.
