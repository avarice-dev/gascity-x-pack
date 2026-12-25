#!/usr/bin/env bash
set -euo pipefail

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-$(cd "$(dirname "$0")/../../.." && pwd)}}"
export PACK_DIR="${GC_PACK_DIR:-$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)}"

rc=0
PYTHONDONTWRITEBYTECODE=1 python3 - "$CITY_DIR" <<'PY' || rc=$?
import os
import re
import stat
import sys
import tomllib
from pathlib import Path

city_dir = Path(sys.argv[1]).resolve()
pack_dir = Path(os.environ.get("PACK_DIR", str(city_dir))).resolve()
fails = []

def rel_label(p: Path) -> str:
    pr = p.resolve()
    if pr.is_relative_to(city_dir):
        return str(pr.relative_to(city_dir))
    if pr.is_relative_to(pack_dir):
        return str(pr.relative_to(pack_dir))
    return str(pr)

# Split token prefixes so this source can be scanned too.
secret_patterns = [
    ("openrouter/anthropic key", re.compile(r"sk-(?:or-v1|ant)-")),
    ("github token", re.compile(r"gh[p]_|github(?:_pat_)")),
    ("slack token", re.compile(r"xox(?:b-)")),
    ("google api key", re.compile(r"AI(?:za)[0-9A-Za-z_-]{10,}")),
]
local_path_re = re.compile("(" + re.escape(str(city_dir)) + r"|/run/user/[0-9]+)")
home_path_re = re.compile(r"(/(?:ho" + r"me|Us" + r"ers)/[A-Za-z0-9._-]+/)")
code_suffixes = {".sh", ".py", ".toml", ".json"}
warns = []

scan_targets = [
    city_dir / "city.toml",
    city_dir / "pack.toml",
    city_dir / "agents",
    pack_dir,
    city_dir / "ui",
]
skip_dirs = {".git", ".gc", ".beads", "plans", "node_modules", "__pycache__"}

def iter_files(target: Path):
    if target.is_file():
        yield target
        return
    if not target.is_dir():
        return
    def on_walk_error(err: OSError):
        p = Path(err.filename) if getattr(err, "filename", None) else target
        warns.append(f"unreadable directory {rel_label(p)}: {err}")
    for root, dirs, files in os.walk(target, onerror=on_walk_error):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        for fname in files:
            p = Path(root) / fname
            if p.is_symlink():
                continue
            yield p

local_root = pack_dir

for tgt in scan_targets:
    for f in iter_files(tgt):
        rel = rel_label(f)
        try:
            data = f.read_text(encoding="utf-8", errors="ignore")
        except OSError as e:
            warns.append(f"unreadable file {rel}: {e}")
            continue
        lines = data.splitlines()
        secret_hit = None
        for lineno, line in enumerate(lines, 1):
            for label, pat in secret_patterns:
                if pat.search(line):
                    secret_hit = (label, lineno)
                    break
            if secret_hit:
                break
        if secret_hit:
            fails.append(f"secret token ({secret_hit[0]}) found in {rel}:{secret_hit[1]}")
        in_local = f.resolve().is_relative_to(local_root)
        if in_local:
            rel_pack = str(f.resolve().relative_to(local_root))
            check_home = (
                not rel_pack.startswith("tests/")
                and "/references/upstream/" not in f"/{rel_pack}"
                and (f.suffix in code_suffixes or (not f.suffix and os.access(f, os.X_OK)))
            )
            for lineno, line in enumerate(lines, 1):
                pm = local_path_re.search(line)
                if pm:
                    fails.append(f"hardcoded path ({pm.group(1)}) in {rel}:{lineno}")
                    break
                if check_home:
                    hm = home_path_re.search(line)
                    if hm:
                        fails.append(f"hardcoded home path ({hm.group(1)}) in {rel}:{lineno}")
                        break

# Check CLAUDE_CONFIG_DIR/settings.json (mode 0600) and portable path warnings in city.toml
docker_uid_re = re.compile(r"/run/user/[0-9]+/docker\.sock")
checked_cfgs = []
city_toml = city_dir / "city.toml"
if city_toml.is_file():
    try:
        ct_raw = city_toml.read_text(encoding="utf-8")
        for lineno, line in enumerate(ct_raw.splitlines(), 1):
            if docker_uid_re.search(line):
                warns.append(f"city.toml:{lineno}: UID-hardcoded DOCKER_HOST socket")
            elif home_path_re.search(line) and not line.lstrip().startswith("#"):
                warns.append(f"city.toml:{lineno}: hardcoded host-specific home path")
        ct = tomllib.loads(ct_raw)
        for pname, pcfg in (ct.get("providers") or {}).items():
            if not isinstance(pcfg, dict):
                continue
            cdir = (pcfg.get("env") or {}).get("CLAUDE_CONFIG_DIR")
            if not cdir or not isinstance(cdir, str):
                continue
            sf = Path(cdir).expanduser() / "settings.json"
            if sf in checked_cfgs:
                continue
            if sf.is_file():
                checked_cfgs.append(sf)
                mode = stat.S_IMODE(sf.stat().st_mode)
                if mode != 0o600:
                    fails.append(f"{sf} (provider {pname}) has mode {oct(mode)} (expected 0o600)")
    except (OSError, tomllib.TOMLDecodeError) as e:
        fails.append(f"cannot read city.toml providers: {e}")

if fails:
    print(f"Secrets/paths check failed ({len(fails)} issue(s)): " + "; ".join(fails[:3]))
    print("Remove hardcoded secrets/paths (use $GC_CITY/{{.CityRoot}}) and ensure provider settings.json files are chmod 0600.")
    sys.exit(2)

if warns:
    print(f"Secrets/paths check warned ({len(warns)} warning(s)): " + "; ".join(warns[:3]))
    print("Verify file permissions and avoid hardcoded host-specific paths or UID sockets in city config.")
    sys.exit(10)

cfg_note = f"; {len(checked_cfgs)} provider settings.json checked (0600)" if checked_cfgs else ""
print(f"No hardcoded secrets or local/machine paths found{cfg_note}")
PY

case "$rc" in
  0) exit 0 ;;
  10) exit 1 ;;
  2) exit 2 ;;
  *) printf '%s\n' "Doctor check crashed (exit $rc)." "Inspect the diagnostic output and repair the check." >&2; exit 2 ;;
esac
