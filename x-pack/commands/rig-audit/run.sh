#!/usr/bin/env bash
set -euo pipefail

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-$(cd "$(dirname "$0")/../../.." && pwd)}}"
export PACK_DIR="${GC_PACK_DIR:-$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)}"
RIG_FILTER=""
JSON_MODE=0

usage() {
  cat <<'EOF'
Usage: gc <binding> rig-audit [--rig <name>] [--json]

Audit rig registration (.gc/site.toml vs city.toml), bidirectional
.beads/routes.jsonl, Dolt endpoint parity, overlay hook subset sync,
and broken symlinks.

Options:
  --rig <name>   Audit only the specified rig
  --json         Emit structured JSON output
  -h, --help     Show this help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --city)
      [ $# -ge 2 ] && [ -n "$2" ] || { echo "rig-audit: --city requires a non-empty directory" >&2; exit 2; }
      CITY_DIR="$2"; export GC_CITY="$CITY_DIR" GC_CITY_PATH="$CITY_DIR"; shift 2 ;;
    --city=*)
      CITY_DIR="${1#--city=}"
      [ -n "$CITY_DIR" ] || { echo "rig-audit: --city requires a non-empty directory" >&2; exit 2; }
      export GC_CITY="$CITY_DIR" GC_CITY_PATH="$CITY_DIR"; shift ;;
    --json) JSON_MODE=1; shift ;;
    --rig)
      [ $# -ge 2 ] || { echo "rig-audit: --rig requires a name" >&2; exit 2; }
      RIG_FILTER="$2"; shift 2 ;;
    --rig=*) RIG_FILTER="${1#--rig=}"; shift ;;
    *) echo "rig-audit: unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

rc=0
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PACK_DIR/assets" python3 - "$CITY_DIR" "$RIG_FILTER" "$JSON_MODE" <<'PY' || rc=$?
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

from city_dolt import database, endpoint

city_dir = Path(sys.argv[1])
pack_dir = Path(os.environ.get("PACK_DIR", str(city_dir)))
host, port = endpoint(city_dir)
rig_filter = sys.argv[2]
json_mode = sys.argv[3] == "1"

site_toml = city_dir / ".gc" / "site.toml"
city_toml = city_dir / "city.toml"

s = {}
site_rigs = {}
if site_toml.is_file():
    s = tomllib.loads(site_toml.read_text())
    for r in s.get("rig") or s.get("rigs") or []:
        if r.get("name"):
            site_rigs[r["name"]] = r.get("path", "")

c = {}
city_rigs = {}
if city_toml.is_file():
    c = tomllib.loads(city_toml.read_text())
    for r in c.get("rigs") or []:
        if r.get("name"):
            city_rigs[r["name"]] = r

all_names = sorted(set(site_rigs) | set(city_rigs))
if rig_filter:
    if rig_filter not in all_names:
        print(f"rig-audit: unknown rig '{rig_filter}'", file=sys.stderr)
        sys.exit(2)
    all_names = [rig_filter]

def route_prefix(name):
    name = name.removesuffix("-py").removesuffix("-go")
    parts = [part for part in re.split("[-_]", name) if part]
    if len(parts) == 1:
        word = parts[0]
        cuts = [i for i in range(1, len(word)) if word[i].isupper() and not word[i-1].isupper()]
        bounds = [0, *cuts, len(word)]
        parts = [word[a:b] for a, b in zip(bounds, bounds[1:], strict=False)]
    return ("".join(p[0] for p in parts) if len(parts) > 1 else name if len(name) <= 3 else name[:2]).lower()


workspace = c.get("workspace", {})
city_name = s.get("workspace_name", "").strip() or workspace.get("name", "").strip() or city_dir.name
city_prefix = s.get("workspace_prefix", "").strip() or workspace.get("prefix", "").strip() or route_prefix(city_name)


def rig_path(name):
    raw = site_rigs.get(name) or city_rigs.get(name, {}).get("path", "")
    return Path(os.path.abspath(city_dir / raw)) if raw else None


RESERVED_PREFIXES = {"gcg", "gcm", "gcs", "gco", "gcn", "gcnq"}

expected_routes = {city_prefix: Path(os.path.abspath(city_dir))}
route_config_issues = []
if city_prefix in RESERVED_PREFIXES:
    route_config_issues.append(f"city prefix {city_prefix!r} is reserved by split storage")
for name, rig in city_rigs.items():
    path = rig_path(name)
    if path is None:
        continue
    prefix = rig.get("prefix") or route_prefix(name)
    if prefix in RESERVED_PREFIXES:
        route_config_issues.append(f"rig {name}: prefix {prefix!r} is reserved by split storage")
    if prefix in expected_routes:
        route_config_issues.append(f"duplicate configured route prefix {prefix!r} for {name}")
    else:
        expected_routes[prefix] = path


def audit_routes(root, label):
    path = root / ".beads" / "routes.jsonl"
    issues = []
    entries = {}
    try:
        lines = path.read_text().splitlines()
    except (OSError, UnicodeError) as e:
        return [f"{label}: cannot read routes.jsonl: {e}"]
    for lineno, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            row = json.loads(line)
            prefix, dest = row["prefix"], row["path"]
            if any(not isinstance(v, str) or not v.strip() or v != v.strip() or "\0" in v for v in (prefix, dest)):
                raise ValueError("prefix and path must be nonempty strings without surrounding whitespace or NULs")
        except (KeyError, TypeError, ValueError) as e:
            issues.append(f"{label}: malformed routes.jsonl line {lineno} ({e})")
            continue
        if prefix in entries:
            issues.append(f"{label}: duplicate routes.jsonl prefix {prefix!r} on line {lineno}")
            continue
        # Gas City's API joins relative destinations to the city or rig root.
        entries[prefix] = Path(os.path.abspath(root / dest))
    for prefix, expected in expected_routes.items():
        if prefix not in entries:
            issues.append(f"{label}: routes.jsonl missing route for prefix {prefix!r}")
        elif entries[prefix] != expected:
            issues.append(f"{label}: routes.jsonl prefix {prefix!r} points to {entries[prefix]}, expected {expected}")
    return issues


city_route_issues = audit_routes(city_dir, "city") + route_config_issues

src_claude_path = pack_dir / "overlay/per-provider/claude/.claude/settings.json"
src_claude = json.loads(src_claude_path.read_text()) if src_claude_path.is_file() else None

def claude_subset_ok(src: dict, mat_path: Path) -> tuple[bool, str]:
    if not mat_path.is_file():
        return False, f"missing {mat_path.name}"
    try:
        mat = json.loads(mat_path.read_text())
    except Exception as e:
        return False, f"invalid JSON: {e}"
    sh = src.get("hooks") or {}
    mh = mat.get("hooks") or {}
    for ev, entries in sh.items():
        mlist = mh.get(ev)
        if not isinstance(mlist, list):
            return False, f"missing event {ev}"
        for ent in entries:
            if ent not in mlist:
                return False, f"drifted hook entry in {ev}"
    return True, "ok"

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

skip_dirs = {".git", "data", "node_modules", ".gc"}
results = []
drift = bool(city_route_issues)

for rname in all_names:
    issues = city_route_issues.copy()
    in_site = rname in site_rigs
    in_city = rname in city_rigs
    if not in_site:
        issues.append("missing from .gc/site.toml")
    if not in_city:
        issues.append("missing from city.toml [[rigs]]")

    rpath_str = site_rigs.get(rname) or city_rigs.get(rname, {}).get("path", "")
    rpath = rig_path(rname)
    prefix = city_rigs.get(rname, {}).get("prefix") or route_prefix(rname)
    if prefix in RESERVED_PREFIXES and not any(f"rig {rname}: prefix {prefix!r}" in m for m in issues):
        issues.append(f"rig {rname}: prefix {prefix!r} is reserved by split storage")

    hygiene_summary = None
    rig_check = False

    if not rpath or not rpath.is_dir():
        issues.append(f"rig path missing on disk: {rpath_str}")
    else:
        issues.extend(audit_routes(rpath, f"rig:{rname}"))

        # Dolt endpoint parity
        try:
            database(rpath, host, port)
        except (OSError, ValueError) as e:
            issues.append(str(e))
        kv = parse_yaml_kv(rpath / ".beads" / "config.yaml")
        if kv.get("gc.endpoint_origin") != "inherited_city" or kv.get("gc.endpoint_status") != "verified":
            issues.append(f"config.yaml endpoint parity drift (origin={kv.get('gc.endpoint_origin')}, status={kv.get('gc.endpoint_status')})")

        # Existing materialized Claude overlay JSON validity & hook-subset parity
        mat_path = rpath / ".claude/settings.json"
        if mat_path.is_file():
            try:
                data = json.loads(mat_path.read_text())
                if not isinstance(data, dict):
                    issues.append(".claude/settings.json: top-level JSON must be an object")
                elif src_claude is not None:
                    ok_sub, msg_sub = claude_subset_ok(src_claude, mat_path)
                    if not ok_sub:
                        issues.append(f".claude/settings.json: {msg_sub}")
            except Exception as e:
                issues.append(f".claude/settings.json: invalid JSON: {e}")

        # Broken symlinks
        broken = []
        for root, dirs, files in os.walk(rpath):
            dirs[:] = [d for d in dirs if d not in skip_dirs]
            for entry in list(dirs) + list(files):
                full = Path(root) / entry
                if full.is_symlink() and not full.exists():
                    broken.append(str(full.relative_to(rpath)))
        if broken:
            issues.append(f"broken symlinks: {', '.join(broken[:5])}")

        # Nested <RIGS_DIR>/rigs/ and recursive .gc/worktrees/*/.gc/worktrees/
        if (rpath.parent / "rigs").is_dir() and rpath.parent.name == "rigs":
            issues.append(f"nested rigs directory detected: {rpath.parent / 'rigs'}")
        wt_root = rpath / ".gc" / "worktrees"
        if wt_root.is_dir():
            for child in wt_root.iterdir():
                if child.is_dir() and (child / ".gc" / "worktrees").is_dir():
                    issues.append(f"recursive worktree directory: {child / '.gc' / 'worktrees'}")

        # Unmerged workflow branches (derived dynamically from pack formulas + gc/*)
        if (rpath / ".git").exists():
            wf_prefixes = {"gc/"}
            fdir = pack_dir / "formulas"
            if fdir.is_dir():
                for fp in fdir.glob("*.toml"):
                    wf_prefixes.add(fp.stem.removesuffix(".formula") + "/")
            default_branch = city_rigs.get(rname, {}).get("default_branch") or "main"
            br_proc = subprocess.run(
                ["git", "-C", str(rpath), "branch", "--no-merged", default_branch, "--format=%(refname:short)"],
                text=True, capture_output=True, check=False, timeout=15,
            )
            if br_proc.returncode == 0:
                unmerged = [
                    b.strip() for b in br_proc.stdout.splitlines()
                    if any(b.strip().startswith(pfx) for pfx in wf_prefixes)
                ]
                if unmerged:
                    issues.append(f"unmerged workflow branches ({len(unmerged)}): {', '.join(unmerged[:5])}")

        # gc_ops.py audit --summary and doc-prescan integration
        gc_ops = pack_dir / "overlay" / ".gc-scripts" / "gc_ops.py"
        if not gc_ops.is_file():
            gc_ops = rpath / ".gc-scripts" / "gc_ops.py"
        hygiene_summary = None
        if gc_ops.is_file():
            ap = subprocess.run(
                ["python3", str(gc_ops), "audit", "--summary", "--repo", str(rpath)],
                text=True, capture_output=True, check=False, timeout=30,
            )
            if ap.returncode == 0 and ap.stdout.strip():
                hygiene_summary = ap.stdout.strip().splitlines()[0]
            dp = subprocess.run(
                ["python3", str(gc_ops), "doc-prescan", "--repo", str(rpath)],
                text=True, capture_output=True, check=False, timeout=30,
            )
            if dp.returncode == 0 and dp.stdout.strip():
                try:
                    dp_data = json.loads(dp.stdout)
                    if isinstance(dp_data, dict) and dp_data.get("error_count", 0):
                        issues.append(f"doc-prescan reported {dp_data['error_count']} error(s)")
                except json.JSONDecodeError:
                    pass

        # Opt-in tools/rig-check detection
        rig_check = (rpath / "tools" / "rig-check").is_file()

        # Check .gc/settings.json hook-format parity if present
        gc_settings = rpath / ".gc" / "settings.json"
        if gc_settings.is_file():
            try:
                gs_text = gc_settings.read_text(encoding="utf-8", errors="ignore")
                if "--hook-format codex" in gs_text and c.get("workspace", {}).get("provider", "claude").startswith("claude"):
                    issues.append(".gc/settings.json contains '--hook-format codex' on a Claude workspace")
            except OSError:
                pass

    if issues:
        drift = True
    results.append({
        "rig": rname,
        "path": rpath_str,
        "prefix": prefix,
        "ok": len(issues) == 0,
        "issues": issues,
        "hygiene_summary": hygiene_summary,
        "has_rig_check": rig_check,
    })

if json_mode:
    print(json.dumps({"ok": not drift, "rigs": results, "city_route_issues": city_route_issues}, indent=2))
else:
    if not results:
        for issue in city_route_issues:
            print(f"  ! {issue}")
    for r in results:
        st = "OK" if r["ok"] else "DRIFT"
        print(f"[{st}] {r['rig']} ({r['path']}, prefix={r['prefix']})")
        for iss in r["issues"]:
            print(f"  ! {iss}")

sys.exit(10 if drift else 0)
PY

case "$rc" in
  0) exit 0 ;;
  10) exit 1 ;;
  *) exit 2 ;;
esac
