#!/usr/bin/env bash
# Unified fail-closed #376 verdict reducer for Ralph review loops.
# Supports design, implementation, research, and generic review kinds.
#
# Usage:
#   review-approved.sh --kind design|implementation|research|generic
#                      [--verdict-key KEY] [--status-key KEY]
#                      [--expected-status VAL] [--verdict-path-key KEY]
#                      [--require-head-match]
#
# Exit codes:
#   0  - Approved (all kind-specific invariants satisfied)
#   1  - Not approved / needs another iteration
#   75 - Infrastructure / transient query failure (EX_TEMPFAIL)
set -euo pipefail

KIND="${REVIEW_KIND:-}"
CUSTOM_VERDICT_KEY=""
STATUS_KEY=""
EXPECTED_STATUS="approved"
VERDICT_PATH_KEY=""
REQUIRE_HEAD_MATCH=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --kind)
      [ "$#" -ge 2 ] || { echo "review-approved: --kind requires design|implementation|research|generic" >&2; exit 2; }
      KIND="$2"
      shift 2
      ;;
    --kind=*)
      KIND="${1#--kind=}"
      shift
      ;;
    --verdict-key)
      [ "$#" -ge 2 ] || { echo "review-approved: --verdict-key requires a key" >&2; exit 2; }
      CUSTOM_VERDICT_KEY="$2"
      shift 2
      ;;
    --verdict-key=*)
      CUSTOM_VERDICT_KEY="${1#--verdict-key=}"
      shift
      ;;
    --status-key)
      [ "$#" -ge 2 ] || { echo "review-approved: --status-key requires a key" >&2; exit 2; }
      STATUS_KEY="$2"
      shift 2
      ;;
    --status-key=*)
      STATUS_KEY="${1#--status-key=}"
      shift
      ;;
    --expected-status)
      [ "$#" -ge 2 ] || { echo "review-approved: --expected-status requires a value" >&2; exit 2; }
      EXPECTED_STATUS="$2"
      shift 2
      ;;
    --expected-status=*)
      EXPECTED_STATUS="${1#--expected-status=}"
      shift
      ;;
    --verdict-path-key)
      [ "$#" -ge 2 ] || { echo "review-approved: --verdict-path-key requires a key" >&2; exit 2; }
      VERDICT_PATH_KEY="$2"
      shift 2
      ;;
    --verdict-path-key=*)
      VERDICT_PATH_KEY="${1#--verdict-path-key=}"
      shift
      ;;
    --require-head-match)
      REQUIRE_HEAD_MATCH=1
      shift
      ;;
    -h|--help)
      echo "Usage: review-approved.sh --kind design|implementation|research|generic [--verdict-key KEY] [--status-key KEY] [--expected-status VAL] [--verdict-path-key KEY] [--require-head-match]"
      exit 0
      ;;
    *)
      echo "review-approved: unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib-check-helpers.sh
source "$SCRIPT_DIR/lib-check-helpers.sh"

require_check_env gc jq
BEAD_ID="$GC_BEAD_ID"

GC_ERR="$(mktemp)"
trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP

BEAD_JSON="$(fetch_bead_json "$BEAD_ID" "$GC_ERR")"

# Fall back to step bead metadata when CLI flags are omitted (gc v1.5.1 [steps.check.check] has no args/env).
[ -n "$KIND" ] || KIND="$(metadata_value "$BEAD_JSON" "gc.review.kind")"
[ -n "$CUSTOM_VERDICT_KEY" ] || CUSTOM_VERDICT_KEY="$(metadata_value "$BEAD_JSON" "gc.review.verdict_key")"
[ -n "$STATUS_KEY" ] || STATUS_KEY="$(metadata_value "$BEAD_JSON" "gc.review.status_key")"
if [ "$EXPECTED_STATUS" = "approved" ]; then
  _meta_exp="$(metadata_value "$BEAD_JSON" "gc.review.expected_status")"
  [ -n "$_meta_exp" ] && EXPECTED_STATUS="$_meta_exp"
fi
[ -n "$VERDICT_PATH_KEY" ] || VERDICT_PATH_KEY="$(metadata_value "$BEAD_JSON" "gc.review.verdict_path_key")"
if [ "$REQUIRE_HEAD_MATCH" -eq 0 ]; then
  _meta_rhm="$(metadata_value "$BEAD_JSON" "gc.review.require_head_match")"
  [ "$_meta_rhm" = "true" ] && REQUIRE_HEAD_MATCH=1
fi

case "$KIND" in
  design|implementation|research|generic) ;;
  *)
    echo "review-approved: invalid or missing --kind / gc.review.kind '$KIND' (expected design|implementation|research|generic)" >&2
    exit 2
    ;;
esac

# shellcheck disable=SC2034
CHECK_NAME="${KIND}-review-approved"

# One shared approval vocabulary matched case-insensitively everywhere.
APPROVAL_VERDICTS=(approve approved pass "done")
APPROVAL_VERDICTS_JSON="$(printf '%s\n' "${APPROVAL_VERDICTS[@]}" \
  | jq -Rsc 'split("\n") | map(select(. != "")) | map(ascii_downcase)')"

is_approved() {
  local candidate known
  candidate="$(printf '%s' "${1-}" | tr '[:upper:]' '[:lower:]')"
  [ -n "$candidate" ] || return 1
  for known in "${APPROVAL_VERDICTS[@]}"; do
    if [ "$candidate" = "$(printf '%s' "$known" | tr '[:upper:]' '[:lower:]')" ]; then
      return 0
    fi
  done
  return 1
}

ATTEMPT="${GC_ITERATION:-}"
if [ -z "$ATTEMPT" ]; then
  ATTEMPT="$(metadata_value "$BEAD_JSON" "gc.attempt")"
fi
ROOT_ID="$(metadata_value "$BEAD_JSON" "gc.root_bead_id")"
if [ -z "$ROOT_ID" ]; then
  if [ "$KIND" = "implementation" ]; then
    ROOT_ID="$BEAD_ID"
  else
    fail_artifact "missing gc.root_bead_id on $BEAD_ID"
  fi
fi

ROOT_JSON="$BEAD_JSON"
if [ "$ROOT_ID" != "$BEAD_ID" ]; then
  ROOT_JSON="$(fetch_bead_json "$ROOT_ID" "$GC_ERR")"
fi

SCOPE_REF="$(metadata_value "$BEAD_JSON" "gc.scope_ref")"
[ -n "$SCOPE_REF" ] || SCOPE_REF="$(metadata_value "$BEAD_JSON" "gc.step_ref")"
STEP_ID="$(metadata_value "$BEAD_JSON" "gc.step_id")"

# Kind-specific metadata keys and pre-verdict checks.
case "$KIND" in
  design)
    VERDICT_KEY="design_review.verdict"
    LANE_REGEX=""
    DEFAULT_CG_LIST='["compound-plan-review-fixes","design-review-fixes"]'
    ;;
  implementation)
    VERDICT_KEY="code_review.verdict"
    LANE_REGEX="^code_review\\..+_verdict$"
    DEFAULT_CG_LIST='[]'
    ;;
  research)
    VERDICT_KEY="research_review.verdict"
    LANE_REGEX=""
    DEFAULT_CG_LIST='["research-deep-review-fixes"]'
    VALIDATOR="$SCRIPT_DIR/validate_research.py"
    [ -f "$VALIDATOR" ] || fail_infra "validator missing: $VALIDATOR"
    ARTIFACT_ROOT="$(metadata_value "$ROOT_JSON" "gc.research.artifact_root")"
    [ -n "$ARTIFACT_ROOT" ] || fail_artifact "missing gc.research.artifact_root on $ROOT_ID"
    DEPTH="$(metadata_value "$ROOT_JSON" "gc.research.depth")"
    OUTPUT_MODE="$(metadata_value "$ROOT_JSON" "gc.research.output_mode")"
    [ -n "$OUTPUT_MODE" ] || OUTPUT_MODE="report"
    SLUG="$(metadata_value "$ROOT_JSON" "gc.research.slug")"
    VALIDATOR_ARGS=(--schema "research.dossier.v1" --artifact "$ARTIFACT_ROOT/dossier.md")
    [ -n "$DEPTH" ] && VALIDATOR_ARGS+=(--depth "$DEPTH")
    [ -n "$OUTPUT_MODE" ] && VALIDATOR_ARGS+=(--output-mode "$OUTPUT_MODE")
    [ -n "$SLUG" ] && VALIDATOR_ARGS+=(--slug "$SLUG")
    run_check_validator "$VALIDATOR" "${VALIDATOR_ARGS[@]}"
    ;;
  generic)
    VERDICT_KEY="${CUSTOM_VERDICT_KEY:-review.verdict}"
    LANE_REGEX=""
    DEFAULT_CG_LIST='[]'
    ;;
esac

MATCHES="$(gmol_ready "$ROOT_ID")" || fail_infra "gmol_ready query failed for workflow root $ROOT_ID"

# Permutation-invariant fail-closed #376 verdict selection:
#   - status == "closed" (strict)
#   - gc.outcome == "pass" (strict — NO default)
#   - scoped to current attempt (and scope/step/continuation_group when applicable)
#   - excludes lane beads matching LANE_REGEX when selecting owner verdict
#   - newest() picks max updated_at only when EVERY row is dated
#   - decide() picks lexicographically smallest non-approval if any exists
VERDICT_SELECTION="$(printf '%s\n' "$MATCHES" | jq -r \
  --arg root "$ROOT_ID" \
  --arg attempt "$ATTEMPT" \
  --arg scope "$SCOPE_REF" \
  --arg step "$STEP_ID" \
  --arg vkey "$VERDICT_KEY" \
  --arg lane_re "$LANE_REGEX" \
  --argjson cg_list "$DEFAULT_CG_LIST" \
  --argjson approvals "$APPROVAL_VERDICTS_JSON" '
  def is_approval($value):
    (($value // "") | ascii_downcase) as $v
    | any($approvals[]; . == $v);
  def newest($rows):
    ($rows | map(select((.updated_at // "") != "")) | length) as $dated
    | if $dated > 0 and $dated == ($rows | length)
      then ($rows | map(.updated_at) | max) as $max
        | ($rows | map(select(.updated_at == $max)))
      else $rows
      end;
  def decide($rows):
    ($rows | map(.value | ascii_downcase) | unique) as $vals
    | ($vals | map(select(is_approval(.) | not))) as $blocking
    | if ($blocking | length) > 0 then $blocking[0] else ($vals[0] // "") end;
  def scope_match:
    if ($cg_list | length) == 0 then
      true
    elif $attempt != "" and $scope != "" then
      ((.metadata["gc.scope_ref"] // "") == $scope)
    elif $step != "" then
      ((.metadata["gc.ralph_step_id"] // "") == $step) or
      (((.metadata["gc.scope_ref"] // "") | startswith($step + ".iteration.")))
    elif $scope != "" then
      ((.metadata["gc.scope_ref"] // "") == $scope)
    else
      ((.metadata["gc.continuation_group"] // "") as $cg | any($cg_list[]; . == $cg))
    end;
  [
    .[]
    | select((.metadata["gc.root_bead_id"] // $root) == $root)
    | select((.status // "") == "closed")
    | select((.metadata["gc.outcome"] // "") == "pass")
    | select(($attempt == "") or ((.metadata["gc.attempt"] // "") == $attempt))
    | select(scope_match)
    | select((.metadata[$vkey] // "") != "")
    | {
        id: (.id // ""),
        value: .metadata[$vkey],
        updated_at: (.updated_at // ""),
        lane: (
          if $lane_re == "" then false
          else ([(.metadata // {}) | keys[] | select(test($lane_re))] | length > 0)
          end
        )
      }
  ] as $candidates
  | ($candidates | map(select(.lane | not))) as $owners
  | ($owners | map(.value | ascii_downcase) | unique) as $values
  | newest($owners) as $current
  | decide($current) as $verdict
  | (
      if ($owners | length) == 0 then
        "no closed owner bead with \($vkey) and gc.outcome=pass at attempt \($attempt // "<any>") (total candidates incl. lanes: \($candidates | length))"
      elif ($owners | length) > 1 then
        "\($owners | length) owner beads carry \($vkey) at attempt \($attempt) (values: \($values | join(", "))); selected \"\($verdict)\""
      else
        ""
      end
    ) as $note
  | "\($verdict)\n\($note)\n\($candidates | length)"
' 2>"$GC_ERR")" || fail_infra "jq verdict reducer failed: $(tail -c 300 "$GC_ERR" | tr '\n' ' ')"

VERDICT="$(printf '%s\n' "$VERDICT_SELECTION" | sed -n '1p')"
VERDICT_NOTE="$(printf '%s\n' "$VERDICT_SELECTION" | sed -n '2p')"
CANDIDATE_COUNT="$(printf '%s\n' "$VERDICT_SELECTION" | sed -n '3p')"

if [ -n "$VERDICT_NOTE" ]; then
  echo "${CHECK_NAME}: [attempt=${ATTEMPT:-unset} candidates=${CANDIDATE_COUNT:-0}] $VERDICT_NOTE" >&2
fi

verify_code_review_ledger() {
  local expected_sha="$1"
  local iter_dir ledger_file l_schema l_sha l_verdict l_blocking l_cov_len
  iter_dir="$(metadata_value "$ROOT_JSON" "gc.build.code_review_iter_dir")"
  [ -n "$iter_dir" ] || return 0
  ledger_file="${iter_dir%/}/ledger-summary.json"
  if [ ! -f "$ledger_file" ] || [ ! -s "$ledger_file" ]; then
    fail_artifact "missing or empty code-review ledger-summary.json in gc.build.code_review_iter_dir: $ledger_file"
  fi
  jq -e 'type == "object"' >/dev/null 2>&1 < "$ledger_file" || \
    fail_artifact "ledger-summary.json is malformed or not a JSON object: $ledger_file"
  l_schema="$(jq -r 'if (.schema | type) == "string" then .schema else "" end' "$ledger_file")"
  l_sha="$(jq -r 'if (.reviewed_sha | type) == "string" then .reviewed_sha else "" end' "$ledger_file")"
  l_verdict="$(jq -r 'if (.verdict | type) == "string" then (.verdict | ascii_downcase) else "" end' "$ledger_file")"
  l_blocking="$(jq -r 'if (.open_blocking | type) == "number" and .open_blocking == 0 and (.open_blocking | floor) == 0 then "0" else (if .open_blocking == null then "MISSING" else (.open_blocking | tostring) end) end' "$ledger_file")"
  l_cov_len="$(jq -r 'if (.coverage_errors | type) == "array" then (.coverage_errors | length | tostring) else "INVALID" end' "$ledger_file")"
  if [ "$l_schema" != "gc.review_ledger.v1" ]; then
    fail_artifact "ledger-summary.json invalid schema '${l_schema:-<missing>}' (expected gc.review_ledger.v1)"
  fi
  if [ -z "$expected_sha" ] || [ "$l_sha" != "$expected_sha" ]; then
    fail_artifact "ledger-summary.json reviewed_sha '${l_sha:-<missing>}' != integration_sha '${expected_sha:-<missing>}'"
  fi
  if [ "$l_cov_len" != "0" ]; then
    fail_artifact "ledger-summary.json has coverage_errors (count=$l_cov_len): $ledger_file"
  fi
  if [ "$l_blocking" != "0" ]; then
    fail_artifact "ledger-summary.json has open_blocking=$l_blocking: $ledger_file"
  fi
  if ! is_approved "$l_verdict"; then
    fail_artifact "ledger-summary.json verdict '${l_verdict:-<missing>}' is not approving: $ledger_file"
  fi
}

# Implementation report-mode branch (handles report mode even without an approval verdict).
if [ "$KIND" = "implementation" ]; then
  REVIEW_MODE="$(metadata_value "$BEAD_JSON" "gc.var.review_mode")"
  [ -n "$REVIEW_MODE" ] || REVIEW_MODE="$(metadata_value "$ROOT_JSON" "gc.var.review_mode")"
  [ -n "$REVIEW_MODE" ] || REVIEW_MODE="agent"
  case "$REVIEW_MODE" in
    agent|report) ;;
    *)
      fail_artifact "unknown review_mode '$REVIEW_MODE' (expected agent|report)"
      ;;
  esac
  if [ "$REVIEW_MODE" = "report" ]; then
    REPORT_MODE_PATH="$(metadata_value "$ROOT_JSON" "gc.build.code_review_report_path")"
    [ -n "$REPORT_MODE_PATH" ] || REPORT_MODE_PATH="$(metadata_value "$ROOT_JSON" "gc.build.review_report_path")"
    if [ -z "$REPORT_MODE_PATH" ]; then
      REPORT_MODE_PATH="$(printf '%s\n' "$MATCHES" | jq -r --arg attempt "$ATTEMPT" '
        [
          .[]
          | select((.status // "") == "closed")
          | select((.metadata["gc.outcome"] // "") == "pass")
          | select(($attempt == "") or ((.metadata["gc.attempt"] // "") == $attempt))
          | select((.metadata["code_review.review_report_path"] // .metadata["code_review.report_path"] // .metadata["code_review.output_path"] // "") != "")
          | {
              updated_at: (.updated_at // ""),
              path: (.metadata["code_review.review_report_path"] // .metadata["code_review.report_path"] // .metadata["code_review.output_path"])
            }
        ] | sort_by(.updated_at) | last.path // ""
      ' 2>/dev/null || true)"
    fi
    if [ -z "$REPORT_MODE_PATH" ] || [ ! -f "$REPORT_MODE_PATH" ] || [ ! -s "$REPORT_MODE_PATH" ]; then
      fail_artifact "report mode requires an existing non-empty review report file (got: ${REPORT_MODE_PATH:-<missing>}, attempt=${ATTEMPT:-unset})"
    fi
    # Require reviewed SHA match in report mode (both metadata and report file itself).
    INT_SHA="$(metadata_value "$ROOT_JSON" "gc.build.integration_sha")"
    REP_SHA="$(metadata_value "$ROOT_JSON" "gc.build.code_review_sha")"
    if [ -z "$INT_SHA" ] || [ "$REP_SHA" != "$INT_SHA" ]; then
      fail_artifact "report mode SHA mismatch: code_review_sha=${REP_SHA:-<missing>} != integration_sha=${INT_SHA:-<missing>}"
    fi
    # Run validate-verdict if gc_ops.py is present (fail infra if missing; preserve exit 75).
    GC_OPS="$SCRIPT_DIR/../gc_ops.py"
    [ -f "$GC_OPS" ] || fail_infra "gc_ops.py missing: $GC_OPS"
    command -v python3 >/dev/null 2>&1 || fail_infra "python3 is required on PATH"
    case "$REPORT_MODE_PATH" in
      *.json|*.md)
        V_ARGS=(validate-verdict --path "$REPORT_MODE_PATH" --mode code --expected-sha "$INT_SHA")
        _vrc=0
        run_py "$GC_OPS" "${V_ARGS[@]}" >/dev/null 2>&1 || _vrc=$?
        if [ "$_vrc" -eq "$EX_TEMPFAIL" ]; then
          fail_infra "validate-verdict infra error on $REPORT_MODE_PATH"
        elif [ "$_vrc" -ne 0 ]; then
          fail_artifact "report mode verdict file failed validation or SHA mismatch: $REPORT_MODE_PATH (expected $INT_SHA)"
        fi
        ;;
      *)
        fail_artifact "unsupported report mode file extension: $REPORT_MODE_PATH"
        ;;
    esac
    verify_code_review_ledger "$INT_SHA"
    echo "Implementation review report mode satisfied: $REPORT_MODE_PATH"
    exit 0
  fi
fi

if [ -z "$VERDICT" ] && [ "$KIND" = "generic" ]; then
  ROOT_VERDICT="$(metadata_value "$ROOT_JSON" "$VERDICT_KEY")"
  if [ -n "$ROOT_VERDICT" ]; then
    VERDICT="$(printf '%s' "$ROOT_VERDICT" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' | tr '[:upper:]' '[:lower:]')"
    echo "${CHECK_NAME}: [attempt=${ATTEMPT:-unset} source=root] fell back to $VERDICT_KEY='$VERDICT' on root $ROOT_ID" >&2
  fi
fi

if [ -z "$VERDICT" ]; then
  echo "${CHECK_NAME}: needs another iteration (missing verdict, attempt=${ATTEMPT:-unset}, candidates=${CANDIDATE_COUNT:-0})" >&2
  exit 1
fi

if ! is_approved "$VERDICT"; then
  echo "${CHECK_NAME}: needs another iteration (verdict=$VERDICT, attempt=${ATTEMPT:-unset})" >&2
  exit 1
fi

# Kind-specific post-approval invariants.
case "$KIND" in
  design)
    PLAN_REVIEW_STATUS="$(metadata_value "$ROOT_JSON" "gc.build.plan_review_status")"
    PLAN_REVIEW_STATUS_LC="$(printf '%s' "$PLAN_REVIEW_STATUS" | tr '[:upper:]' '[:lower:]')"
    if [ "$PLAN_REVIEW_STATUS_LC" != "approved" ]; then
      fail_artifact "design_review.verdict=$VERDICT but gc.build.plan_review_status='${PLAN_REVIEW_STATUS:-<missing>}' (expected 'approved', attempt=${ATTEMPT:-unset})"
    fi
    echo "Design review approved"
    exit 0
    ;;

  implementation)
    INT_SHA="$(metadata_value "$ROOT_JSON" "gc.build.integration_sha")"
    REVIEWED_SHA="$(metadata_value "$ROOT_JSON" "gc.build.code_review_sha")"
    if [ -z "$INT_SHA" ] || [ "$REVIEWED_SHA" != "$INT_SHA" ]; then
      fail_artifact "reviewed SHA ${REVIEWED_SHA:-<missing>} does not match integration_sha ${INT_SHA:-<missing>} (attempt=${ATTEMPT:-unset})"
    fi
    INT_VERIFIED="$(metadata_value "$ROOT_JSON" "gc.build.integration_verified")"
    INT_VERIFIED_SHA="$(metadata_value "$ROOT_JSON" "gc.build.integration_verified_sha")"
    if [ "$INT_VERIFIED" != "true" ]; then
      fail_artifact "gc.build.integration_verified is '${INT_VERIFIED:-<missing>}' (expected 'true')"
    fi
    if [ "$INT_VERIFIED_SHA" != "$INT_SHA" ]; then
      fail_artifact "gc.build.integration_verified_sha ('${INT_VERIFIED_SHA:-<missing>}') does not match integration_sha ($INT_SHA)"
    fi
    INT_WT="$(metadata_value "$ROOT_JSON" "gc.build.integration_worktree")"
    [ -n "$INT_WT" ] || INT_WT="$(metadata_value "$ROOT_JSON" "gc.build.integration_work_dir")"
    [ -n "$INT_WT" ] || INT_WT="$(metadata_value "$ROOT_JSON" "gc.work_dir")"
    if [ -n "$INT_WT" ]; then
      [ -d "$INT_WT" ] || fail_artifact "integration worktree directory does not exist: $INT_WT"
      command -v git >/dev/null 2>&1 || fail_infra "git is required to verify live HEAD in $INT_WT"
      LIVE_HEAD="$(git -C "$INT_WT" rev-parse --verify HEAD 2>/dev/null)" || \
        fail_artifact "cannot resolve live HEAD in integration worktree: $INT_WT"
      if [ "$LIVE_HEAD" != "$INT_SHA" ]; then
        fail_artifact "live HEAD ($LIVE_HEAD) in $INT_WT does not match integration_sha ($INT_SHA)"
      fi
      DIRTY_INT="$(git -C "$INT_WT" status --porcelain 2>/dev/null)" || \
        fail_infra "git status failed in integration worktree: $INT_WT"
      if [ -n "$DIRTY_INT" ]; then
        fail_artifact "integration worktree $INT_WT is dirty"
      fi
    fi
    verify_code_review_ledger "$INT_SHA"
    echo "Implementation review approved"
    exit 0
    ;;

  research)
    APPROVED_SHA256="$(metadata_value "$ROOT_JSON" "gc.research.approved_dossier_sha256")"
    if [ "${DEPTH:-}" = "deep" ] && [ -z "$APPROVED_SHA256" ]; then
      fail_artifact "missing gc.research.approved_dossier_sha256 on $ROOT_ID"
    fi
    if [ -n "$APPROVED_SHA256" ]; then
      ACTUAL_SHA256="$(sha256sum "$ARTIFACT_ROOT/dossier.md" | awk '{print $1}')"
      if [ "$ACTUAL_SHA256" != "$APPROVED_SHA256" ]; then
        fail_artifact "dossier digest mismatch ($ACTUAL_SHA256 != $APPROVED_SHA256)"
      fi
    fi
    echo "Research deep review approved"
    exit 0
    ;;

  generic)
    if [ -n "$STATUS_KEY" ]; then
      ACTUAL_STATUS="$(metadata_value "$ROOT_JSON" "$STATUS_KEY")"
      ACTUAL_STATUS_LC="$(printf '%s' "$ACTUAL_STATUS" | tr '[:upper:]' '[:lower:]')"
      EXPECTED_STATUS_LC="$(printf '%s' "$EXPECTED_STATUS" | tr '[:upper:]' '[:lower:]')"
      if [ "$ACTUAL_STATUS_LC" != "$EXPECTED_STATUS_LC" ]; then
        fail_artifact "${VERDICT_KEY}=$VERDICT but $STATUS_KEY='${ACTUAL_STATUS:-<missing>}' (expected '$EXPECTED_STATUS', attempt=${ATTEMPT:-unset})"
      fi
    fi
    INT_SHA=""
    if [ "$REQUIRE_HEAD_MATCH" -eq 1 ]; then
      INT_SHA="$(metadata_value "$ROOT_JSON" "gc.build.integration_sha")"
      [ -n "$INT_SHA" ] || INT_SHA="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.final_sha")"
      [ -n "$INT_SHA" ] || INT_SHA="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.head_sha")"
      [ -n "$INT_SHA" ] || INT_SHA="$(metadata_value "$ROOT_JSON" "gc.review.target_sha")"
      REVIEWED_SHA="$(metadata_value "$ROOT_JSON" "gc.build.code_review_sha")"
      [ -n "$REVIEWED_SHA" ] || REVIEWED_SHA="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.reviewed_sha")"
      [ -n "$REVIEWED_SHA" ] || REVIEWED_SHA="$(metadata_value "$ROOT_JSON" "gc.review.reviewed_sha")"
      if [ -z "$INT_SHA" ] || [ "$REVIEWED_SHA" != "$INT_SHA" ]; then
        fail_artifact "reviewed SHA ${REVIEWED_SHA:-<missing>} does not match target SHA ${INT_SHA:-<missing>} (attempt=${ATTEMPT:-unset})"
      fi
      INT_WT="$(metadata_value "$ROOT_JSON" "gc.build.integration_worktree")"
      [ -n "$INT_WT" ] || INT_WT="$(metadata_value "$ROOT_JSON" "gc.build.integration_work_dir")"
      [ -n "$INT_WT" ] || INT_WT="$(metadata_value "$ROOT_JSON" "gc.docs_sweep.worktree")"
      [ -n "$INT_WT" ] || INT_WT="$(metadata_value "$ROOT_JSON" "gc.work_dir")"
      if [ -n "$INT_WT" ]; then
        [ -d "$INT_WT" ] || fail_artifact "target worktree directory does not exist: $INT_WT"
        command -v git >/dev/null 2>&1 || fail_infra "git is required to verify live HEAD in $INT_WT"
        LIVE_HEAD="$(git -C "$INT_WT" rev-parse --verify HEAD 2>/dev/null)" || \
          fail_artifact "cannot resolve live HEAD in $INT_WT"
        if [ "$LIVE_HEAD" != "$INT_SHA" ]; then
          fail_artifact "live HEAD ($LIVE_HEAD) in $INT_WT does not match target SHA ($INT_SHA)"
        fi
        DIRTY_WT="$(git -C "$INT_WT" status --porcelain 2>/dev/null)" || \
          fail_infra "git status failed in $INT_WT"
        if [ -n "$DIRTY_WT" ]; then
          fail_artifact "target worktree $INT_WT is dirty"
        fi
      fi
    fi
    if [ -n "$VERDICT_PATH_KEY" ]; then
      VPATH="$(metadata_value "$ROOT_JSON" "$VERDICT_PATH_KEY")"
      if [ -z "$VPATH" ] || [ ! -f "$VPATH" ] || [ ! -s "$VPATH" ]; then
        fail_artifact "verdict file from $VERDICT_PATH_KEY is missing or empty (got: ${VPATH:-<missing>})"
      fi
      GC_OPS="$SCRIPT_DIR/../gc_ops.py"
      [ -f "$GC_OPS" ] || fail_infra "gc_ops.py missing: $GC_OPS"
      command -v python3 >/dev/null 2>&1 || fail_infra "python3 is required on PATH"
      V_ARGS=(validate-verdict --path "$VPATH" --mode generic --require-approve)
      if [ "$REQUIRE_HEAD_MATCH" -eq 1 ]; then
        V_ARGS+=(--expected-sha "$INT_SHA")
      fi
      _vrc=0
      run_py "$GC_OPS" "${V_ARGS[@]}" >/dev/null 2>&1 || _vrc=$?
      if [ "$_vrc" -eq "$EX_TEMPFAIL" ]; then
        fail_infra "validate-verdict infra error on $VPATH"
      elif [ "$_vrc" -ne 0 ]; then
        fail_artifact "verdict file failed approval validation: $VPATH"
      fi
    fi
    echo "Generic review approved ($VERDICT_KEY=$VERDICT)"
    exit 0
    ;;
esac
