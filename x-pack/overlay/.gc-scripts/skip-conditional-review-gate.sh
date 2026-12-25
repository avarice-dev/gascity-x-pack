#!/usr/bin/env bash
# skip-conditional-review-gate.sh — deterministically skip a conditional code-review
# lane without hitting Graph v2's blocked-bead closure deadlock or racing with workers.
#
# Order of operations:
#   1. Resolve the paired reviewer bead (gate gc.step_ref minus trailing -gate).
#   2. Add hold:mayor + skip metadata to the paired bead BEFORE unblocking it so
#      worker-scale-check.sh / worker-work-query.sh never scale up or claim it.
#   3. Write the concise no-op lane artifact under <artifact_root>/code-review/.
#   4. Close THIS gate bead FIRST via finish-work (unblocks the paired bead).
#   5. Try closing the paired bead, then clear hold:mayor. If the controller
#      scope check is still pending, the reviewer will complete the recorded no-op.
set -euo pipefail

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
# shellcheck source=lib-worker-env.sh
. "$SCRIPT_DIR/lib-worker-env.sh"
# shellcheck source=checks/lib-check-helpers.sh
. "$SCRIPT_DIR/checks/lib-check-helpers.sh"

REASON=""
ARTIFACT_ROOT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --reason)
      [ $# -ge 2 ] || { echo "skip-conditional-review-gate: --reason requires a value" >&2; exit 2; }
      REASON="$2"
      shift 2
      ;;
    --artifact-root)
      [ $# -ge 2 ] || { echo "skip-conditional-review-gate: --artifact-root requires a value" >&2; exit 2; }
      ARTIFACT_ROOT="$2"
      shift 2
      ;;
    -h|--help)
      cat <<'EOF'
Usage: skip-conditional-review-gate.sh --reason "<manifest reason>" [--artifact-root "<dir>"]
EOF
      exit 0
      ;;
    *)
      echo "skip-conditional-review-gate: unexpected argument: $1" >&2
      exit 2
      ;;
  esac
done

[ -n "$REASON" ] || { echo "skip-conditional-review-gate: --reason is required" >&2; exit 2; }

STEP_META="$("$SCRIPT_DIR/workflow-meta" --step dump)"
ROOT_ID="$("$SCRIPT_DIR/workflow-meta" root-id)"
[ -n "$ROOT_ID" ] || { echo "skip-conditional-review-gate: could not resolve workflow root id" >&2; exit 1; }

REVIEW_KEY="$(printf '%s\n' "$STEP_META" | jq -r '.["ce.review_key"] // empty')"
ARTIFACT_NAME="$(printf '%s\n' "$STEP_META" | jq -r '.["ce.review_artifact_name"] // empty')"
GATE_STEP_REF="$(printf '%s\n' "$STEP_META" | jq -r '.["gc.step_ref"] // empty')"
GATE_SCOPE_REF="$(printf '%s\n' "$STEP_META" | jq -r '.["gc.scope_ref"] // empty')"
GATE_ATTEMPT="$(printf '%s\n' "$STEP_META" | jq -r '.["gc.attempt"] // empty')"

[ -n "$REVIEW_KEY" ] || { echo "skip-conditional-review-gate: missing ce.review_key on gate bead" >&2; exit 1; }
[ -n "$ARTIFACT_NAME" ] || { echo "skip-conditional-review-gate: missing ce.review_artifact_name on gate bead" >&2; exit 1; }
case "$GATE_STEP_REF" in
  *-gate) PAIRED_STEP_REF="${GATE_STEP_REF%-gate}" ;;
  *)
    echo "skip-conditional-review-gate: gate gc.step_ref '$GATE_STEP_REF' does not end with -gate" >&2
    exit 1
    ;;
esac

if [ -z "$ARTIFACT_ROOT" ]; then
  ROOT_META="$("$SCRIPT_DIR/workflow-meta" dump)"
  ARTIFACT_ROOT="$(printf '%s\n' "$ROOT_META" | jq -r '.["gc.build.artifact_root"] // .["gc.var.artifact_root"] // .["gc.artifact_root"] // empty')"
fi
[ -n "$ARTIFACT_ROOT" ] || { echo "skip-conditional-review-gate: could not resolve artifact_root" >&2; exit 1; }
# A relative root is rig-relative, never relative to whatever worktree we are in.
REPO_ROOT="$(resolve_rig_root "$SCRIPT_DIR")"
ARTIFACT_ROOT="$(resolve_artifact_path "$ARTIFACT_ROOT" "$REPO_ROOT")"

if ! GMOL_JSON="$(gmol_ready "$ROOT_ID")"; then
  echo "skip-conditional-review-gate: federated molecule query failed for root=$ROOT_ID" >&2
  exit 1
fi
PAIRED_JSON="$(printf '%s\n' "$GMOL_JSON" | jq -c \
  --arg root "$ROOT_ID" \
  --arg step_ref "$PAIRED_STEP_REF" \
  --arg scope_ref "$GATE_SCOPE_REF" \
  --arg attempt "$GATE_ATTEMPT" '
  [
    .[]
    | select((.metadata["gc.root_bead_id"] // "") == $root)
    | select((.metadata["gc.step_ref"] // "") == $step_ref)
    | select(($scope_ref == "") or ((.metadata["gc.scope_ref"] // "") == $scope_ref))
    | select(($attempt == "") or ((.metadata["gc.attempt"] // "") == $attempt))
  ]
')"
MATCH_COUNT="$(printf '%s\n' "$PAIRED_JSON" | jq 'length')"
if [ "$MATCH_COUNT" -ne 1 ]; then
  echo "skip-conditional-review-gate: expected 1 paired bead for step_ref=$PAIRED_STEP_REF scope=$GATE_SCOPE_REF attempt=$GATE_ATTEMPT under root=$ROOT_ID, found $MATCH_COUNT" >&2
  exit 1
fi

PAIRED_ID="$(printf '%s\n' "$PAIRED_JSON" | jq -r '.[0].id')"
PAIRED_STATUS="$(printf '%s\n' "$PAIRED_JSON" | jq -r '.[0].status')"
[ -n "$PAIRED_ID" ] && [ "$PAIRED_ID" != "null" ] || { echo "skip-conditional-review-gate: empty paired bead id" >&2; exit 1; }

# Step 1: Write concise no-op lane artifact.
ARTIFACT_DIR="$ARTIFACT_ROOT/code-review"
ARTIFACT_PATH="$ARTIFACT_DIR/$ARTIFACT_NAME"
mkdir -p "$ARTIFACT_DIR"
cat > "$ARTIFACT_PATH" <<EOF
# $REVIEW_KEY review skipped

reviewer: $REVIEW_KEY
selected: false
review_verdict: approve
reason: $REASON
EOF

# Step 2: Place hold:mayor + skip metadata on the paired reviewer bead BEFORE closing the gate.
# hold:mayor is filtered out by worker-scale-check.sh and worker-work-query.sh, preventing
# any reviewer session from scaling up or claiming the bead once the gate closes.
# Preserve any pre-existing operator hold and always release a hold we added via trap.
PAIRED_HAD_HOLD="$(printf '%s\n' "$PAIRED_JSON" | jq -r '((.[0].labels // []) | index("hold:mayor")) != null')"
HOLD_ADDED=0
HOLD_RELEASE_FAILED=0
cleanup_hold() {
  if [ "$HOLD_ADDED" -eq 1 ]; then
    _removed=0
    for _h_attempt in 1 2 3; do
      if gc_bd update "$PAIRED_ID" --remove-label "hold:mayor" >/dev/null; then
        _removed=1
        break
      fi
      [ "$_h_attempt" -eq 3 ] || sleep 1
    done
    if [ "$_removed" -eq 1 ]; then
      HOLD_ADDED=0
    else
      HOLD_RELEASE_FAILED=1
      echo "ERROR: skip-conditional-review-gate: failed to remove hold:mayor from $PAIRED_ID after 3 attempts" >&2
    fi
  fi
}
trap cleanup_hold EXIT INT TERM

if [ "$PAIRED_STATUS" != "closed" ]; then
  if [ "$PAIRED_HAD_HOLD" != "true" ]; then
    gc_bd update "$PAIRED_ID" \
      --add-label "hold:mayor" \
      --set-metadata "gc.outcome=pass" \
      --set-metadata "code_review.review_verdict=approve" \
      --set-metadata "code_review.lane_report_path=$ARTIFACT_PATH" \
      --set-metadata "code_review.gate_decision=skipped" \
      --set-metadata "code_review.review_key=$REVIEW_KEY" \
      --set-metadata "code_review.skip_reason=$REASON"
    HOLD_ADDED=1
  else
    gc_bd update "$PAIRED_ID" \
      --set-metadata "gc.outcome=pass" \
      --set-metadata "code_review.review_verdict=approve" \
      --set-metadata "code_review.lane_report_path=$ARTIFACT_PATH" \
      --set-metadata "code_review.gate_decision=skipped" \
      --set-metadata "code_review.review_key=$REVIEW_KEY" \
      --set-metadata "code_review.skip_reason=$REASON"
  fi
fi

# Step 3: Close THIS gate bead FIRST so Graph v2 unblocks the paired reviewer bead.
"$SCRIPT_DIR/finish-work" --outcome pass \
  --meta "code_review.gate_decision=skipped" \
  --meta "code_review.review_key=$REVIEW_KEY" \
  --meta "code_review.skip_reason=$REASON" \
  "Skipped conditional reviewer lane $REVIEW_KEY"

# Step 4: Try the fast path while the reviewer is held.
if [ "$PAIRED_STATUS" != "closed" ]; then
  closed_ok=0
  for _attempt in 1 2 3; do
    if gc_bd close "$PAIRED_ID" --reason "Skipped by ce-cr-selector: $REASON"; then
      closed_ok=1
      break
    fi
    [ "$_attempt" -eq 3 ] || sleep 1
  done
  cleanup_hold
  if [ "$HOLD_RELEASE_FAILED" -ne 0 ]; then
    exit 1
  fi
  if [ "$closed_ok" -ne 1 ]; then
    printf 'skip-conditional-review-gate: released skipped bead %s for reviewer no-op\n' "$PAIRED_ID"
    exit 0
  fi
fi

FINAL_RAW="$(gc_bd show "$PAIRED_ID" --json)" || { echo "skip-conditional-review-gate: gc bd show failed for $PAIRED_ID" >&2; exit 1; }
FINAL_STATUS="$(printf '%s\n' "$FINAL_RAW" | jq -r 'if type == "array" then .[0].status else .status end // empty')"
if [ "$FINAL_STATUS" != "closed" ]; then
  echo "skip-conditional-review-gate: paired bead $PAIRED_ID status is '$FINAL_STATUS', expected 'closed'" >&2
  exit 1
fi

printf 'skip-conditional-review-gate: closed gate and skipped paired bead %s (%s)\n' "$PAIRED_ID" "$REVIEW_KEY"
