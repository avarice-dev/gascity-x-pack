#!/usr/bin/env bash
# Unified fail-closed #376 verdict reducer for Ralph review loops.
# Replaces design-review-approved.sh, implementation-review-approved.sh, and
# research-review-approved.sh.
#
# Usage:
#   review-approved.sh --kind design|implementation|research
#
# Exit codes:
#   0  - Approved (all kind-specific invariants satisfied)
#   1  - Not approved / needs another iteration
#   75 - Infrastructure / transient query failure (EX_TEMPFAIL)
set -euo pipefail

KIND="${REVIEW_KIND:-}"
while [ "$#" -gt 0 ]; do
  case "$1" in
    --kind)
      [ "$#" -ge 2 ] || { echo "review-approved: --kind requires design|implementation|research" >&2; exit 2; }
      KIND="$2"
      shift 2
      ;;
    --kind=*)
      KIND="${1#--kind=}"
      shift
      ;;
    -h|--help)
      echo "Usage: review-approved.sh --kind design|implementation|research"
      exit 0
      ;;
    *)
      echo "review-approved: unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

case "$KIND" in
  design|implementation|research) ;;
  *)
    echo "review-approved: invalid or missing --kind '$KIND' (expected design|implementation|research)" >&2
    exit 2
    ;;
esac

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC2034
CHECK_NAME="${KIND}-review-approved"
# shellcheck source=lib-check-helpers.sh
source "$SCRIPT_DIR/lib-check-helpers.sh"

require_check_env gc jq
BEAD_ID="$GC_BEAD_ID"

GC_ERR="$(mktemp)"
trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP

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

BEAD_JSON="$(fetch_bead_json "$BEAD_ID" "$GC_ERR")"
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
    # Require reviewed SHA match when integration_sha is recorded.
    INT_SHA="$(metadata_value "$ROOT_JSON" "gc.build.integration_sha")"
    REP_SHA="$(metadata_value "$ROOT_JSON" "gc.build.code_review_sha")"
    if [ -n "$INT_SHA" ] && [ -n "$REP_SHA" ] && [ "$REP_SHA" != "$INT_SHA" ]; then
      fail_artifact "report mode SHA mismatch: code_review_sha=$REP_SHA != integration_sha=$INT_SHA"
    fi
    # Run validate-verdict if gc_ops.py is present.
    GC_OPS="$SCRIPT_DIR/../gc_ops.py"
    if [ -f "$GC_OPS" ] && command -v python3 >/dev/null 2>&1; then
      case "$REPORT_MODE_PATH" in
        *.json)
          run_py "$GC_OPS" validate-verdict --path "$REPORT_MODE_PATH" --mode code >/dev/null 2>&1 || \
            fail_artifact "report mode verdict file failed validation: $REPORT_MODE_PATH"
          ;;
      esac
    fi
    echo "Implementation review report mode satisfied: $REPORT_MODE_PATH"
    exit 0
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
    if [ -n "$INT_VERIFIED" ] && [ "$INT_VERIFIED" != "true" ]; then
      fail_artifact "gc.build.integration_verified is '$INT_VERIFIED' (expected 'true')"
    fi
    if [ -n "$INT_VERIFIED_SHA" ] && [ "$INT_VERIFIED_SHA" != "$INT_SHA" ]; then
      fail_artifact "gc.build.integration_verified_sha ($INT_VERIFIED_SHA) does not match integration_sha ($INT_SHA)"
    fi
    INT_WT="$(metadata_value "$ROOT_JSON" "gc.build.integration_work_dir")"
    [ -n "$INT_WT" ] || INT_WT="$(metadata_value "$ROOT_JSON" "gc.work_dir")"
    if [ -n "$INT_WT" ] && [ -d "$INT_WT" ] && command -v git >/dev/null 2>&1; then
      if LIVE_HEAD="$(git -C "$INT_WT" rev-parse HEAD 2>/dev/null)"; then
        if [ "$LIVE_HEAD" != "$INT_SHA" ]; then
          fail_artifact "live HEAD ($LIVE_HEAD) in $INT_WT does not match integration_sha ($INT_SHA)"
        fi
      fi
    fi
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
esac
