#!/usr/bin/env bash
# Language-agnostic project verification gate consuming gc_ops.py discover-gates.
# Honors .gc-verify.toml overrides (via discover-gates), runs uv-first commands for target-repo Python
# rigs, reports UNCOVERED categories explicitly, and stamps gc.failure_class=hard
# on 3x identical failure digest.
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

if [ -n "${GC_BEAD_ID:-}" ] && command -v "${GC_BIN:-gc}" >/dev/null 2>&1; then
  GC_ERR="$(mktemp)"
  trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP
  BEAD_JSON="$(fetch_bead_json "$GC_BEAD_ID" "$GC_ERR")"
  [ -n "$MODE" ] || MODE="$(metadata_value "$BEAD_JSON" "gc.verify.mode")"
  [ -n "$COMPONENTS" ] || COMPONENTS="$(metadata_value "$BEAD_JSON" "gc.verify.components")"
  ROOT_ID="$(metadata_value "$BEAD_JSON" "gc.root_bead_id")"
  ROOT_JSON="$BEAD_JSON"
  if [ -n "$ROOT_ID" ] && [ "$ROOT_ID" != "$GC_BEAD_ID" ]; then
    ROOT_JSON="$(fetch_bead_json "$ROOT_ID" "$GC_ERR")"
  fi
  if [ -z "$REPO_PATH" ]; then
    REPO_PATH="$(metadata_value "$BEAD_JSON" "gc.work_dir")"
    [ -n "$REPO_PATH" ] || REPO_PATH="$(metadata_value "$BEAD_JSON" "work_dir")"
    [ -n "$REPO_PATH" ] || REPO_PATH="$(metadata_value "$ROOT_JSON" "gc.work_dir")"
    [ -n "$REPO_PATH" ] || REPO_PATH="$(metadata_value "$ROOT_JSON" "work_dir")"
  fi
  if [ -z "$ARTIFACT_ROOT" ]; then
    ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.build.artifact_root")"
    [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.var.artifact_root")"
  fi
  REPRO_CMD="$(metadata_value "$ROOT_JSON" "gc.bugfix.repro_cmd")"
  REPRO_FILE="$(metadata_value "$ROOT_JSON" "gc.bugfix.repro_file")"
  REPRO_SHA256="$(metadata_value "$ROOT_JSON" "gc.bugfix.repro_sha256")"
fi

[ -n "$MODE" ] || MODE="item"
case "$MODE" in
  item|integration|repro-red|fix-green) ;;
  *) fail_infra "invalid --mode / gc.verify.mode '$MODE' (expected item|integration|repro-red|fix-green)" ;;
esac

if [ -z "$REPO_PATH" ]; then
  REPO_PATH="$(resolve_rig_root "$SCRIPT_DIR")"
fi
[ -d "$REPO_PATH" ] || fail_infra "repository directory not found: $REPO_PATH"

# Track repeated identical failure digests; stamp gc.failure_class=hard on 3x match.
record_failure_and_exit() {
  local label="$1" output="$2"
  local digest state_dir state_file count
  digest="$(printf '%s' "$output" | sha256sum | awk '{print $1}')"
  state_dir="${ARTIFACT_ROOT:-${TMPDIR:-/tmp}}/checks"
  mkdir -p "$state_dir" 2>/dev/null || state_dir="${TMPDIR:-/tmp}"
  state_file="${state_dir}/verify-project-${GC_BEAD_ID:-local}.digests"
  printf '%s\n' "$digest" >> "$state_file" 2>/dev/null || true
  count="$(grep -c "^${digest}$" "$state_file" 2>/dev/null || echo 1)"
  if [ "${count:-1}" -ge 3 ]; then
    fail_hard "identical verification failure repeated ${count}x (digest=${digest:0:12}): $(printf '%s' "$output" | head -c 400)"
  fi
  emit_digest_and_fail "$label" "$output" 1
}

# Reproducer-first Red phase: command MUST fail with non-infra exit code.
if [ "$MODE" = "repro-red" ]; then
  [ -n "$REPRO_CMD" ] || fail_artifact "missing gc.bugfix.repro_cmd on workflow root"
  if [ -n "$REPRO_FILE" ] && [ -f "$REPO_PATH/$REPRO_FILE" ]; then
    NEW_SHA="$(sha256sum "$REPO_PATH/$REPRO_FILE" | awk '{print $1}')"
    if [ -n "${ROOT_ID:-}" ] && command -v "${GC_BIN:-gc}" >/dev/null 2>&1; then
      "${GC_BIN:-gc}" bd update "$ROOT_ID" --set-metadata "gc.bugfix.repro_sha256=$NEW_SHA" >/dev/null 2>&1 || true
    fi
  fi
  RC=0
  OUT="$(cd "$REPO_PATH" && sh -c "$REPRO_CMD" 2>&1)" || RC=$?
  if [ "$RC" -eq 0 ]; then
    fail_artifact "repro-red expected reproducer to FAIL, but it passed (exit 0)"
  fi
  if [ "$RC" -eq 126 ] || [ "$RC" -eq 127 ]; then
    fail_artifact "repro-red command failed with infra/command error (exit $RC): $(printf '%s' "$OUT" | head -c 300)"
  fi
  echo "verify-project (repro-red): confirmed reproducer fails (exit $RC)"
  exit 0
fi

# Fix-green phase: assert reproducer file untouched and now passes.
if [ "$MODE" = "fix-green" ]; then
  if [ -n "$REPRO_FILE" ] && [ -n "$REPRO_SHA256" ]; then
    [ -f "$REPO_PATH/$REPRO_FILE" ] || fail_artifact "repro file deleted: $REPRO_FILE"
    CUR_SHA="$(sha256sum "$REPO_PATH/$REPRO_FILE" | awk '{print $1}')"
    if [ "$CUR_SHA" != "$REPRO_SHA256" ]; then
      fail_hard "repro file $REPRO_FILE was modified ($CUR_SHA != $REPRO_SHA256)"
    fi
  fi
  if [ -n "$REPRO_CMD" ]; then
    RC=0
    OUT="$(cd "$REPO_PATH" && sh -c "$REPRO_CMD" 2>&1)" || RC=$?
    if [ "$RC" -ne 0 ]; then
      record_failure_and_exit "repro-fix-green" "$OUT"
    fi
    echo "verify-project (fix-green): reproducer passed"
  fi
fi

# Discover language-agnostic verification gates.
DG_ARGS=(discover-gates --repo "$REPO_PATH" --format json)
[ -n "$COMPONENTS" ] && DG_ARGS+=(--components "$COMPONENTS")
GATES_JSON=""
GATES_RC=0
GATES_JSON="$(run_py "$GC_OPS" "${DG_ARGS[@]}" 2>&1)" || GATES_RC=$?
if [ "$GATES_RC" -ne 0 ]; then
  fail_infra "gc_ops.py discover-gates failed (exit $GATES_RC): $(printf '%s' "$GATES_JSON" | head -c 400)"
fi

UNCOVERED="$(printf '%s' "$GATES_JSON" | jq -r '
  (.categories // .gates // .) | to_entries[]
  | select((.value.status // "") == "UNCOVERED" or (((.value.commands // .value) | if type == "array" then length else 0 end) == 0))
  | .key
' 2>/dev/null | paste -sd ',' - || true)"
if [ -n "$UNCOVERED" ]; then
  echo "verify-project: UNCOVERED categories: $UNCOVERED"
fi

# Extract executable commands (category|command).
CMDS="$(printf '%s' "$GATES_JSON" | jq -r '
  (.categories // .gates // .) | to_entries[]
  | .key as $cat
  | (.value.commands // (if (.value | type) == "array" then .value else [] end))[]
  | if type == "string" then "\($cat)|\(.)"
    elif type == "object" then "\($cat)|\(.cmd // .command // "")"
    else empty end
' 2>/dev/null || true)"

RAN=0
while IFS='|' read -r cat cmd; do
  [ -n "$cmd" ] || continue
  RAN=$((RAN + 1))
  echo "verify-project [$MODE/$cat]: running $cmd"
  RC=0
  OUT="$(cd "$REPO_PATH" && sh -c "$cmd" 2>&1)" || RC=$?
  if [ "$RC" -ne 0 ]; then
    record_failure_and_exit "verify-${cat}" "$OUT"
  fi
done <<EOF
$CMDS
EOF

echo "verify-project ($MODE): passed ($RAN gate command(s) executed; uncovered=${UNCOVERED:-none})"
exit 0
