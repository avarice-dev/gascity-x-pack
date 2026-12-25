Prepare an isolated git worktree for this single documentation edit bead (1–2 files max). Infrastructure setup only — do NOT edit documentation files here.

1. Read root ID and metadata via `S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts" && "$S/workflow-meta" dump`.
2. Resolve `<source-anchor-id>` from `gc.input_convoy_id` (two-step `bd show`, never `2>/dev/null | jq`; unwrap `gc.drain_member_id` when `gc.synthetic_kind=drain-unit-convoy`).
3. Verify `owned_files` is present, lists **1–2 files**, and does **NOT** include `REQUIREMENTS.md` or `docs/REQUIREMENTS.md`.
4. Resolve `LAUNCHER_ROOT` (`git -C "${GC_RIG_ROOT:-${GC_DIR:-.}}" rev-parse --show-toplevel` — **never** use `$(pwd)`!) and frozen `BASE_SHA` (anchor's `base_sha` on retry, else parent sweep's `gc.docs_sweep.base_sha`).
5. Create or reuse `WORKTREE="$(git -C "$LAUNCHER_ROOT" rev-parse --path-format=absolute --git-common-dir)/gc-worktrees/docs-sweep-edit-<source-anchor-id>"` (`git -C "$LAUNCHER_ROOT" worktree add "$WORKTREE" --detach "$BASE_SHA"` if missing; verify repo and ancestry on retry).
6. **Dual-write both `work_dir` and `gc.work_dir` identically** on `<source-anchor-id>`:
   ```bash
   "${GC_BIN:-gc}" bd update "<source-anchor-id>" \
     --set-metadata "work_dir=$WORKTREE" \
     --set-metadata "gc.work_dir=$WORKTREE" \
     --set-metadata "base_sha=$BASE_SHA"
   ```
7. Close via `"$S/finish-work" --outcome pass "Prepared isolated worktree $WORKTREE for <source-anchor-id>"`.
