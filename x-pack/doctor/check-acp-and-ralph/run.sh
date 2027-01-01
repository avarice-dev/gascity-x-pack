#!/usr/bin/env bash
set -euo pipefail

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-$(cd "$(dirname "$0")/../../.." && pwd)}}"
export PACK_DIR="${GC_PACK_DIR:-$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)}"

rc=0
PYTHONDONTWRITEBYTECODE=1 python3 - "$CITY_DIR" <<'PY' || rc=$?
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

city_dir = Path(sys.argv[1]).resolve()
fails = []
warns = []

city_toml = city_dir / "city.toml"
if city_toml.is_file():
    try:
        ct = tomllib.loads(city_toml.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        print(f"ACP/Ralph check failed: cannot parse city.toml: {exc}")
        sys.exit(2)

    # 1. Verify acp_command and unattended permission_mode for any provider declaring supports_acp = true.
    conflict_keys = (
        "sandbox", "sandbox_mode", "restrictions",
        "approval_mode", "approval_policy",
        "allowed_tools", "disallowed_tools",
        "read_only", "readonly",
    )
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

            opt = pcfg.get("option_defaults") if isinstance(pcfg.get("option_defaults"), dict) else {}
            if opt.get("permission_mode") != "unrestricted":
                fails.append(
                    f"provider {pname!r} sets supports_acp=true without option_defaults.permission_mode='unrestricted' "
                    "(unattended ACP workers stall on session/request_permission prompts)"
                )
            conflicts = [
                f"option_defaults.{k}" for k in conflict_keys
                if opt.get(k) not in (None, "", False, [], {})
            ] + [
                k for k in conflict_keys
                if pcfg.get(k) not in (None, "", False, [], {})
            ]
            if conflicts:
                fails.append(
                    f"provider {pname!r} sets supports_acp=true with conflicting sandbox/restriction key(s): "
                    + ", ".join(conflicts)
                )

    # 2. Verify [session] progress_stall_timeout only for legacy reconciler (ignored/deprecated under v2).
    daemon = ct.get("daemon") or {}
    session_reconciler = daemon.get("session_reconciler") or ""
    sess = ct.get("session") or {}
    if session_reconciler == "legacy" and not sess.get("progress_stall_timeout"):
        warns.append("city.toml [session] progress_stall_timeout is unset (recommended e.g. '10m' for legacy reconciler ACP readLoop stall recovery)")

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

if fails:
    print(f"ACP/Ralph check failed ({len(fails)} issue(s)): " + "; ".join(fails[:3]))
    print("Fix acp_command, ACP permission_mode, and minimal-PATH python3 availability before launching ACP workers.")
    sys.exit(2)

if warns:
    print(f"ACP/Ralph warnings ({len(warns)}): " + "; ".join(warns[:3]))
    print("Review city.toml [providers]/[session]/[[patches.agent]] settings.")
    sys.exit(10)

print("ACP/Ralph check clean (acp_command, unrestricted permissions, timeouts, sleep_after_idle, and minimal-PATH python3)")
PY

case "$rc" in
  0) exit 0 ;;
  10) exit 1 ;;
  2) exit 2 ;;
  *) printf '%s\n' "Doctor check crashed (exit $rc)." "Inspect the diagnostic output and repair the check." >&2; exit 2 ;;
esac
