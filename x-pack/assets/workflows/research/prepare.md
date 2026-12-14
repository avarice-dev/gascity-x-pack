Prepare the research workflow baseline and validate all launch inputs.

1. Get the workflow root bead ID via `ROOT_ID=$("${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" root-id)` (hard-fail if missing) and inspect root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump`.
2. Read launch vars safely without interpolating raw `{{topic}}` into double-quoted shell strings (topics may contain quotes, `$`, backticks, or newlines):
   - Read `TOPIC` from a single-quoted heredoc or `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" get gc.var.topic` (fallback to heredoc `cat <<'__GC_TOPIC__'`).
   - Validate inputs and fail fast via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/block-work" "<reason>"; exit 0` (always exit immediately after `block-work`, which returns `0`) if any check fails:
     - `DEPTH` (`{{depth}}`) must be `light` or `deep`.
     - `OUTPUT_MODE` (`{{output_mode}}`) must be `report` or `grill-me`.
     - `RUN_SPIKE` (`{{run_spike}}`) must be `auto`, `always`, or `never`.
     - `PUSH` (`{{push}}`, default `false`) must be `true` or `false`.
     - If `DEPTH == "light"` and `RUN_SPIKE == "always"`, fail fast (`run_spike=always is only supported when depth=deep`).
     - Verify git repository state:
       - `BASE_BRANCH=$(git rev-parse --abbrev-ref HEAD)` — must NOT be `HEAD` (detached HEAD; fail fast otherwise).
       - If an `origin` remote exists, resolve the default branch (`DEFAULT_BRANCH=$(git symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null | sed 's|^origin/||' || true)`). When `PUSH=true` and `DEFAULT_BRANCH` is empty, fall back to `DEFAULT_BRANCH=$(git ls-remote --symref origin HEAD 2>/dev/null | awk '/^ref:/ {sub(/^refs\/heads\//, "", $2); print $2; exit}')` and fail fast if `DEFAULT_BRANCH` is still empty (`cannot resolve origin default branch for push=true`). Whenever `DEFAULT_BRANCH` is non-empty and `BASE_BRANCH != DEFAULT_BRANCH`, fail fast (`current branch $BASE_BRANCH does not match default branch $DEFAULT_BRANCH`).
       - `git diff --cached --quiet` — must be clean (no pre-staged files in index; fail fast if staged changes exist).
       - `BASE_SHA=$(git rev-parse HEAD)`.
       - Check whether an `origin` remote exists:
         ```bash
         if git remote get-url origin >/dev/null 2>&1; then
           HAS_ORIGIN=true
         else
           HAS_ORIGIN=false
         fi
         ```
3. Resolve `SLUG` (kebab-case `[a-z0-9-]`, 1–64 chars):
   - If `{{slug}}` is non-empty, use it; otherwise derive it safely from `TOPIC` using Python: lowercase, replace non-`[a-z0-9]+` with `-`, **truncate to 64 chars first, THEN strip leading/trailing `-`** (so truncation never leaves a trailing hyphen); fallback to `research-$(echo "$ROOT_ID" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9-')` if empty.
   - Always validate the final `SLUG` against `^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$` (fail fast if invalid).
4. Resolve `OUTPUT_PATH`:
   - If `{{output_path}}` is non-empty, use it; otherwise default to `docs/research/${SLUG}.md`.
   - Validate via Python that `OUTPUT_PATH`:
     - is a relative path (no leading `/`, no `..` traversal escaping repo root, no `.git/` component),
     - starts with `docs/research/`, and
     - ends with `.md`.
   - Fail fast via `block-work` if any of these checks fail.
5. Resolve `ARTIFACT_ROOT`:
   - Use `{{artifact_root}}` if non-empty; otherwise `$(pwd)/plans/research-${ROOT_ID}`.
   - Convert to an absolute path and create it (`mkdir -p "$ARTIFACT_ROOT"`).
6. Handle optional `{{context_path}}`:
   - If non-empty, resolve relative paths against `$(pwd)`, verify it is a regular readable file (fail fast if missing or a directory), and copy it to `"$ARTIFACT_ROOT/context-input.md"`.
   - Record `CONTEXT_COPY="$ARTIFACT_ROOT/context-input.md"` (or empty string if none).
7. Record all baseline metadata on the workflow root bead (passing `$TOPIC` as a quoted shell variable populated safely in step 2, never raw template interpolation):
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" set \
     "gc.research.artifact_root=$ARTIFACT_ROOT" \
     "gc.research.topic=$TOPIC" \
     "gc.research.depth=$DEPTH" \
     "gc.research.output_mode=$OUTPUT_MODE" \
     "gc.research.slug=$SLUG" \
     "gc.research.output_path=$OUTPUT_PATH" \
     "gc.research.run_spike=$RUN_SPIKE" \
     "gc.research.base_sha=$BASE_SHA" \
     "gc.research.base_branch=$BASE_BRANCH" \
     "gc.research.has_origin=$HAS_ORIGIN" \
     "gc.research.push=$PUSH" \
     "gc.research.context_path=$CONTEXT_COPY"
   ```
8. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Prepared research baseline (depth=$DEPTH, output_mode=$OUTPUT_MODE, slug=$SLUG, output=$OUTPUT_PATH, has_origin=$HAS_ORIGIN)"
   ```
