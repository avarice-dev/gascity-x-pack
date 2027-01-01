#!/usr/bin/env bash
set -euo pipefail

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-$(cd "$(dirname "$0")/../../.." && pwd)}}"
export PACK_DIR="${GC_PACK_DIR:-$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)}"

rc=0
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PACK_DIR/assets" python3 - "$CITY_DIR" <<'PY' || rc=$?
import os
import re
import sqlite3
import subprocess
import sys
import tomllib
from pathlib import Path

from city_dolt import database, dolt_sql_command, endpoint, sql_rows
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
ct = {}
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

# 2. Collect rigs from .gc/site.toml and reject reserved split-city prefixes.
RESERVED_PREFIXES = {"gcg", "gcm", "gcs", "gco", "gcn", "gcnq"}

def route_prefix(name: str) -> str:
    name = name.removesuffix("-py").removesuffix("-go")
    parts = [part for part in re.split("[-_]", name) if part]
    if len(parts) == 1:
        word = parts[0]
        cuts = [i for i in range(1, len(word)) if word[i].isupper() and not word[i - 1].isupper()]
        bounds = [0, *cuts, len(word)]
        parts = [word[a:b] for a, b in zip(bounds, bounds[1:], strict=False)]
    return ("".join(p[0] for p in parts) if len(parts) > 1 else name if len(name) <= 3 else name[:2]).lower()

rigs = []
site_toml = city_dir / ".gc" / "site.toml"
if site_toml.is_file():
    site = tomllib.loads(site_toml.read_text())
    for r in site.get("rig") or site.get("rigs") or []:
        if r.get("name") and r.get("path"):
            rigs.append((r["name"], city_dir / r["path"]))

checked_prefix_rigs = set()
for r in ct.get("rigs") or []:
    rname = r.get("name") or ""
    if not rname:
        continue
    checked_prefix_rigs.add(rname)
    prefix = (r.get("prefix") or "").strip() or route_prefix(rname)
    if prefix.lower() in RESERVED_PREFIXES:
        fails.append(f"rig {rname}: prefix {prefix!r} is reserved by split storage ({', '.join(sorted(RESERVED_PREFIXES))})")
for rname, _ in rigs:
    if rname in checked_prefix_rigs:
        continue
    prefix = route_prefix(rname)
    if prefix.lower() in RESERVED_PREFIXES:
        fails.append(f"rig {rname}: derived prefix {prefix!r} is reserved by split storage ({', '.join(sorted(RESERVED_PREFIXES))})")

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

# 3. Split-aware workflow routing & closed-bead worktree checks
#    (reads Dolt work store plus <city>/.gc/store/graph/beads.sqlite when present).
def dolt_sql(db: str, query: str):
    cmd, env = dolt_sql_command(host, port, query, db=db or None, city=city_dir)
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=5, env=env)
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

graph_sqlite_path = city_dir / ".gc" / "store" / "graph" / "beads.sqlite"

def sqlite_query(label, query):
    if not graph_sqlite_path.is_file():
        return []
    conn = None
    try:
        conn = sqlite3.connect(f"file:{graph_sqlite_path}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(query)]
    except (OSError, sqlite3.Error) as e:
        fails.append(f"{label}: SQLite graph store query failed: {e}")
        return []
    finally:
        if conn is not None:
            conn.close()

def worktree_roots(rig_root: Path):
    roots = []
    wt_root = rig_root / "worktrees"
    if wt_root.is_dir():
        roots.append(wt_root)
    if (rig_root / ".git").exists():
        try:
            proc = subprocess.run(
                ["git", "-C", str(rig_root), "rev-parse", "--git-common-dir"],
                capture_output=True, text=True, timeout=10,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                common_dir = Path(proc.stdout.strip())
                if not common_dir.is_absolute():
                    common_dir = rig_root / common_dir
                gc_wt_root = common_dir.resolve() / "gc-worktrees"
                if gc_wt_root.is_dir() and gc_wt_root not in roots:
                    roots.append(gc_wt_root)
        except (OSError, subprocess.SubprocessError) as e:
            warns.append(f"rig:{rig_root.name}: cannot resolve git-common-dir: {e}")
    return roots


bindings = None
try:
    bindings = resolve_bindings(city_dir, pack_dir, os.environ.get("GC_BIN") or "gc")
except BindingError as e:
    fails.append(f"cannot resolve this pack's import binding; routing not checked: {e}")
gc_cmd = bindings.command() if bindings else "gc <binding>"

seen_routed = set()
sqlite_closed_ids = None

# 3a. Open workflow gc.routed_to checks in split-city SQLite graph store.
if graph_sqlite_path.is_file():
    sg_rows = sqlite_query(
        "city graph store workflow routing",
        """SELECT b.id,
                  rt.meta_value AS rt,
                  rsr.meta_value AS rsr,
                  erc.meta_value AS erc
           FROM beads b
           JOIN metadata mk ON mk.bead_id = b.id AND mk.meta_key = 'gc.kind' AND mk.meta_value = 'workflow'
           JOIN metadata rt ON rt.bead_id = b.id AND rt.meta_key = 'gc.routed_to'
           LEFT JOIN metadata rsr ON rsr.bead_id = b.id AND rsr.meta_key = 'gc.root_store_ref'
           LEFT JOIN metadata erc ON erc.bead_id = b.id AND erc.meta_key = 'gc.execution_rig_context'
           WHERE b.status != 'closed' AND COALESCE(rt.meta_value, '') != ''""",
    )
    for row in sg_rows:
        bid = row.get("id") or ""
        rt = (row.get("rt") or "").strip()
        erc = (row.get("erc") or "").strip()
        rsr = (row.get("rsr") or "").strip()
        scope = erc or (rsr.removeprefix("rig:").strip() if rsr.startswith("rig:") else None)
        row_label = f"rig:{scope}" if scope else "city"
        if (bid, rt) not in seen_routed and bindings and bindings.owns(rt, scope):
            seen_routed.add((bid, rt))
            fails.append(f"{row_label}: open workflow bead {bid} has worker-pool gc.routed_to={rt}")

# 3b. Dolt work-store checks and per-rig closed-bead worktree scan.
for label, root in [("city", city_dir), *((f"rig:{name}", path) for name, path in rigs)]:
    try:
        db = database(root, host, port)
    except (OSError, ValueError) as e:
        fails.append(f"{label}: {e}")
        db = None

    if db is not None:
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
                bid = row.get("id") or ""
                rt = (row.get("rt") or "").strip()
                scope = label.removeprefix("rig:") if label != "city" else None
                if (bid, rt) not in seen_routed and bindings and bindings.owns(rt, scope):
                    seen_routed.add((bid, rt))
                    fails.append(f"{label}: open workflow bead {bid} has worker-pool gc.routed_to={rt}")

    if label != "city":
        wt_entries = [
            (wt_root.name, p.name)
            for wt_root in worktree_roots(root)
            for p in wt_root.iterdir()
            if p.is_dir()
        ]
        if wt_entries:
            closed_ids = set()
            if graph_sqlite_path.is_file():
                if sqlite_closed_ids is None:
                    sqlite_closed_ids = {
                        row["id"]
                        for row in sqlite_query("city graph store closed worktrees", "SELECT id FROM beads WHERE status = 'closed'")
                        if row.get("id")
                    }
                closed_ids.update(sqlite_closed_ids)
            if db is not None:
                for table in ("issues", "wisps"):
                    closed_ids.update(
                        row["id"]
                        for row in query_rows(
                            f"{label} {table} closed worktrees", db,
                            f"SELECT id FROM {table} WHERE status = 'closed'",
                        )
                        if row.get("id")
                    )
            sorted_closed_ids = sorted(closed_ids)
            for wt_parent, wt in sorted(wt_entries):
                for cid in sorted_closed_ids:
                    if cid in wt and re.search(rf"(^|[^a-zA-Z0-9]){re.escape(cid)}([^a-zA-Z0-9.]|$)", wt):
                        warns.append(f"{label}: worktree '{wt_parent}/{wt}' belongs to closed bead {cid}")
                        break

if fails:
    print(f"Rig hygiene check failed ({len(fails)} error(s)): " + "; ".join(fails[:3]))
    print(f"Verify rootless Docker (systemctl --user start docker.service), remove broken symlinks, and run '{gc_cmd} workflow-cleanup'.")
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
