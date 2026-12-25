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

from city_dolt import database, endpoint, sql_rows
from pack_binding import BindingError, resolve_bindings

city_dir = Path(sys.argv[1]).resolve()
pack_dir = Path(os.environ.get("PACK_DIR", str(city_dir))).resolve()
try:
    host, port = endpoint(city_dir)
except (OSError, ValueError, tomllib.TOMLDecodeError) as e:
    print(f"Rig hygiene check failed: cannot resolve Dolt endpoint: {e}")
    print("Verify [dolt] host/port in city.toml.")
    sys.exit(2)
fails = []
warns = []

# 1. Docker daemon probe (10s timeout) -> FAIL exit 2 if down
docker_host = ""
city_toml = city_dir / "city.toml"
if city_toml.is_file():
    try:
        ct = tomllib.loads(city_toml.read_text())
    except (OSError, tomllib.TOMLDecodeError) as e:
        fails.append(f"cannot parse city.toml: {e}")
        ct = {}
    # Look for DOCKER_HOST in session/workspace/agent_defaults/env
    def find_docker_host(obj):
        if isinstance(obj, dict):
            if "DOCKER_HOST" in obj and isinstance(obj["DOCKER_HOST"], str):
                return obj["DOCKER_HOST"]
            for v in obj.values():
                r = find_docker_host(v)
                if r:
                    return r
        elif isinstance(obj, list):
            for v in obj:
                r = find_docker_host(v)
                if r:
                    return r
        return ""
    docker_host = find_docker_host(ct)

# Ask the Docker CLI, which resolves DOCKER_HOST and the configured context
# (unix, tcp, or ssh). A city.toml DOCKER_HOST is what sessions will use.
docker_env = dict(os.environ)
if docker_host:
    docker_env["DOCKER_HOST"] = docker_host
    docker_env.pop("DOCKER_CONTEXT", None)
try:
    info = subprocess.run(
        ["docker", "info", "--format", "{{.ServerVersion}}"],
        capture_output=True, text=True, timeout=10, env=docker_env,
    )
    if info.returncode != 0 or not info.stdout.strip():
        detail = (info.stderr.strip() or f"exit {info.returncode}").splitlines()[-1]
        fails.append(f"Docker daemon unreachable (docker info): {detail}")
except FileNotFoundError:
    fails.append("Docker CLI not found on PATH")
except subprocess.TimeoutExpired:
    fails.append("Docker daemon unreachable: docker info timed out after 10s")

# 2. Collect rigs from .gc/site.toml
rigs = []
site_toml = city_dir / ".gc" / "site.toml"
if site_toml.is_file():
    site = tomllib.loads(site_toml.read_text())
    for r in site.get("rig") or site.get("rigs") or []:
        if r.get("name") and r.get("path"):
            rigs.append((r["name"], city_dir / r["path"]))

skip_dirs = {".git", "data", "node_modules", ".gc"}

for rname, rpath in rigs:
    if not rpath.is_dir():
        fails.append(f"rig {rname}: directory missing: {rpath}")
        continue
    # Broken symlinks (pruning .git, data, node_modules, .gc)
    for root, dirs, files in os.walk(rpath):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        for entry in list(dirs) + list(files):
            full = Path(root) / entry
            if full.is_symlink() and not full.exists():
                fails.append(f"rig {rname}: broken symlink {full.relative_to(rpath)}")
    # Legacy GT_ROOT in .beads/.env
    env_file = rpath / ".beads" / ".env"
    if env_file.is_file():
        for line in env_file.read_text().splitlines():
            if line.strip().startswith("GT_ROOT="):
                fails.append(f"rig {rname}: legacy GT_ROOT present in .beads/.env")
                break
    # Fail on nested <RIGS_DIR>/rigs/ or recursive .gc/worktrees/*/.gc/worktrees/
    if (rpath.parent / "rigs").is_dir() and rpath.parent.name == "rigs":
        fails.append(f"rig {rname}: nested rigs directory detected at {rpath.parent / 'rigs'}")
    gc_wt = rpath / ".gc" / "worktrees"
    if gc_wt.is_dir():
        for child in gc_wt.iterdir():
            if child.is_dir() and (child / ".gc" / "worktrees").is_dir():
                fails.append(f"rig {rname}: recursive worktree directory {child / '.gc' / 'worktrees'}")
    # Surface unmerged workflow branches (derived dynamically from pack formulas + gc/*)
    if (rpath / ".git").exists():
        wf_prefixes = {"gc/"}
        fdir = pack_dir / "formulas"
        if fdir.is_dir():
            for fp in fdir.glob("*.toml"):
                wf_prefixes.add(fp.stem.removesuffix(".formula") + "/")
        br_proc = subprocess.run(
            ["git", "-C", str(rpath), "branch", "--no-merged", "HEAD", "--format=%(refname:short)"],
            capture_output=True, text=True, timeout=10,
        )
        if br_proc.returncode == 0:
            unmerged = [
                b.strip() for b in br_proc.stdout.splitlines()
                if any(b.strip().startswith(pfx) for pfx in wf_prefixes)
            ]
            if unmerged:
                warns.append(f"rig {rname}: unmerged workflow branch(es): {', '.join(unmerged[:5])}")
    # Integrate gc_ops.py audit --summary (read-only)
    gc_ops = pack_dir / "overlay" / ".gc-scripts" / "gc_ops.py"
    if gc_ops.is_file():
        ap = subprocess.run(
            ["python3", str(gc_ops), "audit", "--summary", "--repo", str(rpath)],
            capture_output=True, text=True, timeout=20,
        )
        if ap.returncode != 0 and ap.stderr.strip():
            warns.append(f"rig {rname}: gc_ops audit warning: {ap.stderr.strip().splitlines()[0]}")

# 3. Dolt SQL checks (closed-bead worktrees -> WARN; open workflow routed_to this pack's pools -> FAIL)
def dolt_sql(db: str, query: str):
    cmd = [
        "dolt", "--host", host, "--port", port,
        "--user", "root", "--password", "", "--no-tls",
    ]
    if db:
        cmd += ["--use-db", db]
    cmd += ["sql", "-r", "json", "-q", query]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
    return res.returncode, res.stdout.strip(), res.stderr.strip()

def query_rows(label, db, query):
    try:
        rc, out, err = dolt_sql(db, query)
        if rc:
            raise ValueError(err or out or f"Dolt exited {rc}")
        return sql_rows(out)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        fails.append(f"{label}: Dolt query failed: {e}")
        return []


bindings = None
try:
    bindings = resolve_bindings(city_dir, pack_dir, os.environ.get("GC_BIN") or "gc")
except BindingError as e:
    fails.append(f"cannot resolve this pack's import binding; routing not checked: {e}")
gc_cmd = bindings.command() if bindings else "gc <binding>"

for label, root in [("city", city_dir), *((f"rig:{name}", path) for name, path in rigs)]:
    try:
        db = database(root, host, port)
    except (OSError, ValueError) as e:
        fails.append(f"{label}: {e}")
        continue

    for table in ("issues", "wisps"):
        rows = query_rows(
            f"{label} {table} workflow routing", db,
            f"""SELECT id, JSON_UNQUOTE(JSON_EXTRACT(metadata, '$."gc.routed_to"')) AS rt
            FROM {table}
            WHERE status != 'closed'
            AND JSON_UNQUOTE(JSON_EXTRACT(metadata, '$."gc.kind"')) = 'workflow'
            AND COALESCE(JSON_UNQUOTE(JSON_EXTRACT(metadata, '$."gc.routed_to"')), '') != ''"""
        )
        for row in rows:
            rt = (row.get("rt") or "").strip()
            scope = label.removeprefix("rig:") if label != "city" else None
            if bindings and bindings.owns(rt, scope):
                fails.append(f"{label}: open workflow bead {row.get('id')} has worker-pool gc.routed_to={rt}")

    wt_root = root / "worktrees"
    if label != "city" and wt_root.is_dir():
        wt_dirs = [p.name for p in wt_root.iterdir() if p.is_dir()]
        if wt_dirs:
            closed_ids = [
                row["id"] for table in ("issues", "wisps")
                for row in query_rows(f"{label} {table} closed worktrees", db,
                                      f"SELECT id FROM {table} WHERE status = 'closed'")
            ]
            for wt in wt_dirs:
                for cid in closed_ids:
                    if re.search(rf"(^|[^a-zA-Z0-9]){re.escape(cid)}([^a-zA-Z0-9]|$)", wt):
                        warns.append(f"{label}: worktree '{wt}' belongs to closed bead {cid}")
                        break

if fails:
    print(f"Rig hygiene check failed ({len(fails)} error(s)): " + "; ".join(fails[:3]))
    print(f"Verify rootless Docker (systemctl --user start docker.service), remove broken symlinks/GT_ROOT, and run '{gc_cmd} workflow-cleanup'.")
    sys.exit(2)

if warns:
    print(f"Rig hygiene warnings ({len(warns)}): " + "; ".join(warns[:3]))
    print(f"Inspect stale worktrees with '{gc_cmd} workflow-cleanup' (unmerged branches are preserved until manually merged/removed).")
    sys.exit(10)

print(f"Rig hygiene clean ({len(rigs)} rig(s), Docker reachable, no stale worktrees or bad workflow routing)")
PY

case "$rc" in
  0) exit 0 ;;
  10) exit 1 ;;
  2) exit 2 ;;
  *) printf '%s\n' "Doctor check crashed (exit $rc)." "Inspect the diagnostic output and repair the check." >&2; exit 2 ;;
esac
