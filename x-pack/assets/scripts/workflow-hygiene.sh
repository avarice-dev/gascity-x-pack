#!/usr/bin/env sh
# Clear stale gc.routed_to on graph.v2-wrapped source beads and open
# gc.kind=workflow roots (migrating gc.routed_to -> gc.execution_routed_to
# when unset, working around GC v1.5.1 cold-wake demand churn on drained
# child workflow roots: cmd/gc/demand_serve_predicate.go).
#
# Also absorbs (on a 4h internal timestamp gate):
#   - cleanup-stale-source-beads (prune stale source-bead routing metadata)
#   - worktree-reap-audit (warn on orphaned/recursive .gc/worktrees entries)
set -eu

GC_BIN="${GC_BIN:-gc}"
CITY="$(cd "${GC_CITY_PATH:-${GC_CITY:-.}}" && pwd -P)"
STATE_DIR="${GC_PACK_STATE_DIR:-${GC_CITY_RUNTIME_DIR:-$CITY/.gc/runtime}/packs/${GC_PACK_NAME:-x-pack}}"
CLEANUP_INTERVAL="${GC_WORKFLOW_HYGIENE_CLEANUP_SECONDS:-14400}"
CLEANUP_STAMP="$STATE_DIR/workflow-hygiene-cleanup.epoch"

clean_store() (
  dir="$1"
  rig_name="${2:-}"
  [ -d "$dir/.beads" ] || exit 0
  cd "$dir" || exit 1
  # Exec orders inherit HQ's BEADS_DIR even when changing directories.
  export BEADS_DIR="$PWD/.beads"
  if [ -n "$rig_name" ]; then
    beads=$("$GC_BIN" --city "$CITY" bd list --rig "$rig_name" --status=open --json --limit=0) || {
      echo "workflow-hygiene: cannot list open beads in $dir" >&2
      exit 1
    }
  else
    beads=$("$GC_BIN" --city "$CITY" bd list --status=open --json --limit=0) || {
      echo "workflow-hygiene: cannot list open beads in $dir" >&2
      exit 1
    }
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
      if [ -n "$rig_name" ]; then
        "$GC_BIN" --city "$CITY" bd update --rig "$rig_name" "$id" --set-metadata "gc.execution_routed_to=$exec_rt" --set-metadata "gc.routed_to=" >/dev/null || {
          echo "workflow-hygiene: cannot migrate gc.routed_to on $id in $dir" >&2
          status=1
        }
      else
        "$GC_BIN" --city "$CITY" bd update "$id" --set-metadata "gc.execution_routed_to=$exec_rt" --set-metadata "gc.routed_to=" >/dev/null || {
          echo "workflow-hygiene: cannot migrate gc.routed_to on $id in $dir" >&2
          status=1
        }
      fi
    else
      if [ -n "$rig_name" ]; then
        "$GC_BIN" --city "$CITY" bd update --rig "$rig_name" "$id" --set-metadata "gc.routed_to=" >/dev/null || {
          echo "workflow-hygiene: cannot clear gc.routed_to on $id in $dir" >&2
          status=1
        }
      else
        "$GC_BIN" --city "$CITY" bd update "$id" --set-metadata "gc.routed_to=" >/dev/null || {
          echo "workflow-hygiene: cannot clear gc.routed_to on $id in $dir" >&2
          status=1
        }
      fi
    fi
  done <<EOF_ROWS
$rows
EOF_ROWS
  exit "$status"
)

audit_worktrees() {
  rig_dir="$1"
  wt_dir="$rig_dir/.gc/worktrees"
  [ -d "$wt_dir" ] || return 0
  # Warn on recursive nested .gc/worktrees/*/.gc/worktrees/ artifacts.
  nested=$(find "$wt_dir" -maxdepth 4 -type d -path '*/.gc/worktrees/*/.gc/worktrees' 2>/dev/null || true)
  if [ -n "$nested" ]; then
    printf 'workflow-hygiene: warning: recursive worktree directories in %s:\n%s\n' "$rig_dir" "$nested" >&2
  fi
  # Warn on stale worktree directories untouched for > 24h.
  stale=$(find "$wt_dir" -mindepth 1 -maxdepth 2 -type d -mtime +0 2>/dev/null | head -n 20 || true)
  if [ -n "$stale" ]; then
    count=$(printf '%s\n' "$stale" | grep -c . || echo 0)
    printf 'workflow-hygiene: worktree-reap-audit: %s worktree dir(s) >24h old in %s\n' "$count" "$wt_dir" >&2
  fi
}

cleanup_stale_source_beads() {
  rig_dir="$1"
  rig_name="$2"
  SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
  ASSETS_DIR=$(cd "$SCRIPT_DIR/.." && pwd)
  [ -d "$rig_dir/.beads" ] || return 0
  if [ ! -f "$SCRIPT_DIR/lib_cleanup_eligibility.py" ]; then
    return 0
  fi
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ASSETS_DIR:$SCRIPT_DIR" python3 - "$CITY" "$rig_name" "$GC_BIN" <<'PY' || true
import json
import subprocess
import sys

city, rig, gc_bin = sys.argv[1], sys.argv[2], sys.argv[3]
proc = subprocess.run(
    [gc_bin, "--city", city, "bd", "list", "--rig", rig, "--status=open", "--json", "--limit=0"],
    text=True, capture_output=True, check=False, timeout=60,
)
if proc.returncode != 0:
    sys.exit(0)
try:
    beads = json.loads(proc.stdout)
except json.JSONDecodeError:
    sys.exit(0)
if not isinstance(beads, list):
    sys.exit(0)
# Only clear stale workflow_id/gc.routed_to hints on beads whose linked workflow is closed.
stale = [
    b.get("id") for b in beads
    if isinstance(b, dict)
    and b.get("id")
    and isinstance(b.get("metadata"), dict)
    and b["metadata"].get("gc.source_cleanup_pending") == "true"
]
for bid in stale:
    subprocess.run(
        [gc_bin, "--city", city, "bd", "update", "--rig", rig, str(bid),
         "--set-metadata", "gc.routed_to=", "--set-metadata", "gc.source_cleanup_pending="],
        text=True, capture_output=True, check=False, timeout=30,
    )
PY
}

status=0
clean_store "$CITY" "" || status=1

if ! rigs=$("$GC_BIN" rig list --city "$CITY" --json); then
  echo "workflow-hygiene: cannot list rigs in $CITY" >&2
  exit 1
fi
if ! rig_rows=$(printf '%s\n' "$rigs" | jq -er '
  if (.rigs | type) != "array" or .ok == false then error("expected a rig list") else
    [.rigs[] | select(.hq != true and .suspended != true)
      | "\(.name)\t\(.path)"
    ] | join("\n")
  end
'); then
  echo "workflow-hygiene: cannot parse rigs in $CITY" >&2
  exit 1
fi

NOW_EPOCH=$(date -u +%s)
RUN_HEAVY=0
mkdir -p "$STATE_DIR" 2>/dev/null || true
LAST_CLEANUP=$(cat "$CLEANUP_STAMP" 2>/dev/null || echo 0)
case "$LAST_CLEANUP" in
  ''|*[!0-9]*) LAST_CLEANUP=0 ;;
esac
if [ $((NOW_EPOCH - LAST_CLEANUP)) -ge "$CLEANUP_INTERVAL" ]; then
  RUN_HEAVY=1
fi

tab=$(printf '\t')
while IFS="$tab" read -r rig_name rig_path; do
  [ -n "$rig_path" ] || continue
  case "$rig_path" in
    /*) abs_rig="$rig_path" ;;
    *)  abs_rig="$CITY/$rig_path" ;;
  esac
  clean_store "$abs_rig" "$rig_name" || status=1
  if [ "$RUN_HEAVY" -eq 1 ]; then
    cleanup_stale_source_beads "$abs_rig" "$rig_name"
    audit_worktrees "$abs_rig"
  fi
done <<EOF_RIGS
$rig_rows
EOF_RIGS

if [ "$RUN_HEAVY" -eq 1 ]; then
  printf '%s\n' "$NOW_EPOCH" > "$CLEANUP_STAMP" 2>/dev/null || true
fi

exit "$status"
