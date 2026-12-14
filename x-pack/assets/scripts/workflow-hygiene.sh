#!/usr/bin/env sh
# Clear stale gc.routed_to on graph.v2-wrapped source beads and open
# gc.kind=workflow roots (migrating gc.routed_to -> gc.execution_routed_to
# when unset, working around GC v1.5.1 cold-wake demand churn on drained
# child workflow roots: cmd/gc/demand_serve_predicate.go).
set -eu

clean_store() (
  dir="$1"
  [ -d "$dir/.beads" ] || exit 0
  cd "$dir" || exit 1
  # Exec orders inherit HQ's BEADS_DIR even when changing directories.
  export BEADS_DIR="$PWD/.beads"
  if ! beads=$(bd list --status=open --json --limit=0); then
    echo "workflow-hygiene: cannot list open beads in $dir" >&2
    exit 1
  fi
  if ! rows=$(printf '%s\n' "$beads" | jq -er '
    if type != "array" then error("expected a bead array") else
      map(
        (.metadata["gc.routed_to"] // "") as $rt
        | (.metadata["gc.execution_routed_to"] // "") as $ert
        | select($rt != "")
        | select(
            ((.metadata["workflow_id"] // "") != "" and $ert != "")
            or ((.metadata["gc.kind"] // "") == "workflow")
          )
        | (if $ert == "" then $rt else "" end) as $set_ert
        | if (.id | type == "string" and test("^[[:alnum:]_.-]+$"))
             and ($set_ert | type == "string" and test("^[^\\t\\r\\n]*$")) then
            "\(.id)\t\($set_ert)"
          else error("expected valid bead ID and route") end
      ) | join("\n")
    end
  '); then
    echo "workflow-hygiene: cannot parse open beads in $dir" >&2
    exit 1
  fi
  status=0
  tab=$(printf '\t')
  while IFS="$tab" read -r id exec_rt; do
    [ -n "$id" ] || continue
    if [ -n "$exec_rt" ]; then
      if ! bd update "$id" --set-metadata "gc.execution_routed_to=$exec_rt" --set-metadata "gc.routed_to=" >/dev/null; then
        echo "workflow-hygiene: cannot migrate gc.routed_to on $id in $dir" >&2
        status=1
      fi
    else
      if ! bd update "$id" --set-metadata "gc.routed_to=" >/dev/null; then
        echo "workflow-hygiene: cannot clear gc.routed_to on $id in $dir" >&2
        status=1
      fi
    fi
  done <<EOF_ROWS
$rows
EOF_ROWS
  exit "$status"
)

CITY="$(cd "${GC_CITY_PATH:-${GC_CITY:-.}}" && pwd -P)"
status=0
clean_store "$CITY" || status=1

if ! rigs=$("${GC_BIN:-gc}" rig list --city "$CITY" --json); then
  echo "workflow-hygiene: cannot list rigs in $CITY" >&2
  exit 1
fi
if ! rig_paths=$(printf '%s\n' "$rigs" | jq -er '
  if (.rigs | type) != "array" or .ok == false then error("expected a rig list") else
    [.rigs[] | select(.hq != true and .suspended != true)
      | .path
      | if type == "string" and length > 0 then . else error("expected a rig path") end
    ] | join("\n")
  end
'); then
  echo "workflow-hygiene: cannot parse rigs in $CITY" >&2
  exit 1
fi
while IFS= read -r rig_path; do
  [ -n "$rig_path" ] || continue
  case "$rig_path" in
    /*) clean_store "$rig_path" || status=1 ;;
    *)  clean_store "$CITY/$rig_path" || status=1 ;;
  esac
done <<EOF_RIGS
$rig_paths
EOF_RIGS
exit "$status"
