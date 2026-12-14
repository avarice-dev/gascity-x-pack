"""Canonical endpoint and database metadata for city operational checks."""

import json
import tomllib


def endpoint(city):
    config = tomllib.loads((city / "city.toml").read_text()).get("dolt", {})
    host, port = config.get("host"), config.get("port")
    if not isinstance(host, str) or not host.strip() or type(port) is not int or not 0 < port <= 65535:
        raise ValueError("city.toml must specify a valid [dolt] host and port")
    return host, str(port)


def database(root, host, port):
    path = root / ".beads" / "metadata.json"
    meta = json.loads(path.read_text())
    if not isinstance(meta, dict):
        raise ValueError(f"{path}: expected an object")
    if (meta.get("dolt_mode"), meta.get("dolt_server_host"), str(meta.get("dolt_server_port"))) != ("server", host, port):
        raise ValueError(f"{path}: expected server endpoint {host}:{port}")
    db = meta.get("dolt_database")
    if not isinstance(db, str) or not db.strip():
        raise ValueError(f"{path}: missing dolt_database")
    return db


def sql_rows(out):
    # Dolt's JSON renderer emits {} for a SELECT with no rows.
    data = json.loads(out)
    if data == {}:
        return []
    rows = data.get("rows") if isinstance(data, dict) else None
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("invalid Dolt SQL JSON result")
    return rows


def sql_text(value):
    """Encode an identifier used as a SQL value independently of escaping mode."""
    return "CONVERT(X'" + value.encode("utf-8").hex() + "' USING utf8mb4)"
