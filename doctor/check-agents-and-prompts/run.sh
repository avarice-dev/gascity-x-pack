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

# 1. Inspect compiled config via gc config show --json
res = subprocess.run(
    [os.environ.get("GC_BIN") or "gc", "config", "show", "--city", str(city_dir), "--json"],
    capture_output=True, text=True
)
if res.returncode != 0:
    print(f"gc config show failed: {(res.stderr or res.stdout).strip().splitlines()[0]}")
    print("Run 'gc <binding> validate' to inspect configuration errors.")
    sys.exit(2)

cfg = json.loads(res.stdout).get("config") or {}
agents = cfg.get("Agents") or []

name_re = re.compile(r"^[a-z][a-z0-9_-]{0,17}$")
claude_model_re = re.compile(r"^claude-[0-9a-zA-Z._-]+$")
codex_model_re = re.compile(r"^gpt-[0-9a-zA-Z._-]+$")
agy_model_re = re.compile(r"^gemini-[0-9a-zA-Z._-]+$")
valid_efforts = {"low", "medium", "high"}
hook_map = {
    "claude": "claude",
    "codex": "codex",
    "antigravity": "antigravity",
}
custom_claude_providers = set()
city_toml_path = city_dir / "city.toml"
if city_toml_path.is_file():
    try:
        ct_data = tomllib.loads(city_toml_path.read_text(encoding="utf-8"))
        for pname, pcfg in (ct_data.get("providers") or {}).items():
            if not isinstance(pcfg, dict):
                continue
            base = str(pcfg.get("base") or "").strip()
            base_leaf = base.removeprefix("builtin:")
            if base_leaf in hook_map and pname not in hook_map:
                hook_map[pname] = hook_map[base_leaf]
                if base_leaf == "claude":
                    custom_claude_providers.add(pname)
    except (OSError, tomllib.TOMLDecodeError):
        pass

local_agents_dir = pack_dir / "agents"
pack_agent_names = {
    p.name for p in local_agents_dir.iterdir()
    if p.is_dir() and not p.name.startswith((".", "_"))
} if local_agents_dir.is_dir() else set()

checked_agents = 0
for a in agents:
    name = a.get("Name") or ""
    prov = a.get("Provider") or ""
    tpl = a.get("PromptTemplate") or ""
    hooks = a.get("InstallAgentHooks") or []
    opt = a.get("OptionDefaults") or {}

    # Scope naming/hook/model contract checks to this pack's agents only
    if not prov or "internal/bootstrap/packs/core" in tpl:
        continue
    tpl_in_pack = False
    if tpl:
        try:
            tpl_in_pack = (city_dir / tpl).resolve().is_relative_to(pack_dir)
        except OSError:
            tpl_in_pack = False
    if not tpl_in_pack and name not in pack_agent_names:
        continue

    checked_agents += 1
    if not name_re.match(name):
        fails.append(f"agent {name!r} violates ^[a-z][a-z0-9_-]{{0,17}}$")

    expected_hook = hook_map.get(prov)
    if expected_hook and expected_hook not in hooks:
        fails.append(f"agent {name!r} (provider={prov}) missing install_agent_hooks={expected_hook!r}")

    if prov in custom_claude_providers:
        # Custom Claude-based provider aliases may supply their own model via provider env.
        pass
    elif prov == "claude":
        model = opt.get("model") or ""
        if model and not claude_model_re.match(model):
            fails.append(f"agent {name!r} (claude) model {model!r} is not a valid claude-* model")
    elif prov == "codex":
        model = opt.get("model") or ""
        if model and not codex_model_re.match(model):
            fails.append(f"agent {name!r} (codex) model {model!r} is not a valid gpt-* model")
    elif prov == "antigravity":
        model = opt.get("model") or ""
        if model and not agy_model_re.match(model):
            fails.append(f"agent {name!r} (antigravity) model {model!r} is not a valid gemini-* model")

    effort = opt.get("effort") or ""
    if effort and effort not in valid_efforts:
        fails.append(f"agent {name!r} ({prov}) has invalid option_defaults.effort={effort!r} (want low|medium|high)")

# 2. Verify the shared worker keys on x-pack/agents/*/agent.toml
# Classify rig worker pools independently of work_query (exclude city-scoped agents
# and persistent named_session owners declared in pack.toml / city pack.toml).
named_session_templates = set()
for pt_path in (city_dir / "pack.toml", pack_dir / "pack.toml"):
    if pt_path.is_file():
        try:
            pt_data = tomllib.loads(pt_path.read_text(encoding="utf-8"))
            for ns in pt_data.get("named_session") or []:
                if isinstance(ns, dict):
                    for key in ("template", "name"):
                        val = ns.get(key)
                        if isinstance(val, str) and val:
                            named_session_templates.add(val.split(".")[-1])
        except Exception:
            pass

required_worker_keys = [
    "scope", "pre_start", "work_query", "scale_check",
    "auto_reclaim_stale_claims", "assigned_work_defer_limit",
    "max_session_age", "max_session_age_jitter",
]
if local_agents_dir.is_dir():
    for adir in sorted(p for p in local_agents_dir.iterdir() if p.is_dir()):
        atoml = adir / "agent.toml"
        if not atoml.is_file():
            continue
        data = tomllib.loads(atoml.read_text())
        if data.get("scope") == "city" or adir.name in named_session_templates:
            continue  # city coordinator or persistent named-session owner — not a rig worker pool
        missing = [k for k in required_worker_keys if k not in data]
        if missing:
            fails.append(f"x-pack/agents/{adir.name}/agent.toml missing shared keys: {', '.join(missing)}")

# 3. Scan prompts and workflows for YAML frontmatter (line 1 only in x-pack/agents/) & banned drift tokens
banned_tokens = [
    "gc bd mol current",
    "AI-CellHack2",
    "Superpowers",
    "$CLAIMED_BEAD_ID",
    "$CLAIMED_ROOT_BEAD_ID",
]

prompt_files = []
if local_agents_dir.is_dir():
    for p in sorted(local_agents_dir.glob("*/prompt.template.md")):
        prompt_files.append((p, True))
mayor_prompt = city_dir / "agents" / "mayor" / "prompt.template.md"
if mayor_prompt.is_file():
    prompt_files.append((mayor_prompt, False))
wf_dir = pack_dir / "assets" / "workflows"
if wf_dir.is_dir():
    for p in sorted(wf_dir.rglob("*.md")):
        prompt_files.append((p, False))

for p, check_fm in prompt_files:
    text = p.read_text(encoding="utf-8", errors="ignore")
    lines = text.splitlines()
    rel = rel_label(p)
    if check_fm and lines and lines[0].strip() == "---":
        # Check for closing --- frontmatter fence
        for ln in lines[1:40]:
            if ln.strip() == "---":
                fails.append(f"{rel} has top-of-file YAML frontmatter")
                break
    for tok in banned_tokens:
        if tok in text:
            fails.append(f"{rel} contains banned drift token {tok!r}")

if fails:
    print(f"Agents/prompts check failed ({len(fails)} issue(s)): " + "; ".join(fails[:3]))
    print("Fix agent.toml provider/hook/model/shared keys and clean prompt templates under x-pack/agents/ and workflows/.")
    sys.exit(2)

print(f"Agents & prompts clean ({checked_agents} compiled agents, {len(prompt_files)} prompts/workflows checked)")
PY

case "$rc" in
  0) exit 0 ;;
  10) exit 1 ;;
  2) exit 2 ;;
  *) printf '%s\n' "Doctor check crashed (exit $rc)." "Inspect the diagnostic output and repair the check." >&2; exit 2 ;;
esac
