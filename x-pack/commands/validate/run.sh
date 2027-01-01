#!/usr/bin/env bash
set -euo pipefail

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-$(cd "$(dirname "$0")/../../.." && pwd)}}"
export PACK_DIR="${GC_PACK_DIR:-$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)}"
FAST_MODE=0
JSON_MODE=0

usage() {
  cat <<'EOF'
Usage: gc <binding> validate [--fast] [--json]

Validate city configuration in an isolated scratch copy, check shell script
syntax (shebang-aware), embedded Python and JSON overlays, and run doctor checks.
Full mode also runs shellcheck, ruff (F,E9,B), and the pack's verification suite (tests/run.py).

Options:
  --fast     Fast post-edit structural validation:
             scratch config validate + syntax/Python/JSON + 6 local doctor checks
  --json     Emit structured JSON output
  -h, --help Show this help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --city)
      [ $# -ge 2 ] || { echo "validate: --city requires a directory" >&2; exit 2; }
      CITY_DIR="$2"; export GC_CITY="$CITY_DIR" GC_CITY_PATH="$CITY_DIR"; shift 2 ;;
    --city=*) CITY_DIR="${1#--city=}"; export GC_CITY="$CITY_DIR" GC_CITY_PATH="$CITY_DIR"; shift ;;
    --fast) FAST_MODE=1; shift ;;
    --json) JSON_MODE=1; shift ;;
    *) echo "validate: unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

SCRATCH="$(mktemp -d /tmp/gc-validate.XXXXXX)"
trap 'rm -rf "$SCRATCH"' EXIT

# Copy city config and any local relative imported packs into isolated scratch copy
for item in city.toml pack.toml packs.lock agents; do
  if [ -e "${CITY_DIR}/${item}" ]; then
    cp -a "${CITY_DIR}/${item}" "${SCRATCH}/${item}"
  fi
done
if [ -f "${CITY_DIR}/.gc/site.toml" ]; then
  mkdir -p "${SCRATCH}/.gc"
  cp -a "${CITY_DIR}/.gc/site.toml" "${SCRATCH}/.gc/site.toml"
fi

PYTHONDONTWRITEBYTECODE=1 python3 - "$CITY_DIR" "$SCRATCH" "$FAST_MODE" "$JSON_MODE" <<'PY'
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

city_dir = Path(sys.argv[1]).resolve()
gc_bin = os.environ.get("GC_BIN") or "gc"
pack_dir = Path(os.environ.get("PACK_DIR", str(city_dir))).resolve()
scratch = Path(sys.argv[2]).resolve()
fast_mode = sys.argv[3] == "1"
json_mode = sys.argv[4] == "1"

def rel_label(p: Path) -> str:
    p_res = p.resolve()
    if p_res.is_relative_to(city_dir):
        return str(p_res.relative_to(city_dir))
    if p_res.is_relative_to(pack_dir):
        return str(p_res.relative_to(pack_dir))
    return str(p_res)

# Populate local relative [imports.*].source packs into scratch copy
pack_toml = city_dir / "pack.toml"
if pack_toml.is_file():
    try:
        pdata = tomllib.loads(pack_toml.read_text(encoding="utf-8"))
        for _name, spec in (pdata.get("imports") or {}).items():
            src = spec.get("source", "") if isinstance(spec, dict) else ""
            if not src or src.startswith(("http://", "https://", "git@", "ssh://")):
                continue
            src_path = (city_dir / src).resolve()
            if not src_path.exists():
                continue
            if src_path.is_relative_to(city_dir):
                dst = scratch / src_path.relative_to(city_dir)
                if not dst.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copytree(src_path, dst, symlinks=True)
    except Exception:
        pass

results = []
overall_rc = 0

def record(name: str, status: str, detail: str, rc: int):
    global overall_rc
    results.append({"check": name, "status": status, "detail": detail, "exit_code": rc})
    if status == "fail":
        overall_rc = 1

# 1. Scratch gc config show --validate
r = subprocess.run(
    [gc_bin, "config", "show", "--city", str(scratch), "--validate"],
    capture_output=True, text=True
)
if r.returncode == 0:
    warn_txt = r.stderr.strip()
    detail = "gc config show --validate passed in scratch copy"
    if warn_txt:
        detail += " (warnings: " + "; ".join(warn_txt.splitlines()[:3])[:300] + ")"
    record("config-validate", "pass", detail, 0)
else:
    err = (r.stderr or r.stdout).strip()
    record("config-validate", "fail", err[:600], r.returncode)

# 2. Shebang-aware syntax check across scripts (assets/scripts, commands, doctor, overlay/.gc-scripts)
syntax_fails = []
shell_scripts = []
for sub in ("assets/scripts", "commands", "doctor", "overlay/.gc-scripts"):
    base = pack_dir / sub
    if not base.is_dir():
        continue
    for p in sorted(base.rglob("*")):
        if not p.is_file() or p.name.endswith((".py", ".toml", ".md", ".json", ".yaml")):
            continue
        first = ""
        try:
            with p.open("r", encoding="utf-8", errors="ignore") as fh:
                first = fh.readline().strip()
        except Exception:
            continue
        if not first.startswith("#!") or "python" in first:
            continue
        shell = "bash" if "bash" in first else "sh"
        sr = subprocess.run([shell, "-n", str(p)], capture_output=True, text=True)
        shell_scripts.append(p)
        if sr.returncode != 0:
            rel = rel_label(p)
            syntax_fails.append(f"{rel}: {(sr.stderr or sr.stdout).strip().splitlines()[0]}")

if syntax_fails:
    record("script-syntax", "fail", "; ".join(syntax_fails[:5]), 1)
else:
    record("script-syntax", "pass", f"{len(shell_scripts)} shell scripts passed syntax check", 0)

# 2b. Compile Python, including heredoc and `python -c` blocks that `bash -n` skips
HEREDOC = re.compile(r"^[^\n#]*\bpython3?\b[^\n]*<<-?\s*(['\"])(\w+)\1[^\n]*\n(.*?)^\2$", re.M | re.S)
DASH_C = re.compile(r"\bpython3?\s+-c\s+'\n(.*?)\n'", re.S)
py_fails = []
py_files = []
embedded_py = []
for sub in ("assets", "commands", "doctor", "overlay/.gc-scripts", "skills"):
    base = pack_dir / sub
    if not base.is_dir():
        continue
    for p in sorted(base.rglob("*")):
        if not p.is_file() or p.name.endswith((".toml", ".md", ".json", ".yaml", ".pyc")):
            continue
        text = p.read_text(encoding="utf-8", errors="ignore")
        first = text.split("\n", 1)[0]
        if p.suffix == ".py" or (first.startswith("#!") and "python" in first):
            py_files.append(p)
            blocks = [text]
        else:
            blocks = [m[2] for m in HEREDOC.findall(text)] + DASH_C.findall(text)
            for block in blocks:
                embedded_py.append((rel_label(p), block))
        for block in blocks:
            try:
                compile(block, str(p), "exec")
            except (SyntaxError, ValueError) as e:
                py_fails.append(f"{rel_label(p)}: {e.__class__.__name__}: {e}")

checked_python = len(py_files) + len(embedded_py)
if py_fails:
    record("python-syntax", "fail", "; ".join(py_fails[:5]), 1)
else:
    record("python-syntax", "pass", f"{checked_python} Python files and embedded blocks compiled", 0)

# 3. JSON validity on all overlay JSON files
overlay_dir = pack_dir / "overlay"
json_targets = sorted(overlay_dir.rglob("*.json")) if overlay_dir.is_dir() else []
json_fails = []
if not json_targets:
    json_fails.append("no *.json files found under overlay/")
for jf in json_targets:
    try:
        json.loads(jf.read_text(encoding="utf-8"))
    except Exception as e:
        json_fails.append(f"{rel_label(jf)}: {e}")

if json_fails:
    record("overlay-json", "fail", "; ".join(json_fails), 1)
else:
    record("overlay-json", "pass", f"{len(json_targets)} overlay JSON files valid", 0)

# 4. Doctor checks
if fast_mode:
    fast_checks = [
        "check-city-wiring",
        "check-formulas",
        "check-agents-and-prompts",
        "check-overlays-and-hooks",
        "check-materialization",
        "check-secrets-and-paths",
    ]
    env = dict(os.environ)
    env["GC_CITY"] = str(city_dir)
    env["GC_CITY_PATH"] = str(city_dir)
    env["GC_PACK_DIR"] = str(pack_dir)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    for chk in fast_checks:
        script = pack_dir / "doctor" / chk / "run.sh"
        if not script.is_file():
            record(chk, "fail", f"missing {script}", 2)
            continue
        try:
            dr = subprocess.run([str(script)], capture_output=True, text=True, env=env)
        except OSError as e:
            record(chk, "fail", str(e), 2)
            continue
        out = "\n".join(s.strip() for s in (dr.stdout, dr.stderr) if s.strip())
        if dr.returncode == 0:
            record(chk, "pass", out.splitlines()[0] if out else "ok", 0)
        elif dr.returncode == 1:
            record(chk, "warn", out, 1)
        else:
            record(chk, "fail", out, dr.returncode)
else:
    # Full mode: shellcheck + ruff linting via city pyproject.toml (falling back to PATH)
    def find_linter(tool: str):
        if (city_dir / "pyproject.toml").is_file() and shutil.which("uv"):
            try:
                probe = subprocess.run(
                    ["uv", "run", "--project", str(city_dir), tool, "--version"],
                    capture_output=True, text=True, timeout=30,
                )
                if probe.returncode == 0:
                    return ["uv", "run", "--project", str(city_dir), tool]
            except (OSError, subprocess.SubprocessError):
                pass
        if shutil.which(tool):
            return [tool]
        return None

    sc_cmd = find_linter("shellcheck")
    if sc_cmd is None:
        record("shell-lint", "fail", "shellcheck is required for full validate (add shellcheck-py to pyproject.toml or install distro shellcheck)", 1)
    elif shell_scripts:
        try:
            sc = subprocess.run(
                [*sc_cmd, "-S", "warning", "-x", "--format=gcc", *[str(p) for p in shell_scripts]],
                capture_output=True, text=True, timeout=120,
            )
            if sc.returncode == 0:
                record("shell-lint", "pass", f"{len(shell_scripts)} shell scripts passed shellcheck (-S warning)", 0)
            else:
                lines = [ln for ln in (sc.stdout + "\n" + sc.stderr).splitlines() if ln.strip()]
                record("shell-lint", "fail", "\n".join(lines[:8])[:3000], sc.returncode)
        except (OSError, subprocess.TimeoutExpired) as e:
            record("shell-lint", "fail", str(e), 1)

    ruff_cmd = find_linter("ruff")
    lint_py_files = list(py_files)
    tests_dir = pack_dir / "tests"
    if tests_dir.is_dir():
        lint_py_files.extend(sorted(tests_dir.glob("*.py")))
    if ruff_cmd is None:
        record("python-lint", "fail", "ruff is required for full validate (add ruff to pyproject.toml or install on PATH)", 1)
    elif lint_py_files or embedded_py:
        try:
            with tempfile.TemporaryDirectory(prefix="gc-ruff.") as rtd:
                rtd_path = Path(rtd)
                embed_map = {}
                targets = [str(p) for p in lint_py_files]
                for idx, (label, block) in enumerate(embedded_py):
                    ef = rtd_path / f"embed_{idx}.py"
                    ef.write_text(block, encoding="utf-8")
                    embed_map[str(ef)] = f"{label} (embedded)"
                    targets.append(str(ef))
                rf = subprocess.run(
                    [*ruff_cmd, "check", "--no-cache", "--select", "F,E9,B", "--output-format", "concise", *targets],
                    capture_output=True, text=True, timeout=120,
                )
                if rf.returncode == 0:
                    record(
                        "python-lint", "pass",
                        f"{len(lint_py_files)} Python files and {len(embedded_py)} embedded blocks passed ruff (F,E9,B)", 0,
                    )
                else:
                    out = (rf.stdout + "\n" + rf.stderr).strip()
                    for src, lbl in embed_map.items():
                        out = out.replace(src, lbl)
                    lines = [ln for ln in out.splitlines() if ln.strip()]
                    record("python-lint", "fail", "\n".join(lines[:8])[:3000], rf.returncode)
        except (OSError, subprocess.TimeoutExpired) as e:
            record("python-lint", "fail", str(e), 1)

    # Full mode: offline pack verification suite (tests/run.py, isolated /tmp fixtures)
    suite = pack_dir / "tests" / "run.py"
    try:
        pt = subprocess.run(
            ["uv", "run", "--no-project", "--script", str(suite), "-q"],
            capture_output=True, text=True, timeout=900,
        )
        lines = (pt.stdout + "\n" + pt.stderr).strip().splitlines()
        if pt.returncode == 0:
            keep = [ln for ln in lines if ln.startswith(("Ran ", "OK"))] or lines[-1:]
        else:
            # The suite ends with one "- <finding>" line per failure.
            keep = [ln for ln in lines if ln.startswith(("Ran ", "FAILED", "- "))] or lines[-5:]
        record(
            "pack-tests", "pass" if pt.returncode == 0 else "fail",
            "\n".join(keep)[:3000] or f"{suite.name} -q produced no output", pt.returncode,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        record("pack-tests", "fail", str(e), 1)

    # Full mode: run live gc doctor, handling explicitly stopped city gracefully
    sup_stopped = False
    try:
        st = subprocess.run(
            [gc_bin, "status", "--city", str(city_dir), "--json"],
            capture_output=True, text=True, timeout=30,
        )
        if st.returncode == 0 and st.stdout.strip():
            st_data = json.loads(st.stdout)
            reported_city = (
                st_data.get("city_path") or (st_data.get("workspace") or {}).get("path")
                if isinstance(st_data, dict) else None
            )
            if (
                isinstance(st_data, dict)
                and st_data.get("ok") is True
                and st_data.get("running") is False
                and isinstance(reported_city, str)
                and reported_city.strip()
                and Path(reported_city).resolve() == city_dir.resolve()
            ):
                sup_stopped = True
    except (OSError, subprocess.SubprocessError, ValueError):
        sup_stopped = False
    dr = subprocess.run(
        [gc_bin, "doctor", "--city", str(city_dir), "--json"],
        capture_output=True, text=True,
    )
    # Audited v1.6.0 doctor checks — none are supervisor-only, so all stay enforced when stopped:
    # bd-version-range, bd-schema, shared-bead-store, legacy-delivery, daemon-session-reconciler,
    # v2-demand-ready, mcp-adoption, dolt-compact-state, scale-check-work-query-correspondence,
    # work-store-full-scan.
    STOPPED_CITY_CHECKS = {
        "controller",
        "supervisor-http-api",
        "supervisor-unit-ownership",
        "agent-sessions",
        "zombie-sessions",
        "orphan-sessions",
    }
    doc_payload = None
    try:
        parsed = json.loads(dr.stdout) if dr.stdout.strip() else None
        if isinstance(parsed, dict) and isinstance(parsed.get("results"), list):
            doc_payload = parsed
    except ValueError:
        doc_payload = None

    if doc_payload is None:
        raw_lines = (dr.stdout + "\n" + dr.stderr).strip().splitlines()
        detail = "; ".join(raw_lines[-5:]) if raw_lines else "gc doctor --json returned unparseable output"
        record("gc-doctor", "fail", detail, dr.returncode or 1)
    else:
        doc_results = [r for r in doc_payload["results"] if isinstance(r, dict)]
        passed_n = doc_payload.get("passed", sum(1 for r in doc_results if r.get("status") == "ok"))
        warned_n = doc_payload.get("warned", sum(1 for r in doc_results if r.get("status") == "warning"))
        failed_n = doc_payload.get("failed", sum(1 for r in doc_results if r.get("status") == "error"))
        summary = f"{passed_n} passed, {warned_n} warnings, {failed_n} failed"
        warn_items = [
            f"{r.get('name', '?')}: {r.get('message', '')}".strip(": ")
            for r in doc_results if r.get("status") == "warning"
        ]
        fail_items = [r for r in doc_results if r.get("status") == "error"]
        if dr.returncode == 0 and not fail_items:
            if warn_items:
                detail = f"{summary} | warnings: " + "; ".join(warn_items[:8])
                if len(warn_items) > 8:
                    detail += f" (+{len(warn_items) - 8} more)"
                record("gc-doctor", "pass", detail, 0)
            else:
                record("gc-doctor", "pass", summary, 0)
        elif (
            sup_stopped
            and fail_items
            and all(isinstance(r.get("name"), str) and r["name"] in STOPPED_CITY_CHECKS for r in fail_items)
        ):
            fail_names = [f"{r.get('name', '?')}: {r.get('message', '')}".strip(": ") for r in fail_items]
            record("gc-doctor", "skipped_stopped", "city supervisor stopped (" + "; ".join(fail_names[:5]) + ")", 0)
        else:
            fail_desc = [f"{r.get('name', '?')}: {r.get('message', '')}".strip(": ") for r in fail_items]
            detail = "; ".join(fail_desc[:5]) if fail_desc else summary
            record("gc-doctor", "fail", detail, dr.returncode or 1)

if json_mode:
    print(json.dumps({
        "ok": overall_rc == 0,
        "mode": "fast" if fast_mode else "full",
        "checks": results,
    }, indent=2))
else:
    for item in results:
        tag = item["status"].upper()
        print(f"[{tag}] {item['check']}: {item['detail']}")

sys.exit(overall_rc)
PY
