"""Bead-store reads shared by scheduled and manual cleanup.

Both cleanup paths must see the same rows (durable issues and ephemeral wisps)
and apply the same cross-store protections before they close anything.
"""

import json
import sqlite3
import subprocess
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from city_dolt import database, dolt_sql_command, sql_rows

WORKFLOW_KIND = """JSON_UNQUOTE(JSON_EXTRACT(metadata, '$."gc.kind"')) = 'workflow'"""
REFERENCE_KEYS = (
    "gc.input_convoy_id", "gc.var.convoy_id", "gc.source_bead_id",
    "gc.drain_member_id",
    "gc.mint.convoy_id",
)


def dolt_sql(host, port, db, query, *, root=None, city=None, timeout=10):
    cmd, env = dolt_sql_command(host, port, query, db=db, fmt="json", root=root, city=city)
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False, env=env)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or res.stdout.strip())
    return sql_rows(res.stdout)


def parse_meta(val):
    if isinstance(val, dict):
        return val
    if isinstance(val, str) and val.strip():
        try:
            d = json.loads(val)
            return d if isinstance(d, dict) else {}
        except (json.JSONDecodeError, ValueError, TypeError):
            return {}
    return {}


def _suspended_rigs(city_dir):
    """Rig names currently suspended via city.toml, site.toml, or runtime suspension state."""
    city_dir = Path(city_dir)
    suspended = set()
    city_toml = city_dir / "city.toml"
    if city_toml.is_file():
        data = tomllib.loads(city_toml.read_text(encoding="utf-8"))
        for rig in data.get("rigs") or []:
            name = rig.get("name")
            if name and (rig.get("suspended") is True or rig.get("suspended_on_start") is True):
                suspended.add(name)
    site_toml = city_dir / ".gc" / "site.toml"
    if site_toml.is_file():
        data = tomllib.loads(site_toml.read_text(encoding="utf-8"))
        for key in ("rig", "rigs"):
            for rig in data.get(key) or []:
                name = rig.get("name")
                if name and rig.get("suspended") is True:
                    suspended.add(name)
    state_path = city_dir / ".gc" / "runtime" / "suspension-state.json"
    if state_path.is_file():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = None
        if isinstance(state, dict) and isinstance(state.get("rigs"), dict):
            for name, entry in state["rigs"].items():
                if not isinstance(entry, dict):
                    continue
                if entry.get("suspended") is True:
                    suspended.add(name)
                elif entry.get("suspended") is False:
                    suspended.discard(name)
    return suspended


def city_scopes(city_dir):
    """Every active bead store in the city as (name, root); `hq` is the city itself."""
    city_dir = Path(city_dir)
    suspended = _suspended_rigs(city_dir)
    scopes = [("hq", city_dir)]
    seen = {"hq"}
    for path, keys in ((city_dir / ".gc" / "site.toml", ("rig", "rigs")), (city_dir / "city.toml", ("rigs",))):
        if not path.is_file():
            continue
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        for key in keys:
            for rig in data.get(key) or []:
                name, root = rig.get("name"), rig.get("path")
                if name and root and name not in seen and name not in suspended:
                    scopes.append((name, city_dir / root))
                    seen.add(name)
    return scopes


def graph_sqlite_path(city_dir):
    """Path to the split-city graph SQLite store when configured and present, else None."""
    if city_dir is None:
        return None
    city_dir = Path(city_dir)
    city_toml = city_dir / "city.toml"
    if not city_toml.is_file():
        return None
    storage = tomllib.loads(city_toml.read_text(encoding="utf-8")).get("storage") or {}
    if not isinstance(storage, dict):
        return None
    classes = storage.get("classes") or {}
    bindings = storage.get("bindings") or {}
    if not isinstance(classes, dict) or not isinstance(bindings, dict):
        return None
    binding_name = classes.get("graph")
    if not binding_name or binding_name == "work":
        return None
    binding = bindings.get(binding_name)
    if not isinstance(binding, dict) or binding.get("provider") != "sqlite-beads":
        return None
    rel_path = binding.get("path")
    if not isinstance(rel_path, str) or not rel_path.strip():
        return None
    candidate = city_dir / rel_path / "graph" / "beads.sqlite"
    return candidate if candidate.is_file() else None


def _ns_to_iso(val):
    if isinstance(val, int) and val > 0:
        try:
            return datetime.fromtimestamp(val / 1_000_000_000, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (OSError, OverflowError, ValueError):
            return None
    return val if isinstance(val, str) and val.strip() else None


def load_graph_beads(city_dir, *, where_sql="1=1", params=()):
    """Read beads (main + wisp) and merged metadata from the split-city graph SQLite store."""
    sqlite_path = graph_sqlite_path(city_dir)
    if sqlite_path is None:
        return []
    con = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True, timeout=5.0)
    try:
        con.row_factory = sqlite3.Row
        rows = con.execute(
            f"SELECT b.id, b.tier, b.title, b.status, b.issue_type, b.assignee, b.parent_id, "  # noqa: S608
            f"b.created_at, b.updated_at, b.bead_json "
            f"FROM beads b WHERE {where_sql}",
            params,
        ).fetchall()
        if not rows:
            return []
        ids = [r["id"] for r in rows]
        meta_by_id = {bid: {} for bid in ids}
        for i in range(0, len(ids), 900):
            chunk = ids[i:i + 900]
            placeholders = ",".join("?" for _ in chunk)
            for mrow in con.execute(
                f"SELECT bead_id, meta_key, meta_value FROM metadata WHERE bead_id IN ({placeholders})",  # noqa: S608
                chunk,
            ):
                meta_by_id[mrow["bead_id"]][mrow["meta_key"]] = mrow["meta_value"]
    finally:
        con.close()

    beads = []
    for r in rows:
        bj = parse_meta(r["bead_json"])
        meta = dict(parse_meta(bj.get("metadata")))
        meta.update(meta_by_id.get(r["id"], {}))
        beads.append({
            "id": r["id"] or bj.get("id") or "",
            "title": r["title"] if r["title"] is not None else (bj.get("title") or ""),
            "issue_type": r["issue_type"] or bj.get("issue_type") or "",
            "status": r["status"] or bj.get("status") or "",
            "assignee": r["assignee"] if r["assignee"] is not None else (bj.get("assignee") or ""),
            "parent": r["parent_id"] or bj.get("parent") or "",
            "tier": r["tier"] or "",
            "closed_at": bj.get("closed_at") or meta.get("closed_at"),
            "created_at": bj.get("created_at") or _ns_to_iso(r["created_at"]),
            "updated_at": bj.get("updated_at") or _ns_to_iso(r["updated_at"]),
            "metadata": meta,
        })
    return beads


def load_graph_deps(city_dir, *, open_only=True):
    """Read dependency edges from the split-city graph SQLite store."""
    sqlite_path = graph_sqlite_path(city_dir)
    if sqlite_path is None:
        return []
    con = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True, timeout=5.0)
    try:
        con.row_factory = sqlite3.Row
        clause = "WHERE b.status != 'closed'" if open_only else ""
        rows = con.execute(
            f"SELECT d.issue_id, d.depends_on_id, d.dep_type "  # noqa: S608
            f"FROM deps d JOIN beads b ON b.id = d.issue_id {clause}"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()


def across_tables(host, port, db, columns, where, *, root=None, city=None):
    # Internal callers pass only constant table/column/filter clauses (no user input).
    return [
        row for table in ("issues", "wisps")
        for row in dolt_sql(
            host, port, db, f"SELECT {columns} FROM {table} WHERE {where}",  # noqa: S608
            root=root, city=city,
        )
    ]


def load_scope_beads(host, port, db, *, city_dir=None, scope_name=None, scope_path=None):
    rows = across_tables(
        host, port, db, "id, title, issue_type, status, closed_at, updated_at, metadata", "1=1",
        root=scope_path, city=city_dir,
    )
    by_id = {}
    for r in rows:
        bid = r.get("id") or ""
        entry = {
            "id": bid,
            "title": r.get("title") or "",
            "issue_type": r.get("issue_type") or "",
            "status": r.get("status") or "",
            "closed_at": r.get("closed_at"),
            "updated_at": r.get("updated_at"),
            "metadata": parse_meta(r.get("metadata")),
        }
        by_id[bid] = entry
    if city_dir is not None and graph_sqlite_path(city_dir) is not None:
        # Graph store is authoritative for workflows, steps, and control beads on split cities.
        for g in load_graph_beads(city_dir):
            by_id[g["id"]] = g
    return list(by_id.values())


def pack_formula_names(pack_dir):
    """Formula names shipped by this pack (stem of formulas/*.toml)."""
    formulas_dir = pack_dir / "formulas"
    if not formulas_dir.is_dir():
        return set()
    return {p.stem for p in formulas_dir.glob("*.toml") if p.is_file()}


def _record_failed_root(failed, meta):
    if str(meta.get("gc.outcome") or "").strip() == "pass":
        return
    for key in ("gc.source_bead_id", "gc.drain_member_id", "gc.input_convoy_id", "gc.var.convoy_id"):
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            failed.add(val.strip())


def _record_convoy_source(convoy_to_source, cid, title, meta):
    cid = str(cid or "").strip()
    if not cid:
        return
    for key in ("gc.drain_member_id", "gc.source_bead_id"):
        val = str(meta.get(key) or "").strip()
        if val:
            convoy_to_source[cid] = val
            return
    title = str(title or "").strip()
    if title.startswith("input convoy for "):
        src = title.removeprefix("input convoy for ").strip()
        if src:
            convoy_to_source[cid] = src


def failed_workflow_references(scopes, host, port, *, city_dir=None):
    """Source/convoy IDs referenced directly or indirectly by any closed workflow with gc.outcome != 'pass'."""
    if city_dir is None:
        city_dir = dict(scopes).get("hq")
    failed = set()
    convoy_to_source = {}
    for _, path in scopes:
        db = database(path, host, port)
        roots = across_tables(
            host, port, db, "id, metadata", f"status = 'closed' AND {WORKFLOW_KIND}",
            root=path, city=city_dir,
        )
        for root in roots:
            _record_failed_root(failed, parse_meta(root.get("metadata")))
        convoys = across_tables(
            host, port, db, "id, title, metadata", "issue_type = 'convoy'",
            root=path, city=city_dir,
        )
        for c in convoys:
            _record_convoy_source(convoy_to_source, c.get("id"), c.get("title"), parse_meta(c.get("metadata")))
    if city_dir is not None and graph_sqlite_path(city_dir) is not None:
        for g in load_graph_beads(city_dir):
            meta = g["metadata"]
            if g["status"] == "closed" and meta.get("gc.kind") == "workflow":
                _record_failed_root(failed, meta)
            if g["issue_type"] == "convoy":
                _record_convoy_source(convoy_to_source, g["id"], g["title"], meta)
    for cid in list(failed):
        if cid in convoy_to_source:
            failed.add(convoy_to_source[cid])
    return failed


def live_workflow_references(scopes, host, port, *, city_dir=None):
    """IDs referenced by open work in any store; bead references cross rigs."""
    if city_dir is None:
        city_dir = dict(scopes).get("hq")
    protected = set()
    for _, path in scopes:
        db = database(path, host, port)
        roots = across_tables(
            host, port, db, "id, metadata", f"status != 'closed' AND {WORKFLOW_KIND}",
            root=path, city=city_dir,
        )
        for root in roots:
            protected.add(root["id"])
            meta = parse_meta(root.get("metadata"))
            protected.update(meta[k] for k in REFERENCE_KEYS if isinstance(meta.get(k), str) and meta[k])
        for table, deps in (("issues", "dependencies"), ("wisps", "wisp_dependencies")):
            rows = dolt_sql(
                host, port, db,
                f"SELECT d.depends_on_issue_id, d.depends_on_wisp_id, d.depends_on_external "  # noqa: S608
                f"FROM {deps} d JOIN {table} b ON b.id = d.issue_id "
                f"WHERE b.status != 'closed'",
                root=path, city=city_dir,
            )
            for row in rows:
                protected.update(value for value in row.values() if value)
    if city_dir is not None and graph_sqlite_path(city_dir) is not None:
        for g in load_graph_beads(city_dir, where_sql="b.status != 'closed'"):
            meta = g["metadata"]
            if meta.get("gc.kind") == "workflow":
                protected.add(g["id"])
                protected.update(meta[k] for k in REFERENCE_KEYS if isinstance(meta.get(k), str) and meta[k])
        for dep in load_graph_deps(city_dir, open_only=True):
            if dep.get("depends_on_id"):
                protected.add(dep["depends_on_id"])
    return protected
