#!/usr/bin/env bash
set -euo pipefail

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-$(cd "$(dirname "$0")/../../.." && pwd)}}"
export PACK_DIR="${GC_PACK_DIR:-$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)}"

rc=0
PYTHONDONTWRITEBYTECODE=1 uv run --no-project python - "$CITY_DIR" <<'PY' || rc=$?
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

city_dir = Path(sys.argv[1])
pack_dir = Path(os.environ.get("PACK_DIR", str(city_dir)))
fails = []
warns = []

src_claude = pack_dir / "overlay" / "per-provider" / "claude" / ".claude" / "settings.json"
src_agy = pack_dir / "overlay" / "per-provider" / "antigravity" / ".agents" / "hooks.json"

def load_json(path: Path, label: str):
    if not path.is_file():
        fails.append(f"missing {label}: {path}")
        return None
    try:
        return json.loads(path.read_text())
    except Exception as e:
        fails.append(f"invalid JSON in {label}: {e}")
        return None

def check_agy_schema(data, label: str):
    if data is None:
        return
    if not isinstance(data, dict) or not data:
        fails.append(f"{label}: expected non-empty JSON object of named hook groups")
        return
    grouped_events = {"PreToolUse", "PostToolUse"}
    flat_events = {"SessionStart", "PreInvocation", "PostInvocation", "Stop"}
    for gname, gobj in data.items():
        if not isinstance(gobj, dict):
            fails.append(f"{label}: hook group {gname!r} must be an object")
            continue
        for ev, entries in gobj.items():
            if not isinstance(entries, list):
                fails.append(f"{label}: {gname}.{ev} must be a list")
                continue
            if ev in grouped_events:
                for i, item in enumerate(entries):
                    if not isinstance(item, dict) or not isinstance(item.get("hooks"), list):
                        fails.append(f"{label}: {gname}.{ev}[{i}] must be grouped ({{matcher, hooks:[...]}})")
            elif ev in flat_events:
                for i, item in enumerate(entries):
                    if not isinstance(item, dict) or "command" not in item or "hooks" in item:
                        fails.append(f"{label}: {gname}.{ev}[{i}] must be flat ({{type, command, ...}})")

def check_claude_subset(src, mat, label: str):
    if not isinstance(src, dict) or not isinstance(mat, dict):
        return
    src_hooks = src.get("hooks") or {}
    mat_hooks = mat.get("hooks") or {}
    for ev, src_list in src_hooks.items():
        mat_list = mat_hooks.get(ev)
        if not isinstance(mat_list, list):
            warns.append(f"{label}: pending gc materialization (missing hook event {ev})")
            continue
        for entry in src_list:
            if entry not in mat_list:
                warns.append(f"{label}: pending gc materialization (source overlay updated under {ev})")

def check_agy_subset(src, mat, label: str):
    if not isinstance(src, dict) or not isinstance(mat, dict):
        return
    for gname, gobj in src.items():
        mg = mat.get(gname)
        if not isinstance(mg, dict):
            warns.append(f"{label}: pending gc materialization (missing hook group {gname!r})")
            continue
        for ev, src_list in gobj.items():
            mat_list = mg.get(ev)
            if not isinstance(mat_list, list):
                warns.append(f"{label}: pending gc materialization (missing {gname}.{ev})")
                continue
            for entry in src_list:
                if entry not in mat_list:
                    warns.append(f"{label}: pending gc materialization (source overlay updated in {gname}.{ev})")
    # gc merges .agents/hooks.json additively and does not prune deleted gascity-* groups.
    for gname in sorted(mat.keys()):
        if gname.startswith("gascity-") and gname not in src:
            fails.append(f"{label}: stale removed hook group {gname!r} left behind by additive merge (prune from {label})")

gc_script_ref_re = re.compile(r"\.gc-scripts/([A-Za-z0-9_./-]+)")

def iter_hook_commands(data, provider: str):
    if not isinstance(data, dict):
        return
    if provider == "claude":
        for ev, groups in (data.get("hooks") or {}).items():
            if not isinstance(groups, list):
                continue
            for group in groups:
                if not isinstance(group, dict):
                    continue
                for hook in group.get("hooks") or []:
                    if isinstance(hook, dict) and isinstance(hook.get("command"), str):
                        yield ev, hook["command"]
    else:
        for gname, gobj in data.items():
            if not isinstance(gobj, dict):
                continue
            for ev, entries in gobj.items():
                if not isinstance(entries, list):
                    continue
                for item in entries:
                    if not isinstance(item, dict):
                        continue
                    if isinstance(item.get("command"), str):
                        yield f"{gname}.{ev}", item["command"]
                    for hook in item.get("hooks") or []:
                        if isinstance(hook, dict) and isinstance(hook.get("command"), str):
                            yield f"{gname}.{ev}", hook["command"]

def check_hook_commands(data, provider: str, label: str):
    src_gc_scripts = pack_dir / "overlay" / ".gc-scripts"
    for loc, cmd in iter_hook_commands(data, provider):
        for match in gc_script_ref_re.finditer(cmd):
            rel_script = match.group(1).rstrip("\"'")
            if src_gc_scripts.is_dir() and not (src_gc_scripts / rel_script).is_file():
                fails.append(f"{label} ({loc}): references missing .gc-scripts/{rel_script}")

def check_required_claude_hooks(data, label: str):
    if not isinstance(data, dict):
        return
    hooks = data.get("hooks") or {}
    for ev in ("SessionStart", "PreCompact", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"):
        if not isinstance(hooks.get(ev), list) or not hooks.get(ev):
            fails.append(f"{label}: missing required Claude hook event {ev}")
    cmds_by_ev = {}
    for ev, cmd in iter_hook_commands(data, "claude"):
        cmds_by_ev.setdefault(ev, []).append(cmd)
    for ev, needle in (
        ("PreToolUse", "guard-bd-close.sh"),
        ("PostToolUse", "reset-stop-counter.sh"),
        ("Stop", "guard-unclosed-bead.sh"),
    ):
        if not any(needle in c for c in cmds_by_ev.get(ev, [])):
            fails.append(f"{label}: {ev} missing required hook script {needle}")

def check_required_agy_hooks(data, label: str):
    if not isinstance(data, dict):
        return
    for gname in (
        "gascity-prime",
        "gascity-nudge-drain",
        "gascity-mail-check",
        "gascity-guard-bd-close",
        "gascity-reset-stop-counter",
        "gascity-guard-unclosed-bead",
    ):
        if not isinstance(data.get(gname), dict) or not data.get(gname):
            fails.append(f"{label}: missing required Antigravity hook group {gname!r}")

c_src = load_json(src_claude, "source claude overlay")
a_src = load_json(src_agy, "source antigravity overlay")
check_agy_schema(a_src, "source antigravity overlay")
check_hook_commands(c_src, "claude", "source claude overlay")
check_hook_commands(a_src, "antigravity", "source antigravity overlay")
check_required_claude_hooks(c_src, "source claude overlay")
check_required_agy_hooks(a_src, "source antigravity overlay")

# Check materialized city & rig overlays (skip city materialized check only if running inside scratch without .claude/.agents)
is_live = (city_dir / ".claude").is_dir() or (city_dir / ".agents").is_dir()
if is_live:
    targets = [("city", city_dir)]
    site_toml = city_dir / ".gc" / "site.toml"
    if site_toml.is_file():
        site = tomllib.loads(site_toml.read_text())
        for r in site.get("rig") or site.get("rigs") or []:
            if r.get("name") and r.get("path"):
                targets.append((f"rig:{r['name']}", (city_dir / r["path"]).resolve()))
    for label, root in targets:
        c_path = root / ".claude" / "settings.json"
        a_path = root / ".agents" / "hooks.json"
        if c_path.is_file():
            c_mat = load_json(c_path, f"{label} .claude/settings.json")
            check_claude_subset(c_src, c_mat, f"{label} .claude/settings.json")
            check_hook_commands(c_mat, "claude", f"{label} .claude/settings.json")
        if a_path.is_file():
            a_mat = load_json(a_path, f"{label} .agents/hooks.json")
            check_agy_schema(a_mat, f"{label} .agents/hooks.json")
            check_agy_subset(a_src, a_mat, f"{label} .agents/hooks.json")
            check_hook_commands(a_mat, "antigravity", f"{label} .agents/hooks.json")

# Check scripts in pack assets/scripts and overlay/.gc-scripts
script_dirs = [pack_dir / "assets" / "scripts", pack_dir / "overlay" / ".gc-scripts"]
checked = 0
for sdir in script_dirs:
    if not sdir.is_dir():
        continue
    for p in sorted(sdir.rglob("*")):
        if not p.is_file() or p.name.endswith((".py", ".md", ".json", ".toml", ".yaml", ".txt", ".pyc")):
            continue
        pr = p.resolve()
        cd = city_dir.resolve()
        pd = pack_dir.resolve()
        rel = pr.relative_to(cd) if pr.is_relative_to(cd) else (pr.relative_to(pd) if pr.is_relative_to(pd) else pr)
        if not os.access(p, os.X_OK):
            fails.append(f"script not executable (+x): {rel}")
        first = ""
        try:
            with p.open("r", encoding="utf-8", errors="ignore") as fh:
                first = fh.readline().strip()
        except Exception:
            pass
        if "python" in first:
            continue
        shell = "bash" if "bash" in first else "sh"
        res = subprocess.run([shell, "-n", str(p)], capture_output=True, text=True)
        checked += 1
        if res.returncode != 0:
            fails.append(f"{shell} -n failed for {rel}: {(res.stderr or res.stdout).strip().splitlines()[0]}")

if fails:
    print(f"Overlays/hooks check failed ({len(fails)} issue(s)): " + "; ".join(fails))
    print("Fix source provider hook configuration under x-pack/overlay/per-provider/ and verify script permissions/syntax.")
    sys.exit(2)

summary = f"Provider hook configuration, overlays, and {checked} scripts OK"
if warns:
    print(f"{summary}. " + "; ".join(warns))
    print("gc materializes overlays natively on next session start/reconcile (do not manually cp into rigs).")
    sys.exit(10)
print(summary)
PY

case "$rc" in
  0) exit 0 ;;
  10) exit 1 ;;
  2) exit 2 ;;
  *) printf '%s\n' "Doctor check crashed (exit $rc)." "Inspect the diagnostic output and repair the check." >&2; exit 2 ;;
esac
