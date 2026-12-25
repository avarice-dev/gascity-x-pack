#!/usr/bin/env bash
set -euo pipefail

# Generic producer-stage build-artifact validation gate.
#
# The checked formula step names its artifact contract in step metadata:
#   gc.build.artifact_schema    - expected schema id (e.g. gc.build.requirements.v1)
#   gc.build.artifact_path_keys - comma-separated workflow-root metadata keys;
#                                 the first non-empty value is the artifact path
#
# The step bead (and the ralph control bead cloned from it) carries that
# metadata, so this script reads $GC_BEAD_ID, resolves the workflow root via
# gc.root_bead_id, resolves the artifact path, and validates the artifact with
# the shared base validator. All failures print machine-readable lines on
# stderr; the dispatcher records them in gc.attempt_log as repair context for
# the next bounded producer attempt. This gate never prompts.

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC2034
CHECK_NAME="build-artifact-check"
# shellcheck source=lib-check-helpers.sh
. "$SCRIPT_DIR/lib-check-helpers.sh"

fail() {
  fail_artifact "$@"
}

BEAD_ID="${GC_BEAD_ID:-}"
require_check_env gc python3 jq

GC_ERR="$(mktemp)"
# EXIT alone does not fire on an untrapped signal, and check gates run under a
# documented 10m dispatcher budget -- timeout kills are an expected path, not a
# hypothetical one, so each would leak this capture file. SIGKILL leaks either way.
trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP
SHOW_JSON="$(fetch_bead_json "$BEAD_ID" "$GC_ERR")"

SCHEMA="$(metadata_value "$SHOW_JSON" "gc.build.artifact_schema")"
PATH_KEYS="$(metadata_value "$SHOW_JSON" "gc.build.artifact_path_keys")"
[ -n "$SCHEMA" ] || fail_infra "step metadata gc.build.artifact_schema is missing on $BEAD_ID"
[ -n "$PATH_KEYS" ] || fail_infra "step metadata gc.build.artifact_path_keys is missing on $BEAD_ID"

ROOT_ID="$(metadata_value "$SHOW_JSON" "gc.root_bead_id")"
ROOT_JSON="$SHOW_JSON"
if [ -n "$ROOT_ID" ] && [ "$ROOT_ID" != "$BEAD_ID" ]; then
  ROOT_JSON="$(fetch_bead_json "$ROOT_ID" "$GC_ERR")"
fi

ARTIFACT_PATH=""
RESOLVED_KEY=""
IFS=',' read -r -a KEYS <<<"$PATH_KEYS"
for key in "${KEYS[@]}"; do
  key="$(printf '%s' "$key" | tr -d '[:space:]')"
  [ -n "$key" ] || continue
  value="$(metadata_value "$ROOT_JSON" "$key")"
  if [ -n "$value" ]; then
    ARTIFACT_PATH="$value"
    RESOLVED_KEY="$key"
    break
  fi
done
[ -n "$ARTIFACT_PATH" ] || fail "no artifact path recorded on workflow root ${ROOT_ID:-$BEAD_ID}; tried metadata keys: $PATH_KEYS. The producing stage must record the resolved artifact path before closing."

case "$ARTIFACT_PATH" in
  /*) ;;
  *)
    # Formula artifact paths are rig-relative. A producer runs in a disposable
    # per-bead worktree, so GC_WORK_DIR points at the wrong place whenever the
    # runtime provides the durable rig root. Controller checks use
    # GC_BEADS_SCOPE_ROOT on some runtimes, while agent sessions use
    # GC_RIG_ROOT. Older controllers supply neither but execute the installed
    # check from <rig>/.gc-scripts/checks, which is another durable root
    # signal. Do not use that fallback for a source-tree script.
    ARTIFACT_ROOT="${GC_RIG_ROOT:-${GC_BEADS_SCOPE_ROOT:-${GC_DIR:-}}}"
    if [ -z "$ARTIFACT_ROOT" ]; then
      INSTALLED_RIG_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
      if [ -d "$INSTALLED_RIG_ROOT/.gc" ]; then
        ARTIFACT_ROOT="$INSTALLED_RIG_ROOT"
      fi
    fi
    if [ -n "$ARTIFACT_ROOT" ]; then
      ARTIFACT_PATH="$ARTIFACT_ROOT/$ARTIFACT_PATH"
    else
      [ -n "${GC_WORK_DIR:-}" ] || fail "artifact path $ARTIFACT_PATH from $RESOLVED_KEY is relative and no rig-root environment is set"
      ARTIFACT_PATH="$GC_WORK_DIR/$ARTIFACT_PATH"
    fi
    ;;
esac
[ -f "$ARTIFACT_PATH" ] || fail "artifact $ARTIFACT_PATH from $RESOLVED_KEY does not exist"

VALIDATOR="$SCRIPT_DIR/../validate_build_artifact.py"
[ -f "$VALIDATOR" ] || fail_infra "validate_build_artifact.py not found at $VALIDATOR"

run_check_validator "$VALIDATOR" --schema "$SCHEMA" --path "$ARTIFACT_PATH" ||
  fail "schema=$SCHEMA path=$ARTIFACT_PATH failed validation"
echo "build artifact valid: schema=$SCHEMA path=$ARTIFACT_PATH"
