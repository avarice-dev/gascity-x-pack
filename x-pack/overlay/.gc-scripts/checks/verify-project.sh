#!/usr/bin/env bash
# Language-agnostic project verification gate consuming gc_ops.py discover-gates.
# Uses gc_ops.py resolve-context so checkout, logical step identity, and
# artifact_root agree across all workflows; enforces strict Red/Green evidence
# for reproducer modes; tracks consecutive identical failures per logical step.
#
# Usage:
#   verify-project.sh [--mode item|integration|repro-red|fix-green]
#                     [--repo PATH] [--artifact-root PATH] [--components CSV]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC2034
CHECK_NAME="verify-project"
# shellcheck source=lib-check-helpers.sh
source "$SCRIPT_DIR/lib-check-helpers.sh"

MODE=""
REPO_PATH=""
ARTIFACT_ROOT=""
COMPONENTS=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    --mode) MODE="${2:-}"; shift 2 ;;
    --mode=*) MODE="${1#--mode=}"; shift ;;
    --repo) REPO_PATH="${2:-}"; shift 2 ;;
    --repo=*) REPO_PATH="${1#--repo=}"; shift ;;
    --artifact-root) ARTIFACT_ROOT="${2:-}"; shift 2 ;;
    --artifact-root=*) ARTIFACT_ROOT="${1#--artifact-root=}"; shift ;;
    --components) COMPONENTS="${2:-}"; shift 2 ;;
    --components=*) COMPONENTS="${1#--components=}"; shift ;;
    -h|--help)
      echo "Usage: verify-project.sh [--mode item|integration|repro-red|fix-green] [--repo PATH] [--artifact-root PATH] [--components CSV]"
      exit 0
      ;;
    *) fail_infra "unknown argument: $1" ;;
  esac
done

command -v jq >/dev/null 2>&1 || fail_infra "jq is required on PATH"
GC_OPS="$SCRIPT_DIR/../gc_ops.py"
[ -f "$GC_OPS" ] || fail_infra "gc_ops.py missing: $GC_OPS"

ROOT_ID=""
REPRO_CMD=""
REPRO_FILE=""
REPRO_SHA256=""
REPRO_RED_VERIFIED=""
REPRO_RED_CMD_SHA=""
LOGICAL_KEY="local"

if [ -n "${GC_BEAD_ID:-}" ] && command -v "${GC_BIN:-gc}" >/dev/null 2>&1; then
  GC_ERR="$(mktemp)"
  trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP
  BEAD_JSON="$(fetch_bead_json "$GC_BEAD_ID" "$GC_ERR")"
  [ -n "$MODE" ] || MODE="$(metadata_value "$BEAD_JSON" "gc.verify.mode")"
  [ -n "$COMPONENTS" ] || COMPONENTS="$(metadata_value "$BEAD_JSON" "gc.verify.components")"
  ROOT_ID="$(metadata_value "$BEAD_JSON" "gc.root_bead_id")"
  [ -n "$ROOT_ID" ] || ROOT_ID="$GC_BEAD_ID"
  ROOT_JSON="$BEAD_JSON"
  if [ "$ROOT_ID" != "$GC_BEAD_ID" ]; then
    ROOT_JSON="$(fetch_bead_json "$ROOT_ID" "$GC_ERR")"
  fi
  REPRO_CMD="$(metadata_value "$ROOT_JSON" "gc.bugfix.repro_cmd")"
  REPRO_FILE="$(metadata_value "$ROOT_JSON" "gc.bugfix.repro_file")"
  REPRO_SHA256="$(metadata_value "$ROOT_JSON" "gc.bugfix.repro_sha256")"
  REPRO_RED_VERIFIED="$(metadata_value "$ROOT_JSON" "gc.bugfix.repro_red_verified")"
  REPRO_RED_CMD_SHA="$(metadata_value "$ROOT_JSON" "gc.bugfix.repro_red_cmd_sha256")"
fi

[ -n "$MODE" ] || MODE="item"
case "$MODE" in
  item|integration|repro-red|fix-green) ;;
  *) fail_infra "invalid --mode / gc.verify.mode '$MODE' (expected item|integration|repro-red|fix-green)" ;;
esac

FALLBACK_REPO=""
if [ -z "$REPO_PATH" ]; then
  FALLBACK_REPO="$(resolve_rig_root "$SCRIPT_DIR" 2>/dev/null || true)"
fi

CTX_ARGS=(--scope "$([ "$MODE" = "integration" ] && echo integration || echo step)")
[ -n "${GC_BEAD_ID:-}" ] && CTX_ARGS+=(--bead-id "$GC_BEAD_ID")
[ -n "$REPO_PATH" ] && CTX_ARGS+=(--repo "$REPO_PATH")
[ -n "$ARTIFACT_ROOT" ] && CTX_ARGS+=(--artifact-root "$ARTIFACT_ROOT")
[ -n "$FALLBACK_REPO" ] && CTX_ARGS+=(--fallback-repo "$FALLBACK_REPO")

if [ -n "${GC_BEAD_ID:-}" ]; then
  CTX_JSON="$(resolve_context_json "$GC_OPS" "${CTX_ARGS[@]}")"
  REPO_PATH="$(printf '%s' "$CTX_JSON" | jq -r '.repo_path // ""')"
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(printf '%s' "$CTX_JSON" | jq -r '.artifact_root // ""')"
  LOGICAL_KEY="$(printf '%s' "$CTX_JSON" | jq -r '.logical_step_key // "local"')"
fi

if [ -z "$REPO_PATH" ]; then
  REPO_PATH="$(resolve_rig_root "$SCRIPT_DIR")"
fi
[ -d "$REPO_PATH" ] || fail_infra "repository directory not found: $REPO_PATH"

SAFE_LOGICAL="${LOGICAL_KEY//[^A-Za-z0-9._-]/_}"

# Track consecutive identical failure digests keyed by (logical_step_key, gate_label).
record_failure_and_exit() {
  local label="$1" output="$2"
  local digest state_dir state_file prev_digest prev_count count
  digest="$(printf '%s' "$output" | sha256sum | awk '{print $1}')"
  state_dir="${ARTIFACT_ROOT:-${TMPDIR:-/tmp}}/checks"
  mkdir -p "$state_dir" 2>/dev/null || state_dir="${TMPDIR:-/tmp}"
  state_file="${state_dir}/verify-streak-${SAFE_LOGICAL}-${label}.state"
  prev_digest=""
  prev_count=0
  if [ -f "$state_file" ]; then
    read -r prev_digest prev_count < "$state_file" 2>/dev/null || true
  fi
  if [ "$prev_digest" = "$digest" ]; then
    count=$(( ${prev_count:-0} + 1 ))
  else
    count=1
  fi
  printf '%s %s\n' "$digest" "$count" > "$state_file" 2>/dev/null || true
  if [ "$count" -ge 3 ]; then
    fail_hard "identical verification failure repeated ${count}x consecutively for ${label} (digest=${digest:0:12}): $(printf '%s' "$output" | head -c 400)"
  fi
  emit_digest_and_fail "$label" "$output" 1
}

clear_failure_streak() {
  local label="$1"
  local state_dir="${ARTIFACT_ROOT:-${TMPDIR:-/tmp}}/checks"
  rm -f "${state_dir}/verify-streak-${SAFE_LOGICAL}-${label}.state" 2>/dev/null || true
}

is_infra_exit_code() {
  local rc="$1"
  case "$rc" in
    124|125|126|127|130|137|143) return 0 ;;
    *) return 1 ;;
  esac
}

validate_repo_rel_file() {
  local rel="$1" real_repo real_file
  [ -n "$rel" ] || fail_artifact "repro_file is required"
  case "$rel" in
    /*|..|../*|*/../*|*/..)
      fail_artifact "repro_file must be a repo-relative path without '..': $rel"
      ;;
  esac
  command -v python3 >/dev/null 2>&1 || fail_infra "python3 is required on PATH"
  [ -f "$REPO_PATH/$rel" ] || fail_artifact "repro_file does not exist in $REPO_PATH: $rel"
  real_repo="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$REPO_PATH")" || \
    fail_infra "failed to resolve repository root: $REPO_PATH"
  real_file="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$REPO_PATH/$rel")" || \
    fail_infra "failed to resolve repro_file path: $rel"
  [ -f "$real_file" ] || fail_artifact "repro_file does not exist in $REPO_PATH: $rel"
  case "$real_file" in
    "$real_repo"/*) ;;
    *) fail_artifact "repro_file resolves outside repository root: $rel" ;;
  esac
}

# Reproducer-first Red phase: requires repo-relative file + command, persists Red evidence,
# and rejects pass (0) or runner-setup/timeout/interrupt exit codes (124, 125, 126, 127, 130, 137, 143).
if [ "$MODE" = "repro-red" ]; then
  [ -n "$REPRO_CMD" ] || fail_artifact "missing gc.bugfix.repro_cmd on workflow root"
  validate_repo_rel_file "$REPRO_FILE"
  NEW_SHA="$(sha256sum "$REPO_PATH/$REPRO_FILE" | awk '{print $1}')"
  CMD_SHA="$(printf '%s' "$REPRO_CMD" | sha256sum | awk '{print $1}')"
  if [ "$REPRO_RED_VERIFIED" = "true" ]; then
    if [ -n "$REPRO_SHA256" ] && [ "$REPRO_SHA256" != "$NEW_SHA" ]; then
      fail_artifact "repro_file changed between Red attempts ($NEW_SHA != $REPRO_SHA256)"
    fi
    if [ -n "$REPRO_RED_CMD_SHA" ] && [ "$REPRO_RED_CMD_SHA" != "$CMD_SHA" ]; then
      fail_artifact "repro_cmd changed between Red attempts"
    fi
  fi
  RC=0
  OUT="$(cd "$REPO_PATH" && sh -c "$REPRO_CMD" 2>&1)" || RC=$?
  if [ "$RC" -eq 0 ]; then
    fail_artifact "repro-red expected reproducer to FAIL, but it passed (exit 0)"
  fi
  if is_infra_exit_code "$RC"; then
    fail_artifact "repro-red command failed with infra/runner-setup/signal error (exit $RC): $(printf '%s' "$OUT" | head -c 300)"
  fi
  if [ -n "${ROOT_ID:-}" ] && command -v "${GC_BIN:-gc}" >/dev/null 2>&1; then
    "${GC_BIN:-gc}" bd update "$ROOT_ID" \
      --set-metadata "gc.bugfix.repro_sha256=$NEW_SHA" \
      --set-metadata "gc.bugfix.repro_red_verified=true" \
      --set-metadata "gc.bugfix.repro_red_cmd_sha256=$CMD_SHA" >/dev/null || \
      fail_infra "failed to persist Red reproducer evidence on $ROOT_ID"
  fi
  echo "verify-project (repro-red): confirmed reproducer fails (exit $RC, sha256=${NEW_SHA:0:12})"
  exit 0
fi

# Fix-green phase: fail closed unless Red evidence (file, digest, verified flag, command hash) is present and unchanged.
if [ "$MODE" = "fix-green" ]; then
  [ -n "$REPRO_CMD" ] || fail_artifact "fix-green requires gc.bugfix.repro_cmd from Red phase"
  [ -n "$REPRO_SHA256" ] || fail_artifact "fix-green requires gc.bugfix.repro_sha256 from Red phase"
  if [ "$REPRO_RED_VERIFIED" != "true" ]; then
    fail_artifact "fix-green requires gc.bugfix.repro_red_verified=true (got '${REPRO_RED_VERIFIED:-<missing>}')"
  fi
  [ -n "$REPRO_RED_CMD_SHA" ] || fail_artifact "fix-green requires gc.bugfix.repro_red_cmd_sha256 from Red phase"
  CUR_CMD_SHA="$(printf '%s' "$REPRO_CMD" | sha256sum | awk '{print $1}')"
  if [ "$CUR_CMD_SHA" != "$REPRO_RED_CMD_SHA" ]; then
    fail_artifact "fix-green repro_cmd changed since Red phase"
  fi
  validate_repo_rel_file "$REPRO_FILE"
  CUR_SHA="$(sha256sum "$REPO_PATH/$REPRO_FILE" | awk '{print $1}')"
  if [ "$CUR_SHA" != "$REPRO_SHA256" ]; then
    fail_hard "repro file $REPRO_FILE was modified ($CUR_SHA != $REPRO_SHA256)"
  fi
  RC=0
  OUT="$(cd "$REPO_PATH" && sh -c "$REPRO_CMD" 2>&1)" || RC=$?
  if is_infra_exit_code "$RC"; then
    fail_infra "repro-fix-green failed with infra/runner-setup/signal error (exit $RC): $(printf '%s' "$OUT" | head -c 400)"
  elif [ "$RC" -ne 0 ]; then
    record_failure_and_exit "repro-fix-green" "$OUT"
  fi
  clear_failure_streak "repro-fix-green"
  echo "verify-project (fix-green): reproducer passed"
fi

# Remove any stale verification result before running gates so a failed run never leaves an old pass.
if [ -n "$ARTIFACT_ROOT" ]; then
  rm -f "$ARTIFACT_ROOT/checks/verify-${MODE}.json" 2>/dev/null || true
fi

# Discover language-agnostic verification gates (fail closed on malformed JSON).
DG_ARGS=(discover-gates --repo "$REPO_PATH" --format json)
[ -n "$COMPONENTS" ] && DG_ARGS+=(--components "$COMPONENTS")
GATES_JSON=""
GATES_RC=0
GATES_JSON="$(run_py "$GC_OPS" "${DG_ARGS[@]}" 2>&1)" || GATES_RC=$?
if [ "$GATES_RC" -ne 0 ]; then
  fail_infra "gc_ops.py discover-gates failed (exit $GATES_RC): $(printf '%s' "$GATES_JSON" | head -c 400)"
fi

jq -e 'type == "object"' >/dev/null 2>&1 <<< "$GATES_JSON" || \
  fail_infra "gc_ops.py discover-gates emitted invalid JSON: $(printf '%s' "$GATES_JSON" | head -c 300)"

UNCOVERED="$(printf '%s' "$GATES_JSON" | jq -r '
  (.categories // .gates // .) | to_entries[]
  | select((.value.status // "") == "UNCOVERED" or (((.value.commands // .value) | if type == "array" then length else 0 end) == 0))
  | .key
' | paste -sd ',' -)"
if [ -n "$UNCOVERED" ]; then
  echo "verify-project: UNCOVERED categories: $UNCOVERED"
fi

CMDS="$(printf '%s' "$GATES_JSON" | jq -r '
  (.categories // .gates // .) | to_entries[]
  | .key as $cat
  | (.value.commands // (if (.value | type) == "array" then .value else [] end))[]
  | if type == "string" then "\($cat)\t\(.)"
    elif type == "object" then "\($cat)\t\(.cmd // .command // "")"
    else empty end
')"

git_tracked_diff_sha() {
  local repo="$1"
  {
    git -C "$repo" --no-pager diff --binary --no-ext-diff --no-textconv 2>/dev/null || exit 1
    printf '\n--GC-INDEX--\n'
    git -C "$repo" --no-pager diff --cached --binary --no-ext-diff --no-textconv 2>/dev/null || exit 1
  } | sha256sum | awk '{print $1}'
}

assert_repo_unmutated() {
  local gate_cat="$1" gate_cmd="$2"
  local head_after status_after diff_sha_after summary
  head_after="$(git -C "$REPO_PATH" rev-parse --verify HEAD 2>/dev/null || true)"
  if [ "$head_after" != "$HEAD_BEFORE" ]; then
    fail_artifact "verification gate [$MODE/$gate_cat] moved HEAD (${HEAD_BEFORE:-<unborn>} -> ${head_after:-<unborn>}) while running: $gate_cmd"
  fi
  status_after="$(git -C "$REPO_PATH" status --porcelain=v1 --untracked-files=no 2>/dev/null)" || \
    fail_infra "git status failed in $REPO_PATH"
  diff_sha_after="$(git_tracked_diff_sha "$REPO_PATH")" || \
    fail_infra "git diff failed in $REPO_PATH"
  if [ "$status_after" != "$STATUS_BEFORE" ] || [ "$diff_sha_after" != "$DIFF_SHA_BEFORE" ]; then
    summary="$(printf '%s' "$status_after" | tr '\n' ' ' | head -c 240)"
    fail_artifact "verification gate [$MODE/$gate_cat] mutated tracked files while running: $gate_cmd${summary:+ (status: $summary)}"
  fi
}

IN_GIT=0
HEAD_BEFORE=""
STATUS_BEFORE=""
DIFF_SHA_BEFORE=""
if command -v git >/dev/null 2>&1 && git -C "$REPO_PATH" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  IN_GIT=1
  HEAD_BEFORE="$(git -C "$REPO_PATH" rev-parse --verify HEAD 2>/dev/null || true)"
  STATUS_BEFORE="$(git -C "$REPO_PATH" status --porcelain=v1 --untracked-files=no 2>/dev/null)" || \
    fail_infra "git status failed in $REPO_PATH"
  DIFF_SHA_BEFORE="$(git_tracked_diff_sha "$REPO_PATH")" || \
    fail_infra "git diff failed in $REPO_PATH"
fi

RAN=0
while IFS=$'\t' read -r -u 3 cat cmd; do
  [ -n "$cmd" ] || continue
  RAN=$((RAN + 1))
  echo "verify-project [$MODE/$cat]: running $cmd"
  RC=0
  OUT="$(cd "$REPO_PATH" && sh -c "$cmd" < /dev/null 3<&- 2>&1)" || RC=$?
  if [ "$IN_GIT" -eq 1 ]; then
    assert_repo_unmutated "$cat" "$cmd"
  fi
  if is_infra_exit_code "$RC"; then
    fail_infra "verify-${cat} failed with tool/timeout/interrupt infra error (exit $RC): $(printf '%s' "$OUT" | head -c 400)"
  fi
  if [ "$RC" -ne 0 ]; then
    record_failure_and_exit "verify-${cat}" "$OUT"
  fi
  clear_failure_streak "verify-${cat}"
done 3<<EOF
$CMDS
EOF

HEAD_NOW="$(git -C "$REPO_PATH" rev-parse --verify HEAD 2>/dev/null || true)"
STATUS_LABEL="passed"
if [ "$RAN" -eq 0 ]; then
  STATUS_LABEL="no-gates-configured"
fi

if [ -n "$ARTIFACT_ROOT" ]; then
  mkdir -p "$ARTIFACT_ROOT/checks" || fail_infra "cannot create $ARTIFACT_ROOT/checks"
  jq -n \
    --arg mode "$MODE" \
    --arg status "$STATUS_LABEL" \
    --arg head "$HEAD_NOW" \
    --arg repo "$(cd "$REPO_PATH" && pwd -P)" \
    --arg uncovered "${UNCOVERED:-none}" \
    --argjson commands_run "$RAN" \
    '{schema:"gc.verify_result.v1",mode:$mode,status:$status,head_sha:$head,repo:$repo,commands_run:$commands_run,uncovered:$uncovered}' \
    > "$ARTIFACT_ROOT/checks/verify-${MODE}.json" || fail_infra "failed to write $ARTIFACT_ROOT/checks/verify-${MODE}.json"
fi

echo "verify-project ($MODE): $STATUS_LABEL ($RAN gate command(s) executed; uncovered=${UNCOVERED:-none})"
exit 0
