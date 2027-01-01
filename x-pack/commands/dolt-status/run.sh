#!/usr/bin/env bash
set -euo pipefail

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-$(cd "$(dirname "$0")/../../.." && pwd)}}"
export PACK_DIR="${GC_PACK_DIR:-$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)}"
DATA_DIR="${GC_DOLT_DATA_DIR:-${XDG_DATA_HOME:-${HOME}/.local/share}/gascity-dolt}"

JSON_MODE=0
DO_GC=0
FORCE_GC=0
BACKUP_REQUESTED=0
BACKUP_DIR=""

usage() {
  cat <<'EOF'
Usage: gc <binding> dolt-status [--json] [--backup <dir>] [--gc [--force]]

Inspect external Dolt SQL server health, databases, row counts,
disk usage, and city/rig endpoint parity.

Options:
  --json           Emit structured JSON output
  --backup <dir>   Run online SQL dolt_backup('sync-url', ...) per DB (must succeed before --gc)
  --gc             Run CALL dolt_gc() per DB (refuses if gc supervisor is running unless --force)
  --force          Allow --gc even while gc supervisor is running
  -h, --help       Show this help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --city)
      [ $# -ge 2 ] || { echo "dolt-status: --city requires a directory" >&2; exit 2; }
      CITY_DIR="$2"; export GC_CITY="$CITY_DIR" GC_CITY_PATH="$CITY_DIR"; shift 2 ;;
    --city=*) CITY_DIR="${1#--city=}"; export GC_CITY="$CITY_DIR" GC_CITY_PATH="$CITY_DIR"; shift ;;
    --json) JSON_MODE=1; shift ;;
    --gc) DO_GC=1; shift ;;
    --force) FORCE_GC=1; shift ;;
    --backup)
      [ $# -ge 2 ] || { echo "dolt-status: --backup requires a directory" >&2; exit 2; }
      BACKUP_REQUESTED=1; BACKUP_DIR="$2"; shift 2 ;;
    --backup=*) BACKUP_REQUESTED=1; BACKUP_DIR="${1#--backup=}"; shift ;;
    *) echo "dolt-status: unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ "$BACKUP_REQUESTED" -eq 1 ] && [ -z "$BACKUP_DIR" ]; then
  echo "dolt-status: --backup requires a directory" >&2
  exit 2
fi

if [ "$FORCE_GC" -eq 1 ] && [ "$DO_GC" -eq 0 ]; then
  echo "dolt-status: --force requires --gc" >&2
  exit 2
fi

rc=0
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PACK_DIR/assets" python3 - "$CITY_DIR" "$DATA_DIR" "$JSON_MODE" "$DO_GC" "$FORCE_GC" "$BACKUP_DIR" <<'PY' || rc=$?
import json
import os
import subprocess
import sys
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path

from city_dolt import database, dolt_sql_command, endpoint, sql_rows
from cleanup_stores import graph_sqlite_path

city_dir = Path(sys.argv[1])
host, port = endpoint(city_dir)
is_split = graph_sqlite_path(city_dir) is not None
data_dir = Path(sys.argv[2])
json_mode = sys.argv[3] == "1"
do_gc = sys.argv[4] == "1"
force_gc = sys.argv[5] == "1"
backup_dir_raw = sys.argv[6]

report = {
    "service_active": "unknown",
    "sql_ok": False,
    "latency_ms": None,
    "storage_mode": "split" if is_split else "single",
    "counts_scope": "work-store (Dolt)",
    "data_dir": str(data_dir),
    "disk_usage": None,
    "databases": {},
    "endpoints": {},
    "backup": None,
    "gc": None,
    "issues": [],
}

def dolt_sql(db: str, query: str, timeout: int = 30):
    cmd, env = dolt_sql_command(host, port, query, db=db or None, fmt="json", city=city_dir)
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    return res.returncode, res.stdout.strip(), res.stderr.strip()

# 1. systemd unit check
try:
    r = subprocess.run(["systemctl", "is-active", "gascity-dolt.service"], capture_output=True, text=True, timeout=5)
    report["service_active"] = (r.stdout.strip() or r.stderr.strip() or "unknown")
    if r.returncode != 0:
        report["issues"].append(f"gascity-dolt.service state: {report['service_active']}")
except Exception as e:
    report["service_active"] = f"probe_error:{e}"
    report["issues"].append(f"gascity-dolt.service probe failed: {e}")

# 2. SQL latency + SHOW DATABASES
t0 = time.monotonic()
try:
    rc, out, err = dolt_sql("", "SELECT 1", timeout=5)
    report["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
    if rc == 0:
        report["sql_ok"] = True
    else:
        report["issues"].append(f"SQL SELECT 1 failed: {err or out}")
except Exception as e:
    report["issues"].append(f"SQL probe error: {e}")

dbs = set()
db_list_error = None
if report["sql_ok"]:
    try:
        rc, out, err = dolt_sql("", "SHOW DATABASES", timeout=10)
        if rc:
            raise ValueError(err or out or f"Dolt exited {rc}")
        for row in sql_rows(out):
            name = row.get("Database")
            if not isinstance(name, str) or not name:
                raise ValueError("invalid database name in SHOW DATABASES result")
            if name not in ("information_schema", "mysql"):
                dbs.add(name)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        db_list_error = f"SHOW DATABASES failed: {e}"
        report["issues"].append(db_list_error)

# 4. Disk usage — verify candidate data_dir is an absolute path holding actual Dolt DB repos
# (gc exports GC_DOLT_DATA_DIR pointing at an empty runtime placeholder for external Dolt).
def _has_db_dirs(candidate: Path) -> bool:
    if not candidate.is_absolute() or not candidate.is_dir():
        return False
    if dbs:
        return any((candidate / name / ".dolt").is_dir() for name in dbs)
    return (candidate / "config.yaml").is_file() or (candidate / ".dolt").is_dir()

candidates = [data_dir]
if report["sql_ok"]:
    try:
        rc, out, _ = dolt_sql("", "SELECT @@datadir AS datadir", timeout=5)
        if rc == 0:
            rows = sql_rows(out)
            sql_dd = rows[0].get("datadir") if rows and isinstance(rows[0], dict) else ""
            if isinstance(sql_dd, str) and sql_dd.strip():
                sql_path = Path(sql_dd.strip())
                if sql_path.is_absolute():
                    candidates.append(sql_path)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
xdg_fallback = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / "gascity-dolt"
if xdg_fallback not in candidates:
    candidates.append(xdg_fallback)

resolved_data_dir = next((c for c in candidates if _has_db_dirs(c)), None)
if resolved_data_dir is not None:
    report["data_dir"] = str(resolved_data_dir)
    du = subprocess.run(["du", "-sh", str(resolved_data_dir)], capture_output=True, text=True)
    if du.returncode == 0 and du.stdout.strip():
        report["disk_usage"] = du.stdout.strip().split()[0]
else:
    report["data_dir"] = None
    report["disk_usage"] = None

# 5. Endpoint parity (city + rigs)
def parse_yaml_kv(path: Path) -> dict:
    vals = {}
    if not path.is_file():
        return vals
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        k, v = line.split(":", 1)
        vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals

targets = [("city", city_dir, "city_canonical")]
site_toml = city_dir / ".gc" / "site.toml"
if site_toml.is_file():
    site = tomllib.loads(site_toml.read_text())
    for r in site.get("rig") or site.get("rigs") or []:
        if r.get("name") and r.get("path"):
            targets.append((f"rig:{r['name']}", city_dir / r["path"], "inherited_city"))

def clean_str(val, label, field):
    if val is None or isinstance(val, str):
        return val
    report["issues"].append(f"{label}: invalid {field} type ({type(val).__name__})")
    return None


def clean_port(val, label):
    if val is None or (isinstance(val, (int, str)) and not isinstance(val, bool)):
        return val
    report["issues"].append(f"{label}: invalid port type ({type(val).__name__})")
    return None


expected_dbs = set()
endpoint_error = False
for label, root, expected_origin in targets:
    meta = {}
    mpath = root / ".beads" / "metadata.json"
    if mpath.is_file():
        try:
            meta = json.loads(mpath.read_text())
        except (OSError, ValueError):
            pass
    if not isinstance(meta, dict):
        meta = {}
    kv = parse_yaml_kv(root / ".beads" / "config.yaml")
    ep = {
        "dolt_mode": clean_str(meta.get("dolt_mode"), label, "dolt_mode"),
        "host": clean_str(meta.get("dolt_server_host"), label, "host"),
        "port": clean_port(meta.get("dolt_server_port"), label),
        "database": clean_str(meta.get("dolt_database"), label, "database"),
        "endpoint_origin": clean_str(kv.get("gc.endpoint_origin"), label, "endpoint_origin"),
        "endpoint_status": clean_str(kv.get("gc.endpoint_status"), label, "endpoint_status"),
        "ok": True,
    }
    try:
        expected_dbs.add(database(root, host, port))
    except (OSError, ValueError) as e:
        endpoint_error = True
        ep["ok"] = False
        report["issues"].append(f"{label}: {e}")
    if (
        ep["dolt_mode"] != "server"
        or str(ep["host"]) != host
        or str(ep["port"]) != port
        or ep["endpoint_origin"] != expected_origin
        or ep["endpoint_status"] != "verified"
    ):
        ep["ok"] = False
        endpoint_error = True
        report["issues"].append(f"{label}: endpoint parity mismatch")
    report["endpoints"][label] = ep

if report["sql_ok"] and db_list_error is None:
    missing = expected_dbs - dbs
    if missing:
        db_list_error = "Missing expected Dolt databases: " + ", ".join(sorted(missing))
        report["issues"].append(db_list_error)

# A failed count is null, while an empty successful count is {}.
count_error = False
for db in sorted(dbs):
    db_info = {}
    for table in ("issues", "wisps"):
        try:
            rc, out, err = dolt_sql(db, f"SELECT status, COUNT(*) AS cnt FROM {table} GROUP BY status", timeout=10)
            if rc:
                raise ValueError(err or out or f"Dolt exited {rc}")
            counts = {}
            for row in sql_rows(out):
                status, count = row.get("status"), row.get("cnt")
                if isinstance(count, str) and count.isdecimal():
                    count = int(count)
                if not isinstance(status, str) or not status or type(count) is not int or count < 0 or status in counts:
                    raise ValueError("invalid status count in SQL output")
                counts[status] = count
            db_info[table] = counts
        except (OSError, subprocess.SubprocessError, ValueError) as e:
            db_info[table] = None
            count_error = True
            report["issues"].append(f"{db}.{table}: count failed: {e}")
    report["databases"][db] = db_info

mutation_error = (
    db_list_error
    or ("endpoint parity check failed" if endpoint_error else None)
    or ("table count check failed" if count_error else None)
)

exit_code = 0
if not report["sql_ok"] or db_list_error:
    exit_code = 2
elif report["issues"]:
    exit_code = 1

# 6. Optional --backup (executes BEFORE --gc)
if backup_dir_raw:
    if not report["sql_ok"]:
        report["backup"] = {"ok": False, "error": "Dolt SQL unreachable"}
        exit_code = 2
    elif mutation_error:
        report["backup"] = {"ok": False, "error": mutation_error}
        exit_code = 2
    else:
        abs_dir = Path(os.path.realpath(os.path.abspath(backup_dir_raw)))
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        dest_root = abs_dir / ts
        try:
            dest_root.mkdir(parents=True, exist_ok=True)
            # Test writability for the Dolt service user
            probe = dest_root / ".write-probe"
            probe.write_text("ok")
            probe.unlink()
        except Exception as e:
            report["backup"] = {"ok": False, "path": str(dest_root), "error": f"unwritable backup dir: {e}"}
            exit_code = 2
        else:
            b_results = {}
            b_ok = True
            for db in sorted(dbs):
                target_url = (dest_root / db).as_uri()
                try:
                    rc, out, err = dolt_sql(db, f"CALL dolt_backup('sync-url', '{target_url}')", timeout=300)
                except (OSError, subprocess.TimeoutExpired) as e:
                    rc, out, err = 1, "", str(e)
                if rc == 0:
                    b_results[db] = {"ok": True, "url": target_url}
                else:
                    b_results[db] = {"ok": False, "url": target_url, "error": err or out}
                    b_ok = False
                    exit_code = 2
            report["backup"] = {"ok": b_ok, "path": str(dest_root), "databases": b_results}

# 7. Optional --gc
if do_gc:
    if report["backup"] is not None and not report["backup"]["ok"]:
        report["gc"] = {"ok": False, "skipped": True, "reason": "requested backup failed"}
    elif not report["sql_ok"]:
        report["gc"] = {"ok": False, "error": "Dolt SQL unreachable"}
        exit_code = max(exit_code, 2)
    elif mutation_error:
        report["gc"] = {"ok": False, "skipped": True, "reason": mutation_error}
        exit_code = 2
    else:
        gc_bin = os.environ.get("GC_BIN") or "gc"
        sup_stopped = False
        sup_reason = "gc status unavailable; refusing --gc without --force"
        try:
            st = subprocess.run(
                [gc_bin, "status", "--city", str(city_dir), "--json"],
                capture_output=True, text=True, timeout=30,
            )
            if st.returncode == 0 and st.stdout.strip():
                payload = json.loads(st.stdout)
                if not isinstance(payload, dict) or payload.get("ok") is not True:
                    sup_reason = "gc status returned ok!=true; refusing --gc without --force"
                else:
                    reported_city = payload.get("city_path") or (payload.get("workspace") or {}).get("path")
                    if not isinstance(reported_city, str) or not reported_city.strip():
                        sup_reason = "gc status missing city_path identity; refusing --gc without --force"
                    elif Path(reported_city).resolve() != city_dir.resolve():
                        sup_reason = f"gc status city mismatch ({reported_city}); refusing --gc without --force"
                    elif payload.get("running") is False:
                        sup_stopped = True
                    elif payload.get("running") is True:
                        sup_reason = "gc supervisor is running; stop Gas City before --gc or pass --force"
                    else:
                        sup_reason = "gc status missing explicit boolean running field; refusing --gc without --force"
        except (OSError, subprocess.SubprocessError, ValueError) as e:
            sup_reason = f"gc status probe failed ({e}); refusing --gc without --force"
        if not sup_stopped and not force_gc:
            msg = sup_reason
            report["gc"] = {"ok": False, "skipped": True, "reason": msg}
            report["issues"].append(msg)
            exit_code = max(exit_code, 1)
        else:
            gc_results = {}
            gc_ok = True
            for db in sorted(dbs):
                try:
                    rc, out, err = dolt_sql(db, "CALL dolt_gc()", timeout=300)
                except (OSError, subprocess.SubprocessError) as e:
                    rc, out, err = 1, "", str(e)
                if rc == 0:
                    gc_results[db] = {"ok": True}
                else:
                    gc_results[db] = {"ok": False, "error": err or out}
                    gc_ok = False
                    exit_code = max(exit_code, 2)
            report["gc"] = {"ok": gc_ok, "databases": gc_results}

if json_mode:
    print(json.dumps(report, indent=2))
else:
    print(f"Service:  gascity-dolt.service ({report['service_active']})")
    print(f"SQL:      {host}:{port} ({'ok' if report['sql_ok'] else 'FAILED'}, {report['latency_ms']}ms)")
    print(f"Disk:     {report['disk_usage'] or 'unknown'} ({report['data_dir'] if report['disk_usage'] else 'no local DB directory'})")
    if is_split:
        print("Databases (work-store Dolt counts only; graph/sessions/messaging/orders/nudges live in .gc/store):")
    else:
        print("Databases (work-store Dolt counts):")
    for db, info in report["databases"].items():
        iss = ", ".join(f"{k}={v}" for k, v in sorted((info["issues"] or {}).items())) or ("unavailable" if info["issues"] is None else "none")
        wsp = ", ".join(f"{k}={v}" for k, v in sorted((info["wisps"] or {}).items())) or ("unavailable" if info["wisps"] is None else "none")
        print(f"  - {db}: issues[{iss}] wisps[{wsp}]")
    print("Endpoints:")
    for lbl, ep in report["endpoints"].items():
        st = "OK" if ep["ok"] else "DRIFT"
        print(f"  - {lbl}: {st} (db={ep['database']} {ep['host']}:{ep['port']} origin={ep['endpoint_origin']} status={ep['endpoint_status']})")
    if report["backup"] is not None:
        print(f"Backup:   {'OK' if report['backup'].get('ok') else 'FAILED'} -> {report['backup'].get('path', '')}")
    if report["gc"] is not None:
        if report["gc"].get("skipped"):
            print(f"GC:       SKIPPED ({report['gc'].get('reason')})")
        else:
            print(f"GC:       {'OK' if report['gc'].get('ok') else 'FAILED'}")
    if report["issues"]:
        print("Issues:")
        for i in report["issues"]:
            print(f"  ! {i}")

sys.exit(10 if exit_code == 1 else exit_code)
PY

case "$rc" in
  0) exit 0 ;;
  10) exit 1 ;;
  *) exit 2 ;;
esac
