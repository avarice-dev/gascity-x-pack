"""Canonical endpoint and database metadata for city operational checks."""

import json
import os
import tomllib
from pathlib import Path

_TRUTHY = {"1", "true", "yes", "on"}


def endpoint(city):
    config = tomllib.loads((city / "city.toml").read_text()).get("dolt", {})
    host, port = config.get("host"), config.get("port")
    if not isinstance(host, str) or not host.strip() or type(port) is not int or not 0 < port <= 65535:
        raise ValueError("city.toml must specify a valid [dolt] host and port")
    return host, str(port)


def _read_env_file(path):
    values = {}
    if not path.is_file():
        return values
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return values
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
            if "=" not in line:
                continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def _first_str(mapping, keys):
    for key in keys:
        val = mapping.get(key)
        if isinstance(val, str) and val != "":
            return val
    return None


def dolt_credentials(root=None, city=None):
    """Return (user, password, no_tls) from env, .beads/.env, metadata.json, or city.toml."""
    user = _first_str(os.environ, ("DOLT_USER", "BEADS_DOLT_USER"))
    password = None
    for key in ("DOLT_PASSWORD", "BEADS_DOLT_PASSWORD", "DOLT_SERVER_PASSWORD"):
        if key in os.environ:
            password = os.environ[key]
            break
    tls_raw = _first_str(os.environ, ("DOLT_TLS", "BEADS_DOLT_TLS"))

    dirs = []
    for candidate in (root, city):
        if candidate is None:
            continue
        path = Path(candidate)
        if path not in dirs:
            dirs.append(path)

    for base in dirs:
        env_vals = _read_env_file(base / ".beads" / ".env")
        if user is None:
            user = _first_str(env_vals, ("DOLT_USER", "BEADS_DOLT_USER"))
        if password is None:
            for key in ("DOLT_PASSWORD", "BEADS_DOLT_PASSWORD", "DOLT_SERVER_PASSWORD"):
                if key in env_vals:
                    password = env_vals[key]
                    break
        if tls_raw is None:
            tls_raw = _first_str(env_vals, ("DOLT_TLS", "BEADS_DOLT_TLS"))

        meta_path = base / ".beads" / "metadata.json"
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = None
            if isinstance(meta, dict):
                if user is None:
                    user = _first_str(meta, ("dolt_user", "dolt_server_user"))
                if password is None:
                    for key in ("dolt_password", "dolt_server_password"):
                        if isinstance(meta.get(key), str):
                            password = meta[key]
                            break
                if tls_raw is None and "dolt_tls" in meta:
                    val = meta.get("dolt_tls")
                    if isinstance(val, bool):
                        tls_raw = "true" if val else "false"
                    elif isinstance(val, str):
                        tls_raw = val

        city_toml = base / "city.toml"
        if city_toml.is_file():
            try:
                dolt_cfg = tomllib.loads(city_toml.read_text(encoding="utf-8")).get("dolt", {})
            except (OSError, tomllib.TOMLDecodeError):
                dolt_cfg = None
            if isinstance(dolt_cfg, dict):
                if user is None:
                    user = _first_str(dolt_cfg, ("user",))
                if password is None and isinstance(dolt_cfg.get("password"), str):
                    password = dolt_cfg["password"]
                if tls_raw is None and "tls" in dolt_cfg:
                    val = dolt_cfg.get("tls")
                    if isinstance(val, bool):
                        tls_raw = "true" if val else "false"
                    elif isinstance(val, str):
                        tls_raw = val

    no_tls = not (tls_raw is not None and tls_raw.strip().lower() in _TRUTHY)
    return (user or "root", "" if password is None else password, no_tls)


def dolt_sql_command(host, port, query, *, db=None, fmt="json", root=None, city=None):
    """Build (argv, env) for running `dolt sql` with configured credentials."""
    user, password, no_tls = dolt_credentials(root=root, city=city)
    cmd = [
        "dolt", "--host", str(host), "--port", str(port),
        "--user", user, "--password", password,
    ]
    if no_tls:
        cmd.append("--no-tls")
    if db:
        cmd.extend(["--use-db", db])
    cmd.extend(["sql", "-r", fmt, "-q", query])
    return cmd, dict(os.environ)


def database(root, host, port):
    path = root / ".beads" / "metadata.json"
    meta = json.loads(path.read_text())
    if not isinstance(meta, dict):
        raise TypeError(f"{path}: expected an object")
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
