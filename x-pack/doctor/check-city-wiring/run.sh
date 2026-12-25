#!/usr/bin/env bash
set -euo pipefail

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-$(cd "$(dirname "$0")/../../.." && pwd)}}"
export PACK_DIR="${GC_PACK_DIR:-$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)}"

rc=0
PYTHONDONTWRITEBYTECODE=1 python3 - "$CITY_DIR" <<'PY' || rc=$?
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

city_dir = Path(sys.argv[1])
pack_dir = Path(os.environ.get("PACK_DIR", str(city_dir)))
fails = []
warns = []

# Compiled config from gc config show --json
res = subprocess.run(
    [os.environ.get("GC_BIN") or "gc", "config", "show", "--city", str(city_dir), "--json"],
    capture_output=True, text=True
)
if res.returncode != 0:
    print(f"gc config show failed: {(res.stderr or res.stdout).strip().splitlines()[0]}")
    print("Fix syntax/config errors reported by 'gc <binding> validate'.")
    sys.exit(2)

cfg = json.loads(res.stdout).get("config") or {}
agents_cfg = cfg.get("Agents") or []
agent_by_name = {}
for a in agents_cfg:
    n = a.get("Name") or ""
    if n:
        agent_by_name.setdefault(n, []).append(a)

def rel_label(p: Path) -> str:
    pr = p.resolve()
    cd = city_dir.resolve()
    pd = pack_dir.resolve()
    if pr.is_relative_to(cd):
        return str(pr.relative_to(cd))
    if pr.is_relative_to(pd):
        return str(pr.relative_to(pd))
    return str(pr)

def expand_city_vars(raw: str, config_dir: Path | None = None) -> str:
    s = raw
    cfg_dir = str(config_dir or pack_dir)
    s = s.replace("{{.CityRoot}}", str(city_dir)).replace("{{ .CityRoot }}", str(city_dir))
    s = s.replace("{{.ConfigDir}}", cfg_dir).replace("{{ .ConfigDir }}", cfg_dir)
    s = s.replace("${GC_CITY_PATH}", str(city_dir)).replace("$GC_CITY_PATH", str(city_dir))
    s = s.replace("${GC_CITY}", str(city_dir)).replace("$GC_CITY", str(city_dir))
    s = s.replace("${GC_PACK_DIR}", str(pack_dir)).replace("$GC_PACK_DIR", str(pack_dir))
    s = s.replace("${PACK_DIR}", str(pack_dir)).replace("$PACK_DIR", str(pack_dir))
    return s

def command_word(command: str, label: str) -> str | None:
    """Return the program word of an sh -c command string, honoring its quoting."""
    try:
        return shlex.split(command)[0]
    except (ValueError, IndexError) as e:
        fails.append(f"{label}: unparseable command {command!r}: {e}")
        return None

def check_shell_script(p: Path, label: str):
    if not p.is_file():
        fails.append(f"{label}: script missing: {p}")
        return
    if not os.access(p, os.X_OK):
        fails.append(f"{label}: script not executable (+x): {p}")
    if p.name.endswith(".py"):
        return
    first = ""
    try:
        with p.open("r", encoding="utf-8", errors="ignore") as fh:
            first = fh.readline().strip()
    except Exception:
        pass
    if "python" in first:
        return
    shell = "bash" if "bash" in first else "sh"
    r = subprocess.run([shell, "-n", str(p)], capture_output=True, text=True)
    if r.returncode != 0:
        fails.append(f"{label}: {shell} -n failed on {p.name}: {(r.stderr or r.stdout).strip().splitlines()[0]}")

# 1. Agents completeness
for base, is_local in [(city_dir / "agents", False), (pack_dir / "agents", True)]:
    if not base.is_dir():
        continue
    for adir in sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))):
        atoml = adir / "agent.toml"
        ptpl = adir / "prompt.template.md"
        rel = rel_label(adir)
        if not ptpl.is_file():
            fails.append(f"{rel}: missing prompt.template.md")
        if is_local and atoml.is_file():
            try:
                ad = tomllib.loads(atoml.read_text())
            except Exception as e:
                fails.append(f"{rel}/agent.toml: TOML error: {e}")
                continue
            # Require paired work_query + scale_check + pre_start (worker pool roles only).
            # City agents and persistent owners legitimately have none — skip them.
            compiled = agent_by_name.get(adir.name) or [{}]
            c0 = compiled[0]
            if not (ad.get("work_query") or c0.get("WorkQuery")):
                continue
            if not (ad.get("scale_check") or c0.get("ScaleCheck")):
                fails.append(f"{rel}: missing scale_check")
            if not (ad.get("pre_start") or c0.get("PreStart")):
                fails.append(f"{rel}: missing pre_start")

# Check compiled prompt_template & pre_start paths resolve
for a in agents_cfg:
    name = a.get("Name") or ""
    pt = a.get("PromptTemplate") or ""
    if pt:
        ep = Path(expand_city_vars(pt))
        if ep.is_absolute() and not ep.is_file():
            fails.append(f"agent {name}: prompt_template missing: {ep}")
    for ps in a.get("PreStart") or []:
        if not isinstance(ps, str) or not ps.strip():
            continue
        tok = command_word(expand_city_vars(ps), f"agent {name} pre_start")
        if tok and tok.startswith("/"):
            check_shell_script(Path(tok), f"agent {name} pre_start")

# Check [[patches.agent]] in city.toml resolve to real compiled agents,
# and verify session_template .Agent & [events.rotation] enabled = true.
city_toml = city_dir / "city.toml"
if city_toml.is_file():
    ct = tomllib.loads(city_toml.read_text())
    stpl = (ct.get("workspace") or {}).get("session_template") or ""
    if stpl and ".Agent" not in stpl:
        warns.append(f"city.toml [workspace] session_template={stpl!r} does not reference .Agent")
    ev_rot = (ct.get("events") or {}).get("rotation") or {}
    if ev_rot.get("enabled") is not True:
        warns.append("city.toml [events.rotation] enabled is not true")
    patches = (ct.get("patches") or {}).get("agent") or []
    for p in patches:
        pname = p.get("name") or ""
        if not pname:
            continue
        base_name = pname.split(".", 1)[-1] if "." in pname else pname
        if pname not in agent_by_name and base_name not in agent_by_name:
            fails.append(f"city.toml [[patches.agent]] name={pname!r} does not match any compiled agent")

# 2. Orders <-> Scripts / Formulas
formula_names = set()
fdir = pack_dir / "formulas"
formula_files = sorted(fdir.glob("*.toml"))
for fp in formula_files:
    try:
        fd = tomllib.loads(fp.read_text())
        if fd.get("formula"):
            formula_names.add(fd["formula"])
    except Exception:
        pass
    formula_names.add(fp.stem.removesuffix(".formula"))

odir = pack_dir / "orders"
if odir.is_dir():
    for op in sorted(odir.glob("*.toml")):
        try:
            od = tomllib.loads(op.read_text())
        except Exception as e:
            fails.append(f"orders/{op.name}: TOML error: {e}")
            continue
        sec = od.get("order") if isinstance(od.get("order"), dict) else od
        trig = sec.get("trigger") or ""
        has_valid_trigger = (
            (trig == "cooldown" and bool(sec.get("interval"))) or
            (trig == "event" and bool(sec.get("on"))) or
            (trig == "cron" and bool(sec.get("schedule")))
        )
        if not has_valid_trigger:
            fails.append(f"orders/{op.name}: invalid trigger={trig!r} (need cooldown+interval, event+on, or cron+schedule)")
        if trig == "cooldown" and sec.get("interval") and sec.get("timeout"):
            def _dur_s(val):
                m = re.fullmatch(r"([0-9]+)(s|m|h)", str(val).strip())
                if not m:
                    return None
                n, u = int(m.group(1)), m.group(2)
                return n * {"s": 1, "m": 60, "h": 3600}[u]
            iv_s, to_s = _dur_s(sec.get("interval")), _dur_s(sec.get("timeout"))
            if iv_s is not None and to_s is not None and to_s >= iv_s:
                fails.append(f"orders/{op.name}: timeout ({sec.get('timeout')}) must be shorter than interval ({sec.get('interval')})")
        exec_cmd = sec.get("exec")
        if isinstance(exec_cmd, str) and exec_cmd.strip():
            expanded = expand_city_vars(exec_cmd)
            tok = command_word(expanded, f"orders/{op.name}")
            if tok is None:
                pass
            elif "/" not in tok:
                if not shutil.which(tok):
                    fails.append(f"orders/{op.name}: command not found on PATH: {tok}")
            else:
                ep = Path(tok)
                if not ep.is_absolute():
                    ep = (city_dir / ep).resolve()
                check_shell_script(ep, f"orders/{op.name}")
        fml = sec.get("formula")
        if isinstance(fml, str) and fml.strip():
            fbase = fml.split(":", 1)[-1]
            if fml not in formula_names and fbase not in formula_names:
                fails.append(f"orders/{op.name}: formula={fml!r} not found in x-pack/formulas/")

# Warn on orphan scripts in pack assets/scripts/. Agents, hooks, and prompts call
# these helpers by name (via $PACK_DIR, {{.ConfigDir}}, or PATH), so a script
# is "referenced" when its basename appears anywhere in the pack source (orders,
# agents, workflow prompts, skills, doctor checks, commands, or a sibling script).
# Matching by basename across the whole pack avoids the false positives the old
# path-based scan produced by resolving template-var paths ({{.ConfigDir}},
# {{.RigRoot}}, …) and iterating string-valued WorkQuery/ScaleCheck char-by-char.
city_scripts_dir = pack_dir / "assets" / "scripts"
if city_scripts_dir.is_dir():
    script_names = {sp.name for sp in city_scripts_dir.iterdir() if sp.is_file()}
    sources = {}
    for p in pack_dir.rglob("*"):
        if not p.is_file():
            continue
        try:
            sources[str(p)] = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
    referenced = set()
    for name in sorted(script_names):
        own = (city_scripts_dir / name).resolve()
        for path, text in sources.items():
            if Path(path).resolve() == own:
                continue
            if name in text:
                referenced.add(name)
                break
    for name in sorted(script_names - referenced):
        warns.append(f"orphan script in assets/scripts/ not referenced anywhere: {name}")

# 3. Formulas <-> Prompts / Sub-formulas / Checks / Drain guards
def walk_formula_steps(steps, fp: Path, fvars: dict):
    for st in steps or []:
        sid = st.get("id", "<unnamed>")
        df = st.get("description_file")
        if isinstance(df, str) and df.strip():
            resolved = (fp.parent / df).resolve()
            if not resolved.is_file():
                fails.append(f"{fp.name}:{sid}: description_file missing: {df}")
        exp = st.get("expand")
        if isinstance(exp, str) and exp.strip() and "{" not in exp:
            if exp not in formula_names:
                fails.append(f"{fp.name}:{sid}: expand formula {exp!r} not found")
        drain = st.get("drain")
        if isinstance(drain, dict):
            dfml = drain.get("formula")
            if isinstance(dfml, str) and dfml.strip() and "{" not in dfml:
                if dfml not in formula_names:
                    fails.append(f"{fp.name}:{sid}: drain.formula {dfml!r} not found")
            rt = (st.get("metadata") or {}).get("gc.run_target") or ""
            if isinstance(rt, str) and re.search(r"(^|/)(x\.|\{\{?binding_prefix\}\}?)", rt):
                fails.append(f"{fp.name}:{sid}: [steps.drain] must not set worker-pool gc.run_target={rt!r}")
        chk = st.get("check")
        if isinstance(chk, dict):
            cpaths = []
            if isinstance(chk.get("path"), str):
                cpaths.append(chk["path"])
            if isinstance(chk.get("check"), dict) and isinstance(chk["check"].get("path"), str):
                cpaths.append(chk["check"]["path"])
            for cp in cpaths:
                if "{{" in cp or "$" in cp:
                    fails.append(f"{fp.name}:{sid} check: unexpanded template/env var in path ({cp!r}); use .gc-scripts/checks/<name>")
                    continue
                if cp.startswith(".gc-scripts/"):
                    p = (pack_dir / "overlay" / cp).resolve()
                else:
                    p = Path(cp)
                    if not p.is_absolute():
                        p = (city_dir / p).resolve()
                check_shell_script(p, f"{fp.name}:{sid} check")
        if isinstance(st.get("children"), list):
            walk_formula_steps(st["children"], fp, fvars)
        if isinstance(st.get("loop"), dict) and isinstance(st["loop"].get("body"), list):
            walk_formula_steps(st["loop"]["body"], fp, fvars)

for fp in formula_files:
    try:
        fd = tomllib.loads(fp.read_text())
    except Exception as e:
        fails.append(f"x-pack/formulas/{fp.name}: TOML error: {e}")
        continue
    walk_formula_steps(fd.get("steps") or [], fp, fd.get("vars") or {})
    walk_formula_steps(fd.get("template") or [], fp, fd.get("vars") or {})

# 4. Commands & Doctor manifests + executable syntax (supports v1.5.1 optional manifests & nested commands)
for kind, manifest in [("commands", "command.toml"), ("doctor", "doctor.toml")]:
    seen = set()
    for base in (city_dir, pack_dir):
        kdir = base / kind
        if not kdir.is_dir():
            continue
        candidates = sorted(p.parent for p in kdir.rglob(manifest)) if kind == "commands" else sorted(
            p for p in kdir.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))
        )
        for sub in candidates:
            rel_sub = str(sub.relative_to(kdir))
            if any(part.startswith((".", "_")) for part in Path(rel_sub).parts):
                continue
            if rel_sub in seen:
                continue
            seen.add(rel_sub)
            mf = sub / manifest
            run_rel = "run.sh"
            if mf.is_file():
                try:
                    md = tomllib.loads(mf.read_text())
                except Exception as e:
                    fails.append(f"{kind}/{rel_sub}/{manifest}: TOML error: {e}")
                    continue
                if md.get("run"):
                    run_rel = md["run"]
            if (sub / run_rel).is_file():
                check_shell_script((sub / run_rel).resolve(), f"{kind}/{rel_sub}")
            else:
                fails.append(f"{kind}/{rel_sub}: missing run target {run_rel}")

if fails:
    print(f"City wiring check failed ({len(fails)} error(s)): " + "; ".join(fails[:3]))
    print("Fix all broken agent/order/formula/command/doctor references before finishing city edits.")
    sys.exit(2)

if warns:
    print(f"City wiring warnings ({len(warns)}): " + "; ".join(warns[:3]))
    print("Remove unreferenced scripts in assets/scripts/ or wire them to an order in orders/.")
    sys.exit(10)

print("City wiring complete (agents, patches, orders, formulas, commands, and doctor checks all resolve cleanly)")
PY

case "$rc" in
  0) exit 0 ;;
  10) exit 1 ;;
  2) exit 2 ;;
  *) printf '%s\n' "Doctor check crashed (exit $rc)." "Inspect the diagnostic output and repair the check." >&2; exit 2 ;;
esac
