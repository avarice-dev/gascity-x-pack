#!/usr/bin/env bash
set -euo pipefail

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-$(cd "$(dirname "$0")/../../.." && pwd)}}"
export PACK_DIR="${GC_PACK_DIR:-$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)}"

rc=0
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PACK_DIR/assets" python3 - "$CITY_DIR" <<'PY' || rc=$?
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

from city_dolt import database, endpoint

city_dir = Path(sys.argv[1]).resolve()
try:
    host, port = endpoint(city_dir)
except (OSError, ValueError, tomllib.TOMLDecodeError) as e:
    print(f"External Dolt check failed: cannot resolve Dolt endpoint: {e}")
    print("Verify [dolt] host/port in city.toml.")
    sys.exit(2)

fails = []
MIN_DOLT_VERSION = (2, 6, 0)
dolt_password = (
    os.environ["DOLT_PASSWORD"]
    if "DOLT_PASSWORD" in os.environ
    else os.environ.get("BEADS_DOLT_PASSWORD", "")
)

# 0. Verify Dolt CLI version >= 2.6.0
try:
    ver_res = subprocess.run(["dolt", "version"], capture_output=True, text=True, timeout=5)
    ver_out = (ver_res.stdout or ver_res.stderr or "").strip()
    m = re.search(r"\bdolt version\s+v?(\d+)\.(\d+)\.(\d+)", ver_out)
    if ver_res.returncode != 0 or not m:
        fails.append(f"cannot determine Dolt version (need >=2.6.0): {ver_out or f'exit {ver_res.returncode}'}")
    else:
        parsed_ver = tuple(int(g) for g in m.groups())
        if parsed_ver < MIN_DOLT_VERSION:
            fails.append(
                f"Dolt version {parsed_ver[0]}.{parsed_ver[1]}.{parsed_ver[2]} is below required >=2.6.0"
            )
except (OSError, subprocess.SubprocessError) as e:
    fails.append(f"Dolt CLI version check failed (need >=2.6.0): {e}")

def dolt_sql(query: str):
    cmd = [
        "dolt", "--host", host, "--port", port,
        "--user", "root", "--password", dolt_password, "--no-tls",
        "sql", "-r", "csv", "-q", query,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
    return res.returncode, res.stdout.strip(), res.stderr.strip()

# 1. SQL reachability & databases
dbs = None
try:
    rc, out, err = dolt_sql("SELECT 1")
    if rc != 0:
        fails.append(f"Dolt SQL unreachable at {host}:{port}: {err or out}")
    else:
        rc2, out2, err2 = dolt_sql("SHOW DATABASES")
        if rc2 != 0:
            fails.append(f"SHOW DATABASES failed: {err2 or out2}")
        else:
            dbs = set()
            for line in out2.splitlines()[1:]:
                name = line.strip().strip('"')
                if name:
                    dbs.add(name)
except Exception as e:
    fails.append(f"Dolt SQL probe failed: {e}")

# Collect rigs from .gc/site.toml
rigs = []
site_toml = city_dir / ".gc" / "site.toml"
if site_toml.is_file():
    try:
        site = tomllib.loads(site_toml.read_text())
        for r in site.get("rig") or site.get("rigs") or []:
            if r.get("name") and r.get("path"):
                rigs.append((r["name"], city_dir / r["path"]))
    except (OSError, tomllib.TOMLDecodeError) as e:
        fails.append(f"cannot parse .gc/site.toml: {e}")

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

def check_endpoint(label: str, root: Path, expected_origin: str, default_db: str):
    cfg_path = root / ".beads" / "config.yaml"
    try:
        db_name = database(root, host, port)
    except (OSError, ValueError) as e:
        fails.append(f"{label}: {e}")
        db_name = default_db
    if dbs is not None and db_name not in dbs:
        fails.append(f"{label}: database {db_name!r} missing from Dolt SHOW DATABASES")
    if not cfg_path.is_file():
        fails.append(f"{label}: missing .beads/config.yaml")
    else:
        kv = parse_yaml_kv(cfg_path)
        origin = kv.get("gc.endpoint_origin", "")
        status = kv.get("gc.endpoint_status", "")
        if origin != expected_origin:
            fails.append(f"{label}: gc.endpoint_origin={origin!r} (expected {expected_origin!r})")
        if status != "verified":
            fails.append(f"{label}: gc.endpoint_status={status!r} (expected 'verified')")

    # Stale embedded Dolt data (ignore empty placeholder .beads/dolt/ created by bd/gc)
    stale_dolt = root / ".beads" / "dolt"
    if stale_dolt.is_symlink() or (stale_dolt.is_file()) or (stale_dolt.is_dir() and any(stale_dolt.iterdir())):
        fails.append(f"{label}: stale embedded Dolt data exists: {stale_dolt}")
    for p in (root / ".beads").glob("dolt-backup*.json") if (root / ".beads").is_dir() else []:
        fails.append(f"{label}: stale backup state exists: {p}")

check_endpoint("city", city_dir, "city_canonical", "hq")
for stale in (
    city_dir / ".dolt",
    city_dir / ".gc" / "runtime" / "packs" / "dolt" / "dolt-provider-state.json",
):
    if stale.exists() or stale.is_symlink():
        fails.append(f"city: stale path exists: {stale}")

for rname, rpath in rigs:
    check_endpoint(f"rig:{rname}", rpath, "inherited_city", rname)

if fails:
    print(f"External Dolt check failed ({len(fails)} issue(s)): " + "; ".join(fails[:3]))
    print("Run 'gc <binding> dolt-status' and verify gascity-dolt.service, .beads/metadata.json, and .beads/config.yaml.")
    sys.exit(2)

print(f"External Dolt healthy at {host}:{port} (DBs: {', '.join(sorted(d for d in dbs if d not in ('information_schema','mysql')))}; {len(rigs)} rig(s) aligned)")
PY

case "$rc" in
  0) exit 0 ;;
  10) exit 1 ;;
  2) exit 2 ;;
  *) printf '%s\n' "Doctor check crashed (exit $rc)." "Inspect the diagnostic output and repair the check." >&2; exit 2 ;;
esac
