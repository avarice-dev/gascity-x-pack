Prepare the workflow run: validate inputs, resolve canonical `REQUIREMENTS.md`, capture the verbatim user request, generate bounded `repo-map.md`, freeze the base SHA, and dual-write `work_dir` + `gc.work_dir`.

1. Read root ID and launch inputs safely from `workflow-meta` (NEVER interpolate raw `{{var}}` into shell strings; never use `$(pwd)` for durable paths):
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   ROOT_ID="$("$S/workflow-meta" root-id)" &&
   ROOT_DUMP="$("$S/workflow-meta" dump)" &&
   LAUNCHER_ROOT="$(git -C "${GC_RIG_ROOT:-${GC_DIR:-.}}" rev-parse --show-toplevel)"
   ```
2. Validate non-interactive inputs (`tier`: `tiny|standard|deep`; `drain_policy`: `separate|same-session`; `review_mode`: `agent|report`; `publish_mode`: `branch|ff_local|push`; `write_compound_docs`: `false|true`). Reject `review_mode=report` with `publish_mode=push` or `ff_local` (`gc.outcome=fail`, `gc.failure_class=methodology_incompatible`). Never ask questions.
3. Resolve absolute `ARTIFACT_ROOT`: read `RAW_ART` from `gc.var.artifact_root`; if non-empty, keep absolute paths or anchor relative paths to `$LAUNCHER_ROOT` (`case "$RAW_ART" in /*) ARTIFACT_ROOT="$RAW_ART" ;; *) ARTIFACT_ROOT="$LAUNCHER_ROOT/$RAW_ART" ;; esac`); if blank, default to `$LAUNCHER_ROOT/plans/build-$ROOT_ID`. Run `mkdir -p "$ARTIFACT_ROOT"` and verify `git -C "$LAUNCHER_ROOT" check-ignore -q "$ARTIFACT_ROOT"` (record warning if tracked/unignored; do not silently write workflow artifacts into tracked paths). Derive canonical paths under `$ARTIFACT_ROOT`: `requirements.md`, `implementation-plan.md`, `decomposition.md`, `implementation-summary.md`, `review-report.md`, `factory-run.md`.
4. Capture verbatim source request (from `gc.source_bead_id` / `gc.var.context_path`) to `$ARTIFACT_ROOT/user-request.md`. If `gc.var.context_path` is non-empty, resolve relative paths against `$LAUNCHER_ROOT` (never `$(pwd)`), verify it is a readable regular file (fail closed otherwise), and capture its contents verbatim.
5. Resolve & validate `REQUIREMENTS.md` contract via `gc_ops.py`:
   ```bash
   python3 "$S/gc_ops.py" resolve --repo "$LAUNCHER_ROOT" --format json
   ```
   - On `conflict` or `schema_invalid`: hard-fail via `"$S/finish-work" --outcome fail --meta gc.failure_class=hard "<reason>"`.
   - If present, run `python3 "$S/gc_ops.py" validate --repo "$LAUNCHER_ROOT" --format json` and record `gc.requirements.{path,sha256,status,mode}`.
   - If missing, record `gc.requirements.status=bootstrap` (unless `enforce_mode: strict`).
6. Generate bounded `repo-map.md` (`<= 40KB` for ACP safety):
   `python3 "$S/gc_ops.py" repo-map --repo "$LAUNCHER_ROOT" --output "$ARTIFACT_ROOT/repo-map.md" --max-bytes 40000`
7. Freeze `BASE` only on first attempt (if `gc.context.base_sha` is already recorded on the root, reuse both `gc.context.base_sha` and `gc.context.base_branch` unchanged). Otherwise extract `BASE_REF="$(printf '%s\n' "$ROOT_DUMP" | jq -r '.["gc.var.base_ref"] // ""')"` and run `"$S/resolve-base" "$BASE_REF"`. When freezing `gc.context.base_branch`, strip `refs/heads/` and require an actual local branch (`CAND="${BASE_NAME#refs/heads/}"`; `git -C "$LAUNCHER_ROOT" show-ref --verify --quiet "refs/heads/$CAND"`), setting `""` on detached HEAD, tag, raw SHA, or remote-only ref. Persist plain scalars via `"$S/workflow-meta" set`:
   - `work_dir=$LAUNCHER_ROOT`, `gc.work_dir=$LAUNCHER_ROOT` (dual-written identically)
   - `gc.context.base_branch`, `gc.context.base_sha`, `gc.context.artifact_root=$ARTIFACT_ROOT`
   - `gc.requirements.{path,sha256,status,mode}`
   - `gc.var.<name>` for each launch input.
   (All workflow artifact paths are derived by convention from `$ARTIFACT_ROOT`: `user-request.md`, `repo-map.md`, `requirements.md`, `implementation-plan.md`, `decomposition.md`, `implementation-summary.md`, `review-report.md`, `factory-run.md`.)
8. Close via `"$S/finish-work" --outcome pass "Prepared build baseline, REQUIREMENTS status, user-request, and repo-map"`. Do not edit source files.
