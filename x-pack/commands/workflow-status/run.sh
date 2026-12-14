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
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PACK_DIR/assets" uv run --no-project python - "$CITY_DIR" "$RIG_FILTER" "$ROOT_ID" "$JSON_MODE" <<'PY' || rc=$?
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

from city_dolt import database, endpoint, sql_rows, sql_text

city_dir = Path(sys.argv[1])
gc_bin = os.environ.get("GC_BIN") or "gc"
host, port = endpoint(city_dir)
rig_filter = sys.argv[2]
root_id = sys.argv[3]
json_mode = sys.argv[4] == "1"

def dolt_sql(db: str, query: str):
    cmd = [
        "dolt", "--host", host, "--port", port,
        "--user", "root", "--password", "", "--no-tls",
        "--use-db", db, "sql", "-r", "json", "-q", query,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or res.stdout.strip())
    return sql_rows(res.stdout)

def parse_meta(val):
    if isinstance(val, dict):
        return val
    if isinstance(val, str) and val.strip():
        try:
            d = json.loads(val)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}
    return {}

# Discover scopes (hq + rigs)
scopes = [("hq", city_dir)]
seen_scopes = {"hq"}
site_toml = city_dir / ".gc" / "site.toml"
if site_toml.is_file():
    s = tomllib.loads(site_toml.read_text())
    for r in s.get("rig") or s.get("rigs") or []:
        rname = r.get("name")
        rpath_raw = r.get("path")
        if not rname or not rpath_raw or rname in seen_scopes:
            continue
        scopes.append((rname, city_dir / rpath_raw))
        seen_scopes.add(rname)
city_toml = city_dir / "city.toml"
if city_toml.is_file():
    try:
        c = tomllib.loads(city_toml.read_text())
        for r in c.get("rigs") or []:
            rname = r.get("name")
            rpath_raw = r.get("path")
            if not rname or not rpath_raw or rname in seen_scopes:
                continue
            scopes.append((rname, city_dir / rpath_raw))
            seen_scopes.add(rname)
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
        capture_output=True, text=True, timeout=15,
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

workflows = []
human_gates = []
alerts = []
found_requested = False

for sname, spath in scopes:
    try:
        db = database(spath, host, port)
        def query_both(where_sql: str, db=db):
            return [
                row for tbl in ("issues", "wisps") for row in dolt_sql(
                    db, "SELECT id, title, status, issue_type, assignee, updated_at, metadata "
                    f"FROM {tbl} WHERE {where_sql}"
                )
            ]

        # Open human mail / gates and parked interactive review approvals (issues + wisps)
        seen_gate_ids = set()
        mail_rows = query_both(
            "status != 'closed' AND ("
            "assignee = 'human' OR issue_type = 'gate' OR ("
            "status = 'blocked' AND "
            "JSON_UNQUOTE(JSON_EXTRACT(metadata, '$.\"gc.build.approval_requested_sha\"')) IS NOT NULL AND "
            "JSON_UNQUOTE(JSON_EXTRACT(metadata, '$.\"gc.build.approval_requested_sha\"')) != ''"
            "))"
        )
        for mr in mail_rows:
            mid = mr.get("id")
            if mid in seen_gate_ids:
                continue
            seen_gate_ids.add(mid)
            mmeta = parse_meta(mr.get("metadata"))
            req_sha = mmeta.get("gc.build.approval_requested_sha") or ""
            entry = {
                "scope": sname,
                "id": mid,
                "title": mr.get("title"),
                "type": "interactive-approval" if req_sha else mr.get("issue_type"),
                "assignee": mr.get("assignee") or ("human" if req_sha else ""),
                "status": mr.get("status"),
            }
            if req_sha:
                entry["report_sha"] = req_sha
            human_gates.append(entry)
            if req_sha:
                alerts.append(f"{sname}: parked interactive approval {mid} ({mr.get('title')}, sha={req_sha[:12]})")
            else:
                alerts.append(f"{sname}: open human gate/mail {mid} ({mr.get('title')})")

        if root_id:
            root_rows = query_both(f"id = {sql_text(root_id)} AND " + """JSON_UNQUOTE(JSON_EXTRACT(metadata, '$."gc.kind"')) = 'workflow'""")
        else:
            root_rows = query_both(
                "status != 'closed' "
                "AND JSON_UNQUOTE(JSON_EXTRACT(metadata, '$.\"gc.kind\"')) = 'workflow'"
            )

        ready_ids = set()
        if root_rows:
            args = ["bd"]
            if sname != "hq":
                args += ["--rig", sname]
            ready = gc_result(args + ["ready", "--limit", "0", "--include-ephemeral",
                                      "--has-metadata-key", "gc.root_bead_id"])
            if not isinstance(ready, list) or any(
                not isinstance(row, dict) or not isinstance(row.get("id"), str) for row in ready
            ):
                raise ValueError("invalid ready-work result")
            ready_ids = {row["id"] for row in ready}

        for rr in root_rows:
            found_requested = True
            rid = rr.get("id")
            rmeta = parse_meta(rr.get("metadata"))
            root_value = sql_text(rid)

            # Child steps referencing gc.root_bead_id = rid (issues + wisps)
            steps = query_both(
                f"id != {root_value} "
                f"AND JSON_UNQUOTE(JSON_EXTRACT(metadata, '$.\"gc.root_bead_id\"')) = {root_value}"
            )

            # Convoys / anchors linked via gc.input_convoy_id or dependencies
            convoy_ids = []
            for ck in ("gc.input_convoy_id", "gc.var.convoy_id", "gc.build.implementation_convoy_id"):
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
    except Exception as e:
        print(f"workflow-status: failed querying {sname}: {e}", file=sys.stderr)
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
