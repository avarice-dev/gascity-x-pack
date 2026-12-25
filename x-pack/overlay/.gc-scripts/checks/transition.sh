#!/usr/bin/env bash
# Idempotent piggyback transition runner called from [steps.check].
# Consolidates mint-convoy, close-anchor, integrate, setup-review,
# skip-on-verdict, and teardown transitions into a single POSIX/bash entrypoint.
#
# Usage:
#   transition.sh --action mint-convoy|close-anchor|integrate|setup-review|skip-on-verdict|teardown
#                 [--mode auto|generic|<preset>] [--namespace STR] [--plan PATH]
#                 [--items-key KEY] [--pre-checks CSV] [--repo PATH]
#                 [--artifact-root PATH] [--tier tiny|standard|deep] [--wait-root]
#                 [--verdict-key KEY] [--skip-values CSV] [--skip-step-ref CSV]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC2034
CHECK_NAME="transition"
# shellcheck source=lib-check-helpers.sh
source "$SCRIPT_DIR/lib-check-helpers.sh"

ACTION=""
MINT_MODE=""
NAMESPACE=""
PLAN_ARG=""
ITEMS_KEY=""
PRE_CHECKS=""
REPO_PATH=""
ARTIFACT_ROOT=""
TIER=""
WAIT_ROOT=0
VERDICT_KEY=""
SKIP_VALUES=""
SKIP_STEP_REF=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    --action) ACTION="${2:-}"; shift 2 ;;
    --action=*) ACTION="${1#--action=}"; shift ;;
    --mode) MINT_MODE="${2:-}"; shift 2 ;;
    --mode=*) MINT_MODE="${1#--mode=}"; shift ;;
    --namespace) NAMESPACE="${2:-}"; shift 2 ;;
    --namespace=*) NAMESPACE="${1#--namespace=}"; shift ;;
    --plan) PLAN_ARG="${2:-}"; shift 2 ;;
    --plan=*) PLAN_ARG="${1#--plan=}"; shift ;;
    --items-key) ITEMS_KEY="${2:-}"; shift 2 ;;
    --items-key=*) ITEMS_KEY="${1#--items-key=}"; shift ;;
    --pre-checks) PRE_CHECKS="${2:-}"; shift 2 ;;
    --pre-checks=*) PRE_CHECKS="${1#--pre-checks=}"; shift ;;
    --repo) REPO_PATH="${2:-}"; shift 2 ;;
    --repo=*) REPO_PATH="${1#--repo=}"; shift ;;
    --artifact-root) ARTIFACT_ROOT="${2:-}"; shift 2 ;;
    --artifact-root=*) ARTIFACT_ROOT="${1#--artifact-root=}"; shift ;;
    --tier) TIER="${2:-}"; shift 2 ;;
    --tier=*) TIER="${1#--tier=}"; shift ;;
    --verdict-key) VERDICT_KEY="${2:-}"; shift 2 ;;
    --verdict-key=*) VERDICT_KEY="${1#--verdict-key=}"; shift ;;
    --skip-values) SKIP_VALUES="${2:-}"; shift 2 ;;
    --skip-values=*) SKIP_VALUES="${1#--skip-values=}"; shift ;;
    --skip-step-ref) SKIP_STEP_REF="${2:-}"; shift 2 ;;
    --skip-step-ref=*) SKIP_STEP_REF="${1#--skip-step-ref=}"; shift ;;
    --wait-root) WAIT_ROOT=1; shift ;;
    -h|--help)
      echo "Usage: transition.sh --action mint-convoy|close-anchor|integrate|setup-review|skip-on-verdict|teardown [--mode auto|generic|<preset>] [--namespace STR] [--plan PATH] [--items-key KEY] [--pre-checks CSV] [--repo PATH] [--artifact-root PATH] [--tier tiny|standard|deep] [--verdict-key KEY] [--skip-values CSV] [--skip-step-ref CSV] [--wait-root]"
      exit 0
      ;;
    *) fail_infra "unknown argument: $1" ;;
  esac
done

if [ -z "${GC_BEAD_ID:-}" ] && [ "$ACTION" = "teardown" ] && [ -x "$SCRIPT_DIR/../current-bead" ]; then
  GC_BEAD_ID="$("$SCRIPT_DIR/../current-bead" --id 2>/dev/null || true)"
  export GC_BEAD_ID
fi

require_check_env gc jq
GC_OPS="$SCRIPT_DIR/../gc_ops.py"
GC_ERR="$(mktemp)"
trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP

BEAD_JSON="$(fetch_bead_json "$GC_BEAD_ID" "$GC_ERR")"

# Fall back to step bead metadata when CLI flags are omitted (gc v1.5.1 [steps.check.check] has no args/env).
[ -n "$ACTION" ] || ACTION="$(metadata_value "$BEAD_JSON" "gc.transition.action")"
[ -n "$MINT_MODE" ] || MINT_MODE="$(metadata_value "$BEAD_JSON" "gc.transition.mode")"
[ -n "$NAMESPACE" ] || NAMESPACE="$(metadata_value "$BEAD_JSON" "gc.transition.namespace")"
[ -n "$PLAN_ARG" ] || PLAN_ARG="$(metadata_value "$BEAD_JSON" "gc.transition.plan")"
[ -n "$ITEMS_KEY" ] || ITEMS_KEY="$(metadata_value "$BEAD_JSON" "gc.transition.items_key")"
[ -n "$PRE_CHECKS" ] || PRE_CHECKS="$(metadata_value "$BEAD_JSON" "gc.transition.pre_checks")"
[ -n "$VERDICT_KEY" ] || VERDICT_KEY="$(metadata_value "$BEAD_JSON" "gc.transition.verdict_key")"
[ -n "$SKIP_VALUES" ] || SKIP_VALUES="$(metadata_value "$BEAD_JSON" "gc.transition.skip_values")"
[ -n "$SKIP_STEP_REF" ] || SKIP_STEP_REF="$(metadata_value "$BEAD_JSON" "gc.transition.skip_step_ref")"
if [ "$WAIT_ROOT" -eq 0 ]; then
  _meta_wr="$(metadata_value "$BEAD_JSON" "gc.transition.wait_root")"
  [ "$_meta_wr" = "true" ] && WAIT_ROOT=1
fi

case "$ACTION" in
  mint-convoy|close-anchor|integrate|setup-review|skip-on-verdict|teardown) ;;
  *) fail_infra "invalid or missing --action / gc.transition.action '$ACTION'" ;;
esac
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
  ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.context.artifact_root")"
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.artifact_root")"
  if [ -z "$ARTIFACT_ROOT" ] && [ -n "$NAMESPACE" ]; then
    ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.${NAMESPACE}.artifact_root")"
  fi
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.build.artifact_root")"
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.bugfix.artifact_root")"
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.artifact_root")"
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.research.artifact_root")"
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.var.artifact_root")"
fi

# Optional ordered pre-checks under $SCRIPT_DIR (gc v1.5.1 allows one check per step).
PRE_HAS_VERIFY=0
PRE_HAS_REPO_GUARD=0
GUARD_MODE_META="$(metadata_value "$BEAD_JSON" "gc.guard.mode")"
[ -n "$GUARD_MODE_META" ] || GUARD_MODE_META="gate"
GUARD_PREFLIGHT_META="$(metadata_value "$BEAD_JSON" "gc.guard.preflight")"
if [ -n "$PRE_CHECKS" ]; then
  _norm_pre="$(printf '%s' "$PRE_CHECKS" | tr -d '[:space:]')"
  case ",$_norm_pre," in
    *,verify-project.sh,*) PRE_HAS_VERIFY=1 ;;
  esac
  case ",$_norm_pre," in
    *,repo-guard-check.sh,*) PRE_HAS_REPO_GUARD=1 ;;
  esac
  IFS=',' read -r -a _pre_list <<< "$PRE_CHECKS"
  for _raw in "${_pre_list[@]}"; do
    _chk="$(printf '%s' "$_raw" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
    [ -n "$_chk" ] || continue
    case "$_chk" in
      */*|*..*)
        fail_infra "invalid pre_check filename '$_chk' (must be a basename under checks/)"
        ;;
      transition.sh)
        fail_infra "refusing recursive transition.sh in gc.transition.pre_checks"
        ;;
    esac
    _chk_path="$SCRIPT_DIR/$_chk"
    [ -f "$_chk_path" ] || fail_infra "pre_check script not found: $_chk_path"
    echo "transition: running pre-check $_chk"
    _rc=0
    if [ "$_chk" = "worktree-commit-hygiene.sh" ] && [ "$PRE_HAS_REPO_GUARD" -eq 1 ] && [ "$GUARD_MODE_META" = "gate" ] && [ "$GUARD_PREFLIGHT_META" != "true" ]; then
      if [ -x "$_chk_path" ]; then
        GC_HYGIENE_SKIP_GATE=1 "$_chk_path" || _rc=$?
      else
        GC_HYGIENE_SKIP_GATE=1 bash "$_chk_path" || _rc=$?
      fi
    elif [ -x "$_chk_path" ]; then
      "$_chk_path" || _rc=$?
    else
      bash "$_chk_path" || _rc=$?
    fi
    if [ "$_rc" -ne 0 ]; then
      echo "transition: pre-check $_chk failed (exit $_rc); aborting $ACTION" >&2
      exit "$_rc"
    fi
  done
fi

case "$ACTION" in
  mint-convoy)
    [ -f "$GC_OPS" ] || fail_infra "gc_ops.py missing: $GC_OPS"
    if [ -z "$MINT_MODE" ]; then
      MINT_MODE="auto"
    fi

    # Mode-specific plan/decomposition discovery: explicit --plan first, then mode-appropriate
    # artifact keys so gc.var.plan_path never overrides gc.build.decomposition_path in build mode.
    PLAN_PATH="$PLAN_ARG"
    if [ -z "$PLAN_PATH" ]; then
      case "$MINT_MODE" in
        build)
          PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.build.decomposition_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.decomposition_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.plan_path")"
          if [ -z "$PLAN_PATH" ] && [ -n "$NAMESPACE" ]; then
            PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.${NAMESPACE}.decomposition_path")"
            [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.${NAMESPACE}.plan_path")"
          fi
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.build.plan_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.var.plan_path")"
          ;;
        docs-sweep)
          PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.plan_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.plan_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.decomposition_path")"
          if [ -z "$PLAN_PATH" ] && [ -n "$NAMESPACE" ]; then
            PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.${NAMESPACE}.plan_path")"
            [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.${NAMESPACE}.decomposition_path")"
          fi
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.var.plan_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.build.decomposition_path")"
          ;;
        *)
          PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.plan_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.decomposition_path")"
          if [ -z "$PLAN_PATH" ] && [ -n "$NAMESPACE" ]; then
            PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.${NAMESPACE}.decomposition_path")"
            [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.${NAMESPACE}.plan_path")"
          fi
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.build.decomposition_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.plan_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.var.plan_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.build.plan_path")"
          ;;
      esac
    fi
    [ -n "$PLAN_PATH" ] || fail_artifact "missing plan/decomposition path on root $ROOT_ID for mint-convoy (mode=$MINT_MODE)"
    PLAN_PATH="$(resolve_artifact_path "$PLAN_PATH" "$REPO_PATH")"

    MC_ARGS=(mint-convoy --root "$ROOT_ID" --plan "$PLAN_PATH" --mode "$MINT_MODE" --format json)
    [ -n "$NAMESPACE" ] && MC_ARGS+=(--namespace "$NAMESPACE")
    [ -n "$ITEMS_KEY" ] && MC_ARGS+=(--items-key "$ITEMS_KEY")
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
  | select((.metadata["gc.root_bead_id"] // $root) == $root)
  | select((.status // "") != "closed")
  | select((.metadata["gc.scope_role"] // "") != "teardown")
  | select(((.metadata["gc.kind"] // "") as $k | ["workflow","cleanup","workflow-finalize","scope","scope-check","ralph","retry","drain","spec"] | index($k)) == null)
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
    BATCH_SKIP_OUTCOME=pass \
      batch_skip_beads "Closed via transition.sh piggyback after verified step $GC_BEAD_ID" "$ANCHOR_ID"
    echo "transition (close-anchor): closed $ANCHOR_ID"
    exit 0
    ;;

  integrate)
    [ -f "$GC_OPS" ] || fail_infra "gc_ops.py missing: $GC_OPS"
    INT_CTX="$(resolve_context_json "$GC_OPS" --bead-id "$GC_BEAD_ID" --scope integration --fallback-repo "$REPO_PATH" --require-clean --require-committed --allow-empty-range)"
    INT_WT="$(printf '%s' "$INT_CTX" | jq -r '.repo_path // ""')"
    INT_SHA="$(printf '%s' "$INT_CTX" | jq -r '.live_head_sha // ""')"
    [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(printf '%s' "$INT_CTX" | jq -r '.artifact_root // ""')"
    [ -n "$INT_SHA" ] || fail_artifact "could not resolve verified integration HEAD"
    CANON_INT_WT="$(cd "$INT_WT" 2>/dev/null && pwd -P)" || fail_infra "cannot resolve integration worktree path: $INT_WT"
    # Require real verification evidence matching INT_SHA (verify-integration.json preferred,
    # or verify-project.sh pre-check with gc.verify.mode=integration when artifact_root is unset).
    if [ -n "$ARTIFACT_ROOT" ]; then
      VERIFY_JSON="$ARTIFACT_ROOT/checks/verify-integration.json"
      [ -f "$VERIFY_JSON" ] || fail_artifact "refusing to stamp integration_verified=true without passing verify-integration.json for $INT_SHA"
      jq -e 'type == "object"' >/dev/null 2>&1 < "$VERIFY_JSON" || \
        fail_artifact "verify-integration.json is malformed or not a JSON object: $VERIFY_JSON"
      _v_schema="$(jq -r 'if (.schema | type) == "string" then .schema else "" end' "$VERIFY_JSON")"
      _v_mode="$(jq -r 'if (.mode | type) == "string" then .mode else "" end' "$VERIFY_JSON")"
      _v_head="$(jq -r 'if (.head_sha | type) == "string" then .head_sha else "" end' "$VERIFY_JSON")"
      _v_status="$(jq -r 'if (.status | type) == "string" then .status else "" end' "$VERIFY_JSON")"
      _v_repo="$(jq -r 'if (.repo | type) == "string" then .repo else "" end' "$VERIFY_JSON")"
      if [ "$_v_schema" != "gc.verify_result.v1" ]; then
        fail_artifact "verify-integration.json invalid schema '${_v_schema:-<missing>}' (expected gc.verify_result.v1)"
      fi
      if [ "$_v_mode" != "integration" ]; then
        fail_artifact "verify-integration.json invalid mode '${_v_mode:-<missing>}' (expected integration)"
      fi
      if [ "$_v_status" != "passed" ] && [ "$_v_status" != "no-gates-configured" ]; then
        fail_artifact "verify-integration.json status '${_v_status:-<missing>}' is not passing"
      fi
      if [ "$_v_head" != "$INT_SHA" ]; then
        fail_artifact "verify-integration.json head_sha '${_v_head:-<missing>}' != integration HEAD $INT_SHA"
      fi
      [ -n "$_v_repo" ] || fail_artifact "verify-integration.json missing repo field"
      _v_canon_repo="$(cd "$_v_repo" 2>/dev/null && pwd -P || true)"
      if [ -z "$_v_canon_repo" ] || [ "$_v_canon_repo" != "$CANON_INT_WT" ]; then
        fail_artifact "verify-integration.json repo '$_v_repo' does not match integration worktree '$CANON_INT_WT'"
      fi
    else
      VERIFY_MODE_META="$(metadata_value "$BEAD_JSON" "gc.verify.mode")"
      if [ "$PRE_HAS_VERIFY" -ne 1 ] || [ "$VERIFY_MODE_META" != "integration" ]; then
        fail_artifact "refusing to stamp integration_verified=true with empty artifact_root without verify-project.sh pre-check (gc.verify.mode=integration) for $INT_SHA"
      fi
    fi
    # Confirm HEAD did not drift during pre-checks and tree remains clean.
    FINAL_HEAD="$(git -C "$INT_WT" rev-parse --verify HEAD 2>/dev/null)" || fail_infra "git rev-parse HEAD failed in $INT_WT"
    if [ "$FINAL_HEAD" != "$INT_SHA" ]; then
      fail_artifact "integration HEAD drifted during checks ($FINAL_HEAD != $INT_SHA)"
    fi
    DIRTY_POST="$(git -C "$INT_WT" status --porcelain 2>/dev/null)" || fail_infra "git status failed in $INT_WT"
    if [ -n "$DIRTY_POST" ]; then
      fail_artifact "integration worktree $INT_WT became dirty during checks"
    fi
    "${GC_BIN:-gc}" bd update "$ROOT_ID" \
      --set-metadata "gc.build.integration_sha=$INT_SHA" \
      --set-metadata "gc.build.integration_verified=true" \
      --set-metadata "gc.build.integration_verified_sha=$INT_SHA" >/dev/null || fail_infra "failed to record integration_sha on $ROOT_ID"
    echo "transition (integrate): verified and recorded integration_sha=$INT_SHA"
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
        LANE_KEY="$lane"
        ALT_KEYS_JSON="[]"
        case "$lane" in
          ce-maint-rev)  LANE_KEY="maintainability" ;;
          ce-adv-rev)    LANE_KEY="adversarial" ;;
          ce-sec-rev)    LANE_KEY="security" ;;
          ce-perf-rev)   LANE_KEY="performance" ;;
          ce-rel-rev)    LANE_KEY="reliability" ;;
          ce-api-rev)    LANE_KEY="api-contract"; ALT_KEYS_JSON='["api-contracts"]' ;;
          ce-mig-rev)    LANE_KEY="data-migration"; ALT_KEYS_JSON='["data-migrations"]' ;;
          ce-deploy-ver) LANE_KEY="deployment-verification"; ALT_KEYS_JSON='["deployment"]' ;;
          ce-fe-race-rev) LANE_KEY="julik-frontend-races"; ALT_KEYS_JSON='["frontend-races"]' ;;
          ce-test-rev)   LANE_KEY="testing" ;;
          ce-agent-rev)  LANE_KEY="agent-native" ;;
          ce-learnings)  LANE_KEY="learnings" ;;
          ce-std-rev)    LANE_KEY="standards" ;;
          ce-corr-rev)   LANE_KEY="correctness" ;;
        esac
        LANE_ID="$(printf '%s\n' "$GMOL_JSON" | jq -r \
          --arg lane "$lane" \
          --arg lane_key "$LANE_KEY" \
          --argjson alt_keys "$ALT_KEYS_JSON" \
          --arg attempt "$ATTEMPT" '
          .[]
          | select((.status // "") != "closed")
          | select((.metadata["ce.review_key"] // "") != "gap-analysis")
          | select((.metadata["ce.review_key"] // "") != "gap-analysis-review")
          | select(((.metadata["gc.step_ref"] // "") | test("gap-analysis-review")) | not)
          | (.metadata["ce.review_key"] // "") as $rk
          | (.metadata["gc.run_target"] // "") as $rt
          | select(
              ($rk == $lane_key)
              or ($rk == $lane)
              or (($alt_keys | index($rk)) != null)
              or ($rt == $lane)
              or ($rt | endswith("/" + $lane))
              or ($rt | endswith("." + $lane))
              or ($rt | endswith(":" + $lane))
            )
          | select(($attempt == "") or ((if (.metadata["gc.attempt"] // "") == "" then "1" else .metadata["gc.attempt"] end) == $attempt))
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

  skip-on-verdict)
    [ -n "$VERDICT_KEY" ] || fail_infra "skip-on-verdict requires --verdict-key / gc.transition.verdict_key"
    [ -n "$SKIP_STEP_REF" ] || fail_infra "skip-on-verdict requires --skip-step-ref / gc.transition.skip_step_ref"
    [ -n "$SKIP_VALUES" ] || SKIP_VALUES="approved,pass,approve,clean"

    VERDICT_VAL="$(metadata_value "$BEAD_JSON" "$VERDICT_KEY")"
    [ -n "$VERDICT_VAL" ] || VERDICT_VAL="$(metadata_value "$ROOT_JSON" "$VERDICT_KEY")"
    VERDICT_VAL="$(printf '%s' "$VERDICT_VAL" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' | tr '[:upper:]' '[:lower:]')"

    MATCHED=0
    IFS=',' read -r -a _skip_vals <<< "$SKIP_VALUES"
    for _raw_val in "${_skip_vals[@]}"; do
      _cand="$(printf '%s' "$_raw_val" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' | tr '[:upper:]' '[:lower:]')"
      [ -n "$_cand" ] || continue
      if [ -n "$VERDICT_VAL" ] && [ "$VERDICT_VAL" = "$_cand" ]; then
        MATCHED=1
        break
      fi
    done

    if [ "$MATCHED" -ne 1 ]; then
      echo "transition (skip-on-verdict): $VERDICT_KEY='${VERDICT_VAL:-<unset>}' did not match skip_values='$SKIP_VALUES'; continuing"
      exit 0
    fi

    ATTEMPT="${GC_ITERATION:-$(metadata_value "$BEAD_JSON" "gc.attempt")}"
    [ -n "$ATTEMPT" ] || ATTEMPT="1"

    REFS_JSON="$(printf '%s' "$SKIP_STEP_REF" \
      | jq -Rsc 'split(",") | map(gsub("^\\s+|\\s+$"; "")) | map(select(. != ""))')"
    GMOL_JSON="$(gmol_ready "$ROOT_ID")" || fail_infra "gmol_ready failed for skip-on-verdict under $ROOT_ID"
    SKIP_IDS=()
    while IFS= read -r sid; do
      [ -n "$sid" ] && SKIP_IDS+=("$sid")
    done <<EOF
$(printf '%s\n' "$GMOL_JSON" | jq -r \
  --arg self "$GC_BEAD_ID" \
  --arg root "$ROOT_ID" \
  --arg attempt "$ATTEMPT" \
  --argjson refs "$REFS_JSON" '
  .[]
  | select(.id != $self and .id != $root)
  | select((.metadata["gc.root_bead_id"] // $root) == $root)
  | select((.status // "") == "open")
  | select((if (.metadata["gc.attempt"] // "") == "" then "1" else .metadata["gc.attempt"] end) == $attempt)
  | (.metadata["gc.step_ref"] // "") as $sr
  | (.metadata["gc.step_id"] // "") as $si
  | select(any($refs[];
      . as $ref
      | ($sr == $ref) or ($sr | endswith("." + $ref)) or ($sr | startswith($ref + "."))
      or ($si == $ref) or ($si | endswith("." + $ref)) or ($si | startswith($ref + "."))
    ))
  | .id
')
EOF
    if [ "${#SKIP_IDS[@]}" -gt 0 ]; then
      batch_skip_beads "Skipped by transition.sh skip-on-verdict ($VERDICT_KEY=$VERDICT_VAL, attempt=$ATTEMPT)" "${SKIP_IDS[@]}"
    fi
    echo "transition (skip-on-verdict): $VERDICT_KEY=$VERDICT_VAL matched; skipped ${#SKIP_IDS[@]} step(s) (attempt=$ATTEMPT, refs=$SKIP_STEP_REF)"
    exit 0
    ;;

  teardown)
    if [ "$WAIT_ROOT" -eq 1 ]; then
      ROOT_STATUS="$(printf '%s' "$ROOT_JSON" | jq -r 'if type == "array" then .[0].status else .status end // ""')"
      if [ "$ROOT_STATUS" != "closed" ]; then
        fail_infra "workflow root $ROOT_ID not yet closed (status=$ROOT_STATUS); deferring teardown"
      fi
    fi
    TEARDOWN_ERR=0
    BASE_SHA="$(metadata_value "$ROOT_JSON" "gc.build.base_sha")"
    [ -n "$BASE_SHA" ] || BASE_SHA="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.base_sha")"
    [ -n "$BASE_SHA" ] || BASE_SHA="$(metadata_value "$ROOT_JSON" "gc.bugfix.base_sha")"
    HEAD_SHA="$(metadata_value "$ROOT_JSON" "gc.build.integration_sha")"
    [ -n "$HEAD_SHA" ] || HEAD_SHA="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.final_sha")"
    [ -n "$HEAD_SHA" ] || HEAD_SHA="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.head_sha")"
    [ -n "$HEAD_SHA" ] || HEAD_SHA="$(metadata_value "$ROOT_JSON" "gc.bugfix.head_sha")"
    PUBLISH_MODE="$(metadata_value "$ROOT_JSON" "gc.var.publish_mode")"
    [ -n "$PUBLISH_MODE" ] || PUBLISH_MODE="ff_local"
    PUBLISH_OUTCOME="$(metadata_value "$ROOT_JSON" "gc.publish.outcome")"
    if [ -z "$PUBLISH_OUTCOME" ]; then
      case "$(metadata_value "$ROOT_JSON" "gc.build.publish_status")" in
        published) PUBLISH_OUTCOME="landed" ;;
        noop) PUBLISH_OUTCOME="skipped" ;;
        *) PUBLISH_OUTCOME="unknown" ;;
      esac
    fi

    if [ -f "$GC_OPS" ] && [ -n "$ARTIFACT_ROOT" ]; then
      [ -n "$TIER" ] || TIER="$(metadata_value "$ROOT_JSON" "gc.var.tier")"
      [ -n "$TIER" ] || TIER="standard"
      R_ARGS=(receipt --repo "$REPO_PATH" --artifact-root "$ARTIFACT_ROOT" --tier "$TIER" --publish-mode "$PUBLISH_MODE" --publish-outcome "$PUBLISH_OUTCOME" --workflow-id "$ROOT_ID")
      [ -n "$BASE_SHA" ] && R_ARGS+=(--base-sha "$BASE_SHA")
      [ -n "$HEAD_SHA" ] && R_ARGS+=(--head-sha "$HEAD_SHA")
      if [ -f "$ARTIFACT_ROOT/code-review/findings-ledger.json" ]; then
        R_ARGS+=(--ledger "$ARTIFACT_ROOT/code-review/findings-ledger.json")
      elif [ -f "$ARTIFACT_ROOT/code-review/ledger-summary.json" ]; then
        R_ARGS+=(--ledger "$ARTIFACT_ROOT/code-review/ledger-summary.json")
      fi
      for _vf in "$ARTIFACT_ROOT/checks/verify-integration.json" "$ARTIFACT_ROOT/checks/verify-item.json" "$ARTIFACT_ROOT/checks/verify-fix-green.json"; do
        if [ -f "$_vf" ]; then
          R_ARGS+=(--verify-json "$_vf")
          break
        fi
      done
      R_OUT=""
      R_RC=0
      R_OUT="$(run_py "$GC_OPS" "${R_ARGS[@]}" 2>&1)" || R_RC=$?
      if [ "$R_RC" -ne 0 ]; then
        echo "transition (teardown): gc_ops.py receipt failed (exit $R_RC): $(printf '%s' "$R_OUT" | tail -c 400 | tr '\n' ' ')" >&2
        TEARDOWN_ERR=1
      fi
    fi

    # Conservative worktree cleanup: only remove registered linked worktrees distinct from
    # launcher that have verified clean status AND whose HEAD is reachable from a landed/retained ref.
    CAND_WTS=()
    for _wk in "gc.build.integration_worktree" "gc.build.integration_work_dir" "gc.build.shared_worktree" "gc.docs_sweep.worktree"; do
      _wv="$(metadata_value "$ROOT_JSON" "$_wk")"
      [ -n "$_wv" ] && CAND_WTS+=("$_wv")
    done
    CONVOY_IDS=()
    for _ck in "gc.build.implementation_convoy_id" "gc.docs_sweep.edit_convoy_id" "gc.input_convoy_id"; do
      _cv="$(metadata_value "$ROOT_JSON" "$_ck")"
      [ -n "$_cv" ] && CONVOY_IDS+=("$_cv")
    done
    if [ "${#CONVOY_IDS[@]}" -gt 0 ]; then
      for _cid in "${CONVOY_IDS[@]}"; do
        _children_json="$("${GC_BIN:-gc}" bd list --parent "$_cid" --all --json --limit 0 2>/dev/null || true)"
        if [ -n "$_children_json" ] && jq -e 'type == "array"' >/dev/null 2>&1 <<< "$_children_json"; then
          while IFS= read -r _cwt; do
            [ -n "$_cwt" ] && CAND_WTS+=("$_cwt")
          done < <(printf '%s' "$_children_json" | jq -r '.[] | (.metadata["gc.work_dir"] // .metadata.work_dir // empty)')
        fi
      done
      for _mf_key in "gc.build.root_bead_id" "gc.docs_sweep.root_bead_id"; do
        _ready_json="$("${GC_BIN:-gc}" ready --metadata-field "${_mf_key}=${ROOT_ID}" --status closed --limit 0 --json 2>/dev/null || true)"
        if [ -n "$_ready_json" ] && jq -e 'type == "array"' >/dev/null 2>&1 <<< "$_ready_json"; then
          while IFS= read -r _cwt; do
            [ -n "$_cwt" ] && CAND_WTS+=("$_cwt")
          done < <(printf '%s' "$_ready_json" | jq -r '.[] | (.metadata["gc.work_dir"] // .metadata.work_dir // empty)')
        fi
      done
    fi
    SEEN_WTS=""
    CANON_REPO="$(cd "$REPO_PATH" 2>/dev/null && pwd -P || printf '%s' "$REPO_PATH")"
    WT_LIST=""
    while IFS= read -r _wl; do
      [ -n "$_wl" ] || continue
      _cwl="$(cd "$_wl" 2>/dev/null && pwd -P || printf '%s' "$_wl")"
      WT_LIST="${WT_LIST}${_cwl}"$'\n'
    done < <(git -C "$REPO_PATH" worktree list --porcelain 2>/dev/null | awk '/^worktree /{print substr($0,10)}' || true)
    DEFAULT_BRANCH="$(metadata_value "$ROOT_JSON" "gc.build.default_branch")"
    [ -n "$DEFAULT_BRANCH" ] || DEFAULT_BRANCH="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.base_branch")"
    [ -n "$DEFAULT_BRANCH" ] || DEFAULT_BRANCH="$(metadata_value "$ROOT_JSON" "gc.var.base_ref")"
    [ -n "$DEFAULT_BRANCH" ] || DEFAULT_BRANCH="$(git -C "$REPO_PATH" symbolic-ref --short HEAD 2>/dev/null || true)"
    [ -n "$DEFAULT_BRANCH" ] || DEFAULT_BRANCH="main"

    for _wt in "${CAND_WTS[@]+"${CAND_WTS[@]}"}"; do
      [ -d "$_wt" ] || continue
      _canon_wt="$(cd "$_wt" 2>/dev/null && pwd -P || printf '%s' "$_wt")"
      if [ "$_canon_wt" = "$CANON_REPO" ]; then
        continue
      fi
      if grep -Fxq "$_canon_wt" <<< "$SEEN_WTS"; then
        continue
      fi
      SEEN_WTS="${SEEN_WTS}${_canon_wt}"$'\n'
      if ! grep -Fxq "$_canon_wt" <<< "$WT_LIST"; then
        echo "transition (teardown): preserving unregistered directory $_wt" >&2
        continue
      fi
      _st_out=""
      if ! _st_out="$(git -C "$_wt" status --porcelain --untracked-files=all 2>&1)"; then
        echo "transition (teardown): preserving $_wt (git status failed)" >&2
        continue
      fi
      if [ -n "$_st_out" ]; then
        echo "transition (teardown): preserving dirty worktree $_wt" >&2
        continue
      fi
      _wt_head=""
      if ! _wt_head="$(git -C "$_wt" rev-parse --verify HEAD 2>/dev/null)"; then
        echo "transition (teardown): preserving $_wt (cannot resolve HEAD)" >&2
        continue
      fi
      _retained=0
      if git -C "$REPO_PATH" merge-base --is-ancestor "$_wt_head" "$DEFAULT_BRANCH" 2>/dev/null; then
        _retained=1
      elif [ "$PUBLISH_MODE" = "branch" ] && [ -n "$(git -C "$REPO_PATH" for-each-ref --points-at "$_wt_head" refs/heads/ 2>/dev/null || true)" ]; then
        _retained=1
      fi
      if [ "$_retained" -ne 1 ]; then
        echo "transition (teardown): preserving unmerged/unretained worktree $_wt (HEAD=$_wt_head)" >&2
        continue
      fi
      if ! git -C "$REPO_PATH" worktree remove "$_wt" >/dev/null 2>&1; then
        echo "transition (teardown): failed to remove worktree $_wt; preserved" >&2
        TEARDOWN_ERR=1
      fi
    done

    if [ "$TEARDOWN_ERR" -ne 0 ]; then
      echo "transition (teardown): completed with warnings/errors for $ROOT_ID" >&2
    else
      echo "transition (teardown): complete for $ROOT_ID"
    fi
    exit 0
    ;;
esac
