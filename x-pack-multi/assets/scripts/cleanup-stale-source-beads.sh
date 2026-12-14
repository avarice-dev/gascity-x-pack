#!/usr/bin/env bash
# cleanup-stale-source-beads — zero-token janitor for orphaned source beads and
# synthetic "input convoy for <id>" wrappers left OPEN after attached workflows
# have closed. Shares eligibility rules (lib_cleanup_eligibility.py) and live
# cross-store protections (cleanup_stores.py) with `workflow-cleanup`.
# Exits nonzero if any rig could not be checked or any close failed.
set -euo pipefail

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
ASSETS_DIR="$(dirname "$SCRIPT_DIR")"
CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-${GC_STORE_ROOT:-.}}}"

if ! command -v uv >/dev/null 2>&1; then
    echo "cleanup-stale-source-beads: uv is required" >&2
    exit 1
fi

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ASSETS_DIR:$SCRIPT_DIR" uv run --no-project python - \
    "$CITY_DIR" "${GC_STALE_SOURCE_MIN_AGE_SECONDS:-600}" "$(dirname "$ASSETS_DIR")" <<'PY'
import json
import os
import subprocess
import sys
from pathlib import Path

from city_dolt import database, endpoint
from cleanup_stores import (
    city_scopes,
    failed_workflow_references,
    live_workflow_references,
    load_scope_beads,
    pack_formula_names,
)
from lib_cleanup_eligibility import find_eligible_cleanup_targets
from pack_binding import BindingError, resolve_bindings

PREFIX = "cleanup-stale-source-beads"
city_dir = Path(sys.argv[1]).resolve()
min_age = int(sys.argv[2])
pack_dir = Path(sys.argv[3]).resolve()
gc_bin = os.environ.get("GC_BIN") or "gc"
failures = []


def gc(*args):
    res = subprocess.run(
        [gc_bin, "--city", str(city_dir), *args], capture_output=True, text=True, timeout=30,
    )
    if res.returncode:
        raise RuntimeError(f"gc {' '.join(args[:3])}: {(res.stderr or res.stdout).strip()}")
    return res.stdout


try:
    host, port = endpoint(city_dir)
    scopes = city_scopes(city_dir)
    paths = dict(scopes)
    owned_formulas = pack_formula_names(pack_dir)
    bindings = resolve_bindings(city_dir, pack_dir, gc_bin)
    owned_prefixes = set(bindings.prefixes())
    rigs = [
        r["name"] for r in json.loads(gc("rig", "list", "--json")).get("rigs") or []
        if r.get("name") and not r.get("hq") and not r.get("suspended")
    ]
except (BindingError, OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as e:
    print(f"{PREFIX}: cannot enumerate rigs or resolve pack bindings: {e}", file=sys.stderr)
    sys.exit(1)


def eligible(rig):
    """Targets in one rig, protected by open and failed work in every store."""
    protected = live_workflow_references(scopes, host, port)
    failed = failed_workflow_references(scopes, host, port)
    beads = load_scope_beads(host, port, database(paths[rig], host, port))
    convoys, sources, _ = find_eligible_cleanup_targets(
        beads,
        min_age,
        protected_ids=protected,
        owned_formulas=owned_formulas,
        owned_prefixes=owned_prefixes,
        failed_source_ids=failed,
    )
    return convoys, sources


for rig in rigs:
    try:
        convoys, sources = eligible(rig)
        failed_convoys = set()
        for item in convoys + sources:
            bid = item["id"]
            if item["kind"] == "source_bead" and any(c in failed_convoys for c in item.get("convoy_ids", [])):
                failures.append(f"{rig}/{bid}: skipped source close because a synthetic convoy failed to close")
                continue
            # Fresh eligibility re-check right before mutation.
            fresh_c, fresh_s = eligible(rig)
            fresh_map = {x["id"]: x["reason"] for x in fresh_c + fresh_s}
            reason = fresh_map.get(bid)
            if reason is None:
                continue
            try:
                gc("bd", "--rig", rig, "close", bid, "--reason", reason)
                print(f"{PREFIX}: closed {rig}/{bid} ({reason})")
            except (RuntimeError, subprocess.SubprocessError) as e:
                if item["kind"] == "synthetic_convoy":
                    failed_convoys.add(bid)
                failures.append(f"{rig}/{bid}: close failed: {e}")
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as e:
        failures.append(f"{rig}: {e}")

for failure in failures:
    print(f"{PREFIX}: {failure}", file=sys.stderr)
sys.exit(1 if failures else 0)
PY
