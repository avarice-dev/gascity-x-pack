#!/usr/bin/env bash
# Idempotent piggyback transition runner called from [steps.check].
# Consolidates mint-convoy, close-anchor, integrate, setup-review, and teardown
# transitions into a single POSIX/bash entrypoint.
#
# Usage:
#   transition.sh --action mint-convoy|close-anchor|integrate|setup-review|teardown
#                 [--mode build|docs-sweep] [--repo PATH] [--artifact-root PATH]
#                 [--tier tiny|standard|deep] [--wait-root]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC2034
CHECK_NAME="transition"
# shellcheck source=lib-check-helpers.sh
source "$SCRIPT_DIR/lib-check-helpers.sh"

ACTION=""
MINT_MODE=""
REPO_PATH=""
ARTIFACT_ROOT=""
TIER=""
WAIT_ROOT=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --action) ACTION="${2:-}"; shift 2 ;;
    --action=*) ACTION="${1#--action=}"; shift ;;
    --mode) MINT_MODE="${2:-}"; shift 2 ;;
    --mode=*) MINT_MODE="${1#--mode=}"; shift ;;
    --repo) REPO_PATH="${2:-}"; shift 2 ;;
    --repo=*) REPO_PATH="${1#--repo=}"; shift ;;
    --artifact-root) ARTIFACT_ROOT="${2:-}"; shift 2 ;;
    --artifact-root=*) ARTIFACT_ROOT="${1#--artifact-root=}"; shift ;;
    --tier) TIER="${2:-}"; shift 2 ;;
    --tier=*) TIER="${1#--tier=}"; shift ;;
    --wait-root) WAIT_ROOT=1; shift ;;
    -h|--help)
      echo "Usage: transition.sh --action mint-convoy|close-anchor|integrate|setup-review|teardown [--mode build|docs-sweep] [--repo PATH] [--artifact-root PATH] [--tier tiny|standard|deep] [--wait-root]"
      exit 0
      ;;
    *) fail_infra "unknown argument: $1" ;;
  esac
done

case "$ACTION" in
  mint-convoy|close-anchor|integrate|setup-review|teardown) ;;
  *) fail_infra "invalid or missing --action '$ACTION'" ;;
esac

require_check_env gc jq
GC_OPS="$SCRIPT_DIR/../gc_ops.py"
GC_ERR="$(mktemp)"
trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP

BEAD_JSON="$(fetch_bead_json "$GC_BEAD_ID" "$GC_ERR")"
ROOT_ID="$(metadata_value "$BEAD_JSON" "gc.root_bead_id")"
[ -n "$ROOT_ID" ] || ROOT_ID="$GC_BEAD_ID"
ROOT_JSON="$BEAD_JSON"
if [ "$ROOT_ID" != "$GC_BEAD_ID" ]; then
  ROOT_JSON="$(fetch_bead_json "$ROOT_ID" "$GC_ERR")"
fi

if [ -z "$REPO_PATH" ]; then
  REPO_PATH="$(metadata_value "$ROOT_JSON" "gc.work_dir")"
  [ -n "$REPO_PATH" ] || REPO_PATH="$(metadata_value "$ROOT_JSON" "work_dir")"
  [ -n "$REPO_PATH" ] || REPO_PATH="$(resolve_rig_root "$SCRIPT_DIR")"
fi

if [ -z "$ARTIFACT_ROOT" ]; then
  ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.build.artifact_root")"
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.artifact_root")"
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.var.artifact_root")"
fi

case "$ACTION" in
  mint-convoy)
    [ -f "$GC_OPS" ] || fail_infra "gc_ops.py missing: $GC_OPS"
    DOCS_PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.plan_path")"
    BUILD_DECOMP_PATH="$(metadata_value "$ROOT_JSON" "gc.build.decomposition_path")"
    BUILD_PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.build.plan_path")"
    if [ -z "$MINT_MODE" ]; then
      if [ -n "$DOCS_PLAN_PATH" ]; then
        MINT_MODE="docs-sweep"
      else
        MINT_MODE="build"
      fi
    fi
    case "$MINT_MODE" in
      build|docs-sweep) ;;
      *) fail_infra "invalid --mode '$MINT_MODE' (expected build|docs-sweep)" ;;
    esac
    if [ "$MINT_MODE" = "docs-sweep" ]; then
      PLAN_PATH="$DOCS_PLAN_PATH"
    else
      PLAN_PATH="${BUILD_DECOMP_PATH:-$BUILD_PLAN_PATH}"
    fi
    [ -n "$PLAN_PATH" ] || fail_artifact "missing plan/decomposition path on root $ROOT_ID for mint-convoy (mode=$MINT_MODE)"
    PLAN_PATH="$(resolve_artifact_path "$PLAN_PATH" "$REPO_PATH")"

    MC_ARGS=(mint-convoy --root "$ROOT_ID" --plan "$PLAN_PATH" --mode "$MINT_MODE" --format json)
    [ -n "$ARTIFACT_ROOT" ] && MC_ARGS+=(--artifact-root "$ARTIFACT_ROOT")
    MC_OUT=""
    MC_RC=0
    MC_OUT="$(run_py "$GC_OPS" "${MC_ARGS[@]}" 2>&1)" || MC_RC=$?
    if [ "$MC_RC" -eq "$EX_TEMPFAIL" ]; then
      fail_infra "gc_ops.py mint-convoy infra error: $(printf '%s' "$MC_OUT" | head -c 400)"
    elif [ "$MC_RC" -ne 0 ]; then
      emit_digest_and_fail "mint-convoy" "$MC_OUT" 1
    fi

    SHORT_CIRCUIT="$(printf '%s' "$MC_OUT" | jq -r '.short_circuit // false' 2>/dev/null || echo false)"
    if [ "$SHORT_CIRCUIT" = "true" ]; then
      GMOL_JSON="$(gmol_ready "$ROOT_ID")" || fail_infra "gmol_ready failed for short-circuit under $ROOT_ID"
      SKIP_IDS=()
      while IFS= read -r sid; do
        [ -n "$sid" ] && SKIP_IDS+=("$sid")
      done <<EOF
$(printf '%s\n' "$GMOL_JSON" | jq -r --arg self "$GC_BEAD_ID" --arg root "$ROOT_ID" '
  .[]
  | select(.id != $self and .id != $root)
  | select((.status // "") != "closed")
  | select((.metadata["gc.scope_role"] // "") != "teardown")
  | select((.metadata["gc.kind"] // "") != "workflow")
  | select((.metadata["gc.kind"] // "") != "cleanup")
  | .id
')
EOF
      if [ "${#SKIP_IDS[@]}" -gt 0 ]; then
        batch_skip_beads "Short-circuited by mint-convoy (count=0, mode=$MINT_MODE)" "${SKIP_IDS[@]}"
      fi
      echo "transition (mint-convoy): short-circuited (count=0, skipped=${#SKIP_IDS[@]})"
      exit 0
    fi
    CONVOY_ID="$(printf '%s' "$MC_OUT" | jq -r '.convoy_id // ""' 2>/dev/null || true)"
    MINT_COUNT="$(printf '%s' "$MC_OUT" | jq -r '.count // 0' 2>/dev/null || echo 0)"
    echo "transition (mint-convoy): mode=$MINT_MODE convoy=${CONVOY_ID:-none} count=$MINT_COUNT"
    exit 0
    ;;

  close-anchor)
    ANCHOR_ID="$(metadata_value "$ROOT_JSON" "gc.source_anchor_id")"
    if [ -z "$ANCHOR_ID" ]; then
      INPUT_CONVOY="$(metadata_value "$ROOT_JSON" "gc.input_convoy_id")"
      if [ -n "$INPUT_CONVOY" ]; then
        CONVOY_JSON="$(fetch_bead_json "$INPUT_CONVOY" "$GC_ERR")"
        SYNTH_KIND="$(metadata_value "$CONVOY_JSON" "gc.synthetic_kind")"
        if [ "$SYNTH_KIND" = "drain-unit-convoy" ]; then
          ANCHOR_ID="$(metadata_value "$CONVOY_JSON" "gc.drain_member_id")"
        else
          ANCHOR_ID="$INPUT_CONVOY"
        fi
      fi
    fi
    [ -n "$ANCHOR_ID" ] || { echo "transition (close-anchor): no anchor bead configured"; exit 0; }
    ANCHOR_JSON="$(fetch_bead_json "$ANCHOR_ID" "$GC_ERR")"
    ANCHOR_STATUS="$(printf '%s' "$ANCHOR_JSON" | jq -r 'if type == "array" then .[0].status else .status end // ""')"
    if [ "$ANCHOR_STATUS" = "closed" ]; then
      echo "transition (close-anchor): anchor $ANCHOR_ID already closed"
      exit 0
    fi
    batch_skip_beads "Closed via transition.sh piggyback after verified step $GC_BEAD_ID" "$ANCHOR_ID"
    echo "transition (close-anchor): closed $ANCHOR_ID"
    exit 0
    ;;

  integrate)
    INT_WT="$(metadata_value "$ROOT_JSON" "gc.build.integration_work_dir")"
    [ -n "$INT_WT" ] || INT_WT="$REPO_PATH"
    [ -d "$INT_WT" ] || fail_artifact "integration worktree not found: $INT_WT"
    INT_SHA="$(git -C "$INT_WT" rev-parse HEAD 2>/dev/null)" || fail_infra "git rev-parse HEAD failed in $INT_WT"
    "${GC_BIN:-gc}" bd update "$ROOT_ID" \
      --set-metadata "gc.build.integration_sha=$INT_SHA" \
      --set-metadata "gc.build.integration_verified=true" \
      --set-metadata "gc.build.integration_verified_sha=$INT_SHA" >/dev/null || fail_infra "failed to record integration_sha on $ROOT_ID"
    echo "transition (integrate): recorded integration_sha=$INT_SHA"
    exit 0
    ;;

  setup-review)
    [ -f "$GC_OPS" ] || fail_infra "gc_ops.py missing: $GC_OPS"
    ATTEMPT="${GC_ITERATION:-$(metadata_value "$BEAD_JSON" "gc.attempt")}"
    [ -n "$ATTEMPT" ] || ATTEMPT="1"
    [ -n "$TIER" ] || TIER="$(metadata_value "$ROOT_JSON" "gc.var.tier")"
    [ -n "$TIER" ] || TIER="standard"

    REV_DIR="${ARTIFACT_ROOT:-$REPO_PATH/plans}/code-review/iter-${ATTEMPT}"
    mkdir -p "$REV_DIR"

    BASE_SHA="$(metadata_value "$ROOT_JSON" "gc.build.prev_code_review_sha")"
    [ -n "$BASE_SHA" ] || BASE_SHA="$(metadata_value "$ROOT_JSON" "gc.build.base_sha")"
    HEAD_SHA="$(metadata_value "$ROOT_JSON" "gc.build.integration_sha")"
    [ -n "$HEAD_SHA" ] || HEAD_SHA="$(git -C "$REPO_PATH" rev-parse HEAD 2>/dev/null || true)"

    if [ -n "$BASE_SHA" ] && [ -n "$HEAD_SHA" ] && [ "$BASE_SHA" != "$HEAD_SHA" ]; then
      git -C "$REPO_PATH" diff "${BASE_SHA}..${HEAD_SHA}" > "$REV_DIR/delta.diff" 2>/dev/null || true
    fi

    SL_ARGS=(select-lanes --repo "$REPO_PATH" --tier "$TIER" --output "$REV_DIR/lanes.json" --format json)
    if [ -n "$BASE_SHA" ] && [ -n "$HEAD_SHA" ]; then
      SL_ARGS+=(--base-sha "$BASE_SHA" --head-sha "$HEAD_SHA")
    fi
    SL_OUT="$(run_py "$GC_OPS" "${SL_ARGS[@]}" 2>&1)" || fail_infra "select-lanes failed: $(printf '%s' "$SL_OUT" | head -c 400)"

    SKIPPED_CSV="$(jq -r '(.skipped // []) | map(if type == "string" then . else (.lane // .name // empty) end) | join(",")' "$REV_DIR/lanes.json" 2>/dev/null || true)"
    if [ -n "$SKIPPED_CSV" ]; then
      GMOL_JSON="$(gmol_ready "$ROOT_ID")" || fail_infra "gmol_ready failed for $ROOT_ID"
      SKIP_IDS=()
      IFS=',' read -r -a SKIP_LANES <<< "$SKIPPED_CSV"
      for lane in "${SKIP_LANES[@]}"; do
        [ -n "$lane" ] || continue
        LANE_ID="$(printf '%s\n' "$GMOL_JSON" | jq -r --arg lane "$lane" --arg attempt "$ATTEMPT" '
          .[]
          | select((.status // "") != "closed")
          | select((.metadata["ce.review_key"] // .metadata["gc.step_ref"] // "") | test($lane))
          | select(($attempt == "") or ((.metadata["gc.attempt"] // "") == $attempt))
          | .id
        ' | head -n 1 || true)"
        [ -n "$LANE_ID" ] && SKIP_IDS+=("$LANE_ID")
      done
      if [ "${#SKIP_IDS[@]}" -gt 0 ]; then
        BATCH_SKIP_META_ARGS="code_review.gate_decision=skipped" \
          batch_skip_beads "Skipped by deterministic select-lanes (tier=$TIER, iter=$ATTEMPT)" "${SKIP_IDS[@]}"
      fi
    fi
    echo "transition (setup-review): iter-$ATTEMPT ready (skipped=${SKIPPED_CSV:-none})"
    exit 0
    ;;

  teardown)
    if [ "$WAIT_ROOT" -eq 1 ]; then
      ROOT_STATUS="$(printf '%s' "$ROOT_JSON" | jq -r 'if type == "array" then .[0].status else .status end // ""')"
      if [ "$ROOT_STATUS" != "closed" ]; then
        fail_infra "workflow root $ROOT_ID not yet closed (status=$ROOT_STATUS); deferring teardown"
      fi
    fi
    if [ -f "$GC_OPS" ] && [ -n "$ARTIFACT_ROOT" ]; then
      PUBLISH_MODE="$(metadata_value "$ROOT_JSON" "gc.var.publish_mode")"
      [ -n "$PUBLISH_MODE" ] || PUBLISH_MODE="ff_local"
      [ -n "$TIER" ] || TIER="$(metadata_value "$ROOT_JSON" "gc.var.tier")"
      [ -n "$TIER" ] || TIER="standard"
      BASE_SHA="$(metadata_value "$ROOT_JSON" "gc.build.base_sha")"
      HEAD_SHA="$(metadata_value "$ROOT_JSON" "gc.build.integration_sha")"
      R_ARGS=(receipt --repo "$REPO_PATH" --artifact-root "$ARTIFACT_ROOT" --tier "$TIER" --publish-mode "$PUBLISH_MODE" --workflow-id "$ROOT_ID")
      [ -n "$BASE_SHA" ] && R_ARGS+=(--base-sha "$BASE_SHA")
      [ -n "$HEAD_SHA" ] && R_ARGS+=(--head-sha "$HEAD_SHA")
      run_py "$GC_OPS" "${R_ARGS[@]}" >/dev/null 2>&1 || true
    fi
    # Remove clean, already-registered worktree directory if distinct from rig root.
    INT_WT="$(metadata_value "$ROOT_JSON" "gc.build.integration_work_dir")"
    if [ -n "$INT_WT" ] && [ -d "$INT_WT" ] && [ "$INT_WT" != "$REPO_PATH" ]; then
      if [ -z "$(git -C "$INT_WT" status --porcelain --untracked-files=all 2>/dev/null)" ]; then
        git -C "$REPO_PATH" worktree remove "$INT_WT" >/dev/null 2>&1 || true
      fi
    fi
    echo "transition (teardown): complete for $ROOT_ID"
    exit 0
    ;;
esac
