#!/usr/bin/env bash
set -euo pipefail

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-${GC_STORE_ROOT:-$(cd "$(dirname "$0")/../../.." && pwd)}}}"
export PACK_DIR="${GC_PACK_DIR:-$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)}"
APPLY=0
JSON_MODE=0

usage() {
  cat <<'EOF'
Usage: gc <binding> herdr-recover [--apply] [--json]

Scan startup delivery markers for this city in Gas City's Herdr runtime directory.
Compare Herdr panes with live Gas City sessions. Recovery requires a stalled
marker at least 15 seconds old and a pane that currently reports idle.
Confirmed orphaned markers (agent_not_found) older than 1 hour are eligible for
cleanup under --apply.

Options:
  --apply     Send one Enter to eligible panes and clear recovered/orphaned markers
  --json      Emit structured JSON output
  -h, --help  Show this help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --city)
      [ $# -ge 2 ] || { echo "herdr-recover: --city requires a directory" >&2; exit 2; }
      CITY_DIR="$2"; export GC_CITY="$CITY_DIR" GC_CITY_PATH="$CITY_DIR"; shift 2 ;;
    --city=*) CITY_DIR="${1#--city=}"; export GC_CITY="$CITY_DIR" GC_CITY_PATH="$CITY_DIR"; shift ;;
    --apply) APPLY=1; shift ;;
    --json) JSON_MODE=1; shift ;;
    *) echo "herdr-recover: unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

exec env PYTHONDONTWRITEBYTECODE=1 uv run --no-project python - "$CITY_DIR" "$APPLY" "$JSON_MODE" <<'PY'
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
import tomllib
from pathlib import Path

city_dir = Path(sys.argv[1]).resolve()
gc_bin = os.environ.get("GC_BIN") or "gc"
order_mode = os.environ.get("GC_HERDR_RECOVERY_ORDER") == "1"
apply_mode = sys.argv[2] == "1"
json_mode = sys.argv[3] == "1"

def config_at(path):
    try:
        return tomllib.loads(path.read_text())
    except FileNotFoundError:
        return {}

# The provider opens the city's own Herdr server, named by its workspace.
city_toml_path = city_dir / "city.toml"
if not city_toml_path.is_file():
    print(f"herdr-recover: city.toml not found at {city_toml_path}", file=sys.stderr)
    sys.exit(2)
try:
    site = config_at(city_dir / ".gc" / "site.toml")
    workspace = config_at(city_toml_path).get("workspace", {})
    herdr_session = site.get("workspace_name") or workspace.get("name") or city_dir.name
except (OSError, tomllib.TOMLDecodeError) as exc:
    print(f"herdr-recover: cannot load city identity: {exc}", file=sys.stderr)
    sys.exit(1)

# Gas City v1.5.1 providerStateDir and supervisor.RuntimeDir.
default_home = Path.home() / ".gc"
home_override = os.environ.get("GC_HOME", "").strip()
xdg_runtime = os.environ.get("XDG_RUNTIME_DIR")
if home_override and Path(home_override).resolve() != default_home.resolve():
    runtime_dir = Path(home_override)
elif xdg_runtime:
    runtime_dir = Path(xdg_runtime) / "gc"
else:
    runtime_dir = Path(home_override) if home_override else default_home
city_hash = hashlib.sha256(os.fsencode(city_dir)).hexdigest()[:8]
herdr_dir = runtime_dir / "herdr" / city_hash

def run_json(args, *, allow_empty=False):
    response = subprocess.run(args, capture_output=True, text=True, timeout=5)
    output = response.stdout.strip() or response.stderr.strip()
    if not output:
        if response.returncode == 0 and allow_empty:
            return {}
        raise ValueError(f"{args[0]} exited {response.returncode} without a response")
    payload = json.loads(output)
    if not isinstance(payload, dict):
        if response.returncode == 0 and isinstance(payload, list):
            return payload
        raise ValueError("unexpected JSON response")
    if error := payload.get("error"):
        raise ValueError(error.get("code", "command returned an error") if isinstance(error, dict) else "command returned an error")
    if response.returncode != 0:
        raise ValueError(f"{args[0]} exited {response.returncode}")
    return payload

def herdr(*args, allow_empty=False):
    return run_json(["herdr", "--session", herdr_session, *args], allow_empty=allow_empty)

errors = []
herdr_panes = []
gc_sessions = []
herdr_available = False
if not order_mode:
    try:
        panes = herdr("pane", "list")
        herdr_panes = panes if isinstance(panes, list) else panes["panes"] if "panes" in panes else panes["result"]["panes"]
        if not isinstance(herdr_panes, list):
            raise ValueError("expected a pane list")
        herdr_available = True
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
        errors.append(f"cannot list Herdr panes: {exc}")
        herdr_panes = []

    try:
        sessions = run_json([gc_bin, "session", "list", "--city", str(city_dir), "--json"])
        gc_sessions = sessions if isinstance(sessions, list) else sessions["sessions"]
        if not isinstance(gc_sessions, list):
            raise ValueError("expected a session list")
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
        errors.append(f"cannot list Gas City sessions: {exc}")
        gc_sessions = []

known_session_tokens = set()
known_session_cwds = set()
for s in gc_sessions:
    if not isinstance(s, dict):
        continue
    for k in ("id", "session_name", "name", "alias", "agent_name", "template", "pane_id", "herdr_pane_id"):
        v = s.get(k)
        if isinstance(v, str) and v:
            known_session_tokens.add(v)
    wd = s.get("work_dir")
    if isinstance(wd, str) and wd:
        known_session_cwds.add(os.path.realpath(wd))

phantoms = []
for p in herdr_panes if not errors else []:
    if not isinstance(p, dict):
        continue
    pid = str(p.get("pane_id") or p.get("id") or "")
    pname = str(p.get("name") or p.get("title") or "")
    prole = str((p.get("tokens") or {}).get("role") or "")
    pcwd = os.path.realpath(p["cwd"]) if isinstance(p.get("cwd"), str) and p.get("cwd") else ""
    if not pid:
        continue
    matched = (
        pid in known_session_tokens
        or (pname and pname in known_session_tokens)
        or (prole and prole in known_session_tokens)
        or (pcwd and pcwd in known_session_cwds)
    )
    if not matched:
        phantoms.append({"pane_id": pid, "role": prole, "name": pname})

# The provider writes "timestamp pane=<id> idle_wait=...: <error>".
# In v1.5.1 the error includes the multiline prompt before its final JSON.
marker_glob = "*/GC_HERDR_STARTUP_DELIVERY_UNCONFIRMED"
pane_pattern = re.compile(r"\bpane=([^\s]+)")
stall_pattern = re.compile(r'"code"\s*:\s*"agent_prompt_stalled"')

def marker_identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)

def recover_marker(path):
    entry = {
        "marker": str(path),
        "pane_id": "",
        "age_seconds": None,
        "agent_status": "unknown",
        "eligible": False,
        "recovered": False,
    }
    try:
        # Both entry points lock the marker inode before checking or sending.
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as marker:
            if apply_mode:
                try:
                    fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return entry
            info = os.fstat(marker.fileno())
            if not stat.S_ISREG(info.st_mode) or marker_identity(info) != marker_identity(path.lstat()):
                return None
            age = time.time() - info.st_mtime
            entry["age_seconds"] = round(age, 1)
            content = marker.read()
            match = pane_pattern.search(content.partition("\n")[0])
            if match is None:
                return entry
            pane_id = match.group(1)
            entry["pane_id"] = pane_id

            # Do not infer the reason from arbitrary text in the startup prompt.
            reason = content.rsplit("]: ", 1)[-1]
            if not stall_pattern.search(reason) and not reason.rstrip().endswith(": agent_prompt_stalled"):
                return entry
            if not (order_mode or herdr_available):
                return entry
            try:
                agent = herdr("agent", "get", pane_id)["result"]["agent"]
            except ValueError as exc:
                if str(exc) == "agent_not_found":
                    entry["agent_status"] = "not_found"
                    try:
                        orphan_age = int(os.environ.get("GC_HERDR_ORPHAN_AGE_SECONDS", "3600"))
                    except ValueError:
                        orphan_age = 3600
                    entry["eligible"] = age >= orphan_age
                    if entry["eligible"] and apply_mode:
                        if marker_identity(info) != marker_identity(path.lstat()):
                            raise ValueError("marker changed before orphan cleanup") from None
                        path.unlink()
                        entry["recovered"] = True
                    return entry
                raise
            if agent["pane_id"] != pane_id:
                raise ValueError("Herdr returned a different pane ID")
            entry["agent_status"] = agent["agent_status"]
            entry["eligible"] = entry["agent_status"] == "idle" and (order_mode or age >= 15)
            if entry["eligible"] and apply_mode:
                if marker_identity(info) != marker_identity(path.lstat()):
                    raise ValueError("marker changed before Enter")
                herdr("pane", "send-keys", pane_id, "Enter", allow_empty=True)
                if marker_identity(info) != marker_identity(path.lstat()):
                    raise ValueError("marker changed after Enter")
                path.unlink()
                entry["recovered"] = True
    except FileNotFoundError as exc:
        if exc.filename != str(path):
            entry["error"] = str(exc)
        else:
            return None
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
        entry["error"] = str(exc)
    return entry

markers = []
# Use the provider's exact two-level layout and do not follow symlinks across cities.
if not herdr_dir.is_symlink():
    for path in sorted(herdr_dir.glob(marker_glob)):
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            continue
        entry = recover_marker(path)
        if entry is not None:
            markers.append(entry)

if order_mode:
    for marker in markers:
        if "error" in marker:
            print(f"herdr-enter-recovery: {marker['marker']}: {marker['error']}", file=sys.stderr)
    sys.exit(1 if any("error" in marker for marker in markers) else 0)

has_drift = bool(errors) or bool(phantoms) or any(not m["recovered"] for m in markers)

out = {
    "ok": not has_drift,
    "mode": "apply" if apply_mode else "dry-run",
    "herdr_available": herdr_available,
    "markers": markers,
    "phantom_panes": phantoms,
    "errors": errors,
}

if json_mode:
    print(json.dumps(out, indent=2))
else:
    print(f"Herdr recover ({out['mode']}): {len(markers)} marker(s), {len(phantoms)} phantom pane(s)")
    for error in errors:
        print(f"  [ERROR] {error}")
    for m in markers:
        st = "RECOVERED" if m["recovered"] else ("ELIGIBLE" if m["eligible"] else "WAIT")
        print(f"  [{st}] pane={m['pane_id']} status={m['agent_status']} marker_age_seconds={m['age_seconds']}")
        if "error" in m:
            print(f"    {m['error']}")
    for ph in phantoms:
        print(f"  [PHANTOM] pane={ph['pane_id']} name={ph['name']} (not auto-killed)")

sys.exit(1 if has_drift else 0)
PY
