"""Bead-store reads shared by scheduled and manual cleanup.

Both cleanup paths must see the same rows (durable issues and ephemeral wisps)
and apply the same cross-store protections before they close anything.
"""

import json
import subprocess
import tomllib

from city_dolt import database, sql_rows

WORKFLOW_KIND = """JSON_UNQUOTE(JSON_EXTRACT(metadata, '$."gc.kind"')) = 'workflow'"""
REFERENCE_KEYS = (
    "gc.input_convoy_id", "gc.var.convoy_id", "gc.source_bead_id",
    "gc.drain_member_id",
    "gc.build.implementation_convoy_id", "gc.docs_sweep.edit_convoy_id",
)


def dolt_sql(host, port, db, query):
    cmd = [
        "dolt", "--host", host, "--port", port,
        "--user", "root", "--password", "", "--no-tls",
        "--use-db", db, "sql", "-r", "json", "-q", query,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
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


def city_scopes(city_dir):
    """Every bead store in the city as (name, root); `hq` is the city itself."""
    scopes = [("hq", city_dir)]
    seen = {"hq"}
    for path, keys in ((city_dir / ".gc" / "site.toml", ("rig", "rigs")), (city_dir / "city.toml", ("rigs",))):
        if not path.is_file():
            continue
        data = tomllib.loads(path.read_text())
        for key in keys:
            for rig in data.get(key) or []:
                name, root = rig.get("name"), rig.get("path")
                if name and root and name not in seen:
                    scopes.append((name, city_dir / root))
                    seen.add(name)
    return scopes


def across_tables(host, port, db, columns, where):
    # Internal callers pass only constant table/column/filter clauses (no user input).
    return [
        row for table in ("issues", "wisps")
        for row in dolt_sql(host, port, db, f"SELECT {columns} FROM {table} WHERE {where}")  # noqa: S608
    ]


def load_scope_beads(host, port, db):
    rows = across_tables(
        host, port, db, "id, title, issue_type, status, closed_at, updated_at, metadata", "1=1",
    )
    return [{
        "id": r.get("id") or "",
        "title": r.get("title") or "",
        "issue_type": r.get("issue_type") or "",
        "status": r.get("status") or "",
        "closed_at": r.get("closed_at"),
        "updated_at": r.get("updated_at"),
        "metadata": parse_meta(r.get("metadata")),
    } for r in rows]


def pack_formula_names(pack_dir):
    """Formula names shipped by this pack (stem of formulas/*.toml)."""
    formulas_dir = pack_dir / "formulas"
    if not formulas_dir.is_dir():
        return set()
    return {p.stem for p in formulas_dir.glob("*.toml") if p.is_file()}


def failed_workflow_references(scopes, host, port):
    """Source/convoy IDs referenced directly or indirectly by any closed workflow with gc.outcome != 'pass'."""
    failed = set()
    convoy_to_source = {}
    for _, path in scopes:
        db = database(path, host, port)
        roots = across_tables(host, port, db, "id, metadata", f"status = 'closed' AND {WORKFLOW_KIND}")
        for root in roots:
            meta = parse_meta(root.get("metadata"))
            if str(meta.get("gc.outcome") or "").strip() == "pass":
                continue
            for key in ("gc.source_bead_id", "gc.drain_member_id", "gc.input_convoy_id", "gc.var.convoy_id"):
                val = meta.get(key)
                if isinstance(val, str) and val.strip():
                    failed.add(val.strip())
        convoys = across_tables(host, port, db, "id, title, metadata", "issue_type = 'convoy'")
        for c in convoys:
            cid = str(c.get("id") or "").strip()
            if not cid:
                continue
            cmeta = parse_meta(c.get("metadata"))
            for key in ("gc.drain_member_id", "gc.source_bead_id"):
                val = str(cmeta.get(key) or "").strip()
                if val:
                    convoy_to_source[cid] = val
                    break
            else:
                title = str(c.get("title") or "").strip()
                if title.startswith("input convoy for "):
                    src = title.removeprefix("input convoy for ").strip()
                    if src:
                        convoy_to_source[cid] = src
    for cid in list(failed):
        if cid in convoy_to_source:
            failed.add(convoy_to_source[cid])
    return failed


def live_workflow_references(scopes, host, port):
    """IDs referenced by open work in any store; bead references cross rigs."""
    protected = set()
    for _, path in scopes:
        db = database(path, host, port)
        roots = across_tables(host, port, db, "id, metadata", f"status != 'closed' AND {WORKFLOW_KIND}")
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
            )
            for row in rows:
                protected.update(value for value in row.values() if value)
    return protected
