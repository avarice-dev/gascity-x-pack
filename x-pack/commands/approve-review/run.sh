#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat "$(dirname "$0")/help.md"
}

city=${GC_CITY_PATH:-${GC_CITY:-.}}
json=0
pos=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --json) json=1; shift ;;
    --city)
      [[ $# -ge 2 ]] || { echo "approve-review: --city requires a directory" >&2; exit 2; }
      city=$2; export GC_CITY="$city" GC_CITY_PATH="$city"; shift 2 ;;
    --city=*) city=${1#--city=}; export GC_CITY="$city" GC_CITY_PATH="$city"; shift ;;
    -*) echo "approve-review: unknown option: $1" >&2; usage >&2; exit 2 ;;
    *) pos+=("$1"); shift ;;
  esac
done
set -- "${pos[@]}"
if [[ $# != 4 || ! $1 =~ ^[a-zA-Z0-9_-]+$ || ! $2 =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]+$ ||
      ! $3 =~ ^[0-9a-f]{64}$ || ( $4 != approved && $4 != declined ) ]]; then
  usage >&2
  exit 2
fi
rig=$1 step=$2 sha=$3 decision=$4
gc_bd() { "${GC_BIN:-gc}" --city "$city" --rig "$rig" bd "$@"; }
refuse() { printf 'approve-review: %s\n' "$*" >&2; exit 1; }

gate=$(gc_bd show "$step" --json | jq -e --arg id "$step" '.[0] | select(.id == $id)') ||
  refuse "cannot load approval step $step"
root=$(jq -er --arg sha "$sha" '
  select((.metadata["gc.step_ref"] // "") | endswith(".approve-review-fixes"))
  | select(.metadata["gc.build.approval_requested_sha"] == $sha)
  | select((.labels // []) | index("hold:external"))
  | .metadata["gc.root_bead_id"] | select(length > 0)
' <<< "$gate") || refuse "step is not parked for report $sha"
report=$(gc_bd show "$root" --json | jq -er --arg id "$root" '
  .[0] | select(.id == $id and .status != "closed")
  | select(.metadata["gc.var.review_mode"] == "interactive")
  | .metadata["gc.build.code_review_report_path"] | select(startswith("/"))
') || refuse "cannot resolve the current interactive report"
actual=$(sha256sum < "$report") || refuse "cannot read the current report"
[[ ${actual%% *} == "$sha" ]] || refuse "report changed since the approval request"

status=$(jq -er '.status | select(. == "blocked")' <<< "$gate") ||
  refuse "approval step is no longer waiting"
assignee=$(jq -r '.assignee // ""' <<< "$gate")
gc_bd update "$step" --if-status "$status" --if-assignee "$assignee" \
  --status open --assignee "" --remove-label hold:external \
  --unset-metadata gc.build.blocked_claim \
  --set-metadata "gc.build.approval_decision=$decision" \
  --set-metadata "gc.build.approval_decision_sha=$sha" >/dev/null ||
  refuse "could not requeue the approval step"
if (( json )); then
  jq -n --arg step "$step" --arg decision "$decision" '{step: $step, decision: $decision, requeued: true}'
else
  printf 'Recorded %s and requeued %s\n' "$decision" "$step"
fi
