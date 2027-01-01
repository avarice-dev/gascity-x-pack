#!/usr/bin/env bash
set -euo pipefail

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-$(cd "$(dirname "$0")/../../.." && pwd)}}"
GC_BIN="${GC_BIN:-gc}"
RIG_NAME=""
JSON_MODE=0
BEAD_ID=""

usage() {
  cat <<'EOF'
Usage: gc <binding> explain <bead-id> [--rig <name>] [--json]

Inspect a workflow or step bead (formula-agnostic).
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --city)
      [ $# -ge 2 ] || { echo "explain: --city requires a directory" >&2; exit 2; }
      CITY_DIR="$2"; shift 2 ;;
    --city=*) CITY_DIR="${1#--city=}"; shift ;;
    --rig)
      [ $# -ge 2 ] || { echo "explain: --rig requires a name" >&2; exit 2; }
      RIG_NAME="$2"; shift 2 ;;
    --rig=*) RIG_NAME="${1#--rig=}"; shift ;;
    --json) JSON_MODE=1; shift ;;
    -*) echo "explain: unknown option: $1" >&2; usage >&2; exit 2 ;;
    *)
      if [ -z "$BEAD_ID" ]; then
        BEAD_ID="$1"
      else
        echo "explain: unexpected argument: $1" >&2; usage >&2; exit 2
      fi
      shift ;;
  esac
done

[ -n "$BEAD_ID" ] || { echo "explain: <bead-id> is required" >&2; usage >&2; exit 2; }

PYTHONDONTWRITEBYTECODE=1 python3 - "$CITY_DIR" "$GC_BIN" "$BEAD_ID" "$RIG_NAME" "$JSON_MODE" <<'PY'
import json
import subprocess
import sys

city_dir, gc_bin, bead_id, rig_name, json_mode = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5] == "1"

cmd = [gc_bin, "--city", city_dir, "bd"]
if rig_name:
    cmd.extend(["--rig", rig_name])
cmd.extend(["show", bead_id, "--json"])

proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
if proc.returncode != 0:
    print(f"explain: failed to load bead {bead_id}: {(proc.stderr or proc.stdout).strip()}", file=sys.stderr)
    sys.exit(1)

try:
    raw = json.loads(proc.stdout)
except json.JSONDecodeError as exc:
    print(f"explain: invalid JSON from gc bd show: {exc}", file=sys.stderr)
    sys.exit(1)

bead = raw[0] if isinstance(raw, list) and raw else raw
if not isinstance(bead, dict):
    print(f"explain: bead {bead_id} not found", file=sys.stderr)
    sys.exit(1)

meta = bead.get("metadata") if isinstance(bead.get("metadata"), dict) else {}
result = {
    "ok": True,
    "id": str(bead.get("id") or bead_id),
    "title": str(bead.get("title") or ""),
    "status": str(bead.get("status") or ""),
    "outcome": str(meta.get("gc.outcome") or ""),
    "failure_class": str(meta.get("gc.failure_class") or ""),
    "formula": str(meta.get("gc.formula_name") or ""),
    "kind": str(meta.get("gc.kind") or ""),
    "work_dir": str(meta.get("gc.work_dir") or bead.get("work_dir") or ""),
    # Fall back to gc.var.artifact_root only for pre-prepare failures before gc.context.artifact_root is written.
    "artifact_root": str(meta.get("gc.context.artifact_root") or meta.get("gc.var.artifact_root") or ""),
    "metadata": meta,
}

if json_mode:
    print(json.dumps(result, indent=2))
else:
    print(f"Bead:          {result['id']}")
    print(f"Title:         {result['title']}")
    print(f"Status:        {result['status']}")
    if result["formula"]:
        print(f"Formula:       {result['formula']}")
    if result["kind"]:
        print(f"Kind:          {result['kind']}")
    if result["outcome"]:
        print(f"Outcome:       {result['outcome']}")
    if result["failure_class"]:
        print(f"Failure class: {result['failure_class']}")
    if result["work_dir"]:
        print(f"Work dir:      {result['work_dir']}")
    if result["artifact_root"]:
        print(f"Artifact root: {result['artifact_root']}")
    if bead.get("close_reason"):
        print(f"Close reason:  {bead['close_reason']}")
PY
