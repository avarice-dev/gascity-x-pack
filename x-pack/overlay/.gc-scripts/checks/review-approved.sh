#!/usr/bin/env bash
# Review-loop check: a thin wrapper around `gc_ops.py evaluate-approval`, the single approval authority.
#
# Usage:
#   review-approved.sh [--kind design|implementation|docs-sweep|simplify-sweep|research|bugfix|report]
# Without --kind the step's gc.review.kind is used (gc v1.5.1 [steps.check.check] has no args/env).
# An implementation review with gc.var.review_mode=report is evaluated as kind `report`.
#
# Exit codes:
#   0  - Approved (report: consistent report recorded, whatever its verdict)
#   1  - Not approved / needs another iteration
#   75 - Infrastructure / transient query failure (EX_TEMPFAIL)
set -euo pipefail

usage() {
  echo "Usage: review-approved.sh [--kind design|implementation|docs-sweep|simplify-sweep|research|bugfix|report]"
}

KIND=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --kind)
      [ "$#" -ge 2 ] || { usage >&2; exit 2; }
      KIND="$2"
      shift 2
      ;;
    --kind=*) KIND="${1#--kind=}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "review-approved: unknown argument: $1" >&2; exit 2 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib-check-helpers.sh
source "$SCRIPT_DIR/lib-check-helpers.sh"

require_check_env gc jq
BEAD_ID="$GC_BEAD_ID"
GC_OPS="$SCRIPT_DIR/../gc_ops.py"
[ -f "$GC_OPS" ] || fail_infra "gc_ops.py missing: $GC_OPS"

GC_ERR="$(mktemp)"
trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP

BEAD_JSON="$(fetch_bead_json "$BEAD_ID" "$GC_ERR")"
[ -n "$KIND" ] || KIND="$(metadata_value "$BEAD_JSON" "gc.review.kind")"

ROOT_ID="$(metadata_value "$BEAD_JSON" "gc.root_bead_id")"
[ -n "$ROOT_ID" ] || fail_artifact "missing gc.root_bead_id on $BEAD_ID"
ROOT_JSON="$(fetch_bead_json "$ROOT_ID" "$GC_ERR")"

case "$KIND" in
  design|implementation|report) ROOT_KEY="gc.build.artifact_root" ;;
  docs-sweep) ROOT_KEY="gc.docs_sweep.artifact_root" ;;
  simplify-sweep) ROOT_KEY="gc.simplify_sweep.artifact_root" ;;
  research) ROOT_KEY="gc.research.artifact_root" ;;
  bugfix) ROOT_KEY="gc.bugfix.artifact_root" ;;
  *)
    echo "review-approved: invalid or missing --kind / gc.review.kind '$KIND'" >&2
    usage >&2
    exit 2
    ;;
esac
# shellcheck disable=SC2034
CHECK_NAME="${KIND}-review-approved"

if [ "$KIND" = "implementation" ]; then
  REVIEW_MODE="$(metadata_value "$BEAD_JSON" "gc.var.review_mode")"
  [ -n "$REVIEW_MODE" ] || REVIEW_MODE="$(metadata_value "$ROOT_JSON" "gc.var.review_mode")"
  case "${REVIEW_MODE:-agent}" in
    agent) ;;
    report) KIND="report" ;;
    *) fail_artifact "unknown review_mode '$REVIEW_MODE' (expected agent|report)" ;;
  esac
fi

ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "$ROOT_KEY")"
[ -n "$ARTIFACT_ROOT" ] || fail_artifact "$KIND approval requires $ROOT_KEY on $ROOT_ID"
ARTIFACT_ROOT="$(resolve_artifact_path "$ARTIFACT_ROOT" "$(metadata_value "$ROOT_JSON" "gc.work_dir")")"

ATTEMPT="${GC_ITERATION:-$(metadata_value "$BEAD_JSON" "gc.attempt")}"

RC=0
OUT="$(run_py "$GC_OPS" evaluate-approval --kind "$KIND" --root-id "$ROOT_ID" --step-id "$BEAD_ID" \
  --attempt "${ATTEMPT:-1}" --artifact-root "$ARTIFACT_ROOT" 2>&1)" || RC=$?
case "$RC" in
  0) echo "$KIND review approval recorded (attempt=${ATTEMPT:-1}): $OUT" ;;
  1) fail_artifact "needs another iteration (attempt=${ATTEMPT:-1}): $(printf '%s' "$OUT" | head -c 3000)" ;;
  *) fail_infra "evaluate-approval failed (exit $RC): $(printf '%s' "$OUT" | head -c 400)" ;;
esac
