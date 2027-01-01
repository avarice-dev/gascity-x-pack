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

city_dir = Path(sys.argv[1]).resolve()
pack_dir = Path(os.environ.get("PACK_DIR", str(city_dir))).resolve()
fails: list[str] = []
warns: list[str] = []

def rel_label(p: Path) -> str:
    pr = p.resolve()
    if pr.is_relative_to(city_dir):
        return str(pr.relative_to(city_dir))
    if pr.is_relative_to(pack_dir):
        return str(pr.relative_to(pack_dir))
    return str(pr)

# 1. No top-level .gc/ inside any overlay dir (gc internal/overlay/overlay.go skipRuntimeMirror unconditionally skips .gc/)
overlay_roots = [city_dir / "overlay", pack_dir / "overlay"]
for ov in overlay_roots:
    if not ov.is_dir():
        continue
    gc_sub = ov / ".gc"
    if gc_sub.exists() or gc_sub.is_symlink():
        fails.append(f"forbidden overlay subdir {rel_label(gc_sub)} (gc skipRuntimeMirror unconditionally skips .gc/)")

# 2. Validate per-provider/ directory names against builtin providers / city.toml [providers.*]
known_providers = {
    "claude", "antigravity", "codex", "gemini", "cursor",
    "copilot", "amp", "opencode", "auggie", "pi",
}
city_toml = city_dir / "city.toml"
if city_toml.is_file():
    try:
        cfg = tomllib.loads(city_toml.read_text())
        known_providers.update((cfg.get("providers") or {}).keys())
    except Exception as e:
        fails.append(f"cannot parse city.toml: {e}")

for ov in overlay_roots:
    pp = ov / "per-provider"
    if not pp.is_dir():
        continue
    for child in sorted(pp.iterdir()):
        if child.is_dir() and child.name not in known_providers:
            fails.append(f"unknown per-provider overlay dir: {rel_label(child)}")

# 3. Git-level checks (only when running in a live git repo, not an isolated scratch copy)
if (city_dir / ".git").exists():
    # 3a. Every file under the pack overlay/ must be tracked in git (no untracked overlay sources)
    ov_local = pack_dir / "overlay"
    if ov_local.is_dir():
        try:
            ov_git_path = str(ov_local.relative_to(city_dir))
        except ValueError:
            # Pack lives outside this repo (e.g. remote import): no city-git
            # tracking to verify against, so skip this check.
            ov_git_path = None
        if ov_git_path:
            res = subprocess.run(
                ["git", "-C", str(city_dir), "ls-files", "--others", "--exclude-standard", ov_git_path],
                capture_output=True, text=True,
            )
            for line in res.stdout.splitlines():
                line = line.strip()
                if line:
                    fails.append(f"untracked overlay source file: {line}")

    # 3b. Materialized root outputs must NOT be tracked in git
    for mat_rel in (".claude/settings.json", ".gc-scripts", ".claude/skills"):
        res = subprocess.run(
            ["git", "-C", str(city_dir), "ls-files", mat_rel],
            capture_output=True, text=True,
        )
        if res.stdout.strip():
            fails.append(f"materialized output must not be tracked in git: {mat_rel}")

# 4. No manual cp/ln -s of overlays or skills inside city/pack scripts
manual_cp_re = re.compile(
    r"(?:^|[;&|]\s*)(?:cp|install)\s+[^\n]*(?:x-pack(?:-multi)?/overlay/|\.claude/settings\.json)"
)
manual_ln_re = re.compile(
    r"(?:^|[;&|]\s*)ln\s+[^\n]*\.claude/skills"
)
for sdir in (pack_dir / "assets" / "scripts",):
    if not sdir.is_dir():
        continue
    for p in sorted(sdir.rglob("*")):
        if not p.is_file():
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if manual_cp_re.search(stripped):
                fails.append(f"{rel_label(p)}:{lineno}: manual overlay copy (let gc materialize overlays natively)")
            if manual_ln_re.search(stripped):
                fails.append(f"{rel_label(p)}:{lineno}: manual skills symlink (let gc materialize skills natively)")

# 5. Compare each scope-root projection with Gas City's catalog.
vendor_sinks = {
    "claude": ".claude/skills",
}
gc = os.environ.get("GC_BIN") or "gc"


def gc_json(*args):
    result = subprocess.run(
        [gc, "--city", str(city_dir), *args, "--json"], cwd=city_dir,
        capture_output=True, text=True, timeout=30, check=True,
    )
    return json.loads(result.stdout)


def provider_family(provider, providers):
    seen = set()
    while provider not in seen:
        seen.add(provider)
        base = providers.get(provider, {}).get("Base")
        if not base or base == f"builtin:{provider}":
            return provider
        provider = base.removeprefix("builtin:")
    raise ValueError(f"provider inheritance cycle at {provider}")


def inspect_sink(sink, expected, projected, running):
    if sink.is_symlink():
        fails.append(f"{sink}: skill directory is a symlink (-> {sink.readlink()})")
        return
    if not sink.is_dir():
        if sink.exists():
            fails.append(f"{sink}: skill directory is obstructed")
        elif projected and expected:
            (fails if running else warns).append(f"{sink}: missing scope projection")
        return

    manifest = sink / ".gc-skill-ownership.json"
    ownership = {}
    if manifest.is_file() and not manifest.is_symlink():
        try:
            ownership = json.loads(manifest.read_text())["targets"]
            if not isinstance(ownership, dict) or not all(
                isinstance(target, str) and Path(target).is_absolute() for target in ownership.values()
            ):
                raise ValueError("targets must map skill names to absolute paths")
        except (OSError, KeyError, TypeError, ValueError) as exc:
            fails.append(f"{manifest}: invalid ownership manifest ({exc})")
            ownership = {}
    elif projected and expected:
        (fails if running else warns).append(f"{manifest}: missing ownership manifest")

    children = {child.name: child for child in sink.iterdir()}
    for name, child in sorted(children.items()):
        if child.is_symlink() and not (child / "SKILL.md").is_file():
            fails.append(f"{child}: skill symlink does not resolve to a folder containing SKILL.md")
        if name in ownership and (
            not child.is_symlink() or child.resolve() != Path(ownership[name]).resolve()
        ):
            fails.append(f"{child}: link disagrees with the ownership manifest")
    for name in sorted(ownership.keys() - children.keys()):
        warns.append(f"{manifest}: stale record for {name} (link absent)")

    for name, sources in sorted(expected.items()):
        child = children.get(name)
        if child is None:
            (fails if running else warns).append(f"{sink / name}: missing skill projection")
        elif not child.is_symlink():
            fails.append(f"{child}: expected a Gas City skill symlink")
        elif not child.readlink().is_absolute():
            fails.append(f"{child}: Gas City skill symlinks must have absolute targets")
        elif child.resolve() not in sources:
            target = ", ".join(map(str, sorted(sources)))
            fails.append(f"{child}: wrong skill target (expected {target})")
        elif name not in ownership:
            warns.append(f"{child}: skill link has no ownership record")


def scope_roots(compiled):
    roots = {"": city_dir}
    roots.update({rig["Name"]: city_dir / rig["Path"] for rig in compiled["Rigs"] if rig.get("Path")})
    return roots


def inspect_scopes(compiled, status):
    online = status["running"] and not status.get("suspended", False)
    suspended = {rig["name"] for rig in status["rigs"] if rig.get("suspended")}
    runtime = compiled["Session"]["Provider"]
    roots = scope_roots(compiled)
    projections = {}
    for agent in compiled["Agents"]:
        if runtime not in ("", "tmux", "subprocess"):
            continue
        provider = agent["Provider"] or compiled["Workspace"]["Provider"]
        sink = vendor_sinks.get(provider_family(provider, compiled["Providers"]))
        scope = agent["Dir"] if agent["Scope"] != "city" and agent["Dir"] in roots else ""
        if agent["Session"] == "acp":
            if sink and not (roots[scope] / sink).is_dir():
                warns.append(f"{roots[scope]}: ACP-only scope lacks materialized {sink} (v1.5.1 skips skill materialization for session='acp')")
            continue
        if sink:
            projections.setdefault((scope, sink), []).append(agent)

    for scope, root in roots.items():
        if not root.is_dir():
            fails.append(f"{root}: configured scope directory is missing")
            continue
        flags = ["--rig", scope] if scope else []
        shared = {}
        if any(key[0] == scope for key in projections):
            for entry in gc_json(*flags, "skill", "list")["entries"] or []:
                target = (city_dir / entry["path"]).parent.resolve()
                shared.setdefault(entry["name"], set()).add(target)
        for relative in sorted(set(vendor_sinks.values())):
            agents = projections.get((scope, relative), [])
            expected = {name: sources.copy() for name, sources in shared.items()} if agents else {}
            # An agent-local skill may shadow a shared name in its provider's
            # sink. Accept both known sources in a sink shared by templates.
            for agent in agents:
                prompt = agent.get("PromptTemplate")
                if not prompt:
                    continue
                role = (city_dir / prompt).parent
                if role.name == agent["Name"] and role.parent.name == "agents":
                    for skill in (role / "skills").glob("*/SKILL.md"):
                        if not skill.parent.name.startswith((".", "_")):
                            expected.setdefault(skill.parent.name, set()).add(skill.parent.resolve())
            inspect_sink(root / relative, expected, bool(agents), online and scope not in suspended)
    return len(roots) - 1


def inspect_gc_scripts(compiled, status):
    # Formula check paths (.gc-scripts/checks/<name>) resolve at runtime against the
    # materialized scope tree (<city>/.gc-scripts or <rig>/.gc-scripts), not the source
    # overlay. Active scopes (city root or rigs with running agents) must have a complete
    # projection; idle rigs with no running sessions warn as pending gc materialization
    # until a session starts there (matching check-overlays-and-hooks).
    src_gc = pack_dir / "overlay" / ".gc-scripts"
    if not src_gc.is_dir():
        fails.append(f"{pack_dir}: source overlay .gc-scripts/ missing (cannot verify projections)")
        return
    active_scopes = set()
    if status.get("running") and not status.get("suspended"):
        active_scopes.add("")
    for agent in status.get("agents") or []:
        if agent.get("running"):
            qn = agent.get("qualified_name") or ""
            if "/" in qn:
                active_scopes.add(qn.split("/", 1)[0])
    for scope, root in scope_roots(compiled).items():
        if not root.is_dir():
            continue  # already reported by inspect_scopes
        mat_gc = root / ".gc-scripts"
        if not mat_gc.is_dir():
            if scope in active_scopes:
                fails.append(f"{root}: missing materialized .gc-scripts/ projection (expected {mat_gc})")
            else:
                warns.append(f"{root}: .gc-scripts/ pending gc materialization on next session start")
            continue
        for sp in sorted(p for p in src_gc.rglob("*") if p.is_file()):
            rel = sp.relative_to(src_gc)
            mp = mat_gc / rel
            if not mp.is_file():
                warns.append(f"{root}: .gc-scripts/{rel} pending gc materialization on next session start (expected {mp})")
            elif os.access(sp, os.X_OK) and not os.access(mp, os.X_OK):
                fails.append(f"{root}: .gc-scripts/{rel} not executable in materialized copy ({mp})")
        # Warn on unowned extra scripts materialized in .gc-scripts/ not present in pack overlay.
        src_rels = {str(p.relative_to(src_gc)) for p in src_gc.rglob("*") if p.is_file()}
        for mp in sorted(p for p in mat_gc.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
            mrel = str(mp.relative_to(mat_gc))
            if mrel not in src_rels:
                warns.append(f"{root}: unowned drift file .gc-scripts/{mrel}")


rigs_checked = 0
try:
    compiled = gc_json("config", "show")["config"]
    status = gc_json("status")
    rigs_checked = inspect_scopes(compiled, status)
    inspect_gc_scripts(compiled, status)
except (OSError, subprocess.SubprocessError, KeyError, TypeError, RuntimeError, ValueError) as exc:
    fails.append(f"cannot verify materialization: {exc}")

if fails:
    print(f"Materialization check failed ({len(fails)} issue(s)): " + "; ".join(fails))
    print("Keep sources under x-pack(?:-multi)?/overlay/ (never .gc/) and skills/, remove manual rig skill symlinks/copy scripts, and let gc materialize natively.")
    sys.exit(2)

if warns:
    print(f"Materialization OK with {len(warns)} warning(s) ({rigs_checked} rig(s) checked): " + "; ".join(warns))
    print("gc materializes skill sinks natively on supervisor tick / session start.")
    sys.exit(10)

print(f"Native overlay, .gc-scripts, and skill materialization clean ({rigs_checked} rig(s) checked)")
PY

case "$rc" in
  0) exit 0 ;;
  10) exit 1 ;;
  2) exit 2 ;;
  *) printf '%s\n' "Doctor check crashed (exit $rc)." "Inspect the diagnostic output and repair the check." >&2; exit 2 ;;
esac
