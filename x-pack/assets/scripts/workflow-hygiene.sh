#!/usr/bin/env sh
# Periodic workflow hygiene (on a 4h internal timestamp gate):
#   - cleanup-stale-source-beads (prune stale source-bead routing metadata)
#   - worktree-reap-audit (warn on orphaned/recursive .gc/worktrees entries)
#
# The former gc v1.5.1 gc.routed_to -> gc.execution_routed_to cold-wake
# workaround was removed after gc v1.6.0 fixed it natively.
set -eu

GC_BIN="${GC_BIN:-gc}"
CITY="$(cd "${GC_CITY_PATH:-${GC_CITY:-.}}" && pwd -P)"
STATE_DIR="${GC_PACK_STATE_DIR:-${GC_CITY_RUNTIME_DIR:-$CITY/.gc/runtime}/packs/${GC_PACK_NAME:-x-pack}}"
CLEANUP_INTERVAL="${GC_WORKFLOW_HYGIENE_CLEANUP_SECONDS:-14400}"
CLEANUP_STAMP="$STATE_DIR/workflow-hygiene-cleanup.epoch"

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
  [ -d "$rig_dir/.beads" ] || return 0
  PYTHONDONTWRITEBYTECODE=1 python3 - "$CITY" "$rig_name" "$GC_BIN" <<'PY' || true
import json
import subprocess
import sys

city, rig, gc_bin = sys.argv[1], sys.argv[2], sys.argv[3]
proc = subprocess.run(
    [gc_bin, "--city", city, "bd", "--rig", rig, "list", "--status=open", "--json", "--limit=0"],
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
        [gc_bin, "--city", city, "bd", "--rig", rig, "update", str(bid),
         "--set-metadata", "gc.routed_to=", "--set-metadata", "gc.source_cleanup_pending="],
        text=True, capture_output=True, check=False, timeout=30,
    )
PY
}

NOW_EPOCH=$(date -u +%s)
mkdir -p "$STATE_DIR" 2>/dev/null || true
LAST_CLEANUP=$(cat "$CLEANUP_STAMP" 2>/dev/null || echo 0)
case "$LAST_CLEANUP" in
  ''|*[!0-9]*) LAST_CLEANUP=0 ;;
esac
if [ $((NOW_EPOCH - LAST_CLEANUP)) -lt "$CLEANUP_INTERVAL" ]; then
  exit 0
fi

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

tab=$(printf '\t')
while IFS="$tab" read -r rig_name rig_path; do
  [ -n "$rig_path" ] || continue
  case "$rig_path" in
    /*) abs_rig="$rig_path" ;;
    *)  abs_rig="$CITY/$rig_path" ;;
  esac
  cleanup_stale_source_beads "$abs_rig" "$rig_name"
  audit_worktrees "$abs_rig"
done <<EOF_RIGS
$rig_rows
EOF_RIGS

printf '%s\n' "$NOW_EPOCH" > "$CLEANUP_STAMP" 2>/dev/null || true
exit 0
