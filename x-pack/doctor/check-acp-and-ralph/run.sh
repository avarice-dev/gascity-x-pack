#!/usr/bin/env bash
set -euo pipefail

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-$(cd "$(dirname "$0")/../../.." && pwd)}}"
export PACK_DIR="${GC_PACK_DIR:-$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)}"

rc=0
PYTHONDONTWRITEBYTECODE=1 python3 - "$CITY_DIR" <<'PY' || rc=$?
import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

city_dir = Path(sys.argv[1]).resolve()
gc_bin = os.environ.get("GC_BIN") or "gc"
fails = []
warns = []

city_toml = city_dir / "city.toml"
if city_toml.is_file():
    try:
        ct = tomllib.loads(city_toml.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        print(f"ACP/Ralph check failed: cannot parse city.toml: {exc}")
        sys.exit(2)

    # 1. Verify acp_command for any provider declaring supports_acp = true.
    for pname, pcfg in (ct.get("providers") or {}).items():
        if not isinstance(pcfg, dict):
            continue
        if pcfg.get("supports_acp") is True:
            cmd = pcfg.get("acp_command") or ""
            if not cmd:
                fails.append(f"provider {pname!r} sets supports_acp=true but omits acp_command")
            elif cmd.startswith("/"):
                if not Path(cmd).is_file():
                    warns.append(f"provider {pname!r} acp_command not found on disk: {cmd}")
            elif not shutil.which(cmd):
                warns.append(f"provider {pname!r} acp_command not found on PATH: {cmd}")

    # 2. Verify [session] progress_stall_timeout and [session.acp] timeouts.
    sess = ct.get("session") or {}
    if not sess.get("progress_stall_timeout"):
        warns.append("city.toml [session] progress_stall_timeout is unset (recommended e.g. '10m' for ACP readLoop stall recovery)")

    # 3. Verify sleep_after_idle on ACP worker patches.
    patches = (ct.get("patches") or {}).get("agent") or []
    acp_no_sleep = [
        p.get("name") or "<unnamed>"
        for p in patches
        if isinstance(p, dict) and p.get("session") == "acp" and not p.get("sleep_after_idle")
    ]
    if acp_no_sleep:
        warns.append(f"{len(acp_no_sleep)} ACP [[patches.agent]] entries omit sleep_after_idle (e.g. {', '.join(acp_no_sleep[:3])})")

# 4. Verify python3 works under minimal conditionPATH() without uv.
min_env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(city_dir)}
py_probe = subprocess.run(
    ["python3", "-c", "import json, tomllib, re, subprocess, pathlib"],
    env=min_env, capture_output=True, text=True, timeout=10,
)
if py_probe.returncode != 0:
    fails.append(f"python3 stdlib probe failed under minimal conditionPATH: {(py_probe.stderr or py_probe.stdout).strip()}")

# 5. Check for stray hold:mayor labels on open beads across active rigs.
rig_res = subprocess.run(
    [gc_bin, "--city", str(city_dir), "rig", "list", "--json"],
    capture_output=True, text=True, timeout=10,
)
if rig_res.returncode == 0:
    try:
        rigs = (json.loads(rig_res.stdout).get("rigs") or [])
    except json.JSONDecodeError:
        rigs = []
    for rig in rigs:
        if rig.get("hq") or rig.get("suspended") or not rig.get("name"):
            continue
        bd_res = subprocess.run(
            [gc_bin, "--city", str(city_dir), "bd", "list", "--rig", rig["name"], "--label", "hold:mayor", "--status=open", "--json", "--limit=0"],
            capture_output=True, text=True, timeout=15,
        )
        if bd_res.returncode == 0:
            try:
                held = json.loads(bd_res.stdout)
                if isinstance(held, list) and held:
                    ids = ", ".join(str(b.get("id")) for b in held[:5])
                    warns.append(f"rig:{rig['name']} has {len(held)} open bead(s) with stray hold:mayor label: {ids}")
            except json.JSONDecodeError:
                pass

if fails:
    print(f"ACP/Ralph check failed ({len(fails)} issue(s)): " + "; ".join(fails[:3]))
    print("Fix acp_command and minimal-PATH python3 availability before launching ACP workers.")
    sys.exit(2)

if warns:
    print(f"ACP/Ralph warnings ({len(warns)}): " + "; ".join(warns[:3]))
    print("Review city.toml [session]/[[patches.agent]] settings and clear any stray hold:mayor labels.")
    sys.exit(10)

print("ACP/Ralph check clean (acp_command, timeouts, sleep_after_idle, minimal-PATH python3, and zero stray hold:mayor labels)")
PY

case "$rc" in
  0) exit 0 ;;
  10) exit 1 ;;
  2) exit 2 ;;
  *) printf '%s\n' "Doctor check crashed (exit $rc)." "Inspect the diagnostic output and repair the check." >&2; exit 2 ;;
esac
