#!/usr/bin/env bash
# Idempotent piggyback transition runner called from [steps.check].
# Consolidates mint-convoy, close-anchor, integrate, setup-review,
# skip-on-verdict, and teardown transitions into a single POSIX/bash entrypoint.
#
# Usage:
#   transition.sh --action mint-convoy|close-anchor|integrate|setup-review|skip-on-verdict|teardown
#                 [--mode build|docs-sweep] [--plan PATH]
#                 [--pre-checks CSV] [--repo PATH]
#                 [--artifact-root PATH] [--tier tiny|standard|deep]
#                 [--verdict-key KEY] [--skip-values CSV] [--skip-step-ref CSV]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC2034
CHECK_NAME="transition"
# shellcheck source=lib-check-helpers.sh
source "$SCRIPT_DIR/lib-check-helpers.sh"

ACTION=""
MINT_MODE=""
PLAN_ARG=""
PRE_CHECKS=""
REPO_PATH=""
ARTIFACT_ROOT=""
TIER=""
VERDICT_KEY=""
SKIP_VALUES=""
SKIP_STEP_REF=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    --action) ACTION="${2:-}"; shift 2 ;;
    --action=*) ACTION="${1#--action=}"; shift ;;
    --mode) MINT_MODE="${2:-}"; shift 2 ;;
    --mode=*) MINT_MODE="${1#--mode=}"; shift ;;
    --plan) PLAN_ARG="${2:-}"; shift 2 ;;
    --plan=*) PLAN_ARG="${1#--plan=}"; shift ;;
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
    -h|--help)
      echo "Usage: transition.sh --action mint-convoy|close-anchor|integrate|setup-review|skip-on-verdict|teardown [--mode build|docs-sweep] [--plan PATH] [--pre-checks CSV] [--repo PATH] [--artifact-root PATH] [--tier tiny|standard|deep] [--verdict-key KEY] [--skip-values CSV] [--skip-step-ref CSV]"
      exit 0
      ;;
    *) fail_infra "unknown argument: $1" ;;
  esac
done

require_check_env gc jq
GC_OPS="$SCRIPT_DIR/../gc_ops.py"
GC_ERR="$(mktemp)"
trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP

BEAD_JSON="$(fetch_bead_json "$GC_BEAD_ID" "$GC_ERR")"

# Fall back to step bead metadata when CLI flags are omitted (gc v1.5.1 [steps.check.check] has no args/env).
[ -n "$ACTION" ] || ACTION="$(metadata_value "$BEAD_JSON" "gc.transition.action")"
[ -n "$MINT_MODE" ] || MINT_MODE="$(metadata_value "$BEAD_JSON" "gc.transition.mode")"
[ -n "$PLAN_ARG" ] || PLAN_ARG="$(metadata_value "$BEAD_JSON" "gc.transition.plan")"
# Inspect the raw key: an empty or non-string value must not pass for an absent one.
PRE_META_STATE="$(jq -ers '.[0] | if type == "array" then .[0] else . end | .metadata // {}
  | if has("gc.transition.pre_checks") | not then "absent"
    else .["gc.transition.pre_checks"]
      | if type != "string" then "non-string" elif test("[\r\n]") then "multi-line"
        elif test("^[\\s,]*$") then "empty" else "present" end
    end' <<< "$BEAD_JSON")" || fail_infra "cannot inspect gc.transition.pre_checks on $GC_BEAD_ID"
if [ "$PRE_META_STATE" = "present" ] && [ -z "$PRE_CHECKS" ]; then
  PRE_CHECKS="$(metadata_value "$BEAD_JSON" "gc.transition.pre_checks")"
fi
[ -n "$VERDICT_KEY" ] || VERDICT_KEY="$(metadata_value "$BEAD_JSON" "gc.transition.verdict_key")"
[ -n "$SKIP_VALUES" ] || SKIP_VALUES="$(metadata_value "$BEAD_JSON" "gc.transition.skip_values")"
[ -n "$SKIP_STEP_REF" ] || SKIP_STEP_REF="$(metadata_value "$BEAD_JSON" "gc.transition.skip_step_ref")"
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

ARTIFACT_ROOT_ARG="$ARTIFACT_ROOT"
if [ -z "$ARTIFACT_ROOT" ]; then
  ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.context.artifact_root")"
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.artifact_root")"
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.build.artifact_root")"
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.bugfix.artifact_root")"
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.artifact_root")"
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.research.artifact_root")"
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.var.artifact_root")"
fi

# Attempt of the loop enclosing this check, from resolve-context. Sets ATTEMPT.
resolve_attempt() {
  local ctx
  ctx="$(resolve_context_json "$GC_OPS" --bead-id "$GC_BEAD_ID")"
  ATTEMPT="$(printf '%s' "$ctx" | jq -r '.attempt // ""')"
  [ -n "$ATTEMPT" ] || fail_artifact "resolve-context returned no attempt for $GC_BEAD_ID"
}

# Ids of the sibling steps named by a JSON array of step names, bound by exact gc.step_ref next to
# this step's own ref. Inside a review loop the siblings must also share its gc.scope_ref and attempt.
# A step with its own check or retry is matched together with its first iteration/attempt bead.
# Usage: sibling_step_ids <members-json> <names-json> <attempt>
sibling_step_ids() {
  local members="$1" names="$2" attempt="$3" own_ref own_step own_scope
  own_ref="$(metadata_value "$BEAD_JSON" "gc.step_ref")"
  own_step="$(metadata_value "$BEAD_JSON" "gc.step_id")"
  own_scope="$(metadata_value "$BEAD_JSON" "gc.scope_ref")"
  if [ -z "$own_ref" ] || [ -z "$own_step" ]; then
    fail_artifact "$GC_BEAD_ID has no gc.step_ref / gc.step_id; cannot bind sibling steps"
  fi
  printf '%s' "$members" | jq -r --arg self "$GC_BEAD_ID" --arg root "$ROOT_ID" --arg attempt "$attempt" \
    --arg own_ref "$own_ref" --arg own_step "$own_step" --arg scope "$own_scope" --argjson names "$names" '
    ($scope | test("\\.iteration\\.[0-9]+")) as $loop
    | ($own_ref | sub("\\.(iteration|attempt)\\.[0-9]+$"; "")) as $ref
    | ($own_step | split(".") | last) as $leaf
    | if ($ref == $leaf or ($ref | endswith("." + $leaf))) then . else error("gc.step_ref does not end with its step name") end
    | ($ref[0:(($ref | length) - ($leaf | length))]) as $base
    | [ $names[] | $base + . ] as $direct
    | [ $names[] | ($base + ., (if $loop then empty else . end)) | . + ".iteration.1", . + ".attempt.1" ] as $wrapped
    | (if $loop then $attempt else "1" end) as $want
    | [ .[]
        | select(.id != $self and .id != $root and .metadata["gc.root_bead_id"] == $root)
        | (.metadata["gc.step_ref"] // "") as $sr
        | if any($wrapped[]; . == $sr) then {id, order: 0}
          elif any($direct[]; . == $sr)
            and (($loop | not) or (.metadata["gc.scope_ref"] // "") == $scope)
            and ((.metadata["gc.attempt"] // "") as $a | $a == $want or ($a == "" and $want == "1"))
          then {id, order: 1}
          else empty end
      ]
    | sort_by(.order, .id) | .[].id
  '
}

# Drop any earlier verification stamp before re-checking, so a failed attempt never leaves a stale pass.
if [ "$ACTION" = "integrate" ]; then
  "${GC_BIN:-gc}" bd update "$ROOT_ID" \
    --set-metadata "gc.build.integration_verified=false" \
    --set-metadata "gc.build.integration_verified_sha=" >/dev/null || fail_infra "failed to clear integration verification on $ROOT_ID"
fi

# Checks each action may never run without, in this order. Step metadata can only add to them.
REQUIRED_CHECKS=""
case "$ACTION" in
  close-anchor)
    case "$MINT_MODE" in
      build) REQUIRED_CHECKS="build-artifact-valid.sh,worktree-commit-hygiene.sh,verify-project.sh,repo-guard-check.sh" ;;
      docs-sweep) REQUIRED_CHECKS="docs-sweep-check.sh,repo-guard-check.sh" ;;
      *) fail_artifact "close-anchor requires gc.transition.mode=build|docs-sweep (got '${MINT_MODE:-<unset>}')" ;;
    esac
    ;;
  integrate) REQUIRED_CHECKS="worktree-commit-hygiene.sh,verify-project.sh,repo-guard-check.sh" ;;
esac
if [ -n "$REQUIRED_CHECKS" ]; then
  case "$PRE_META_STATE" in
    absent|present) ;;
    *) fail_artifact "gc.transition.pre_checks is $PRE_META_STATE; refusing $ACTION" ;;
  esac
  [ -n "$PRE_CHECKS" ] || PRE_CHECKS="$REQUIRED_CHECKS"
  case "$PRE_CHECKS" in
    *$'\n'*|*$'\r'*) fail_artifact "pre-checks list is multi-line; refusing $ACTION" ;;
  esac
  IFS=',' read -r -a _listed <<< "$PRE_CHECKS"
  IFS=',' read -r -a _required <<< "$REQUIRED_CHECKS"
  _last=-1
  for _need in "${_required[@]}"; do
    _at=-1
    for _i in "${!_listed[@]}"; do
      if [ "${_listed[$_i]//[[:space:]]/}" = "$_need" ]; then
        _at="$_i"
        break
      fi
    done
    [ "$_at" -ge 0 ] || fail_artifact "pre-checks omit mandatory $_need for $ACTION"
    [ "$_at" -gt "$_last" ] || fail_artifact "pre-checks alter the mandatory order for $ACTION ($_need runs too early)"
    _last="$_at"
  done
fi

if [ "$ACTION" = "integrate" ]; then
  [ -n "$ARTIFACT_ROOT" ] || fail_artifact "integrate requires a non-empty artifact_root to hold verification evidence"
  STEP_CTX="$(resolve_context_json "$GC_OPS" --bead-id "$GC_BEAD_ID" --scope integration --artifact-root "$ARTIFACT_ROOT" --fallback-repo "$REPO_PATH")"
  ARTIFACT_ROOT="$(printf '%s' "$STEP_CTX" | jq -r '.artifact_root // ""')"
  STEP_ATTEMPT="$(printf '%s' "$STEP_CTX" | jq -r '.attempt // "1"')"
fi

# Optional ordered pre-checks under $SCRIPT_DIR (gc v1.5.1 allows one check per step).
PRE_HAS_REPO_GUARD=0
GUARD_MODE_META="$(metadata_value "$BEAD_JSON" "gc.guard.mode")"
[ -n "$GUARD_MODE_META" ] || GUARD_MODE_META="gate"
GUARD_PREFLIGHT_META="$(metadata_value "$BEAD_JSON" "gc.guard.preflight")"
if [ -n "$PRE_CHECKS" ]; then
  _norm_pre="$(printf '%s' "$PRE_CHECKS" | tr -d '[:space:]')"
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
    case "$MINT_MODE" in
      build|docs-sweep) ;;
      *) fail_artifact "mint-convoy requires gc.transition.mode=build|docs-sweep (got '${MINT_MODE:-<unset>}')" ;;
    esac

    # Mode-specific plan/decomposition discovery: explicit --plan first, then mode-appropriate
    # artifact keys so gc.var.plan_path never overrides gc.build.decomposition_path in build mode.
    PLAN_PATH="$PLAN_ARG"
    if [ -z "$PLAN_PATH" ]; then
      case "$MINT_MODE" in
        build)
          PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.build.decomposition_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.decomposition_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.plan_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.build.plan_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.var.plan_path")"
          ;;
        docs-sweep)
          PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.plan_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.plan_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.decomposition_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.var.plan_path")"
          [ -n "$PLAN_PATH" ] || PLAN_PATH="$(metadata_value "$ROOT_JSON" "gc.build.decomposition_path")"
          ;;
      esac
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
  | select((.metadata["gc.root_bead_id"] // $root) == $root)
  | select((.status // "") != "closed")
  | select((.metadata["gc.scope_role"] // "") != "teardown")
  # Only the docs-sweep body steps. Loop refs carry the formula prefix from iteration 2 on.
  | select((.metadata["gc.step_ref"] // "") | sub("^docs-sweep\\."; "")
      | test("^(apply-edits|integrate-edits|finalize(\\.iteration\\.[0-9]+)?|review-loop(\\.iteration\\.[0-9]+\\.(fact-check|loss-and-style-check|synthesize-review|fix-findings)(\\.iteration\\.[0-9]+)?)?)$"))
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
    [ -f "$GC_OPS" ] || fail_infra "gc_ops.py missing: $GC_OPS"
    CA_ARGS=(--bead-id "$GC_BEAD_ID" --scope anchor --require-clean --require-committed --allow-empty-range)
    [ -n "$ARTIFACT_ROOT_ARG" ] && CA_ARGS+=(--artifact-root "$ARTIFACT_ROOT_ARG")
    CA_CTX="$(resolve_context_json "$GC_OPS" "${CA_ARGS[@]}")"
    ANCHOR_ID="$(printf '%s' "$CA_CTX" | jq -r '.anchor_id // ""')"
    CANDIDATE_SHA="$(printf '%s' "$CA_CTX" | jq -r '.live_head_sha // ""')"
    STEP_ATTEMPT="$(printf '%s' "$CA_CTX" | jq -r '.attempt // "1"')"
    ANCHOR_ART="$(printf '%s' "$CA_CTX" | jq -r '.artifact_root // ""')"
    [ -n "$ANCHOR_ART" ] || fail_artifact "close-anchor requires a non-empty artifact_root to hold completion evidence"
    SAFE_STEP="${GC_BEAD_ID//[^A-Za-z0-9._-]/_}"
    if [ "$MINT_MODE" = "build" ]; then
      EVIDENCE="$ANCHOR_ART/evidence/checks/verify-item-${SAFE_STEP}-attempt-${STEP_ATTEMPT}.json"
    else
      # Docs edits run no project gates; record which checks passed for which anchor commit.
      EVIDENCE="$ANCHOR_ART/evidence/checks/anchor-${SAFE_STEP}-attempt-${STEP_ATTEMPT}.json"
      mkdir -p "$ANCHOR_ART/evidence/checks" || fail_infra "cannot create $ANCHOR_ART/evidence/checks"
      EV_TMP="$(mktemp "$ANCHOR_ART/evidence/checks/.anchor.XXXXXX")" || fail_infra "cannot stage anchor evidence"
      jq -n \
        --arg workflow_id "$ROOT_ID" --arg step_id "$GC_BEAD_ID" --argjson attempt "$STEP_ATTEMPT" \
        --arg anchor "$ANCHOR_ID" --arg candidate "$CANDIDATE_SHA" --arg checks "$PRE_CHECKS" \
        --arg now "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
        '{schema:"gc.evidence.anchor_checks.v1", workflow_id:$workflow_id, step_id:$step_id, attempt:$attempt,
          anchor_id:$anchor, candidate_sha:$candidate, pre_checks:($checks | split(",")), recorded_at:$now}' > "$EV_TMP" &&
        mv -f "$EV_TMP" "$EVIDENCE" || { rm -f "$EV_TMP"; fail_infra "failed to write anchor evidence"; }
    fi
    CA_OUT=""
    CA_RC=0
    CA_OUT="$(run_py "$GC_OPS" complete-anchor --anchor-id "$ANCHOR_ID" --root-id "$ROOT_ID" --step-id "$GC_BEAD_ID" \
      --mode "$MINT_MODE" --candidate-sha "$CANDIDATE_SHA" --evidence "$EVIDENCE" 2>&1)" || CA_RC=$?
    if [ "$CA_RC" -eq "$EX_TEMPFAIL" ]; then
      fail_infra "complete-anchor infra error: $(printf '%s' "$CA_OUT" | head -c 400)"
    elif [ "$CA_RC" -ne 0 ]; then
      fail_artifact "$(printf '%s' "$CA_OUT" | head -c 600)"
    fi
    printf '%s\n' "$CA_OUT"
    echo "transition (close-anchor): closed $ANCHOR_ID"
    exit 0
    ;;

  integrate)
    [ -f "$GC_OPS" ] || fail_infra "gc_ops.py missing: $GC_OPS"
    INT_CTX="$(resolve_context_json "$GC_OPS" --bead-id "$GC_BEAD_ID" --scope integration --fallback-repo "$REPO_PATH" --require-clean --require-committed --allow-empty-range)"
    INT_WT="$(printf '%s' "$INT_CTX" | jq -r '.repo_path // ""')"
    INT_SHA="$(printf '%s' "$INT_CTX" | jq -r '.live_head_sha // ""')"
    [ -n "$INT_SHA" ] || fail_artifact "could not resolve verified integration HEAD"
    CANON_INT_WT="$(cd "$INT_WT" 2>/dev/null && pwd -P)" || fail_infra "cannot resolve integration worktree path: $INT_WT"
    VE_OUT=""
    VE_RC=0
    VE_OUT="$(run_py "$GC_OPS" validate-verify-evidence --artifact-root "$ARTIFACT_ROOT" \
      --workflow-id "$ROOT_ID" --step-id "$GC_BEAD_ID" --attempt "$STEP_ATTEMPT" --mode integration \
      --repo "$CANON_INT_WT" --candidate-sha "$INT_SHA" 2>&1)" || VE_RC=$?
    if [ "$VE_RC" -eq "$EX_TEMPFAIL" ]; then
      fail_infra "validate-verify-evidence infra error: $(printf '%s' "$VE_OUT" | head -c 400)"
    elif [ "$VE_RC" -ne 0 ]; then
      fail_artifact "refusing to stamp integration_verified=true for $INT_SHA: $(printf '%s' "$VE_OUT" | head -c 600)"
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
    resolve_attempt
    [ -n "$TIER" ] || TIER="$(metadata_value "$ROOT_JSON" "gc.var.tier")"
    [ -n "$TIER" ] || TIER="standard"
    REVIEW_MODE="$(metadata_value "$BEAD_JSON" "gc.var.review_mode")"
    [ -n "$REVIEW_MODE" ] || REVIEW_MODE="$(metadata_value "$ROOT_JSON" "gc.var.review_mode")"
    REVIEW_KIND="implementation"
    if [ "$REVIEW_MODE" = "report" ]; then REVIEW_KIND="report"; fi

    [ -n "$ARTIFACT_ROOT" ] || fail_artifact "setup-review requires an artifact_root"
    ARTIFACT_ROOT="$(resolve_artifact_path "$ARTIFACT_ROOT" "$REPO_PATH")"
    REV_DIR="$ARTIFACT_ROOT/evidence/review/$REVIEW_KIND/attempt-${ATTEMPT}"

    BASE_SHA="$(metadata_value "$ROOT_JSON" "gc.build.prev_code_review_sha")"
    [ -n "$BASE_SHA" ] || BASE_SHA="$(metadata_value "$ROOT_JSON" "gc.build.base_sha")"
    HEAD_SHA="$(metadata_value "$ROOT_JSON" "gc.build.integration_sha")"
    if [ -z "$HEAD_SHA" ]; then
      HEAD_SHA="$(git -C "$REPO_PATH" rev-parse --verify HEAD 2>/dev/null)" || \
        fail_artifact "cannot resolve the commit under review in $REPO_PATH"
    fi

    # select-lanes first: it refuses a directory holding another attempt's or commit's files.
    SL_ARGS=(select-lanes --repo "$REPO_PATH" --tier "$TIER" --kind "$REVIEW_KIND" --workflow-id "$ROOT_ID"
      --attempt "$ATTEMPT" --artifact-root "$ARTIFACT_ROOT" --head-sha "$HEAD_SHA" --format json)
    [ -n "$BASE_SHA" ] && SL_ARGS+=(--base-sha "$BASE_SHA")
    SL_RC=0
    SL_OUT="$(run_py "$GC_OPS" "${SL_ARGS[@]}" 2>"$GC_ERR")" || SL_RC=$?
    if [ "$SL_RC" -eq 1 ]; then
      fail_artifact "select-lanes rejected: $(head -c 600 "$GC_ERR")"
    elif [ "$SL_RC" -ne 0 ]; then
      fail_infra "select-lanes failed: $(head -c 400 "$GC_ERR")"
    fi
    if [ -n "$BASE_SHA" ] && [ "$BASE_SHA" != "$HEAD_SHA" ]; then
      git -C "$REPO_PATH" diff "${BASE_SHA}..${HEAD_SHA}" > "$REV_DIR/delta.diff" 2>"$GC_ERR" || \
        fail_artifact "git diff ${BASE_SHA}..${HEAD_SHA} failed: $(head -c 400 "$GC_ERR")"
    fi

    SKIPPED_STEPS="$(printf '%s' "$SL_OUT" | jq -c '.skipped_steps')" || fail_infra "select-lanes printed no JSON"
    SKIPPED_CSV="$(printf '%s' "$SL_OUT" | jq -r '.skipped_lanes | join(",")')"
    if [ -n "$SKIPPED_CSV" ]; then
      GMOL_JSON="$(gmol_ready "$ROOT_ID")" || fail_infra "gmol_ready failed for $ROOT_ID"
      OPEN_JSON="$(printf '%s' "$GMOL_JSON" | jq -c 'map(select((.status // "") != "closed"))')"
      SIBLINGS="$(sibling_step_ids "$OPEN_JSON" "$SKIPPED_STEPS" "$ATTEMPT")" || \
        fail_artifact "cannot bind the skipped review lanes to step beads"
      SKIP_IDS=()
      while IFS= read -r sid; do
        [ -n "$sid" ] && SKIP_IDS+=("$sid")
      done <<< "$SIBLINGS"
      if [ "${#SKIP_IDS[@]}" -gt 0 ]; then
        BATCH_SKIP_META_ARGS="code_review.gate_decision=skipped" \
          batch_skip_beads "Skipped by deterministic select-lanes (tier=$TIER, attempt=$ATTEMPT)" "${SKIP_IDS[@]}"
      fi
    fi
    echo "transition (setup-review): attempt-$ATTEMPT ready (skipped=${SKIPPED_CSV:-none})"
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

    resolve_attempt
    REFS_JSON="$(printf '%s' "$SKIP_STEP_REF" \
      | jq -Rsc 'split(",") | map(gsub("^\\s+|\\s+$"; "")) | map(select(. != ""))')"
    GMOL_JSON="$(gmol_ready "$ROOT_ID")" || fail_infra "gmol_ready failed for skip-on-verdict under $ROOT_ID"
    # Never close a step a worker already claimed.
    OPEN_JSON="$(printf '%s' "$GMOL_JSON" | jq -c 'map(select((.status // "") == "open"))')"
    SIBLINGS="$(sibling_step_ids "$OPEN_JSON" "$REFS_JSON" "$ATTEMPT")" || \
      fail_artifact "cannot bind skip_step_ref to step beads"
    SKIP_IDS=()
    while IFS= read -r sid; do
      [ -n "$sid" ] && SKIP_IDS+=("$sid")
    done <<< "$SIBLINGS"
    if [ "${#SKIP_IDS[@]}" -gt 0 ]; then
      batch_skip_beads "Skipped by transition.sh skip-on-verdict ($VERDICT_KEY=$VERDICT_VAL, attempt=$ATTEMPT)" "${SKIP_IDS[@]}"
    fi
    echo "transition (skip-on-verdict): $VERDICT_KEY=$VERDICT_VAL matched; skipped ${#SKIP_IDS[@]} step(s) (attempt=$ATTEMPT, refs=$SKIP_STEP_REF)"
    exit 0
    ;;

  teardown)
    LAUNCHER="$(resolve_rig_root "$SCRIPT_DIR")"
    run_py "$GC_OPS" teardown --root-id "$ROOT_ID" --launcher "$LAUNCHER" \
      --artifact-root "$ARTIFACT_ROOT" --tier "$TIER"
    exit $?
    ;;
esac
