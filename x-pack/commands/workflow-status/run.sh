#!/usr/bin/env bash
set -euo pipefail

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-$(cd "$(dirname "$0")/../../.." && pwd)}}"
export PACK_DIR="${GC_PACK_DIR:-$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)}"
RIG_FILTER=""
ROOT_ID=""
JSON_MODE=0

usage() {
  cat <<'EOF'
Usage: gc <binding> workflow-status [root-id] [--rig <name>] [--json]

Inspect open workflows (or a specific workflow root-id regardless of status)
across hq and configured rigs: roots, convoys, source anchors, active/ready
steps, live sessions, and open human mail/gates.

Exit codes:
  0  Healthy (no stalled/orphaned workflows or unacknowledged human gates)
  1  Stalled/orphaned workflow or open human gate/mail detected
  2  Unknown root-id, invalid option, or runtime error
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --city)
      [ $# -ge 2 ] && [ -n "$2" ] || { echo "workflow-status: --city requires a non-empty directory" >&2; exit 2; }
      CITY_DIR="$2"; export GC_CITY="$CITY_DIR" GC_CITY_PATH="$CITY_DIR"; shift 2 ;;
    --city=*)
      CITY_DIR="${1#--city=}"
      [ -n "$CITY_DIR" ] || { echo "workflow-status: --city requires a non-empty directory" >&2; exit 2; }
      export GC_CITY="$CITY_DIR" GC_CITY_PATH="$CITY_DIR"; shift ;;
    --json) JSON_MODE=1; shift ;;
    --rig)
      [ $# -ge 2 ] || { echo "workflow-status: --rig requires a name" >&2; exit 2; }
      RIG_FILTER="$2"; shift 2 ;;
    --rig=*) RIG_FILTER="${1#--rig=}"; shift ;;
    -*) echo "workflow-status: unknown option: $1" >&2; usage >&2; exit 2 ;;
    *)
      if [ -n "$ROOT_ID" ]; then
        echo "workflow-status: unexpected extra argument: $1" >&2; exit 2
      fi
      ROOT_ID="$1"; shift ;;
  esac
done

rc=0
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PACK_DIR/assets" python3 - "$CITY_DIR" "$RIG_FILTER" "$ROOT_ID" "$JSON_MODE" <<'PY' || rc=$?
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

from city_dolt import database, endpoint, sql_text
from cleanup_stores import city_scopes, dolt_sql, graph_sqlite_path, load_graph_beads, parse_meta

city_dir = Path(sys.argv[1]).resolve()
gc_bin = os.environ.get("GC_BIN") or "gc"
host, port = endpoint(city_dir)
rig_filter = sys.argv[2]
root_id = sys.argv[3]
json_mode = sys.argv[4] == "1"

# Discover active scopes (hq + non-suspended rigs)
scopes = city_scopes(city_dir)

rig_prefixes = {}
city_toml = city_dir / "city.toml"
if city_toml.is_file():
    try:
        c = tomllib.loads(city_toml.read_text(encoding="utf-8"))
        for r in c.get("rigs") or []:
            if r.get("name") and r.get("prefix"):
                rig_prefixes[r["name"]] = r["prefix"]
    except (OSError, tomllib.TOMLDecodeError):
        pass

if rig_filter:
    scopes = [sc for sc in scopes if sc[0] == rig_filter]
    if not scopes:
        print(f"workflow-status: unknown rig '{rig_filter}'", file=sys.stderr)
        sys.exit(2)

def gc_result(args):
    result = subprocess.run(
        [gc_bin, *args, "--city", str(city_dir), "--json"],
        capture_output=True, text=True, timeout=30,
    )
    if result.returncode:
        raise ValueError(f"gc {' '.join(args)}: {result.stderr.strip() or result.stdout.strip()}")
    return json.loads(result.stdout)


try:
    census = gc_result(["session", "list"])
    if (not isinstance(census, dict) or census.get("schema_version") != "1"
            or census.get("ok") is not True or census.get("filters") != {}
            or not isinstance(census.get("sessions"), list)):
        raise ValueError("invalid session census")
    records = census["sessions"]
    if any(not isinstance(r, dict) or type(r.get("closed")) is not bool
           or not isinstance(r.get("id"), str) or not r["id"] for r in records):
        raise ValueError("invalid session record")
    if (len({r["id"] for r in records}) != len(records)
            or census.get("summary", {}).get("total") != len(records)):
        raise ValueError("incomplete session census")
    live_sessions = [r for r in records if not r["closed"]]
    active_session_ids = {
        r[k] for r in live_sessions
        for k in ("id", "session_name", "name", "alias", "template", "agent_name", "session_key")
        if isinstance(r.get(k), str) and r[k]
    }
except (OSError, subprocess.SubprocessError, ValueError, AttributeError) as e:
    print(f"workflow-status: failed reading sessions: {e}", file=sys.stderr)
    sys.exit(2)

has_graph_store = graph_sqlite_path(city_dir) is not None
graph_beads = []
if has_graph_store:
    try:
        graph_beads = load_graph_beads(city_dir)
    except Exception as e:
        print(f"workflow-status: failed reading graph store: {e}", file=sys.stderr)
        sys.exit(2)

def _graph_matches_rig(bead, target_rig):
    if not target_rig:
        return True
    meta = bead["metadata"]
    vrig = str(meta.get("gc.var.rig_name") or "").strip()
    if vrig:
        return vrig == target_rig
    ert = str(meta.get("gc.execution_routed_to") or "").strip()
    if "/" in ert:
        return ert.split("/", 1)[0] == target_rig
    pfx = rig_prefixes.get(target_rig)
    if pfx and bead["id"].startswith(f"{pfx}-"):
        return True
    return target_rig == "hq"

workflows = []
human_gates = []
alerts = []
seen_gate_ids = set()
seen_root_ids = set()
found_requested = False

# Split-city human mail lives in the messaging infra store, not Dolt work tables.
try:
    mail_data = gc_result(["mail", "inbox", "human"])
    messages = mail_data.get("messages") if isinstance(mail_data, dict) else None
    if not isinstance(messages, list):
        raise ValueError("invalid mail inbox result")
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        mid = msg.get("id")
        if not mid or mid in seen_gate_ids:
            continue
        seen_gate_ids.add(mid)
        human_gates.append({
            "scope": "hq",
            "id": mid,
            "title": msg.get("subject") or msg.get("title") or "",
            "type": "message",
            "assignee": "human",
            "status": "open",
        })
        alerts.append(f"hq: open human mail {mid} ({msg.get('subject') or msg.get('title') or ''})")
except (OSError, subprocess.SubprocessError, ValueError) as e:
    print(f"workflow-status: failed reading human mail inbox: {e}", file=sys.stderr)
    sys.exit(2)

ready_ids_cache = None
def _get_ready_ids():
    global ready_ids_cache
    if ready_ids_cache is not None:
        return ready_ids_cache
    ready = gc_result(["ready", "--limit", "0", "--metadata-field", "gc.root_bead_id"])
    if not isinstance(ready, list) or any(
        not isinstance(row, dict) or not isinstance(row.get("id"), str) for row in ready
    ):
        raise ValueError("invalid ready-work result")
    ready_ids_cache = {row["id"] for row in ready}
    return ready_ids_cache

def _process_root(sname, rr, dolt_query_both=None):
    global found_requested
    rid = rr.get("id")
    if not rid or rid in seen_root_ids:
        return
    seen_root_ids.add(rid)
    found_requested = True
    rmeta = parse_meta(rr.get("metadata"))
    step_by_id = {}
    if dolt_query_both is not None:
        root_value = sql_text(rid)
        for st in dolt_query_both(
            f"id != {root_value} "
            f"AND JSON_UNQUOTE(JSON_EXTRACT(metadata, '$.\"gc.root_bead_id\"')) = {root_value}"
        ):
            step_by_id[st["id"]] = st
    for gb in graph_beads:
        if gb["id"] != rid and gb["metadata"].get("gc.root_bead_id") == rid:
            step_by_id[gb["id"]] = gb
    steps = list(step_by_id.values())
    ready_ids = _get_ready_ids()

    convoy_ids = []
    for ck in ("gc.input_convoy_id", "gc.var.convoy_id", "gc.mint.convoy_id"):
        cv = rmeta.get(ck)
        if isinstance(cv, str) and cv and cv not in convoy_ids:
            convoy_ids.append(cv)

    active_steps = []
    ready_steps = []
    waiting_steps = []
    open_steps = 0
    stalled = False

    for st in steps:
        st_status = st.get("status") or ""
        if st_status == "closed":
            continue
        open_steps += 1
        smeta = parse_meta(st.get("metadata"))
        item = {
            "id": st.get("id"),
            "title": st.get("title"),
            "status": st_status,
            "assignee": st.get("assignee") or "",
            "run_target": smeta.get("gc.run_target") or smeta.get("gc.routed_to") or "",
        }
        if st_status == "in_progress":
            active_steps.append(item)
            if item["assignee"] not in active_session_ids:
                stalled = True
                alerts.append(f"{sname}:{rid}: step {item['id']} in_progress with no live session ({item['assignee']})")
        elif st_status == "open" and item["id"] in ready_ids:
            ready_steps.append(item)
        else:
            waiting_steps.append(item)

    if rr.get("status") != "closed" and open_steps == 0:
        stalled = True
        alerts.append(f"{sname}:{rid}: open workflow root has 0 open child steps (orphaned/stalled)")

    workflows.append({
        "scope": sname,
        "id": rid,
        "title": rr.get("title"),
        "status": rr.get("status"),
        "convoys": convoy_ids,
        "active_steps": active_steps,
        "ready_steps": ready_steps,
        "waiting_steps": waiting_steps,
        "stalled": stalled,
    })

for sname, spath in scopes:
    try:
        db = database(spath, host, port)
        def query_both(where_sql: str, db=db, spath=spath):
            return [
                row for tbl in ("issues", "wisps") for row in dolt_sql(
                    host, port, db,
                    "SELECT id, title, status, issue_type, assignee, updated_at, metadata "
                    f"FROM {tbl} WHERE {where_sql}",
                    root=spath, city=city_dir,
                )
            ]

        # Open human gates / human-assigned beads (issues + wisps)
        mail_rows = query_both(
            "status != 'closed' AND (assignee = 'human' OR issue_type = 'gate')"
        )
        for mr in mail_rows:
            mid = mr.get("id")
            if mid in seen_gate_ids:
                continue
            seen_gate_ids.add(mid)
            human_gates.append({
                "scope": sname,
                "id": mid,
                "title": mr.get("title"),
                "type": mr.get("issue_type"),
                "assignee": mr.get("assignee") or "",
                "status": mr.get("status"),
            })
            alerts.append(f"{sname}: open human gate/mail {mid} ({mr.get('title')})")

        if root_id:
            root_rows = query_both(f"id = {sql_text(root_id)} AND " + """JSON_UNQUOTE(JSON_EXTRACT(metadata, '$."gc.kind"')) = 'workflow'""")
        else:
            root_rows = query_both(
                "status != 'closed' "
                "AND JSON_UNQUOTE(JSON_EXTRACT(metadata, '$.\"gc.kind\"')) = 'workflow'"
            )

        for rr in root_rows:
            _process_root(sname, rr, query_both)
    except Exception as e:
        print(f"workflow-status: failed querying {sname}: {e}", file=sys.stderr)
        sys.exit(2)

# Split-city graph store: gates, workflow roots, and steps.
if has_graph_store:
    try:
        for gb in graph_beads:
            if gb["status"] != "closed" and (gb["assignee"] == "human" or gb["issue_type"] == "gate"):
                if not _graph_matches_rig(gb, rig_filter):
                    continue
                mid = gb["id"]
                if mid not in seen_gate_ids:
                    seen_gate_ids.add(mid)
                    scope_label = str(gb["metadata"].get("gc.var.rig_name") or rig_filter or "hq")
                    human_gates.append({
                        "scope": scope_label,
                        "id": mid,
                        "title": gb["title"],
                        "type": gb["issue_type"],
                        "assignee": gb["assignee"],
                        "status": gb["status"],
                    })
                    alerts.append(f"{scope_label}: open human gate/mail {mid} ({gb['title']})")
        for gb in graph_beads:
            if gb["metadata"].get("gc.kind") != "workflow":
                continue
            if root_id:
                if gb["id"] != root_id:
                    continue
            elif gb["status"] == "closed":
                continue
            if not _graph_matches_rig(gb, rig_filter):
                continue
            scope_label = str(gb["metadata"].get("gc.var.rig_name") or rig_filter or "hq")
            _process_root(scope_label, gb)
    except Exception as e:
        print(f"workflow-status: failed inspecting graph store: {e}", file=sys.stderr)
        sys.exit(2)

if root_id and not found_requested:
    print(f"workflow-status: workflow root '{root_id}' not found", file=sys.stderr)
    sys.exit(2)

out_obj = {
    "ok": len(alerts) == 0,
    "workflows": workflows,
    "live_session_count": len(live_sessions),
    "human_gates": human_gates,
    "alerts": alerts,
}

if json_mode:
    print(json.dumps(out_obj, indent=2))
else:
    print(f"Workflows: {len(workflows)} | Live sessions: {len(live_sessions)} | Open human mail/gates: {len(human_gates)}")
    for wf in workflows:
        flag = " [STALLED]" if wf["stalled"] else ""
        print(f"  - [{wf['scope']}] {wf['id']} ({wf['status']}){flag}: {wf['title']}")
        if wf["convoys"]:
            print(f"      convoys: {', '.join(wf['convoys'])}")
        for st in wf["active_steps"]:
            print(f"      active:  {st['id']} ({st['assignee'] or st['run_target']}): {st['title']}")
        if wf["ready_steps"]:
            print(f"      ready:   {len(wf['ready_steps'])} step(s)")
        for st in wf["waiting_steps"]:
            print(f"      waiting: {st['id']} ({st['status']}): {st['title']}")
    for g in human_gates:
        print(f"  ! [{g['scope']}] {g['id']} ({g['type']}/{g['status']} -> {g['assignee']}): {g['title']}")

sys.exit(10 if alerts else 0)
PY

case "$rc" in
  0) exit 0 ;;
  10) exit 1 ;;
  *) exit 2 ;;
esac
