#!/usr/bin/env bash
set -euo pipefail

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-$(cd "$(dirname "$0")/../../.." && pwd)}}"
export PACK_DIR="${GC_PACK_DIR:-$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)}"

rc=0
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PACK_DIR/assets" python3 - "$CITY_DIR" <<'PY' || rc=$?
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

from pack_binding import BindingError, resolve_bindings

city_dir = Path(sys.argv[1])
pack_dir = Path(os.environ.get("PACK_DIR", str(city_dir))).resolve()
gc_bin = os.environ.get("GC_BIN") or "gc"
fails = []
unverified = []

# Load actual compiled agent inventory (qualified_name preserves scope & binding provenance).
res = subprocess.run(
    [gc_bin, "agent", "list", "--city", str(city_dir), "--json"],
    capture_output=True, text=True
)
if res.returncode != 0:
    print(f"gc agent list failed: {(res.stderr or res.stdout).strip().splitlines()[0]}")
    print("Run 'gc <binding> validate' to inspect configuration errors.")
    sys.exit(2)

try:
    agent_data = json.loads(res.stdout)
except json.JSONDecodeError as e:
    print(f"gc agent list returned invalid JSON: {e}")
    print("Run 'gc agent list --json' to inspect the output.")
    sys.exit(2)
agents = agent_data.get("agents") or []

all_qualified = set()
city_targets = set()
rig_targets = {}
for a in agents:
    qn = a.get("qualified_name") or ""
    if not qn:
        continue
    all_qualified.add(qn)
    if "/" in qn:
        rig, local_qn = qn.split("/", 1)
        rig_targets.setdefault(rig, set()).add(local_qn)
    else:
        city_targets.add(qn)

# Determine actual import binding(s) from source provenance (covers URL imports).
try:
    bindings = resolve_bindings(city_dir, pack_dir, gc_bin)
except BindingError as e:
    print(f"Formulas check failed: cannot resolve this pack's import binding: {e}")
    print("Compare 'gc skill list --json' with 'gc agent list --json'; import the pack under one unshared binding.")
    sys.exit(2)
pack_bindings = bindings.prefixes()

def resolve_target_defaults(target, defaults):
    for _ in range(max(1, len(defaults))):
        resolved = re.sub(
            r"\{\{(\w+)\}\}|\{(\w+)\}",
            lambda match: defaults.get(match[1] or match[2], match[0]),
            target,
        )
        if resolved == target:
            break
        target = resolved
    return target

def validate_resolved_target(resolved, fname, sid, raw_rt):
    if "{" in resolved:
        unverified.append(f"{fname}:{sid}: dynamic gc.run_target={raw_rt!r} (partially resolved {resolved!r})")
        return
    if "/" in resolved:
        if resolved not in all_qualified:
            fails.append(f"{fname}:{sid}: unresolved qualified gc.run_target={raw_rt!r} (resolved {resolved!r})")
        return
    if resolved in city_targets:
        return
    if rig_targets:
        missing_rigs = sorted(rig for rig, targets in rig_targets.items() if resolved not in targets)
        if not missing_rigs:
            return
        fails.append(
            f"{fname}:{sid}: gc.run_target={raw_rt!r} (resolved {resolved!r}) missing in rig(s): {', '.join(missing_rigs)}"
        )
    else:
        fails.append(f"{fname}:{sid}: unresolved gc.run_target={raw_rt!r} (resolved {resolved!r})")

KNOWN_TOP_LEVEL_KEYS = {
    "formula", "description", "type", "version", "phase", "requires",
    "vars", "steps", "template", "composition", "compose", "advice", "pointcuts",
    "ext", "extends", "mixins", "metadata", "legs", "synthesis",
    "convergence", "output", "scope", "catalog", "contract", "pour",
}


def check_step_targets(steps, fname, defaults_list):
    for st in steps or []:
        sid = st.get("id", "<unnamed>")
        meta = st.get("metadata") or {}
        rt = meta.get("gc.run_target")
        if isinstance(rt, str) and rt:
            for defaults in defaults_list:
                resolved = resolve_target_defaults(rt, defaults)
                validate_resolved_target(resolved, fname, sid, rt)
        # Flag KindRalph containers carrying dead gc.run_target or description_file keys.
        if (meta.get("gc.kind") or "").lower() == "ralph" or isinstance(st.get("ralph"), dict):
            if rt:
                unverified.append(f"{fname}:{sid}: Ralph container ignores gc.run_target={rt!r}")
            if st.get("description_file"):
                unverified.append(f"{fname}:{sid}: Ralph container ignores description_file={st.get('description_file')!r}")
        # Flag description_file >4,096 B containing {{var}} placeholders (v1.5.1 stub limit).
        df = st.get("description_file")
        if isinstance(df, str) and df:
            df_path = (pack_dir / "formulas" / df).resolve()
            if df_path.is_file():
                df_raw = df_path.read_text(encoding="utf-8", errors="ignore")
                if len(df_raw.encode("utf-8")) > 4096 and re.search(r"\{\{\w+\}\}", df_raw):
                    unverified.append(f"{fname}:{sid}: description_file {df} >4096 B contains {{{{var}}}}")
        # Check paths in check or check.check
        chk = st.get("check")
        if isinstance(chk, dict):
            # Validate gc.failure_class when explicitly set on check/step metadata.
            fc = meta.get("gc.failure_class")
            if fc is not None and fc not in ("hard", "transient"):
                fails.append(f"{fname}:{sid}: invalid gc.failure_class={fc!r} (expected 'hard' or 'transient')")
            paths = []
            if isinstance(chk.get("path"), str):
                paths.append(chk["path"])
            if isinstance(chk.get("check"), dict) and isinstance(chk["check"].get("path"), str):
                paths.append(chk["check"]["path"])
            for pstr in paths:
                if "{{" in pstr or "$" in pstr:
                    fails.append(f"{fname}:{sid}: check path must not use unexpanded template/env vars ({pstr!r}); use .gc-scripts/checks/<name>")
                    continue
                if pstr.startswith(".gc-scripts/"):
                    p = (pack_dir / "overlay" / pstr).resolve()
                else:
                    p = Path(pstr)
                    if not p.is_absolute():
                        p = (city_dir / p).resolve()
                if not p.is_file():
                    fails.append(f"{fname}:{sid}: check script missing: {p}")
                elif not os.access(p, os.X_OK):
                    fails.append(f"{fname}:{sid}: check script not executable: {p}")
        # Recurse into children / loop.body
        if isinstance(st.get("children"), list):
            check_step_targets(st["children"], fname, defaults_list)
        if isinstance(st.get("loop"), dict) and isinstance(st["loop"].get("body"), list):
            check_step_targets(st["loop"]["body"], fname, defaults_list)

def check_scopes(scopes, step_ids, fname):
    if scopes is None:
        return
    if not isinstance(scopes, list) or not all(isinstance(s, dict) for s in scopes):
        fails.append(f"{fname}: [[scope]] must be a TOML array of tables")
        return
    for idx, sc in enumerate(scopes):
        sname = sc.get("name")
        if not isinstance(sname, str) or not sname.strip():
            fails.append(f"{fname}: scope[{idx}] missing non-empty name")
            sname = f"scope[{idx}]"
        body = sc.get("body")
        if not isinstance(body, str) or not body.strip():
            fails.append(f"{fname}: scope {sname!r} missing non-empty body step id")
        elif body not in step_ids:
            fails.append(f"{fname}: scope {sname!r} body {body!r} has no matching step")
        members = sc.get("members")
        if not isinstance(members, list) or not members or not all(isinstance(m, str) and m.strip() for m in members):
            fails.append(f"{fname}: scope {sname!r} must declare non-empty members list")
        else:
            for m in members:
                if m not in step_ids:
                    fails.append(f"{fname}: scope {sname!r} member {m!r} has no matching step")
        teardown = sc.get("teardown")
        if teardown is not None:
            if not isinstance(teardown, list) or not all(isinstance(t, str) and t.strip() for t in teardown):
                fails.append(f"{fname}: scope {sname!r} teardown must be a list of step ids")
            else:
                for t in teardown:
                    if t not in step_ids:
                        fails.append(f"{fname}: scope {sname!r} teardown {t!r} has no matching step")
        on_fail = sc.get("on_fail")
        if on_fail is not None and on_fail != "" and on_fail != "abort_scope":
            fails.append(f"{fname}: scope {sname!r} unsupported on_fail={on_fail!r} (expected 'abort_scope')")


fdir = pack_dir / "formulas"
formulas = sorted(fdir.glob("*.toml"))
if not formulas:
    fails.append("no formulas found in x-pack/formulas/")

for fp in formulas:
    raw = fp.read_text(encoding="utf-8")
    if str(city_dir) in raw:
        fails.append(f"{fp.name}: contains hardcoded {str(city_dir)} path")
    try:
        data = tomllib.loads(raw)
    except Exception as e:
        fails.append(f"{fp.name}: TOML parse error: {e}")
        continue
    unknown_keys = sorted(set(data.keys()) - KNOWN_TOP_LEVEL_KEYS)
    if unknown_keys:
        fails.append(f"{fp.name}: unknown v1.5.1 top-level key(s): {', '.join(unknown_keys)}")
    # Expansion substitution rewrites {name} only; {{name}} renders as {value}.
    if data.get("type") == "expansion":
        for ref in sorted(set(re.findall(r'^description_file = "([^"]+)"', raw, re.M))):
            body = (fp.parent / ref)
            if body.is_file() and re.search(r"\{\{\w+\}\}", body.read_text(encoding="utf-8")):
                fails.append(f"{fp.name}: {body.name} uses double-brace placeholders; expansion descriptions need {{name}}")
    if data.get("contract") == "graph.v2":
        fails.append(f"{fp.name}: uses legacy contract='graph.v2' instead of [requires]")
    req = data.get("requires") or {}
    if req.get("formula_compiler") != ">=2.0.0":
        fails.append(f"{fp.name}: missing [requires] formula_compiler = '>=2.0.0'")
    base_defaults = {}
    for name, definition in (data.get("vars") or {}).items():
        default = definition.get("default") if isinstance(definition, dict) else definition
        if isinstance(default, str):
            base_defaults[name] = default
    if "binding_prefix" in base_defaults and pack_bindings:
        defaults_list = [dict(base_defaults, binding_prefix=b) for b in pack_bindings]
    else:
        defaults_list = [base_defaults]
    steps = data.get("steps") or []
    templates = data.get("template") or []
    top_ids = {st.get("id") for st in (steps + templates) if isinstance(st, dict) and isinstance(st.get("id"), str)}
    check_scopes(data.get("scope"), top_ids, fp.name)
    check_step_targets(steps, fp.name, defaults_list)
    check_step_targets(templates, fp.name, defaults_list)

if fails:
    print(f"Formulas check failed ({len(fails)} issue(s)): " + "; ".join(fails[:3]))
    print("Update x-pack/formulas/*.toml to use [requires] formula_compiler='>=2.0.0', portable check paths, and valid qualified gc.run_target agents.")
    sys.exit(2)

if unverified:
    print(f"All {len(formulas)} local formulas valid, with {len(unverified)} unverified dynamic target(s): " + "; ".join(unverified[:3]))
    print("Verify dynamic gc.run_target variables have valid defaults or are validated at launch time.")
    sys.exit(10)

print(f"All {len(formulas)} local formulas valid (compiler >=2.0.0, portable check scripts, actual qualified targets verified across {len(rig_targets)} rig(s))")
PY

case "$rc" in
  0) exit 0 ;;
  10) exit 1 ;;
  2) exit 2 ;;
  *) printf '%s\n' "Doctor check crashed (exit $rc)." "Inspect the diagnostic output and repair the check." >&2; exit 2 ;;
esac
