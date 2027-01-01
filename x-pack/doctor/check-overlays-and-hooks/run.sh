#!/usr/bin/env bash
set -euo pipefail

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-$(cd "$(dirname "$0")/../../.." && pwd)}}"
export PACK_DIR="${GC_PACK_DIR:-$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)}"

rc=0
PYTHONDONTWRITEBYTECODE=1 python3 - "$CITY_DIR" <<'PY' || rc=$?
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

def load_json(path: Path, label: str):
    if not path.is_file():
        fails.append(f"missing {label}: {path}")
        return None
    try:
        return json.loads(path.read_text())
    except Exception as e:
        fails.append(f"invalid JSON in {label}: {e}")
        return None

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

gc_script_ref_re = re.compile(r"\.gc-scripts/([A-Za-z0-9_./-]+)")

def iter_hook_commands(data):
    if not isinstance(data, dict):
        return
    for ev, groups in (data.get("hooks") or {}).items():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            for hook in group.get("hooks") or []:
                if isinstance(hook, dict) and isinstance(hook.get("command"), str):
                    yield ev, hook["command"]

def check_hook_commands(data, label: str):
    src_gc_scripts = pack_dir / "overlay" / ".gc-scripts"
    for loc, cmd in iter_hook_commands(data):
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
    for ev, cmd in iter_hook_commands(data):
        cmds_by_ev.setdefault(ev, []).append(cmd)
    for ev, needle in (
        ("PreToolUse", "guard-bd-close.sh"),
        ("PostToolUse", "reset-stop-counter.sh"),
        ("Stop", "guard-unclosed-bead.sh"),
    ):
        if not any(needle in c for c in cmds_by_ev.get(ev, [])):
            fails.append(f"{label}: {ev} missing required hook script {needle}")

overlay_dir = pack_dir / "overlay"
overlay_json = {}
if overlay_dir.is_dir():
    for jp in sorted(overlay_dir.rglob("*.json")):
        if not jp.is_file():
            continue
        rel = jp.relative_to(pack_dir)
        overlay_json[jp.resolve()] = load_json(jp, str(rel))

c_src = overlay_json.get(src_claude.resolve())
if not src_claude.is_file():
    fails.append(f"missing source claude overlay: {src_claude}")
check_hook_commands(c_src, "source claude overlay")
check_required_claude_hooks(c_src, "source claude overlay")

# Check materialized city & rig overlays (skip city materialized check only if running inside scratch without .claude)
is_live = (city_dir / ".claude").is_dir()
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
        if c_path.is_file():
            c_mat = load_json(c_path, f"{label} .claude/settings.json")
            check_claude_subset(c_src, c_mat, f"{label} .claude/settings.json")
            check_hook_commands(c_mat, f"{label} .claude/settings.json")
        # Verify --hook-format parity across .gc/settings.json, .claude/settings.json, .agents/hooks.json, .codex/hooks.json
        for rel_hf, expected_fmt in (
            (".claude/settings.json", "claude"),
            (".agents/hooks.json", "antigravity"),
            (".codex/hooks.json", "codex"),
        ):
            hf_path = root / rel_hf
            if hf_path.is_file():
                hf_text = hf_path.read_text(encoding="utf-8", errors="ignore")
                for m in re.finditer(r"--hook-format\s+([A-Za-z0-9_-]+)", hf_text):
                    if m.group(1) != expected_fmt:
                        fails.append(f"{label} {rel_hf}: mismatched --hook-format {m.group(1)} (expected {expected_fmt})")
        gc_settings = root / ".gc" / "settings.json"
        if gc_settings.is_file():
            gs_text = gc_settings.read_text(encoding="utf-8", errors="ignore")
            if "--hook-format codex" in gs_text:
                warns.append(f"{label} .gc/settings.json contains '--hook-format codex' (stale copy can leak into ACP sessions)")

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

summary = f"Claude hook configuration, overlays, and {checked} scripts OK"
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
