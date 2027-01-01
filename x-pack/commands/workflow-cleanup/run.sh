#!/usr/bin/env bash
set -euo pipefail

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-$(cd "$(dirname "$0")/../../.." && pwd)}}"
export PACK_DIR="${GC_PACK_DIR:-$(CDPATH='' cd -- "$(dirname "$0")/../.." && pwd)}"
APPLY=0
RIG_FILTER=""
JSON_MODE=0

usage() {
  cat <<'EOF'
Usage: gc <binding> workflow-cleanup [--apply] [--rig <name>] [--json]

Safe, idempotent cleanup (dry-run by default):
  1. Orphaned source anchors / convoys whose workflow root closed >= 30m ago
  2. Stale gc.routed_to naming this pack's pools on closed beads and open workflows
     (skipped with a refusal when this pack's import binding is ambiguous)
  3. Closed-bead worktrees (refuses dirty, unmerged, or active-session worktrees)
  4. Stuck in_progress wisps >= 6h old with no live session

Worktree and wisp cleanup require a running city controller and a complete session census.

Options:
  --apply        Apply safe mutations (default is dry-run)
  --rig <name>   Restrict to one rig (or hq)
  --json         Emit structured JSON output
  -h, --help     Show this help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --city)
      [ $# -ge 2 ] && [ -n "$2" ] || { echo "workflow-cleanup: --city requires a non-empty directory" >&2; exit 2; }
      CITY_DIR="$2"; export GC_CITY="$CITY_DIR" GC_CITY_PATH="$CITY_DIR"; shift 2 ;;
    --city=*)
      CITY_DIR="${1#--city=}"
      [ -n "$CITY_DIR" ] || { echo "workflow-cleanup: --city requires a non-empty directory" >&2; exit 2; }
      export GC_CITY="$CITY_DIR" GC_CITY_PATH="$CITY_DIR"; shift ;;
    --apply) APPLY=1; shift ;;
    --json) JSON_MODE=1; shift ;;
    --rig)
      [ $# -ge 2 ] || { echo "workflow-cleanup: --rig requires a name" >&2; exit 2; }
      RIG_FILTER="$2"; shift 2 ;;
    --rig=*) RIG_FILTER="${1#--rig=}"; shift ;;
    *) echo "workflow-cleanup: unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

rc=0
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$PACK_DIR/assets" python3 - "$CITY_DIR" "$APPLY" "$RIG_FILTER" "$JSON_MODE" <<'PY' || rc=$?
import json
import os
import re
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path

from city_dolt import database, endpoint
from cleanup_stores import (
    WORKFLOW_KIND, across_tables, city_scopes, dolt_sql,
    failed_workflow_references, graph_sqlite_path, live_workflow_references,
    load_graph_beads, load_scope_beads, pack_formula_names, parse_meta,
)
from pack_binding import BindingError, resolve_bindings

city_dir = Path(sys.argv[1]).resolve()
pack_dir = Path(os.environ.get("PACK_DIR", str(city_dir))).resolve()
gc_bin = os.environ.get("GC_BIN") or "gc"
host, port = endpoint(city_dir)
has_graph_store = graph_sqlite_path(city_dir) is not None
apply_mode = sys.argv[2] == "1"
rig_filter = sys.argv[3]
json_mode = sys.argv[4] == "1"

def run_bd(scope_name: str, args: list[str]):
    cmd = [gc_bin, "bd", "--city", str(city_dir)]
    if scope_name != "hq":
        cmd += ["--rig", scope_name]
    result = subprocess.run(cmd + args, capture_output=True, text=True, timeout=15)
    return result.returncode == 0, (result.stderr.strip() or result.stdout.strip())

def parse_ts(s):
    if not s or not isinstance(s, str):
        return None
    s = s.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None

rig_default_branch = {}
city_toml = city_dir / "city.toml"
if city_toml.is_file():
    for _r in (tomllib.loads(city_toml.read_text()).get("rigs") or []):
        if _r.get("name"):
            rig_default_branch[_r["name"]] = _r.get("default_branch") or "main"

scopes = city_scopes(city_dir)

all_scopes = scopes
if rig_filter:
    scopes = [sc for sc in scopes if sc[0] == rig_filter]
    if not scopes:
        print(f"workflow-cleanup: unknown rig '{rig_filter}'", file=sys.stderr)
        sys.exit(2)

def gc_json(args):
    result = subprocess.run(
        [gc_bin, *args, "--city", str(city_dir), "--json"],
        capture_output=True, text=True, timeout=30,
    )
    label = "gc " + " ".join(args)
    if result.returncode:
        raise ValueError(f"{label} exited {result.returncode}: {result.stderr.strip()}")
    data = json.loads(result.stdout)
    if not isinstance(data, dict) or data.get("schema_version") != "1" or data.get("ok") is not True:
        raise ValueError(f"{label} returned an invalid or unsuccessful result")
    return data

def session_census():
    # A host-wide process match can report another city or the invoking shell.
    status = gc_json(["status"])
    status_path = status.get("city_path")
    if (not isinstance(status_path, str) or not os.path.isabs(status_path)
            or os.path.realpath(status_path) != os.path.realpath(city_dir)):
        raise ValueError("city status did not identify the requested city")
    controller = status.get("controller")
    if not isinstance(controller, dict) or controller.get("running") is not True:
        raise ValueError("city controller is not running or its state is unknown")
    health = status.get("health")
    if not isinstance(health, dict) or health.get("usable") is not True or health.get("degraded") is not False:
        raise ValueError("city status is degraded or its health is unknown")

    census = gc_json(["session", "list"])
    sessions = census.get("sessions")
    if census.get("filters") != {} or not isinstance(sessions, list):
        raise ValueError("expected an unfiltered session array")

    ids = set()
    identities = set()
    work_dirs = set()
    launcher_dirs = set()
    counts = {"total": len(sessions), "active": 0, "suspended": 0, "closed": 0}
    for index, session in enumerate(sessions, start=1):
        if not isinstance(session, dict):
            raise ValueError(f"invalid session record {index}")
        sid = session.get("id")
        template = session.get("template")
        state = session.get("state")
        closed = session.get("closed")
        if (not isinstance(sid, str) or not sid.strip() or sid in ids
                or not isinstance(template, str) or not template.strip()
                or not isinstance(state, str) or type(closed) is not bool
                or closed != (state in ("", "closed")) or state != state.strip()):
            raise ValueError(f"invalid or duplicate session record {index}")
        ids.add(sid)
        if closed:
            counts["closed"] += 1
            continue
        if state in ("active", "suspended"):
            counts[state] += 1

        for key in ("id", "session_name", "name", "alias", "template", "agent_name", "session_key"):
            value = session.get(key, "")
            if not isinstance(value, str):
                raise ValueError(f"invalid {key} in session {sid}")
            if value:
                identities.add(value)
        for key in ("work_dir", "worker_dir"):
            value = session.get(key, "")
            if not isinstance(value, str) or (value and (not os.path.isabs(value) or "\0" in value)):
                raise ValueError(f"invalid {key} in session {sid}")
            if value:
                work_dirs.add(os.path.realpath(value))
        worker_dir = session.get("worker_dir")
        if not worker_dir:
            if not session.get("work_dir"):
                raise ValueError(f"missing working directory in session {sid}")
            # The legacy work_dir may be the rig launcher checkout while
            # the worker uses a nested implementation worktree.
            launcher_dirs.add(os.path.realpath(session["work_dir"]))

    summary = census.get("summary")
    if not isinstance(summary, dict) or any(
        type(summary.get(key)) is not int or summary[key] != count for key, count in counts.items()
    ):
        raise ValueError("session summary does not match the listed records")
    status_summary = status.get("summary")
    if not isinstance(status_summary, dict) or any(
        type(status_summary.get(f"{state}_sessions", 0)) is not int
        or status_summary.get(f"{state}_sessions", 0) != counts[state]
        for state in ("active", "suspended")
    ):
        raise ValueError("city status and session list disagree on session counts")
    return identities, work_dirs, launcher_dirs

now = datetime.now(timezone.utc)
actions = []
refusals = []
notes = []
try:
    live_identities, live_cwds, launcher_dirs = session_census()
    census_ok = True
except (OSError, subprocess.SubprocessError, ValueError) as e:
    census_ok = False
    refusals.append(f"session census unavailable or incomplete ({e}); skipped worktree and stuck-wisp cleanup")

try:
    protected_ids = live_workflow_references(all_scopes, host, port, city_dir=city_dir)
except (OSError, subprocess.SubprocessError, ValueError, RuntimeError, KeyError) as e:
    print(f"workflow-cleanup: cannot verify live workflow references: {e}", file=sys.stderr)
    sys.exit(2)

try:
    bindings = resolve_bindings(city_dir, pack_dir, gc_bin)
except BindingError as e:
    bindings = None
    refusals.append(f"cannot resolve this pack's import binding ({e}); skipped stale gc.routed_to cleanup")

for sname, spath in scopes:
    try:
        db = database(spath, host, port)
        scripts_dir = str(pack_dir / "assets" / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from lib_cleanup_eligibility import find_eligible_cleanup_targets

        # 1. Shared eligibility: synthetic convoys only, passing workflows only for source beads.
        owned_formulas = pack_formula_names(pack_dir)
        owned_prefixes = set(bindings.prefixes()) if bindings else None
        failed_source_ids = failed_workflow_references(all_scopes, host, port, city_dir=city_dir)
        scope_dolt_ids = {
            r["id"] for r in across_tables(host, port, db, "id", "1=1", root=spath, city=city_dir)
            if r.get("id")
        }
        convoys_elig, sources_elig, elig_refusals = (
            find_eligible_cleanup_targets(
                load_scope_beads(host, port, db, city_dir=city_dir, scope_name=sname, scope_path=spath),
                min_age_seconds=1800,
                protected_ids=protected_ids,
                now_ts=now.timestamp(),
                owned_formulas=owned_formulas,
                owned_prefixes=owned_prefixes,
                failed_source_ids=failed_source_ids,
            )
            if bindings
            else ([], [], [f"{sname}: skipped orphan/source cleanup because pack binding is unresolved"])
        )
        for ref in elig_refusals:
            ref_id = ref.split(":", 1)[0]
            if sname == "hq" or not has_graph_store or ref_id in scope_dolt_ids:
                refusals.append(f"{sname}:{ref}")

        failed_convoys = set()
        for item in convoys_elig + sources_elig:
            cid = item["id"]
            if sname != "hq" and has_graph_store and cid not in scope_dolt_ids:
                continue
            wf_root = item["workflow_ids"][0] if item["workflow_ids"] else ""
            act = {
                "kind": f"close_{item['kind']}",
                "scope": sname,
                "id": cid,
                "workflow_root": wf_root,
                "applied": False,
            }
            if apply_mode:
                if item["kind"] == "source_bead" and any(c in failed_convoys for c in item.get("convoy_ids", [])):
                    refusals.append(f"{sname}:{cid}: skipped source close because a synthetic convoy failed to close")
                    continue
                # Fresh eligibility re-check right before mutating.
                fresh_protected = live_workflow_references(all_scopes, host, port, city_dir=city_dir)
                fresh_failed = failed_workflow_references(all_scopes, host, port, city_dir=city_dir)
                fresh_c, fresh_s, _ = find_eligible_cleanup_targets(
                    load_scope_beads(host, port, db, city_dir=city_dir, scope_name=sname, scope_path=spath),
                    min_age_seconds=1800,
                    protected_ids=fresh_protected,
                    now_ts=datetime.now(timezone.utc).timestamp(),
                    owned_formulas=owned_formulas,
                    owned_prefixes=owned_prefixes,
                    failed_source_ids=fresh_failed,
                )
                fresh_ids = {x["id"] for x in (fresh_c + fresh_s)}
                if cid not in fresh_ids:
                    refusals.append(f"{sname}:{cid}: no longer eligible on fresh pre-mutation check; skipped")
                    continue
                ok, msg = run_bd(sname, ["close", cid, "--reason", item["reason"]])
                act["applied"] = ok
                if not ok:
                    if item["kind"] == "synthetic_convoy":
                        failed_convoys.add(cid)
                    act["error"] = msg
                    refusals.append(f"{sname}:{cid}: close failed: {msg}")
            actions.append(act)

        # 2. Stale gc.routed_to pointing to THIS pack's worker agents on closed beads & open workflows.
        # For open workflow roots without gc.execution_routed_to, migrate gc.routed_to -> gc.execution_routed_to
        # (matching workflow-hygiene.sh) so the workflow's only route is never erased.
        def _dolt_stale_rt(db=db, spath=spath):
            return [
                {**r, "_source": "dolt"}
                for r in across_tables(
                    host, port, db,
                    """id, status,
                    JSON_UNQUOTE(JSON_EXTRACT(metadata, '$."gc.routed_to"')) AS rt,
                    COALESCE(JSON_UNQUOTE(JSON_EXTRACT(metadata, '$."gc.execution_routed_to"')), '') AS ert,
                    COALESCE(JSON_UNQUOTE(JSON_EXTRACT(metadata, '$."gc.kind"')), '') AS kind""",
                    f"""(status = 'closed' OR {WORKFLOW_KIND})
                    AND COALESCE(JSON_UNQUOTE(JSON_EXTRACT(metadata, '$."gc.routed_to"')), '') != ''""",
                    root=spath, city=city_dir,
                )
            ]

        def _graph_stale_rt():
            out_rows = []
            for g in load_graph_beads(city_dir):
                meta = g["metadata"]
                rt = str(meta.get("gc.routed_to") or "").strip()
                kind = str(meta.get("gc.kind") or "").strip()
                if rt and (g["status"] == "closed" or kind == "workflow"):
                    out_rows.append({
                        "id": g["id"],
                        "status": g["status"],
                        "rt": rt,
                        "ert": str(meta.get("gc.execution_routed_to") or "").strip(),
                        "kind": kind,
                        "_source": "graph",
                    })
            return out_rows

        stale_by_id = {r["id"]: r for r in _dolt_stale_rt()}
        if sname == "hq" and has_graph_store:
            for r in _graph_stale_rt():
                stale_by_id[r["id"]] = r
        stale_rt_candidates = list(stale_by_id.values())
        scope = None if sname == "hq" else sname
        stale_rt = [
            row for row in stale_rt_candidates
            if bindings and bindings.owns((row.get("rt") or "").strip(), scope)
        ]
        for row in stale_rt:
            bid = row["id"]
            old_rt = (row.get("rt") or "").strip()
            row_source = row.get("_source", "dolt")
            act = {
                "kind": "clear_stale_routed_to",
                "scope": sname,
                "id": bid,
                "old_routed_to": old_rt,
                "applied": False,
            }
            if apply_mode:
                # Re-read live status and route metadata right before mutating.
                fresh_pool = _graph_stale_rt() if row_source == "graph" else _dolt_stale_rt()
                fresh_rows = [r for r in fresh_pool if r.get("id") == bid]
                if not fresh_rows:
                    continue
                live_row = fresh_rows[0]
                live_status = str(live_row.get("status") or "").strip()
                live_rt = str(live_row.get("rt") or "").strip()
                live_ert = str(live_row.get("ert") or "").strip()
                live_kind = str(live_row.get("kind") or "").strip()
                if not live_rt or not (bindings and bindings.owns(live_rt, scope)):
                    continue
                update_cmd = ["update", bid]
                if live_status:
                    update_cmd.append(f"--if-status={live_status}")
                if live_status != "closed" and live_kind == "workflow" and not live_ert:
                    update_cmd.extend(["--set-metadata", f"gc.execution_routed_to={live_rt}"])
                update_cmd.extend(["--set-metadata", "gc.routed_to="])
                ok, msg = run_bd(sname, update_cmd)
                act["applied"] = ok
                if not ok:
                    act["error"] = msg
                    refusals.append(f"{sname}:{bid}: clear gc.routed_to failed: {msg}")
            actions.append(act)

        # 3. Closed-bead worktrees
        if census_ok and sname != "hq":
            # <git-common-dir>/gc-worktrees, plus the older <rig>/worktrees location.
            wt_roots = [spath / "worktrees"]
            common = subprocess.run(
                ["git", "-C", str(spath), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                capture_output=True, text=True,
            )
            if common.returncode == 0:
                wt_roots.append(Path(common.stdout.strip()) / "gc-worktrees")
            wt_dirs = sorted(p for root in wt_roots if root.is_dir() for p in root.iterdir() if p.is_dir())
            if wt_dirs:
                closed_set = {r["id"] for r in across_tables(host, port, db, "id", "status = 'closed'", root=spath, city=city_dir)}
                live_set = {r["id"] for r in across_tables(host, port, db, "id", "status != 'closed'", root=spath, city=city_dir)}
                if has_graph_store:
                    for g in load_graph_beads(city_dir):
                        if g["status"] == "closed":
                            closed_set.add(g["id"])
                        else:
                            live_set.add(g["id"])
                            closed_set.discard(g["id"])
                closed_ids = sorted(closed_set)
                live_ids = sorted(live_set)
                def _matches_bead_id(name: str, bid: str) -> bool:
                    # Treat '.' as part of bead IDs so closed parent ab-123 never matches live child ab-123.1.
                    return re.search(rf"(?<![a-zA-Z0-9.]){re.escape(bid)}(?![a-zA-Z0-9.])", name) is not None
                for wtd in wt_dirs:
                    if any(_matches_bead_id(wtd.name, lid) for lid in live_ids):
                        continue
                    matched_id = None
                    for cid in closed_ids:
                        if cid in protected_ids:
                            continue
                        if _matches_bead_id(wtd.name, cid):
                            matched_id = cid
                            break
                    if not matched_id:
                        continue
                    real_wt = os.path.realpath(wtd)
                    # Safety checks: dirty? unmerged? active session?
                    reasons = []
                    st = subprocess.run(["git", "-C", str(wtd), "status", "--porcelain"], capture_output=True, text=True)
                    if st.returncode != 0 or st.stdout.strip():
                        reasons.append("dirty working tree")
                    def_br = rig_default_branch.get(sname, "main")
                    mb = subprocess.run(["git", "-C", str(wtd), "merge-base", "--is-ancestor", "HEAD", def_br], capture_output=True, text=True)
                    if mb.returncode != 0:
                        reasons.append(f"HEAD not merged into {def_br}")
                    for cwd in live_cwds:
                        if cwd == real_wt or cwd.startswith(real_wt + "/"):
                            reasons.append("active gc session cwd inside worktree")
                            break
                    if any(Path(cwd) in Path(real_wt).parents for cwd in launcher_dirs):
                        reasons.append("gc session may be using a worktree below its launcher directory")
                    if reasons:
                        refusals.append(f"{sname}: refused to remove worktree {wtd.name} (closed bead {matched_id}): {', '.join(reasons)}")
                    else:
                        act = {"kind": "remove_closed_worktree", "scope": sname, "id": matched_id, "path": str(wtd), "applied": False}
                        if apply_mode:
                            rm = subprocess.run(["git", "-C", str(spath), "worktree", "remove", str(wtd)], capture_output=True, text=True)
                            act["applied"] = (rm.returncode == 0)
                            if rm.returncode != 0:
                                act["error"] = rm.stderr.strip()
                                refusals.append(f"{sname}: git worktree remove {wtd.name} failed: {rm.stderr.strip()}")
                        actions.append(act)

        # 4. Stuck wisps >= 6h old (owned by this pack's bindings or formulas)
        if census_ok and bindings:
            wisp_by_id = {
                r["id"]: {**r, "_source": "dolt"}
                for r in dolt_sql(
                    host, port, db,
                    "SELECT id, assignee, updated_at, created_at, metadata FROM wisps WHERE status = 'in_progress'",
                    root=spath, city=city_dir,
                )
            }
            if sname == "hq" and has_graph_store:
                for g in load_graph_beads(city_dir, where_sql="b.tier = 'wisp' AND b.status = 'in_progress'"):
                    wisp_by_id[g["id"]] = {**g, "_source": "graph"}
            wisps = list(wisp_by_id.values())
            for w in wisps:
                ts = parse_ts(w.get("updated_at")) or parse_ts(w.get("created_at"))
                if not ts or (now - ts).total_seconds() < 6 * 3600:
                    continue
                wmeta = parse_meta(w.get("metadata"))
                if w["id"] in protected_ids or wmeta.get("gc.root_bead_id") in protected_ids:
                    continue
                assignee = w.get("assignee") or ""
                routed = str(wmeta.get("gc.routed_to") or "").strip()
                formula_raw = str(wmeta.get("gc.formula") or wmeta.get("gc.formula_name") or "").strip()
                _, _, formula_leaf = formula_raw.rpartition(".")
                owned_wisp = (
                    (assignee and bindings.owns(assignee, scope))
                    or (routed and bindings.owns(routed, scope))
                    or (formula_raw in owned_formulas or formula_leaf in owned_formulas)
                )
                if not owned_wisp:
                    continue
                if assignee and assignee in live_identities:
                    continue
                w_source = w.get("_source", "dolt")
                act = {"kind": "close_stuck_wisp", "scope": sname, "id": w["id"], "assignee": assignee, "applied": False}
                if apply_mode:
                    # Re-check live wisp state and session census immediately before closing
                    # so a wisp reclaimed after the initial scan is never closed.
                    try:
                        fresh_identities, _, _ = session_census()
                    except Exception as e:
                        act["error"] = f"session re-check failed: {e}"
                        refusals.append(f"{sname}:{w['id']}: session re-check failed: {e}")
                        actions.append(act)
                        continue
                    if w_source == "graph":
                        fresh_wisps = load_graph_beads(
                            city_dir,
                            where_sql="b.id = ? AND b.tier = 'wisp' AND b.status = 'in_progress'",
                            params=(w["id"],),
                        )
                    else:
                        fresh_wisps = [
                            r for r in dolt_sql(
                                host, port, db,
                                "SELECT id, assignee, updated_at, created_at FROM wisps WHERE status = 'in_progress'",
                                root=spath, city=city_dir,
                            )
                            if r.get("id") == w["id"]
                        ]
                    w_live = fresh_wisps[0] if fresh_wisps else None
                    w_live_assignee = str((w_live or {}).get("assignee") or "").strip()
                    w_live_ts = (
                        (parse_ts(w_live.get("updated_at")) or parse_ts(w_live.get("created_at")))
                        if w_live else None
                    )
                    if (
                        w_live is None
                        or w_live_assignee != assignee
                        or not w_live_ts
                        or (datetime.now(timezone.utc) - w_live_ts).total_seconds() < 6 * 3600
                        or (w_live_assignee and w_live_assignee in fresh_identities)
                    ):
                        act["error"] = "wisp changed state/assignee/liveness before close; skipped"
                        refusals.append(f"{sname}:{w['id']}: wisp changed state/assignee/liveness before close; skipped")
                        actions.append(act)
                        continue
                    ok, msg = run_bd(sname, ["close", w["id"], "--reason", "workflow-cleanup: stuck wisp >= 6h without live session"])
                    act["applied"] = ok
                    if not ok:
                        act["error"] = msg
                        refusals.append(f"{sname}:{w['id']}: close wisp failed: {msg}")
                actions.append(act)
    except Exception as e:
        print(f"workflow-cleanup: error querying {sname}: {e}", file=sys.stderr)
        sys.exit(2)

# Exit 0 if clean or all applied cleanly; 1 if refusals or (dry-run with pending items)
has_drift = bool(refusals) or (not apply_mode and bool(actions))
out = {
    "ok": not has_drift,
    "mode": "apply" if apply_mode else "dry-run",
    "actions": actions,
    "refusals": refusals,
    "notes": notes,
}

if json_mode:
    print(json.dumps(out, indent=2))
else:
    print(f"Mode: {out['mode']} | Actions: {len(actions)} | Refusals: {len(refusals)}")
    for n in notes:
        print(f"  note: {n}")
    for a in actions:
        tag = "APPLIED" if a["applied"] else "WOULD"
        print(f"  [{tag}] {a['kind']} ({a['scope']} {a['id']})")
    for r in refusals:
        print(f"  [REFUSED] {r}")

sys.exit(10 if has_drift else 0)
PY

case "$rc" in
  0) exit 0 ;;
  10) exit 1 ;;
  *) exit 2 ;;
esac
