#!/usr/bin/env python3
"""Unified operational CLI for x-pack workflows, hygiene, and gates.

Exit codes:
  0  - pass / valid / allowed
  1  - policy, validation, or gate failure
  2  - CLI usage error (and hook-pre PreToolUse block with reason on stderr)
  75 - EX_TEMPFAIL (infrastructure, parse, or missing-repository error)
"""

from __future__ import annotations

import argparse
import contextlib
import fnmatch
import fcntl
import hashlib
import importlib
import io
import json
import math
import os
import posixpath
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2
EXIT_TEMPFAIL = 75

DEFAULT_MAX_STDERR = 3500
REPO_MAP_MAX_BYTES = 40_000
CONTEXT_MAX_BYTES = 500_000

CANONICAL_REQ_REL = "docs/REQUIREMENTS.md"
LEGACY_REQ_REL = "REQUIREMENTS.md"
PROPOSALS_DIR_REL = "plans/requirements-proposals"

GATE_CATEGORIES = ("format", "lint", "typecheck", "test", "coverage")
VERIFY_MODES = ("item", "integration", "repro-red", "fix-green")

SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".beads",
    ".gc",
    ".gc-scripts",
    ".claude",
}

FORBIDDEN_REQ_PREFIXES = ("REQ", "TASK", "EDIT", "US", "TS", "AC", "F", "P", "R")
FORBIDDEN_EPHEMERAL_KEYS = {
    "workflow",
    "producer",
    "methodology",
    "trace",
    "attempt",
    "bead_id",
    "rig_root",
    "artifact_root",
    "plan_slug",
}

# ---------------------------------------------------------------------------
# Exceptions & I/O helpers
# ---------------------------------------------------------------------------


class YamlError(ValueError):
    """Raised on malformed YAML or duplicate mapping keys."""


class OpsError(RuntimeError):
    """Raised on infrastructure / operational errors (maps to EX_TEMPFAIL=75)."""


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def atomic_write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, indent=2, sort_keys=True) + "\n")


def _read_json_object(path: Path) -> dict[str, Any]:
    """Load a JSON object from path, raising ValueError if missing, invalid, or not a dict."""
    if not path.is_file():
        raise ValueError(f"missing JSON file: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"unreadable JSON file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"JSON file {path} must contain an object")
    return data


def utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _safe_step_id(raw: str) -> str:
    """Canonical file-name form of a step bead ID (`cli` when no bead is in scope)."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", raw or "cli")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def emit_stderr_digest(
    prefix: str,
    lines: list[str],
    *,
    max_bytes: int = DEFAULT_MAX_STDERR,
    artifact_root: Path | None = None,
    overflow_name: str = "gc-ops.log",
) -> None:
    full = "\n".join(lines).strip()
    if not full:
        return
    encoded = full.encode("utf-8")
    header = f"{prefix}: " if prefix else ""
    budget = max(256, max_bytes - len(header.encode("utf-8")) - 128)
    if len(encoded) + len(header.encode("utf-8")) + 1 <= max_bytes:
        sys.stderr.write(f"{header}{full}\n")
        return
    overflow_note = ""
    if artifact_root is not None:
        try:
            overflow_path = artifact_root / "checks" / overflow_name
            atomic_write_text(overflow_path, full + "\n")
            overflow_note = f"\n... (truncated; full output: {overflow_path})"
        except OSError:
            overflow_note = "\n... (truncated)"
    else:
        overflow_note = "\n... (truncated)"
    clipped = encoded[:budget].decode("utf-8", errors="ignore")
    sys.stderr.write(f"{header}{clipped}{overflow_note}\n")


def parse_csv_arg(raw: str | None) -> list[str]:
    if not raw:
        return []
    out: list[str] = []
    for part in re.split(r"[,]+", raw):
        item = part.strip()
        if item:
            out.append(item)
    return out


# ---------------------------------------------------------------------------
# Strict YAML parser (PyYAML SafeLoader rejecting duplicate keys) & dumper
# ---------------------------------------------------------------------------


class _StrictSafeLoader(yaml.SafeLoader):
    pass


def _construct_strict_mapping(loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise YamlError(f"duplicate mapping key {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_StrictSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_strict_mapping,
)


def parse_yaml_strict(text: str) -> Any:
    """Parse YAML strictly using PyYAML SafeLoader, rejecting duplicate mapping keys."""
    try:
        return yaml.load(text, Loader=_StrictSafeLoader)
    except YamlError:
        raise
    except yaml.YAMLError as exc:
        raise YamlError(str(exc)) from exc


def parse_frontmatter_strict(text: str) -> tuple[dict[str, Any], str]:
    """Split and strictly parse YAML frontmatter from a Markdown document."""
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        raise YamlError("missing opening YAML frontmatter delimiter '---'")
    lines = normalized.split("\n")
    end_idx = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end_idx is None:
        raise YamlError("missing closing YAML frontmatter delimiter '---'")
    data = parse_yaml_strict("\n".join(lines[1:end_idx]))
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise YamlError("YAML frontmatter must be a mapping")
    return data, "\n".join(lines[end_idx + 1 :])


def dump_yaml(data: Any) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True).rstrip("\n")


# ---------------------------------------------------------------------------
# Config loaders (.gc-hygiene.toml & .gc-verify.toml)
# ---------------------------------------------------------------------------


def load_toml_optional(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise OpsError(f"failed to parse {path}: {exc}") from exc


def _main_checkout_root(repo: Path) -> Path | None:
    if not repo.is_dir():
        return None
    proc = git_run(repo, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir")
    if proc.returncode != 0:
        return None
    lines = proc.stdout.splitlines()
    if len(lines) != 2:
        return None
    git_dir, common = Path(lines[0].strip()), Path(lines[1].strip())
    if git_dir.resolve() == common.resolve():
        return None
    return common.parent if common.name == ".git" and common.parent.is_dir() else None


def _resolve_rig_config(repo: Path, name: str) -> Path | None:
    """Resolve rig config: <repo>/.gc-<name>.toml -> <repo>/.gc/<name>.toml -> <main>/.gc-<name>.toml -> <main>/.gc/<name>.toml."""
    for path in (repo / f".gc-{name}.toml", repo / ".gc" / f"{name}.toml"):
        if path.exists() or path.is_symlink():
            return path
    main = _main_checkout_root(repo)
    if main is None:
        return None
    for path in (main / f".gc-{name}.toml", main / ".gc" / f"{name}.toml"):
        if path.exists() or path.is_symlink():
            return path
    return None


def load_hygiene_config(repo: Path) -> dict[str, Any]:
    path = _resolve_rig_config(repo, "hygiene")
    raw = load_toml_optional(path) if path is not None else {}
    return {
        "allow_id_prefixes": list(raw.get("allow_id_prefixes", [])),
        "allow_commit_trailers": list(raw.get("allow_commit_trailers", [])),
        "exempt_doc_paths": list(raw.get("exempt_doc_paths", [])),
        "allow_doc_dirs": list(raw.get("allow_doc_dirs", [])),
        "include_archive": bool(raw.get("include_archive", False)),
        "comment_styles": dict(raw.get("comment_styles", {})),
        "path_extensions": list(raw.get("path_extensions", [])),
        "max_doc_line_growth": int(raw.get("max_doc_line_growth", 400)),
        "ignore_paths": list(raw.get("ignore_paths", [])),
    }


def load_verify_config(repo: Path) -> dict[str, Any]:
    """Load `.gc-verify.toml` (or `.gc/verify.toml` fallback), raising ValueError on schema errors."""
    path = _resolve_rig_config(repo, "verify")
    if path is None:
        return {}
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"malformed {path}: {exc}") from exc
    unknown = sorted(set(raw) - {"gates", *GATE_CATEGORIES})
    if unknown:
        raise ValueError(f"malformed {path}: unknown top-level key(s): {', '.join(unknown)}")
    table = raw.get("gates", {})
    if not isinstance(table, dict):
        raise ValueError(f"malformed {path}: gates must be a table")
    unknown = sorted(set(table) - set(GATE_CATEGORIES))
    if unknown:
        raise ValueError(f"malformed {path}: unknown [gates] key(s): {', '.join(unknown)}")
    for key, value in [*((k, v) for k, v in raw.items() if k != "gates"), *table.items()]:
        if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
            raise ValueError(f"malformed {path}: {key} must be a list of non-empty command strings")
    return raw


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------


def git_run(repo: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if check and proc.returncode != 0:
        raise OpsError(f"git {' '.join(args)} failed in {repo}: {proc.stderr.strip()}")
    return proc


def is_git_repo(repo: Path) -> bool:
    if not repo.is_dir():
        return False
    return git_run(repo, "rev-parse", "--git-dir").returncode == 0


def git_is_tracked(repo: Path, rel_path: str) -> bool:
    return git_run(repo, "ls-files", "--error-unmatch", "--", rel_path).returncode == 0


def git_is_ignored(repo: Path, rel_path: str) -> bool:
    return git_run(repo, "check-ignore", "-q", "--", rel_path).returncode == 0


def _validate_diff_range(diff_range: str) -> str:
    """Validate a git diff revision or range, rejecting option flags and non-range rev expressions."""
    if not diff_range or any(ch.isspace() or ch == "\x00" for ch in diff_range):
        raise OpsError(f"invalid --diff expression: {diff_range!r}")
    if diff_range.startswith(("-", "^", ":")):
        raise OpsError(f"invalid --diff expression (leading flag/operator rejected): {diff_range!r}")
    if "!" in diff_range:
        raise OpsError(f"invalid --diff expression (non-range selector rejected): {diff_range!r}")
    if "..." in diff_range:
        parts = diff_range.split("...")
        if len(parts) != 2 or not parts[0] or not parts[1] or ".." in parts[0] or ".." in parts[1]:
            raise OpsError(f"invalid --diff range: {diff_range!r}")
        endpoints = parts
    elif ".." in diff_range:
        parts = diff_range.split("..")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise OpsError(f"invalid --diff range: {diff_range!r}")
        endpoints = parts
    else:
        endpoints = [diff_range]
    for rev in endpoints:
        if rev.startswith(("-", "^", ":")) or re.search(r"\^[!@-]", rev):
            raise OpsError(f"invalid --diff revision endpoint: {diff_range!r}")
    return diff_range


def resolve_diff_range(repo: Path, diff: str | None, base_sha: str | None, head_sha: str | None) -> str | None:
    if diff:
        return _validate_diff_range(diff)
    if base_sha:
        return _validate_diff_range(f"{base_sha}..{head_sha or 'HEAD'}")
    return None


def git_changed_files(repo: Path, diff_range: str | None = None) -> list[str]:
    if not is_git_repo(repo):
        return []
    files: set[str] = set()
    if diff_range:
        safe_range = _validate_diff_range(diff_range)
        proc = git_run(repo, "diff", "--no-renames", "--name-only", "-z", safe_range, "--")
        if proc.returncode != 0:
            raise OpsError(f"git diff --name-only {safe_range} failed: {proc.stderr.strip()}")
        files.update(name for name in proc.stdout.split("\0") if name)
    else:
        for cmd in (
            ("diff", "--no-renames", "--name-only", "-z"),
            ("diff", "--cached", "--no-renames", "--name-only", "-z"),
            ("ls-files", "--others", "--exclude-standard", "-z"),
        ):
            proc = git_run(repo, *cmd)
            if proc.returncode != 0:
                raise OpsError(f"git {' '.join(cmd)} failed: {proc.stderr.strip()}")
            files.update(name for name in proc.stdout.split("\0") if name)
    return sorted(files)


def git_added_lines_by_file(repo: Path, diff_range: str | None = None) -> dict[str, list[tuple[int, str]]]:
    """Return {rel_path: [(new_lineno, added_line_text), ...]}."""
    if not is_git_repo(repo):
        return {}
    if diff_range:
        safe_range = _validate_diff_range(diff_range)
        proc = git_run(repo, "diff", "-U0", "--no-color", safe_range, "--")
        if proc.returncode != 0:
            raise OpsError(f"git diff -U0 {safe_range} failed: {proc.stderr.strip()}")
        raw = proc.stdout
    else:
        p1 = git_run(repo, "diff", "-U0", "--no-color", "HEAD")
        raw = p1.stdout if p1.returncode == 0 else git_run(repo, "diff", "-U0", "--no-color").stdout
    result: dict[str, list[tuple[int, str]]] = {}
    cur_file: str | None = None
    cur_line = 0
    for ln in raw.splitlines():
        if ln.startswith("+++ b/"):
            cur_file = ln[6:].strip()
            result.setdefault(cur_file, [])
        elif ln.startswith("+++ /dev/null"):
            cur_file = None
        elif ln.startswith("@@ ") and cur_file is not None:
            m = re.search(r"\+(\d+)", ln)
            cur_line = int(m.group(1)) if m else 1
        elif ln.startswith("+") and not ln.startswith("+++") and cur_file is not None:
            result[cur_file].append((cur_line, ln[1:]))
            cur_line += 1
    return result


def has_symlink_component(root: Path, rel_path: str) -> bool:
    cur = root
    for part in Path(rel_path).parts:
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


# ---------------------------------------------------------------------------
# REQUIREMENTS.md resolution, validation, query, diff-guard, approve, migrate
# ---------------------------------------------------------------------------

_FENCED_YAML_RE = re.compile(r"```(?:yaml|yml)\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)


def resolve_requirements_state(repo: Path) -> dict[str, Any]:
    repo = repo.resolve()
    canonical, legacy = repo / CANONICAL_REQ_REL, repo / LEGACY_REQ_REL
    can_exists = canonical.exists() or canonical.is_symlink()
    leg_exists = legacy.exists() or legacy.is_symlink()
    state: dict[str, Any] = {
        "schema": "gc.requirements_resolve.v1", "repo": str(repo), "status": "missing",
        "path": "", "rel_path": "", "sha256": "", "mode": "bootstrap",
        "location_policy": "canonical", "git_tracked": False, "errors": [],
    }
    for exists, rel in ((can_exists, CANONICAL_REQ_REL), (leg_exists, LEGACY_REQ_REL)):
        if exists and has_symlink_component(repo, rel):
            return {**state, "status": "symlink_escape", "errors": [f"{rel} contains a symlink component"]}
    if can_exists and leg_exists:
        can_sha, leg_sha = sha256_file(canonical), sha256_file(legacy)
        if can_sha == leg_sha:
            return {
                **state, "status": "duplicate_identical", "path": str(canonical), "rel_path": CANONICAL_REQ_REL,
                "sha256": can_sha, "git_tracked": git_is_tracked(repo, CANONICAL_REQ_REL) if is_git_repo(repo) else False,
                "errors": [f"duplicate identical requirements files at {CANONICAL_REQ_REL} and {LEGACY_REQ_REL}; remove {LEGACY_REQ_REL}"],
            }
        return {
            **state, "status": "conflict", "path": str(canonical), "rel_path": CANONICAL_REQ_REL, "sha256": can_sha,
            "errors": [f"divergent requirements files at {CANONICAL_REQ_REL} ({can_sha[:12]}) and {LEGACY_REQ_REL} ({leg_sha[:12]})"],
        }
    if not (can_exists or leg_exists):
        return state
    target_rel = CANONICAL_REQ_REL if can_exists else LEGACY_REQ_REL
    target = repo / target_rel
    text = target.read_text(encoding="utf-8", errors="replace")
    state.update(
        status="canonical" if can_exists else "legacy_root", path=str(target), rel_path=target_rel,
        sha256=sha256_text(text), git_tracked=git_is_tracked(repo, target_rel) if is_git_repo(repo) else False,
    )
    try:
        fm, _ = parse_frontmatter_strict(text)
        enforce = str(fm.get("enforce_mode", "bootstrap")).strip().lower()
        state["mode"] = enforce if enforce in ("bootstrap", "strict") else "bootstrap"
        loc_policy = str(fm.get("location_policy", "canonical")).strip().lower()
        state["location_policy"] = loc_policy
        if target_rel == LEGACY_REQ_REL and (loc_policy != "root-legacy" or not str(fm.get("legacy_reason", "")).strip()):
            state["errors"].append("root REQUIREMENTS.md requires location_policy: root-legacy and non-empty legacy_reason")
    except YamlError as exc:
        state["status"] = "schema_invalid"
        state["errors"].append(f"frontmatter error: {exc}")
    return state


def extract_requirements_contract(text: str) -> tuple[dict[str, Any], dict[str, Any]]:
    fm, body = parse_frontmatter_strict(text)
    # Prefer fenced yaml block under `## Canonical Contract`; otherwise single fenced yaml block.
    contract_section = ""
    m_sec = re.search(r"(?ms)^##\s+Canonical Contract\s*$(.*?)(?=^##\s|\Z)", body)
    if m_sec:
        contract_section = m_sec.group(1)
        blocks = _FENCED_YAML_RE.findall(contract_section)
    else:
        blocks = _FENCED_YAML_RE.findall(body)
    if len(blocks) != 1:
        raise YamlError(f"expected exactly 1 fenced yaml contract block, found {len(blocks)}")
    contract = parse_yaml_strict(blocks[0])
    if not isinstance(contract, dict):
        raise YamlError("fenced yaml contract block must be a mapping")
    return fm, contract


def _validate_glob_pattern(pat: str) -> str | None:
    if pat.startswith("/") or ".." in Path(pat).parts or "\\" in pat:
        return f"invalid glob {pat!r}: must be repo-relative POSIX without '..'"
    return None


def validate_requirements_file(repo: Path, target: Path, *, require_tracked: bool = True) -> tuple[list[str], dict[str, Any]]:
    errors: list[str] = []
    info: dict[str, Any] = {"path": str(target), "sha256": "", "ids": []}
    if not target.is_file():
        return [f"requirements file not found: {target}"], info

    try:
        rel = str(target.resolve().relative_to(repo.resolve()))
    except ValueError:
        rel = target.name

    if rel in (CANONICAL_REQ_REL, LEGACY_REQ_REL) and has_symlink_component(repo.resolve(), rel):
        errors.append(f"{rel} contains a symlink component")

    if (
        require_tracked
        and is_git_repo(repo)
        and rel in (CANONICAL_REQ_REL, LEGACY_REQ_REL)
        and not git_is_tracked(repo, rel)
    ):
        errors.append(f"{rel} must be git-tracked")

    text = target.read_text(encoding="utf-8", errors="replace")
    info["sha256"] = sha256_text(text)

    try:
        fm, contract = extract_requirements_contract(text)
    except YamlError as exc:
        return [*errors, f"schema_invalid: {exc}"], info

    schema = fm.get("schema")
    if schema != "requirements.v1":
        errors.append(f"frontmatter.schema must be 'requirements.v1', got {schema!r}")

    if rel == LEGACY_REQ_REL:
        if fm.get("location_policy") != "root-legacy":
            errors.append("root REQUIREMENTS.md requires location_policy: root-legacy")
        if not str(fm.get("legacy_reason", "")).strip():
            errors.append("root REQUIREMENTS.md requires non-empty legacy_reason")

    enforce_mode = fm.get("enforce_mode", "bootstrap")
    if enforce_mode not in ("bootstrap", "strict"):
        errors.append(f"frontmatter.enforce_mode must be 'bootstrap' or 'strict', got {enforce_mode!r}")

    ratified_by = str(fm.get("ratified_by", "")).strip()
    if ratified_by and re.search(r"\b(agent|bot|llm|claude|gpt|gemini|mayor|worker|auto)\b", ratified_by, re.IGNORECASE):
        errors.append(f"ratified_by cannot be an agent/bot identity: {ratified_by!r}")

    # Check forbidden ephemeral keys recursively in frontmatter and contract.
    def check_keys(obj: Any, where: str) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                ks = str(k)
                if ks in FORBIDDEN_EPHEMERAL_KEYS or ks.startswith("gc."):
                    errors.append(f"forbidden ephemeral key {ks!r} in {where}")
                check_keys(v, f"{where}.{ks}")
        elif isinstance(obj, list):
            for idx, item in enumerate(obj):
                check_keys(item, f"{where}[{idx}]")

    check_keys(fm, "frontmatter")
    check_keys(contract, "contract")

    seen_ids: set[str] = set()
    req_list = contract.get("requirements", [])
    if not isinstance(req_list, list):
        errors.append("contract.requirements must be a list")
        req_list = []
    for idx, entry in enumerate(req_list):
        if not isinstance(entry, dict):
            errors.append(f"contract.requirements[{idx}] must be a mapping")
            continue
        rid = str(entry.get("id", "")).strip()
        if not rid:
            errors.append(f"contract.requirements[{idx}].id is required")
            continue
        if rid in seen_ids:
            errors.append(f"duplicate requirement id {rid!r}")
        seen_ids.add(rid)
        prefix = rid.split("-", 1)[0] if "-" in rid else rid
        if prefix in FORBIDDEN_REQ_PREFIXES:
            errors.append(f"forbidden requirement ID prefix {prefix!r} in {rid!r} (use SYS-*, NG-*, or <COMP>-*)")
        elif not re.fullmatch(r"[A-Z][A-Z0-9]*-[A-Z0-9][A-Z0-9_-]*", rid):
            errors.append(f"requirement id {rid!r} must match SYS-*, NG-*, or <COMP>-*")

    components = contract.get("components", {})
    if components is not None and not isinstance(components, dict):
        errors.append("contract.components must be a mapping")
    elif isinstance(components, dict):
        for comp_name, comp in components.items():
            if not isinstance(comp, dict):
                errors.append(f"contract.components.{comp_name} must be a mapping")
                continue
            globs = comp.get("paths", comp.get("globs", []))
            if globs is not None:
                if not isinstance(globs, list):
                    errors.append(f"contract.components.{comp_name}.paths must be a list")
                else:
                    for g in globs:
                        err = _validate_glob_pattern(str(g))
                        if err:
                            errors.append(f"contract.components.{comp_name}: {err}")
            verify = comp.get("verify")
            if verify is not None and not isinstance(verify, (str, list, dict)):
                errors.append(f"contract.components.{comp_name}.verify must be string, list, or mapping")

    info["ids"] = sorted(seen_ids)
    return errors, info


def cmd_resolve(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        emit_stderr_digest("resolve", [f"repo not found: {repo}"])
        return EXIT_TEMPFAIL
    state = resolve_requirements_state(repo)
    if args.format == "json":
        print(json.dumps(state, indent=2, sort_keys=True))
    else:
        print(f"status={state['status']} mode={state['mode']} path={state['rel_path'] or '-'} sha256={state['sha256'][:12] or '-'}")
        for err in state["errors"]:
            print(f"error: {err}", file=sys.stderr)
    if state["status"] in ("conflict", "duplicate_identical", "symlink_escape", "schema_invalid"):
        return EXIT_FAIL
    if state["errors"]:
        return EXIT_FAIL
    if state["status"] == "missing" and args.strict:
        return EXIT_FAIL
    return EXIT_OK


def cmd_validate(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if args.path:
        target = Path(args.path)
        if not target.is_absolute():
            target = repo / target
    else:
        state = resolve_requirements_state(repo)
        if state["status"] == "missing":
            if args.strict:
                emit_stderr_digest("validate", ["REQUIREMENTS.md is missing (strict mode)"])
                return EXIT_FAIL
            out = {"ok": True, "status": "missing", "mode": "bootstrap", "errors": []}
            print(json.dumps(out, indent=2, sort_keys=True) if args.format == "json" else "ok (bootstrap: missing)")
            return EXIT_OK
        if state["status"] in ("conflict", "duplicate_identical", "symlink_escape", "schema_invalid"):
            emit_stderr_digest("validate", state["errors"])
            return EXIT_FAIL
        target = Path(state["path"])

    errors, info = validate_requirements_file(repo, target, require_tracked=True)
    out = {"ok": not errors, "path": info["path"], "sha256": info["sha256"], "ids": info["ids"], "errors": errors}
    if args.format == "json":
        print(json.dumps(out, indent=2, sort_keys=True))
    elif errors:
        emit_stderr_digest("validate", errors)
    else:
        print(f"ok: {target} ({len(info['ids'])} ids, sha256={info['sha256'][:12]})")
    return EXIT_FAIL if errors else EXIT_OK


def _match_any_glob(path: str, globs: list[str]) -> bool:
    return any(fnmatch.fnmatch(path, g) or (g.endswith("/**") and path.startswith(g[:-2])) for g in globs)


def cmd_query(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    state = resolve_requirements_state(repo)
    if state["status"] == "missing":
        out = {"status": "missing", "mode": "bootstrap", "requirements": [], "components": {}}
        print(json.dumps(out, indent=2, sort_keys=True) if args.format == "json" else (dump_yaml(out) if args.format == "yaml" else "REQUIREMENTS: bootstrap (missing)"))
        return EXIT_OK
    if state["status"] in ("conflict", "duplicate_identical", "symlink_escape", "schema_invalid"):
        emit_stderr_digest("query", state["errors"])
        return EXIT_FAIL
    try:
        _, contract = extract_requirements_contract(Path(state["path"]).read_text(encoding="utf-8", errors="replace"))
    except YamlError as exc:
        emit_stderr_digest("query", [str(exc)])
        return EXIT_FAIL

    paths = parse_csv_arg(args.paths) + (git_changed_files(repo, args.diff) if args.diff else [])
    comp_filter = set(parse_csv_arg(args.component))
    matched_comps: dict[str, Any] = {}
    for name, cfg in (contract.get("components") or {}).items():
        if not isinstance(cfg, dict) or (comp_filter and name not in comp_filter):
            continue
        globs = [str(g) for g in (cfg.get("paths") or cfg.get("globs") or [])]
        if paths and globs and not any(_match_any_glob(p, globs) for p in paths):
            continue
        matched_comps[name] = cfg

    matched_reqs = [
        r for r in (contract.get("requirements") or [])
        if isinstance(r, dict) and not (
            (comp_filter or paths) and r.get("component")
            and str(r["component"]) not in matched_comps
            and not str(r.get("id", "")).startswith(("SYS-", "NG-"))
        )
    ]
    payload = {"path": state["rel_path"], "sha256": state["sha256"], "mode": state["mode"], "requirements": matched_reqs, "components": matched_comps}
    if args.compact:
        lines = [f"REQUIREMENTS ({state['rel_path']} sha256={state['sha256'][:12]} mode={state['mode']}):"]
        lines.extend(f"- {r.get('id')}: {str(r.get('statement') or r.get('title') or r.get('summary') or '').strip()}" for r in matched_reqs)
        print("\n".join(lines))
    else:
        print(dump_yaml(payload) if args.format == "yaml" else json.dumps(payload, indent=2, sort_keys=True))
    return EXIT_OK


_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_OID_RE = re.compile(r"^[0-9a-f]{40}$")


def _resolve_commit_oid(repo: Path, rev: str, label: str) -> str:
    """Resolve rev to a full 40-hex commit OID, raising ValueError when it does not name a commit."""
    if not rev or rev.startswith("-"):
        raise ValueError(f"{label} is required (got {rev!r})")
    proc = git_run(repo, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    oid = proc.stdout.strip()
    if proc.returncode != 0 or not _OID_RE.match(oid):
        raise ValueError(f"{label} '{rev}' is not a valid commit in {repo}")
    return oid


def _launcher_repo_root(repo: Path) -> Path | None:
    """Resolve the owner-controlled main launcher worktree root.

    For a standalone/main checkout (`git-dir == git-common-dir`), returns `repo`.
    For a linked worktree (`git-dir != git-common-dir`), returns the main checkout
    when `git-common-dir` is `<main>/.git`; returns `None` for bare repos or
    `--separate-git-dir` so a linked worker worktree can NEVER self-approve.
    """
    if not is_git_repo(repo):
        return repo
    gd_proc = git_run(repo, "rev-parse", "--path-format=absolute", "--git-dir")
    cd_proc = git_run(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if gd_proc.returncode != 0 or cd_proc.returncode != 0:
        return None
    gd = gd_proc.stdout.strip()
    cd = cd_proc.stdout.strip()
    if not gd or not cd:
        return None
    if Path(gd).resolve() == Path(cd).resolve():
        return repo
    common = Path(cd)
    if common.name == ".git" and common.parent.is_dir() and common.parent.resolve() != repo.resolve():
        return common.parent
    return None


def _parse_valid_approval_doc(
    data: Any,
    *,
    source: str,
    target_rel: str,
) -> tuple[str | None, str | None]:
    """Validate an owner requirements approval record.

    Returns (approved_sha256, error_message). Strict schema & provenance check:
    requires status=='approved', schema=='requirements-approval.v1', matching
    target_path, 64-hex approved_sha256/target_sha256, and non-empty
    approved_by + approval_ref.
    """
    if not isinstance(data, dict):
        return None, f"{source}: approval record must be a YAML mapping"
    if str(data.get("status", "")).strip().lower() != "approved":
        return None, None
    schema = str(data.get("schema") or "").strip()
    if schema not in ("requirements-approval.v1", "requirements.proposal.v1"):
        return None, f"{source}: missing or invalid schema {schema!r} (expected 'requirements-approval.v1' or 'requirements.proposal.v1')"
    rec_target = str(data.get("target_path") or data.get("target") or "").strip()
    if not rec_target:
        return None, f"{source}: missing required target_path"
    if rec_target != target_rel:
        return None, None
    sha = str(data.get("approved_sha256") or data.get("target_sha256") or "").strip().lower()
    if not _HEX64_RE.match(sha):
        return None, f"{source}: invalid approved_sha256 {sha!r} (expected 64-hex SHA-256)"
    raw_by = data.get("approved_by")
    raw_ref = data.get("approval_ref")
    approved_by = raw_by.strip() if isinstance(raw_by, str) else ""
    approval_ref = raw_ref.strip() if isinstance(raw_ref, str) else ""
    if not approved_by or not approval_ref:
        return None, f"{source}: missing required approved_by or approval_ref"
    return sha, None


def _approved_shas_for_target(
    repo: Path,
    target_rel: str,
    *,
    approval_file: str | None = None,
    expected_sha: str | None = None,
) -> tuple[set[str], list[str]]:
    """Collect verified approved SHA-256 digests for `target_rel` from owner-controlled launcher context only.

    When explicit `expected_sha` and/or `approval_file` constraints are provided, allowed SHAs
    are strictly constrained to those explicit inputs (intersected when both are set) rather
    than unioned with `proposals/` or `GC_REQUIREMENTS_APPROVAL_SHA`.
    """
    shas: set[str] = set()
    malformed: list[str] = []
    launcher = _launcher_repo_root(repo)
    explicit_mode = bool(expected_sha or approval_file)

    if explicit_mode:
        exp_set: set[str] | None = None
        if expected_sha:
            exp_clean = expected_sha.strip().lower()
            if not _HEX64_RE.match(exp_clean):
                return set(), [f"--expected-sha is not a 64-hex SHA-256: {exp_clean!r}"]
            exp_set = {exp_clean}

        file_set: set[str] | None = None
        if approval_file:
            ap = Path(approval_file)
            if not ap.is_absolute():
                if launcher is None:
                    return set(), [f"cannot resolve relative --approval without owner launcher repo root: {approval_file}"]
                cand = launcher / ap
                if cand.is_file() or launcher.resolve() != repo.resolve() or not ap.is_file():
                    ap = cand
            if not ap.is_file():
                return set(), [f"approval file not found: {ap}"]
            try:
                data = parse_yaml_strict(ap.read_text(encoding="utf-8", errors="replace"))
            except (OSError, YamlError) as exc:
                return set(), [f"invalid approval file {ap}: {exc}"]
            sha, err = _parse_valid_approval_doc(data, source=str(ap), target_rel=target_rel)
            if err:
                return set(), [err]
            file_set = {sha} if sha else set()

        if exp_set is not None and file_set is not None:
            inter = exp_set & file_set
            if not inter:
                return set(), ["--expected-sha does not match --approval approved_sha256"]
            return inter, []
        return (exp_set if exp_set is not None else (file_set or set())), []

    env_sha = os.environ.get("GC_REQUIREMENTS_APPROVAL_SHA", "").strip().lower()
    if env_sha:
        if _HEX64_RE.match(env_sha):
            shas.add(env_sha)
        else:
            malformed.append(f"GC_REQUIREMENTS_APPROVAL_SHA is not a 64-hex SHA-256: {env_sha!r}")

    # Search ONLY the owner-controlled launcher checkout's proposals directory
    # (never a linked worker worktree's gitignored plans/, including bare-repo worktrees).
    pdir = (launcher / PROPOSALS_DIR_REL) if launcher is not None else None
    if pdir is not None and pdir.is_dir():
        for f in sorted(pdir.glob("*.yaml")):
            try:
                data = parse_yaml_strict(f.read_text(encoding="utf-8", errors="replace"))
            except (OSError, YamlError) as exc:
                malformed.append(f"{f.name}: invalid YAML: {exc}")
                continue
            sha, err = _parse_valid_approval_doc(data, source=f.name, target_rel=target_rel)
            if err:
                malformed.append(err)
            elif sha:
                shas.add(sha)
    return shas, malformed


def _target_rev_from_diff_range(diff_range: str | None) -> str | None:
    if not diff_range:
        return None
    safe_range = _validate_diff_range(diff_range)
    if "..." in safe_range:
        return safe_range.split("...", 1)[1].strip()
    if ".." in safe_range:
        return safe_range.split("..", 1)[1].strip()
    # Single rev (`git diff A`) compares commit A against the working tree.
    return None


def _is_staged_change(repo: Path, rel: str) -> bool:
    proc = git_run(repo, "diff", "--cached", "--no-renames", "--name-only", "--", rel)
    if proc.returncode != 0:
        raise OpsError(f"git diff --cached --name-only -- {rel} failed: {proc.stderr.strip()}")
    return rel in {ln.strip() for ln in proc.stdout.splitlines() if ln.strip()}


def _staged_blob_sha256(repo: Path, rel: str) -> tuple[str | None, bool]:
    """Return (sha256_or_none, is_symlink) for the staged index entry at `rel`."""
    ls_proc = git_run(repo, "ls-files", "-s", "--", rel)
    if ls_proc.returncode != 0:
        raise OpsError(f"git ls-files -s -- {rel} failed: {ls_proc.stderr.strip()}")
    for ln in ls_proc.stdout.splitlines():
        if ln.startswith("120000 "):
            return None, True
    proc = subprocess.run(
        ["git", "-C", str(repo), "show", f":{rel}"],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return None, False
    return hashlib.sha256(proc.stdout).hexdigest().lower(), False


def _worktree_blob_sha256(repo: Path, rel: str) -> tuple[str | None, bool]:
    """Return (sha256_or_none, is_symlink) for the working-tree path at `rel`."""
    if has_symlink_component(repo, rel):
        return None, True
    p = repo / rel
    if not p.is_file():
        return None, False
    try:
        if not p.resolve().is_relative_to(repo.resolve()):
            return None, True
    except OSError:
        return None, True
    return sha256_file(p).lower(), False


def _sha256_at_rev_or_worktree(repo: Path, rel: str, target_rev: str | None) -> str | None:
    """Hash the target commit's blob for a committed range, or staged/working-copy bytes for preflight.

    Rejects symlinks in working-tree mode and checks the staged index blob (`git show :<rel>`)
    when staged changes differ from the working tree.
    """
    if target_rev is not None:
        proc = subprocess.run(
            ["git", "-C", str(repo), "show", f"{target_rev}:{rel}"],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            return None
        return hashlib.sha256(proc.stdout).hexdigest().lower()
    wt_sha, wt_is_link = _worktree_blob_sha256(repo, rel)
    if wt_is_link:
        return None
    if _is_staged_change(repo, rel):
        idx_sha, idx_is_link = _staged_blob_sha256(repo, rel)
        if idx_is_link:
            return None
        if idx_sha != wt_sha:
            return idx_sha
    return wt_sha


def _finding(check: str, rel: str, line: int, rule: str, message: str, severity: str = "blocking") -> dict[str, Any]:
    return {"check": check, "severity": severity, "file": rel, "line": line, "rule": rule, "message": message}


def _requirements_finding(rel: str, rule: str, message: str) -> dict[str, Any]:
    return _finding("diff-guard", rel, 1, rule, message)


def _range_endpoint_oids(repo: Path, diff_range: str) -> tuple[str, str]:
    """Resolve a validated A..B or A...B range to (base_oid, head_oid)."""
    sep = "..." if "..." in diff_range else ".."
    left, right = diff_range.split(sep, 1)
    try:
        base_oid = _resolve_commit_oid(repo, left, "range base")
        head_oid = _resolve_commit_oid(repo, right, "range head")
    except ValueError as exc:
        raise OpsError(str(exc)) from exc
    if sep == "...":
        proc = git_run(repo, "merge-base", base_oid, head_oid)
        if proc.returncode != 0:
            raise OpsError(f"git merge-base {diff_range} failed: {proc.stderr.strip()}")
        base_oid = proc.stdout.strip()
    return base_oid, head_oid


def _requirements_tree_modes(repo: Path, rev: str) -> dict[str, str]:
    """Return {rel_path: git mode} for the requirements files present at rev."""
    proc = git_run(repo, "ls-tree", "-z", rev, "--", CANONICAL_REQ_REL, LEGACY_REQ_REL)
    if proc.returncode != 0:
        raise OpsError(f"git ls-tree {rev} failed: {proc.stderr.strip()}")
    modes: dict[str, str] = {}
    for entry in proc.stdout.split("\0"):
        if entry:
            header, _, rel = entry.partition("\t")
            modes[rel] = header.split(" ", 1)[0]
    return modes


def _requirements_range_findings(
    repo: Path,
    diff_range: str,
    approvals: Mapping[str, tuple[set[str], str]],
) -> tuple[list[str], list[dict[str, Any]]]:
    """Check every commit in a range, then its net diff, for unapproved requirements states.

    An unapproved edit stays in published history even when a later commit reverts it,
    so the net diff alone is not enough.
    """
    base_oid, head_oid = _range_endpoint_oids(repo, diff_range)
    touched: set[str] = set()
    findings: list[dict[str, Any]] = []

    def inspect(rev: str, changed: set[str], where: str) -> None:
        modes = _requirements_tree_modes(repo, rev)
        for rel in sorted(changed | {r for r, mode in modes.items() if mode == "120000"}):
            touched.add(rel)
            if modes.get(rel) == "120000":
                findings.append(_requirements_finding(rel, "requirements_symlink_forbidden", f"{rel} is a symlink {where} (requirements_symlink_forbidden)"))
                continue
            if rel not in modes:
                findings.append(_requirements_finding(rel, "requirements_deleted_unapproved", f"{rel} deleted without matching approval {where} (requirements_deleted_unapproved)"))
                continue
            blob_sha = _sha256_at_rev_or_worktree(repo, rel, rev)
            approved_shas, detail = approvals[rel]
            if blob_sha not in approved_shas:
                findings.append(_requirements_finding(
                    rel, "unapproved_requirements_mutation",
                    f"{rel} (sha256={(blob_sha or 'unreadable')[:12]} {where} has no matching approved SHA{detail}) (unapproved_requirements_mutation)",
                ))

    def requirement_paths(proc: subprocess.CompletedProcess[str], what: str) -> set[str]:
        if proc.returncode != 0:
            raise OpsError(f"{what} failed: {proc.stderr.strip()}")
        return {name for name in proc.stdout.split("\0") if name in (CANONICAL_REQ_REL, LEGACY_REQ_REL)}

    history = git_run(repo, "rev-list", "--reverse", "--parents", f"{base_oid}..{head_oid}")
    if history.returncode != 0:
        raise OpsError(f"git rev-list {base_oid}..{head_oid} failed: {history.stderr.strip()}")
    for line in history.stdout.splitlines():
        sha, *parents = line.split()
        if len(parents) > 1:
            proc = git_run(repo, "diff", "--no-renames", "--name-only", "-z", f"{parents[0]}..{sha}")
        else:
            proc = git_run(repo, "diff-tree", "-r", "--root", "--no-commit-id", "--name-only", "--no-renames", "-z", sha)
        changed = requirement_paths(proc, f"requirements history scan of {sha}")
        if changed:
            inspect(sha, changed, f"in commit {sha[:12]}")

    net = git_run(repo, "diff", "--no-renames", "--name-only", "-z", f"{base_oid}..{head_oid}")
    inspect(head_oid, requirement_paths(net, "requirements net diff"), f"at {head_oid[:12]}")
    return sorted(touched), findings


def _check_requirements_approval(
    repo: Path,
    diff_range: str | None,
    *,
    approval_file: str | None = None,
    expected_sha: str | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Unified requirements mutation & approval check shared by diff-guard and gate.

    Returns (touched_rel_paths, blocking_findings).
    """
    if diff_range is not None and _target_rev_from_diff_range(diff_range) is not None:
        approvals: dict[str, tuple[set[str], str]] = {}
        for rel in (CANONICAL_REQ_REL, LEGACY_REQ_REL):
            allowed, bad = _approved_shas_for_target(repo, rel, approval_file=approval_file, expected_sha=expected_sha)
            approvals[rel] = (allowed, f" (malformed proposals: {'; '.join(bad[:2])})" if bad else "")
        return _requirements_range_findings(repo, diff_range, approvals)

    touched = _req_touched_in_git(repo, diff_range)
    if not touched:
        return [], []
    findings: list[dict[str, Any]] = []
    for rel in touched:
        approved_shas, malformed = _approved_shas_for_target(
            repo,
            rel,
            approval_file=approval_file,
            expected_sha=expected_sha,
        )
        detail = f" (malformed proposals: {'; '.join(malformed[:2])})" if malformed else ""
        wt_sha, wt_is_link = _worktree_blob_sha256(repo, rel)
        staged = _is_staged_change(repo, rel)
        idx_sha, idx_is_link = _staged_blob_sha256(repo, rel) if staged else (None, False)
        if wt_is_link or idx_is_link:
            findings.append(_requirements_finding(rel, "unapproved_requirements_mutation", f"{rel} (symlink rejected)"))
            continue
        if staged and idx_sha != wt_sha:
            if not idx_sha:
                findings.append(_requirements_finding(rel, "unapproved_requirements_mutation", f"{rel} (staged deletion without matching approval)"))
            elif idx_sha not in approved_shas:
                findings.append(_requirements_finding(rel, "unapproved_requirements_mutation", f"{rel} (staged sha256={idx_sha[:12]} has no matching approved SHA{detail})"))
        if not wt_sha:
            findings.append(_requirements_finding(rel, "unapproved_requirements_mutation", f"{rel} (deleted without matching approval)"))
        elif wt_sha not in approved_shas:
            findings.append(_requirements_finding(rel, "unapproved_requirements_mutation", f"{rel} (sha256={wt_sha[:12]} has no matching approved SHA{detail})"))
    return touched, findings


def _req_touched_in_git(repo: Path, diff_range: str | None) -> list[str]:
    changed = git_changed_files(repo, diff_range)
    return [p for p in changed if p in (CANONICAL_REQ_REL, LEGACY_REQ_REL)]


def cmd_diff_guard(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not is_git_repo(repo):
        emit_stderr_digest("diff-guard", [f"not a git repository: {repo}"])
        return EXIT_TEMPFAIL
    diff_range = resolve_diff_range(repo, args.diff, args.base_sha, args.head_sha)
    touched, req_findings = _check_requirements_approval(
        repo,
        diff_range,
        approval_file=args.approval,
        expected_sha=args.expected_sha,
    )
    if not touched:
        out = {"ok": True, "touched": [], "approved": True}
        print(json.dumps(out, indent=2, sort_keys=True) if args.format == "json" else "diff-guard: ok (no REQUIREMENTS.md changes)")
        return EXIT_OK

    if req_findings:
        unapproved = [f["message"] for f in req_findings]
        msg = [
            "unapproved REQUIREMENTS.md mutation detected:",
            *[f"  - {u}" for u in unapproved],
            f"record an owner approval under {PROPOSALS_DIR_REL}/ or revert the change.",
        ]
        if args.format == "json":
            print(json.dumps({"ok": False, "touched": touched, "unapproved": unapproved}, indent=2, sort_keys=True))
        else:
            emit_stderr_digest("diff-guard", msg)
        return EXIT_FAIL

    out = {"ok": True, "touched": touched, "approved": True}
    print(json.dumps(out, indent=2, sort_keys=True) if args.format == "json" else f"diff-guard: ok (approved: {', '.join(touched)})")
    return EXIT_OK


# ---------------------------------------------------------------------------
# Hygiene checks: provenance, doc-bloat, comments, stale-refs, commits, gate, audit
# ---------------------------------------------------------------------------

_BEAD_LIKE_RE = re.compile(r"\b([a-z]{2,4})-([a-z0-9]{4,6})\b")
_EXPLICIT_WORKFLOW_ID_RE = re.compile(r"\b(?:REQ|TASK|EDIT|US|TS|AC|OQ)-\d+\b")
_PLANS_REF_RE = re.compile(r"(?:^|[\s(`\"'])(?:plans/|\{artifact_root\}/)")
_AI_CHATTER_RE = re.compile(
    r"\b(?:as an ai|generated by (?:an? )?(?:ai|llm|assistant)|written with ai(?: help)?|i(?:'ve| have) updated this|"
    r"per user(?:'s)? request|per your request|prompted to)\b",
    re.IGNORECASE,
)

# Common English kebab-case prefixes/words that must NOT trigger bead-ID FPs.
_SAFE_KEBAB_WORDS = {
    "bd-close", "bd-show", "bd-list", "bd-update", "ci-strategy", "pre-commit", "post-commit",
    "fast-path", "dry-run", "end-user", "sub-agent", "no-op", "re-run", "co-author", "in-place",
    "non-goal", "off-by", "up-to", "ad-hoc", "utf-8", "sha-256", "py-yaml", "go-mod", "js-doc",
    "no-cache", "on-error", "by-name", "to-do", "re-read", "in-line", "de-dup", "re-use",
}
_ENGLISH_RIGHT_PARTS = {
    "close", "check", "build", "tests", "test", "lint", "sync", "plan", "work", "docs", "refs",
    "diff", "path", "name", "mode", "type", "kind", "size", "hash", "list", "init", "push",
    "pull", "load", "save", "read", "edit", "copy", "move", "open", "exit", "fail", "pass",
    "skip", "warn", "info", "none", "true", "false", "null", "auto", "only", "base", "head",
    "root", "item", "step", "loop", "hook", "gate", "lane", "tier", "pack", "city", "rigs",
    "file", "line", "code", "json", "yaml", "toml", "bash", "text", "html", "http", "grpc",
    "auth", "user", "role", "team", "time", "date", "meta", "data", "body", "flag", "args",
    "opts", "conf", "env", "log", "tmp", "out", "err", "run", "cmd", "api", "cli", "sdk",
}


def _looks_like_bead_id(token: str) -> bool:
    low = token.lower()
    if low in _SAFE_KEBAB_WORDS:
        return False
    _left, right = low.split("-", 1)
    if right in _ENGLISH_RIGHT_PARTS:
        return False
    # Real bead IDs use mixed alphanumeric suffixes; avoid English words and pure numbers.
    return any(ch.isdigit() for ch in right) and any(ch.isalpha() for ch in right)


def _load_canonical_allow_ids(repo: Path) -> set[str]:
    state = resolve_requirements_state(repo)
    if not state["path"] or state["status"] in ("conflict", "schema_invalid", "symlink_escape"):
        return set()
    try:
        _, info = validate_requirements_file(repo, Path(state["path"]), require_tracked=False)
        return set(info["ids"])
    except OSError:
        return set()


def _scan_text_for_provenance(rel_path: str, lines: list[tuple[int, str]], allow_ids: set[str], allow_prefixes: list[str]) -> list[dict[str, Any]]:
    if rel_path.startswith("plans/") or rel_path in (CANONICAL_REQ_REL, LEGACY_REQ_REL):
        return []
    findings: list[dict[str, Any]] = []
    for lineno, text in lines:
        for m in _EXPLICIT_WORKFLOW_ID_RE.finditer(text):
            tok = m.group(0)
            if tok not in allow_ids and tok.split("-", 1)[0] not in allow_prefixes:
                findings.append(_finding("provenance", rel_path, lineno, "workflow_id", f"leaked workflow ID {tok!r}"))
        if _PLANS_REF_RE.search(text) and not rel_path.endswith((".gitignore", ".gc-hygiene.toml")):
            findings.append(_finding("provenance", rel_path, lineno, "plans_ref", "tracked file references ephemeral plans/ or {artifact_root}/"))
        if _AI_CHATTER_RE.search(text):
            findings.append(_finding("provenance", rel_path, lineno, "ai_chatter", "AI meta-chatter phrase detected"))
        for m in _BEAD_LIKE_RE.finditer(text):
            tok = m.group(0)
            if tok not in allow_ids and m.group(1) not in allow_prefixes and _looks_like_bead_id(tok):
                findings.append(_finding("provenance", rel_path, lineno, "bead_id", f"possible bead ID leak {tok!r}"))
    return findings


def _collect_full_repo_files(repo: Path, ignore_paths: list[str]) -> list[str]:
    if is_git_repo(repo):
        proc = git_run(repo, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
        if proc.returncode == 0:
            return sorted(
                {
                    rel
                    for rel in proc.stdout.split("\0")
                    if rel
                    and not any(part in SKIP_DIRS for part in rel.split("/")[:-1])
                    and not (ignore_paths and _match_any_glob(rel, ignore_paths))
                    and (repo / rel).is_file()
                }
            )
    out: list[str] = []
    for root, dirs, files in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for fname in sorted(files):
            rel = (Path(root) / fname).relative_to(repo).as_posix()
            if not (ignore_paths and _match_any_glob(rel, ignore_paths)):
                out.append(rel)
    return out


def _read_lines_numbered(path: Path) -> list[tuple[int, str]]:
    try:
        return list(enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1))
    except OSError:
        return []


def run_provenance(repo: Path, diff_range: str | None, full: bool, explicit_files: list[str]) -> list[dict[str, Any]]:
    cfg = load_hygiene_config(repo)
    allow_ids, allow_prefixes, ignore = _load_canonical_allow_ids(repo), [str(p) for p in cfg["allow_id_prefixes"]], cfg["ignore_paths"]
    items = (
        [(rel, _read_lines_numbered(repo / rel)) for rel in (explicit_files or _collect_full_repo_files(repo, ignore)) if (repo / rel).is_file()]
        if (full or explicit_files)
        else list(git_added_lines_by_file(repo, diff_range).items())
    )
    return [f for rel, lines in items if not (ignore and _match_any_glob(rel, ignore)) for f in _scan_text_for_provenance(rel, lines, allow_ids, allow_prefixes)]


_UNSOLICITED_DOC_DIRS = ("docs/solutions/", "docs/brainstorms/", "docs/plans/", "docs/residual-review-findings/")
_EXEMPT_DOCS = {"README.md", "AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md", "LICENSE", "baseline.txt", CANONICAL_REQ_REL, LEGACY_REQ_REL}


def run_doc_bloat(repo: Path, diff_range: str | None, full: bool, explicit_files: list[str]) -> list[dict[str, Any]]:
    cfg = load_hygiene_config(repo)
    exempt, allow_dirs, ignore = _EXEMPT_DOCS | set(cfg["exempt_doc_paths"]), set(cfg["allow_doc_dirs"]), cfg["ignore_paths"]
    findings: list[dict[str, Any]] = []
    targets = explicit_files or (_collect_full_repo_files(repo, ignore) if full else git_changed_files(repo, diff_range))
    for rel in targets:
        if rel in exempt or Path(rel).name == "baseline.txt" or (ignore and _match_any_glob(rel, ignore)):
            continue
        for d in _UNSOLICITED_DOC_DIRS:
            if d not in allow_dirs and rel.startswith(d):
                findings.append(_finding("doc-bloat", rel, 1, "unsolicited_doc_dir", f"unsolicited documentation directory {d}"))
                break
        if rel.startswith("docs/archive/") and not cfg["include_archive"] and "docs/archive/" not in allow_dirs and rel != "docs/archive/README.md":
            findings.append(_finding("doc-bloat", rel, 1, "archive_hoarding", "new/changed file under docs/archive/ without opt-in", "advisory"))
    if (repo / "plans").exists() and is_git_repo(repo) and not git_is_ignored(repo, "plans/") and not git_is_ignored(repo, "plans/_probe"):
        findings.append(_finding("doc-bloat", ".gitignore", 1, "plans_not_gitignored", "plans/ directory exists but is not gitignored"))
    if not full and is_git_repo(repo):
        limit = cfg["max_doc_line_growth"]
        for rel, lines in git_added_lines_by_file(repo, diff_range).items():
            if rel not in exempt and rel.lower().endswith((".md", ".rst", ".txt")) and len(lines) > limit:
                findings.append(_finding("doc-bloat", rel, 1, "doc_line_inflation", f"added {len(lines)} doc lines (> threshold {limit})", "advisory"))
    return findings


# Extensible comment-family map (Constraint 6: language-agnostic).
_COMMENT_FAMILIES: dict[str, tuple[str, ...]] = {
    "hash": (".py", ".sh", ".bash", ".zsh", ".toml", ".yaml", ".yml", ".rb", ".pl", ".r", ".cmake", ".mk", ".bzl", ".buck", ".star", ".ini", ".conf", ".cfg", ".nix", ".tf", ".hcl"),
    "slash": (".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".rs", ".go", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".zig", ".java", ".kt", ".scala", ".cs", ".swift", ".dart", ".proto", ".css", ".scss", ".less"),
    "semi": (".asm", ".s", ".S", ".lisp", ".clj", ".el", ".scm"),
    "dash": (".sql", ".lua", ".hs", ".ada", ".vhdl"),
    "html": (".md", ".html", ".xml", ".svg"),
}
_DIRECTIVE_RE = re.compile(
    r"\b(?:noqa|type:\s*ignore|pylint:|flake8:|ruff:|mypy:|eslint-|prettier-ignore|"
    r"shellcheck|nolint|clippy:|allow\(|SAFETY:|SPDX-License-Identifier|pragma|fmt:\s*off)\b",
    re.IGNORECASE,
)
_BAD_COMMENT_RE = re.compile(
    r"\b(?:workaround|temporary hack|quick hack|dirty hack|hack(?:y)? to make|"
    r"just in case|written with ai(?: help)?|generated by (?:ai|llm)|"
    r"for now until|leaving this here|do not touch for now)\b",
    re.IGNORECASE,
)


def _extract_comment_text(ext: str, line: str, custom_styles: dict[str, str]) -> str | None:
    if ext in custom_styles:
        prefix = custom_styles[ext]
        if prefix == "<!--":
            m = re.search(r"<!--(.*?)-->", line)
            return m.group(1).strip() if m else None
        idx = line.find(prefix)
        return line[idx + len(prefix) :].strip() if idx >= 0 else None
    if ext in _COMMENT_FAMILIES["hash"]:
        return _find_line_comment(line, "#")
    if ext in _COMMENT_FAMILIES["slash"]:
        if (c := _find_line_comment(line, "//")) is not None:
            return c
        m = re.search(r"/\*(.*?)(?:\*/|$)", line)
        return m.group(1).strip() if m else None
    if ext in _COMMENT_FAMILIES["semi"]:
        return _find_line_comment(line, ";")
    if ext in _COMMENT_FAMILIES["dash"]:
        return _find_line_comment(line, "--")
    if ext in _COMMENT_FAMILIES["html"]:
        m = re.search(r"<!--(.*?)-->", line)
        return m.group(1).strip() if m else None
    return None


def _find_line_comment(line: str, marker: str) -> str | None:
    quote: str | None = None
    mlen, i, n = len(marker), 0, len(line)
    while i < n:
        c = line[i]
        if quote:
            if c == "\\":
                i += 2; continue
            if c == quote:
                quote = None
        elif c in ("'", '"'):
            quote = c
        elif line[i : i + mlen] == marker:
            if marker == "//" and i > 0 and line[i - 1] == ":":
                i += mlen; continue
            return line[i + mlen :].strip()
        i += 1
    return None


def run_comments(repo: Path, diff_range: str | None, full: bool, explicit_files: list[str]) -> list[dict[str, Any]]:
    cfg = load_hygiene_config(repo)
    custom_styles, ignore = {str(k): str(v) for k, v in cfg["comment_styles"].items()}, cfg["ignore_paths"]
    findings: list[dict[str, Any]] = []
    items = (
        [(rel, _read_lines_numbered(repo / rel)) for rel in (explicit_files or _collect_full_repo_files(repo, ignore)) if (repo / rel).is_file()]
        if (full or explicit_files)
        else list(git_added_lines_by_file(repo, diff_range).items())
    )
    for rel, lines in items:
        if ignore and _match_any_glob(rel, ignore):
            continue
        ext = Path(rel).suffix.lower()
        for lineno, line in lines:
            comment = _extract_comment_text(ext, line, custom_styles)
            if comment and not _DIRECTIVE_RE.search(comment) and not re.search(r"copyright|license", comment, re.IGNORECASE):
                if m := _BAD_COMMENT_RE.search(comment):
                    findings.append(_finding("comments", rel, lineno, "comment_hygiene", f"hack-justifying/hedging/AI comment ({m.group(0)!r})"))
    return findings


_DEFAULT_PATH_EXTS = (
    "md|rst|txt|py|sh|bash|go|rs|ts|tsx|js|jsx|mjs|cjs|c|h|cc|cpp|hpp|zig|"
    "toml|yaml|yml|json|sql|lua|asm|s|bzl|buck|cmake|mk|css|html|xml|proto|tf|hcl"
)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
_BACKTICK_RE = re.compile(r"`([^`\n]+)`")


def _slugify_heading(text: str) -> str:
    s = re.sub(r"[^\w\s-]", "", re.sub(r"`([^`]*)`", r"\1", text.strip().lower()))
    return re.sub(r"\s+", "-", s.strip())


def _collect_md_anchors(path: Path) -> set[str]:
    anchors, in_fence = set(), False
    for _, line in _read_lines_numbered(path):
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
        elif not in_fence and (m := re.match(r"^#{1,6}\s+(.+)$", stripped)):
            anchors.add(_slugify_heading(m.group(1)))
    return anchors


def run_stale_refs(repo: Path, diff_range: str | None, full: bool, explicit_files: list[str]) -> list[dict[str, Any]]:
    cfg = load_hygiene_config(repo)
    ignore = cfg["ignore_paths"]
    extra_exts = [e.lstrip(".").lower() for e in cfg["path_extensions"]]
    ext_alt = _DEFAULT_PATH_EXTS + ("|" + "|".join(re.escape(e) for e in extra_exts) if extra_exts else "")
    backtick_path_re = re.compile(rf"^(?:\./)?((?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+|\.?[A-Za-z0-9_-]+\.(?:{ext_alt}))$")

    targets = explicit_files or [
        r for r in (_collect_full_repo_files(repo, ignore) if full else git_changed_files(repo, diff_range))
        if r.lower().endswith(".md")
    ]
    findings: list[dict[str, Any]] = []
    anchor_cache: dict[Path, set[str]] = {}

    for rel in targets:
        if (ignore and _match_any_glob(rel, ignore)) or not (md_path := repo / rel).is_file():
            continue
        in_fence = False
        for lineno, line in _read_lines_numbered(md_path):
            if line.lstrip().startswith(("```", "~~~")):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            for m in _MD_LINK_RE.finditer(line):
                label, target = m.group(1).strip(), m.group(2).strip()
                if target.startswith(("http://", "https://", "mailto:", "file://", "conversation://", "data:")):
                    continue
                fpath_part, _, anchor = target.partition("#")
                resolved = md_path if not fpath_part else (md_path.parent / fpath_part).resolve()
                if fpath_part and not resolved.exists():
                    findings.append(_finding("stale-refs", rel, lineno, "broken_link", f"broken link target {target!r}"))
                    continue
                if fpath_part and label.endswith("/") and resolved.is_file():
                    findings.append(_finding("stale-refs", rel, lineno, "dir_label_to_file", f"directory label {label!r} points to file {target!r}"))
                if anchor and resolved.is_file() and resolved.suffix.lower() == ".md":
                    anchors = anchor_cache.setdefault(resolved, _collect_md_anchors(resolved))
                    if anchor.lower() not in anchors:
                        findings.append(_finding("stale-refs", rel, lineno, "broken_anchor", f"broken heading anchor '#{anchor}' in {resolved.name}"))
            for m in _BACKTICK_RE.finditer(line):
                tok = m.group(1).strip()
                if "/" not in tok or any(ch in tok for ch in " <>*{}$|:") or tok.startswith(("http://", "https://", "plans/", "refs/")) or not backtick_path_re.match(tok):
                    continue
                clean = tok.rstrip("/")
                if not (repo / clean).exists() and not (md_path.parent / clean).exists():
                    findings.append(_finding("stale-refs", rel, lineno, "dead_path_ref", f"backticked path does not exist: {tok!r}", "advisory"))
    return findings


def _check_commit_message(msg: str, allow_ids: set[str], allow_prefixes: list[str], label: str) -> list[dict[str, Any]]:
    findings = _scan_text_for_provenance(label, list(enumerate(msg.splitlines(), 1)), allow_ids, allow_prefixes)
    for f in findings:
        f["check"] = "commits"
    return findings


def run_commits(repo: Path, diff_range: str | None) -> list[dict[str, Any]]:
    if not is_git_repo(repo):
        return []
    cfg = load_hygiene_config(repo)
    allow_ids, allow_prefixes = _load_canonical_allow_ids(repo), [str(p) for p in cfg["allow_id_prefixes"]]
    proc = git_run(repo, "log", "--format=%H%x00%B%x1e", diff_range or "HEAD~1..HEAD")
    if proc.returncode != 0:
        return []
    findings: list[dict[str, Any]] = []
    for raw_rec in proc.stdout.split("\x1e"):
        if "\x00" in raw_rec.strip():
            sha, body = raw_rec.strip().split("\x00", 1)
            findings.extend(_check_commit_message(body, allow_ids, allow_prefixes, f"commit:{sha[:10]}"))
    return findings


def _format_findings(findings: list[dict[str, Any]], fmt: str) -> str:
    if fmt == "json":
        blocking = sum(1 for f in findings if f.get("severity") == "blocking")
        return json.dumps({"ok": blocking == 0, "blocking_count": blocking, "total": len(findings), "findings": findings}, indent=2, sort_keys=True)
    return "\n".join(f"[{f['check']}/{f['severity']}] {f['file']}:{f['line']} {f['rule']}: {f['message']}" for f in findings)


def _emit_check_result(check_name: str, findings: list[dict[str, Any]], fmt: str, artifact_root: Path | None = None) -> int:
    blocking = [f for f in findings if f.get("severity") == "blocking"]
    if fmt == "json":
        print(_format_findings(findings, "json"))
    elif blocking:
        emit_stderr_digest(
            check_name, [f"{f['file']}:{f['line']} [{f['check']}/{f['rule']}] {f['message']}" for f in blocking],
            artifact_root=artifact_root, overflow_name=f"{check_name}.log",
        )
    else:
        print(f"{check_name}: ok" + (f" ({len(findings)} advisory)" if findings else ""))
    return EXIT_FAIL if blocking else EXIT_OK


def cmd_stale_refs(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        emit_stderr_digest("stale-refs", [f"repo not found: {repo}"])
        return EXIT_TEMPFAIL
    try:
        findings = run_stale_refs(repo, args.diff, args.full, parse_csv_arg(args.files))
    except OpsError as exc:
        emit_stderr_digest("stale-refs", [str(exc)])
        return EXIT_TEMPFAIL
    if args.output:
        atomic_write_text(Path(args.output), _format_findings(findings, "json") + "\n")
    rc = _emit_check_result("stale-refs", findings, args.format)
    return EXIT_OK if args.no_fail_on_findings else rc


def cmd_gate(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        emit_stderr_digest("gate", [f"repo not found: {repo}"])
        return EXIT_TEMPFAIL
    diff_range = resolve_diff_range(repo, args.diff, args.base_sha, args.head_sha)
    files = parse_csv_arg(args.files)
    artifact_root = Path(args.artifact_root) if args.artifact_root else None
    findings: list[dict[str, Any]] = []
    try:
        if not args.skip_diff_guard and is_git_repo(repo):
            findings.extend(_check_requirements_approval(repo, diff_range, approval_file=args.approval, expected_sha=args.expected_sha)[1])
        if args.bundle in ("work", "integration", "docs", "all"):
            findings.extend(run_provenance(repo, diff_range, args.full, files))
            findings.extend(run_doc_bloat(repo, diff_range, args.full, files))
        if args.bundle in ("work", "integration", "all"):
            findings.extend(run_comments(repo, diff_range, args.full, files))
        if args.bundle in ("docs", "integration", "all") or any(f.lower().endswith(".md") for f in files):
            findings.extend(run_stale_refs(repo, diff_range, args.full, files))
        if args.bundle in ("work", "integration", "all") and diff_range:
            findings.extend(run_commits(repo, diff_range))
        if args.strict:
            for f in findings:
                if f.get("severity") == "advisory":
                    f["severity"] = "blocking"
    except OpsError as exc:
        emit_stderr_digest("gate", [str(exc)])
        return EXIT_TEMPFAIL
    return _emit_check_result("gate", findings, args.format, artifact_root)


def cmd_audit(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        emit_stderr_digest("audit", [f"repo not found: {repo}"])
        return EXIT_TEMPFAIL
    try:
        req_state = resolve_requirements_state(repo)
        prov, bloat, stale, comments = (fn(repo, None, True, []) for fn in (run_provenance, run_doc_bloat, run_stale_refs, run_comments))
    except OpsError as exc:
        emit_stderr_digest("audit", [str(exc)])
        return EXIT_TEMPFAIL
    counts = {
        "provenance_blocking": sum(1 for f in prov if f["severity"] == "blocking"),
        "doc_bloat_blocking": sum(1 for f in bloat if f["severity"] == "blocking"),
        "stale_refs_blocking": sum(1 for f in stale if f["severity"] == "blocking"),
        "stale_refs_advisory": sum(1 for f in stale if f["severity"] == "advisory"),
        "comments_blocking": sum(1 for f in comments if f["severity"] == "blocking"),
    }
    summary = {
        "schema": "gc.audit.v1", "repo": str(repo), "counts": counts,
        "requirements": {k: req_state[k] for k in ("status", "mode", "git_tracked", "errors")} | {
            "path": req_state["rel_path"], "sha256": req_state["sha256"][:12] if req_state["sha256"] else "",
        },
    }
    if args.format == "json" and not args.summary:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        r = summary["requirements"]
        print(f"audit: req={r['status']}({r['mode']},tracked={r['git_tracked']}) provenance={counts['provenance_blocking']} doc_bloat={counts['doc_bloat_blocking']} stale_refs={counts['stale_refs_blocking']}(+{counts['stale_refs_advisory']}adv) comments={counts['comments_blocking']}")
    return EXIT_OK


# ---------------------------------------------------------------------------
# Language-agnostic quality gate discovery (Constraint 4 & Constraint 6)
# ---------------------------------------------------------------------------


def _add_gate(gates: dict[str, dict[str, Any]], cat: str, cmd: str, source: str) -> None:
    entry = gates[cat]
    if cmd not in entry["commands"]:
        entry["commands"].append(cmd)
    if source not in entry["sources"]:
        entry["sources"].append(source)
    entry["status"] = "covered"


READONLY_FORMAT_TARGETS = ("fmt-check", "format-check", "check-fmt", "check-format")
GOFMT_CHECK_CMD = 'command -v gofmt >/dev/null 2>&1 && out="$(gofmt -l .)" && test -z "$out"'


def _mutating_gate_reason(cmd: str) -> str:
    """Name the source-rewriting tool a gate command invokes, or "" when it only checks."""
    for segment in re.split(r"&&|\|\||[;|&\n]", cmd):
        words = [w.strip("\"'") for w in re.sub(r"\$\(|[()`{}]", " ", segment).split()]
        names = [w.rsplit("/", 1)[-1] for w in words]
        flags = set(words)
        checking = bool(flags & {"--check", "--diff"})
        for idx, name in enumerate(names):
            rest = set(words[idx + 1 :])
            if name == "gofmt" and "-w" in rest:
                return "gofmt -w"
            if name in ("make", "just") and rest & {"fmt", "format"}:
                return f"{name} fmt"
            if name == "ruff" and "format" in rest and not checking:
                return "ruff format without --check"
            if name == "cargo" and "fmt" in rest and not checking:
                return "cargo fmt without --check"
            if name == "prettier" and rest & {"--write", "-w"}:
                return "prettier --write"
            if name == "black" and not checking:
                return "black without --check"
            if name == "eslint" and "--fix" in rest:
                return "eslint --fix"
    return ""


def _requirements_gates(repo: Path, components: list[str] | None) -> list[tuple[str, str, str]]:
    """`verify` commands from the REQUIREMENTS contract, raising ValueError when they cannot be trusted."""
    try:
        state = resolve_requirements_state(repo)
        if state["status"] in ("conflict", "symlink_escape"):
            raise ValueError(f"REQUIREMENTS.md is {state['status']}: {'; '.join(state['errors'])}")
        if not state["path"]:
            return []
        text = Path(state["path"]).read_text(encoding="utf-8")
        # Prose with no contract section and no yaml `verify` key declares no commands.
        declares = re.search(r"(?m)^##\s+Canonical Contract\s*$", text) or (
            re.search(r"(?im)^```(?:yaml|yml)\b", text) and re.search(r"\bverify\s*:", text)
        )
        if not declares:
            return []
        _, contract = extract_requirements_contract(text)
    except (OSError, UnicodeDecodeError, YamlError) as exc:
        raise ValueError(f"unreadable or malformed REQUIREMENTS.md verify block: {exc}") from exc
    comp_map = contract.get("components") or {}
    if not isinstance(comp_map, dict):
        raise ValueError("malformed REQUIREMENTS.md verify block: components must be a mapping")

    found: list[tuple[str, str, str]] = []

    def take(cat: str, value: Any, src: str) -> None:
        values = [value] if isinstance(value, str) else value
        if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
            raise ValueError(f"malformed REQUIREMENTS.md verify block in {src}: commands must be non-empty strings")
        found.extend((cat, v.strip(), src) for v in values)

    for name, cfg in comp_map.items():
        if components and name not in components:
            continue
        if not isinstance(cfg, dict):
            raise ValueError(f"malformed REQUIREMENTS.md verify block: component {name} must be a mapping")
        verify = cfg.get("verify")
        if verify is None:
            continue
        src = f"{state['rel_path']}:{name}"
        if isinstance(verify, dict):
            unknown = sorted(set(verify) - set(GATE_CATEGORIES))
            if unknown:
                raise ValueError(f"malformed REQUIREMENTS.md verify block in {src}: unknown categories {', '.join(unknown)}")
            for cat in GATE_CATEGORIES:
                if cat in verify:
                    take(cat, verify[cat], src)
        else:
            take("test", verify, src)
    return found


def discover_gates_for_repo(repo: Path, components: list[str] | None = None) -> dict[str, Any]:
    gates: dict[str, dict[str, Any]] = {
        cat: {"status": "UNCOVERED", "commands": [], "sources": []}
        for cat in GATE_CATEGORIES
    }
    locked: set[str] = set()
    notes: list[str] = []

    def add_if_unlocked(cat: str, cmd: str, source: str) -> None:
        if cat not in locked:
            _add_gate(gates, cat, cmd, source)

    def lock_covered() -> None:
        for cat in GATE_CATEGORIES:
            if gates[cat]["status"] == "covered":
                locked.add(cat)

    # Priority 1: .gc-verify.toml overrides (locks category even if explicitly empty [])
    vcfg = load_verify_config(repo)
    gates_tbl = vcfg.get("gates", {})
    for cat in GATE_CATEGORIES:
        if cat in vcfg or cat in gates_tbl:
            for item in vcfg.get(cat, gates_tbl.get(cat, [])):
                _add_gate(gates, cat, item.strip(), ".gc-verify.toml")
            locked.add(cat)

    # Priority 2: REQUIREMENTS.md verify commands (always additive/mandatory; never suppressed by locks)
    for cat, cmd, src in _requirements_gates(repo, components):
        _add_gate(gates, cat, cmd, src)
    for cat in GATE_CATEGORIES:
        for cmd in gates[cat]["commands"]:
            reason = _mutating_gate_reason(cmd)
            if reason:
                raise ValueError(f"mutating {cat} gate refused ({reason}): {cmd}")
    lock_covered()

    # Priority 3: AGENTS.md / CLAUDE.md / README.md
    for doc_name in ("AGENTS.md", "CLAUDE.md", "README.md"):
        doc_path = repo / doc_name
        if doc_path.is_file():
            doc_txt = doc_path.read_text(encoding="utf-8", errors="ignore")
            if "clang-format" in doc_txt and gates["format"]["status"] == "UNCOVERED":
                add_if_unlocked("format", "clang-format --dry-run --Werror", doc_name)
            if "clang-tidy" in doc_txt and gates["lint"]["status"] == "UNCOVERED":
                add_if_unlocked("lint", "clang-tidy", doc_name)
    lock_covered()

    # Priority 4a: Task runners (Makefile / Justfile) take precedence over raw language-manifest defaults
    task_targets = (
        ("format", READONLY_FORMAT_TARGETS),
        ("lint", ("lint",)),
        ("typecheck", ("typecheck",)),
        ("test", ("test",)),
        ("coverage", ("coverage",)),
    )
    for runner, filenames, sep_pat in (
        ("make", ("Makefile",), r"\s*:"),
        ("just", ("Justfile", "justfile"), r"(?:\s|:)"),
    ):
        rf = next((repo / name for name in filenames if (repo / name).is_file()), None)
        if rf is None:
            continue
        txt = rf.read_text(encoding="utf-8", errors="ignore")
        for cat, targets in task_targets:
            for target in targets:
                if re.search(rf"(?m)^{re.escape(target)}{sep_pat}", txt):
                    add_if_unlocked(cat, f"{runner} {target}", f"{rf.name}:{target}")
                    break
    lock_covered()

    # Priority 4b: Language & build manifests
    if (repo / "pyproject.toml").is_file():
        py_text = (repo / "pyproject.toml").read_text(encoding="utf-8", errors="ignore")
        use_uv = (repo / "uv.lock").is_file() or "[tool.uv]" in py_text
        py_run = "uv run " if use_uv else "python3 -m "
        if "ruff" in py_text:
            add_if_unlocked("format", f"{py_run}ruff format --check .", "pyproject.toml")
            add_if_unlocked("lint", f"{py_run}ruff check .", "pyproject.toml")
        if "mypy" in py_text:
            add_if_unlocked("typecheck", f"{py_run}mypy .", "pyproject.toml")
        elif "pyright" in py_text:
            add_if_unlocked("typecheck", f"{py_run}pyright", "pyproject.toml")
        if "pytest" in py_text or (repo / "tests").is_dir():
            if "pytest" in py_text:
                add_if_unlocked("test", f"{py_run}pytest", "pyproject.toml")
                if "pytest-cov" in py_text or "[tool.coverage" in py_text:
                    add_if_unlocked("coverage", f"{py_run}pytest --cov", "pyproject.toml")
            elif (repo / "tests" / "run.py").is_file():
                add_if_unlocked("test", f"{py_run}python tests/run.py" if use_uv else "python3 tests/run.py", "tests/run.py")

    _STATIC_MANIFEST_GATES = (
        (("Cargo.toml",), "Cargo.toml", (("format", "cargo fmt --check"), ("lint", "cargo clippy --all-targets -- -D warnings"), ("test", "cargo test"))),
        (("go.mod",), "go.mod", (("format", GOFMT_CHECK_CMD), ("lint", "go vet ./..."), ("test", "go test ./..."), ("coverage", "go test -cover ./..."))),
        (("BUILD", "BUILD.bazel"), "BUILD", (("test", "bazel test //..."),)),
        (("CMakeLists.txt",), "CMakeLists.txt", (("test", "ctest --output-on-failure"),)),
        (("meson.build",), "meson.build", (("test", "meson test"),)),
        (("build.zig",), "build.zig", (("test", "zig build test"),)),
    )
    for filenames, src, entries in _STATIC_MANIFEST_GATES:
        if any((repo / f).is_file() for f in filenames):
            for cat, cmd in entries:
                add_if_unlocked(cat, cmd, src)

    if (repo / "package.json").is_file():
        try:
            pkg = json.loads((repo / "package.json").read_text(encoding="utf-8", errors="ignore"))
            scripts = pkg.get("scripts", {}) if isinstance(pkg, dict) else {}
            pm = "pnpm" if (repo / "pnpm-lock.yaml").is_file() else ("yarn" if (repo / "yarn.lock").is_file() else "npm")
            for cat, keys in (("format", ("format:check", "fmt:check", "format-check", "fmt-check")), ("lint", ("lint",)), ("typecheck", ("typecheck", "type-check", "check:types")), ("test", ("test",)), ("coverage", ("test:coverage", "coverage"))):
                for k in keys:
                    if k in scripts:
                        if reason := _mutating_gate_reason(str(scripts[k])):
                            notes.append(f"package.json:{k} skipped: mutating ({reason})")
                        else:
                            add_if_unlocked(cat, f"{pm} run {k}", f"package.json:{k}")
        except json.JSONDecodeError:
            notes.append("package.json could not be parsed")

    if (repo / "BUCK").is_file() or (repo / ".buckroot").is_file():
        notes.append("Buck2 manifest detected (BUCK/.buckroot)")
        if (repo / "tests").is_dir() or (repo / "BUCK").is_file():
            add_if_unlocked("test", "buck2 test //...", "BUCK")
    lock_covered()

    # Priority 5: Linter / CI configs (only fills still-uncovered, unlocked categories)
    if (repo / ".pre-commit-config.yaml").is_file():
        add_if_unlocked("lint", "pre-commit run --all-files", ".pre-commit-config.yaml")

    uncovered = [cat for cat in GATE_CATEGORIES if gates[cat]["status"] == "UNCOVERED"]
    return {
        "schema": "gc.discover_gates.v1",
        "repo": str(repo),
        "gates": gates,
        "uncovered": uncovered,
        "notes": notes,
    }


def _gate_commands(discovered: Mapping[str, Any]) -> dict[str, list[str]]:
    return {cat: list(discovered["gates"][cat]["commands"]) for cat in GATE_CATEGORIES}


def cmd_discover_gates(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        emit_stderr_digest("discover-gates", [f"repo not found: {repo}"])
        return EXIT_TEMPFAIL
    try:
        result = discover_gates_for_repo(repo, parse_csv_arg(args.components) or None)
    except ValueError as exc:
        emit_stderr_digest("discover-gates", [str(exc)])
        return EXIT_FAIL
    except OpsError as exc:
        emit_stderr_digest("discover-gates", [str(exc)])
        return EXIT_TEMPFAIL
    if args.format == "json":
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(dump_yaml(result))
    return EXIT_OK


# ---------------------------------------------------------------------------
# PreToolUse / PostToolUse Hooks (fail-open on infra error, <2s budget)
# ---------------------------------------------------------------------------


def _read_hook_payload(args: argparse.Namespace) -> dict[str, Any] | None:
    try:
        raw = Path(args.input).read_text(encoding="utf-8") if args.input else sys.stdin.read()
        data = json.loads(raw) if raw.strip() else None
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _is_requirements_path(path_str: str) -> bool:
    norm = path_str.replace("\\", "/").strip().lower()
    return (
        norm in (LEGACY_REQ_REL.lower(), CANONICAL_REQ_REL.lower())
        or norm.endswith("/" + CANONICAL_REQ_REL.lower())
        or (norm.endswith("/" + LEGACY_REQ_REL.lower()) and not norm.endswith("/docs/" + LEGACY_REQ_REL.lower()))
    )


def _split_shell_segments(cmd: str) -> list[list[str]]:
    """Split a shell command into token lists per pipeline/chain segment."""
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=";&|()<>")
        lex.whitespace_split = True
        lex.whitespace = " \t\r"
        tokens = list(lex)
    except ValueError:
        tokens = [t.strip("\"'") for t in re.split(r"(\s+|&&|\|\||[;|\n]|>>|>)", cmd) if t and not t.isspace()]
    segments: list[list[str]] = []
    cur: list[str] = []
    for tok in tokens:
        if tok in (";", ";;", "&", "&&", "|", "||", "(", ")", "\n"):
            if cur:
                segments.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        segments.append(cur)
    return segments


def _segment_words_and_redirects(seg: list[str]) -> tuple[list[str], list[str]]:
    words: list[str] = []
    redir_targets: list[str] = []
    i = 0
    while i < len(seg):
        tok = seg[i]
        if any(c in tok for c in "<>") and tok.lstrip("0123456789&").startswith(("<", ">")):
            if ">" in tok and i + 1 < len(seg):
                redir_targets.append(seg[i + 1])
            i += 2
            continue
        words.append(tok)
        i += 1
    return words, redir_targets


_HOOK_WRAPPER_WORDS = {"env", "command", "exec", "nohup", "time", "sudo", "nice", "timeout"}
_GIT_GLOBAL_VAL_FLAGS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env", "--exec-path"}
_REQ_RO_COMMANDS = {
    "cat", "grep", "egrep", "fgrep", "rg", "head", "tail", "less", "more", "wc",
    "sha256sum", "shasum", "md5sum", "stat", "ls", "file", "diff", "cmp", "nl",
    "bat", "cut", "sort", "uniq", "printf", "echo", "test", "[", "[[",
}
_GIT_RO_SUBCOMMANDS = {
    "diff", "show", "log", "status", "blame", "ls-files", "grep",
    "rev-parse", "cat-file", "check-ignore", "describe", "shortlog",
}
_GC_OPS_SAFE_SUBCOMMANDS = {
    "resolve", "validate", "query", "diff-guard", "audit", "discover-gates",
    "doc-prescan", "stale-refs", "gate", "receipt", "repo-map",
}
_INLINE_WRITE_RE = re.compile(
    r"""(?:open\s*\([^)]*['"][wax+]|mode\s*=\s*['"][wax+]|\.(?:write(?:_text|_bytes|lines)?|unlink|rename|replace)\s*\(|"""
    r"""os\.(?:remove|unlink|rename|replace|truncate)\s*\(|shutil\.(?:copy|copy2|copyfile|move)\s*\(|"""
    r"""fs\.(?:writeFile|appendFile|unlink|rm|rename|copyFile|truncate))""",
    re.IGNORECASE,
)


def _strip_command_wrappers(words: list[str]) -> list[str]:
    i = 0
    while i < len(words):
        tok = words[i]
        if "=" in tok and not tok.startswith("-") and tok.split("=", 1)[0].replace("_", "").isalnum():
            i += 1
            continue
        base = Path(tok).name
        if base not in _HOOK_WRAPPER_WORDS:
            break
        i += 1
        while i < len(words) and words[i].startswith("-"):
            if words[i] in ("-n", "--adjustment", "-u", "-C", "--unset", "--chdir", "-g", "-D", "-R", "-T", "-p", "-U") and i + 1 < len(words):
                i += 2
            else:
                i += 1
        if base == "timeout" and i < len(words):
            i += 1
    return words[i:]


def _skip_git_globals(words: list[str], start: int, base_cwd: Path | None) -> tuple[int, Path | None]:
    j, git_cwd = start, base_cwd
    while j < len(words) and words[j].startswith("-"):
        f = words[j]
        if f == "--":
            return j + 1, git_cwd
        if f in _GIT_GLOBAL_VAL_FLAGS and j + 1 < len(words):
            if f == "-C":
                cand = Path(words[j + 1])
                git_cwd = cand if cand.is_absolute() else ((git_cwd or Path.cwd()) / cand)
            j += 2
        elif f.startswith("-C") and len(f) > 2:
            cand = Path(f[2:].lstrip("="))
            git_cwd = cand if cand.is_absolute() else ((git_cwd or Path.cwd()) / cand)
            j += 1
        else:
            j += 1
    return j, git_cwd


def _extract_shell_c_arg(words: list[str]) -> str | None:
    j = 1
    while j < len(words) and words[j].startswith(("-", "+")):
        f = words[j]
        if f == "--":
            return None
        if f in ("-o", "+o") and j + 1 < len(words):
            j += 2
        elif f.startswith("-") and not f.startswith("--") and "c" in f[1:] and j + 1 < len(words):
            return words[j + 1]
        else:
            j += 1
    return None


def _extract_git_commit_msg(cmd: str, repo: Path | None = None) -> str | None:
    if "git" not in cmd or "commit" not in cmd:
        return None
    msgs: list[str] = []
    for seg in _split_shell_segments(cmd):
        words = _strip_command_wrappers(_segment_words_and_redirects(seg)[0])
        if not words:
            continue
        head = Path(words[0]).name
        if head in ("sh", "bash", "dash", "zsh", "ksh"):
            if (nested_cmd := _extract_shell_c_arg(words)) and (nested := _extract_git_commit_msg(nested_cmd, repo)):
                msgs.append(nested)
            continue
        if head != "git":
            continue
        sub_idx, git_cwd = _skip_git_globals(words, 1, repo)
        if sub_idx >= len(words) or words[sub_idx] != "commit":
            continue

        def read_file(fpath: str, cwd: Path | None = git_cwd) -> None:
            p = Path(fpath) if Path(fpath).is_absolute() else (cwd or Path.cwd()) / fpath
            with contextlib.suppress(OSError):
                if p.is_file():
                    msgs.append(p.read_text(encoding="utf-8", errors="replace"))

        j = sub_idx + 1
        while j < len(words) and words[j] != "--":
            t = words[j]
            if t in ("-m", "--message") and j + 1 < len(words):
                msgs.append(words[j + 1]); j += 2
            elif t.startswith("--message="):
                msgs.append(t.split("=", 1)[1]); j += 1
            elif t in ("-F", "--file") and j + 1 < len(words):
                read_file(words[j + 1]); j += 2
            elif t.startswith("--file="):
                read_file(t.split("=", 1)[1]); j += 1
            elif t.startswith("-") and not t.startswith("--") and len(t) > 1:
                short, consumed = t[1:], False
                for k, ch in enumerate(short):
                    rest = short[k + 1 :].lstrip("=")
                    if ch == "m":
                        if rest:
                            msgs.append(rest)
                        elif j + 1 < len(words):
                            msgs.append(words[j + 1]); consumed = True
                        break
                    if ch == "F":
                        fpath = rest or (words[j + 1] if j + 1 < len(words) else "")
                        if not rest and fpath:
                            consumed = True
                        if fpath:
                            read_file(fpath)
                        break
                    if ch in ("C", "c", "t"):
                        consumed = not short[k + 1 :] and j + 1 < len(words)
                        break
                j += 2 if consumed else 1
            else:
                j += 1
    return "\n\n".join(msgs) if msgs else None


def _is_sanctioned_gc_ops_segment(words: list[str]) -> bool:
    idx = 0
    head = Path(words[0]).name.lower()
    if head in ("python", "python3") or re.fullmatch(r"python3\.\d+", head):
        idx = 1
        while idx < len(words) and words[idx].startswith("-"):
            if words[idx] in ("-c", "-m"):
                return False
            idx += 2 if words[idx] in ("-W", "-X") and idx + 1 < len(words) else 1
    if idx >= len(words) or Path(words[idx]).name != "gc_ops.py":
        return False
    sub = next((w for w in words[idx + 1 :] if not w.startswith("-")), "")
    return sub in _GC_OPS_SAFE_SUBCOMMANDS


def _bash_mutates_requirements(cmd: str) -> bool:
    """Return True if any shell segment mutates REQUIREMENTS.md or docs/REQUIREMENTS.md."""
    if "requirements.md" not in cmd.lower():
        return False
    for seg in _split_shell_segments(cmd):
        seg_text = " ".join(seg)
        if "requirements.md" not in seg_text.lower():
            continue
        raw_words, redir_targets = _segment_words_and_redirects(seg)
        if any(_is_requirements_path(t) for t in redir_targets):
            return True
        words = _strip_command_wrappers(raw_words)
        if not words or _is_sanctioned_gc_ops_segment(words):
            continue
        head, tail = Path(words[0]).name.lower(), words[1:]
        if head in ("sh", "bash", "dash", "zsh", "ksh"):
            if (nested := _extract_shell_c_arg(words)) and _bash_mutates_requirements(nested):
                return True
        elif head == "eval":
            if _bash_mutates_requirements(" ".join(tail)):
                return True
        elif head in _REQ_RO_COMMANDS:
            continue
        elif head == "git":
            sub_idx, _ = _skip_git_globals(words, 1, None)
            if sub_idx < len(words) and words[sub_idx].lower() in ("checkout", "restore", "reset", "rm", "mv", "clean"):
                if any(_is_requirements_path(t) for t in words[sub_idx + 1 :]):
                    return True
        elif head in ("tee", "rm", "truncate", "unlink", "shred", "touch", "chmod", "chown", "ln", "patch", "ed", "ex", "vim", "vi", "nano"):
            if any(_is_requirements_path(t) for t in tail if not t.startswith("-")):
                return True
        elif head in ("sed", "perl", "ruby"):
            has_i = any(a == "--in-place" or a.startswith("--in-place=") or (a.startswith("-") and not a.startswith("--") and "i" in a[1:]) for a in tail if a != "--")
            if (has_i and any(_is_requirements_path(t) for t in tail)) or (head != "sed" and _INLINE_WRITE_RE.search(seg_text)):
                return True
        elif head in ("cp", "mv", "install"):
            operands = [a for a in tail if not a.startswith("-")]
            if head == "mv" and any(_is_requirements_path(op) for op in operands):
                return True
            if operands and (_is_requirements_path(operands[-1]) or (
                operands[-1].replace("\\", "/").rstrip("/").lower() in (".", "docs")
                and any(Path(op).name.lower() == "requirements.md" for op in operands)
            )):
                return True
        elif head == "dd":
            if any(a.startswith("of=") and _is_requirements_path(a[3:]) for a in tail):
                return True
        elif (head in ("python", "python3", "node", "deno", "bun") or re.fullmatch(r"python3\.\d+", head)):
            if any(a in ("-c", "-e", "--eval") for a in tail) and _INLINE_WRITE_RE.search(seg_text):
                return True
    return False


def cmd_hook_pre(args: argparse.Namespace) -> int:
    payload = _read_hook_payload(args)
    if not payload or not isinstance(payload.get("tool_input"), dict):
        return EXIT_OK
    tool, tool_input = str(payload.get("tool_name") or ""), payload["tool_input"]
    repo = Path(args.repo or payload.get("cwd") or ".").resolve()

    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        fp = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
        if fp and _is_requirements_path(fp):
            sys.stderr.write(f"BLOCKED: direct edit to {fp} is forbidden. Write a proposal under {PROPOSALS_DIR_REL}/<slug>.yaml instead.\n")
            return EXIT_USAGE
        return EXIT_OK

    if tool == "Bash" and (cmd := str(tool_input.get("command") or "")):
        if _bash_mutates_requirements(cmd):
            sys.stderr.write(f"BLOCKED: shell mutation of REQUIREMENTS.md is forbidden. Write a proposal under {PROPOSALS_DIR_REL}/<slug>.yaml instead.\n")
            return EXIT_USAGE
        if (msg := _extract_git_commit_msg(cmd, repo)) is not None:
            try:
                cfg = load_hygiene_config(repo)
                findings = _check_commit_message(msg, _load_canonical_allow_ids(repo), cfg["allow_id_prefixes"], "git-commit")
                blocking = [f for f in findings if f["severity"] == "blocking"]
                if blocking:
                    reasons = "; ".join(f"{f['rule']}: {f['message']}" for f in blocking[:5])
                    sys.stderr.write(f"BLOCKED: commit message violates hygiene ({reasons})\n")
                    return EXIT_USAGE
            except Exception:  # noqa: BLE001 — PreToolUse hook must fail open
                return EXIT_OK
    return EXIT_OK


def cmd_hook_post(args: argparse.Namespace) -> int:
    payload = _read_hook_payload(args)
    tool_input = payload.get("tool_input") if payload else None
    fp = str(tool_input.get("file_path") or "") if isinstance(tool_input, dict) else ""
    if not fp:
        return EXIT_OK
    repo = Path(args.repo or payload.get("cwd") or ".").resolve()
    try:
        p = Path(fp) if Path(fp).is_absolute() else repo / fp
        rel = str(p.resolve().relative_to(repo)) if p.exists() else fp
        findings = (run_provenance(repo, None, False, [rel]) + run_comments(repo, None, False, [rel])) if p.is_file() else []
        if findings:
            note = "; ".join(f"L{f['line']} {f['rule']}: {f['message']}" for f in findings[:5])
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": f"hygiene advisory on {rel}: {note}"}}))
    except Exception:  # noqa: BLE001, S110 — PostToolUse advisory hook must fail open
        pass
    return EXIT_OK


# ---------------------------------------------------------------------------
# Formula / Review / Workflow subcommands
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Review lanes: one canonical table, lane selection, mechanics, and ledger
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReviewLane:
    key: str
    agent: str
    step: str
    pattern: str = ""
    always: bool = False
    aliases: tuple[str, ...] = ()


CODE_REVIEW_LANES = (
    ReviewLane("correctness", "ce-corr-rev", "correctness-review", always=True),
    ReviewLane("gap-analysis", "ce-corr-rev", "gap-analysis-review", always=True),
    ReviewLane("standards", "ce-std-rev", "standards-review"),
    ReviewLane("maintainability", "ce-maint-rev", "maintainability-review"),
    ReviewLane("adversarial", "ce-adv-rev", "adversarial-review"),
    ReviewLane("security", "ce-sec-rev", "security-review",
               r"(auth|crypto|secret|token|perm|security|exec|subprocess|shell|sql|eval|hook|guard)"),
    ReviewLane("performance", "ce-perf-rev", "performance-review",
               r"(perf|cache|bench|async|thread|pool|queue|order|loop|sim|kernel)"),
    ReviewLane("reliability", "ce-rel-rev", "reliability-review",
               r"(retry|timeout|lock|race|atomic|recover|cleanup|teardown|order|daemon|supervisor)"),
    ReviewLane("api-contract", "ce-api-rev", "api-contract-review",
               r"(api|route|handler|endpoint|grpc|proto|openapi|graphql|schema|cli|command)", aliases=("api-contracts",)),
    ReviewLane("data-migration", "ce-mig-rev", "data-migration-review",
               r"(migrat|schema|sql|alembic|dolt|store|db)", aliases=("data-migrations",)),
    ReviewLane("deployment-verification", "ce-deploy-ver", "deployment-verification",
               r"(deploy|docker|container|systemd|helm|terraform|k8s|release|install|overlay)", aliases=("deployment",)),
    ReviewLane("julik-frontend-races", "ce-fe-race-rev", "julik-frontend-races-review",
               r"(\.tsx|\.jsx|\.vue|\.svelte|frontend|ui/|browser|dom|component)", aliases=("frontend-races",)),
    ReviewLane("testing", "ce-test-rev", "testing-review", r"(test|spec|_test\.)"),
    ReviewLane("agent-native", "ce-agent-rev", "agent-native-review", r"(agent|prompt|skill|template|mcp|tool)"),
    ReviewLane("learnings", "ce-learnings", "learnings-research"),
)
PLAN_REVIEW_LANES = (
    ReviewLane("coherence", "ce-coher-rev", "coherence-review", always=True, aliases=("plan-coherence", "ce-plan-coh")),
    ReviewLane("feasibility", "ce-feas-rev", "feasibility-review", always=True, aliases=("plan-feasibility", "ce-plan-feas")),
    ReviewLane("scope", "ce-scope-rev", "scope-review", always=True, aliases=("plan-scope", "ce-plan-scope")),
)
LANE_KINDS = ("design", "implementation", "report")


def _lane_alias_map() -> dict[str, str]:
    out: dict[str, str] = {}
    for lane in (*CODE_REVIEW_LANES, *PLAN_REVIEW_LANES):
        for name in (lane.key, lane.step, *lane.aliases):
            out[name] = lane.key
        # A shared agent name identifies its first (primary) lane only.
        out.setdefault(lane.agent, lane.key)
    return out


_LANE_ALIASES = _lane_alias_map()


def _canonical_lane_id(raw: str) -> str:
    norm = re.sub(r"^(?:[a-z0-9_-]+[.:/])+", "", str(raw or "").strip().lower())
    norm = re.sub(r"-\d+$", "", norm)
    return _LANE_ALIASES.get(norm, norm)


def _review_attempt_dir(artifact_root: Path, kind: str, attempt: int) -> Path:
    return artifact_root / "evidence" / "review" / kind / f"attempt-{attempt}"


def _count_executable_lines(repo: Path, diff_range: str | None) -> int:
    if not is_git_repo(repo):
        return 0
    added = git_added_lines_by_file(repo, diff_range)
    count = 0
    for rel, lines in added.items():
        if rel.lower().endswith((".md", ".rst", ".txt", ".json", ".lock")):
            continue
        for _, txt in lines:
            s = txt.strip()
            if s and not s.startswith(("#", "//", "/*", "*", "--", ";")):
                count += 1
    return count


def cmd_select_lanes(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    kind = args.kind
    diff_range = resolve_diff_range(repo, args.diff, args.base_sha, args.head_sha)
    files = [] if kind == "design" else (
        parse_csv_arg(args.files) or (git_changed_files(repo, diff_range) if is_git_repo(repo) else [])
    )
    tier = (args.mode or args.tier or "standard").lower()
    if tier == "lite":
        tier = "tiny"
    exec_lines = 0 if kind == "design" else _count_executable_lines(repo, diff_range)

    required: list[str] = []
    optional: list[str] = []
    reasons: dict[str, str] = {}

    def pick(lane: str, reason: str, *, into: list[str] = required) -> None:
        if lane not in required and lane not in optional:
            into.append(lane)
            reasons[lane] = reason

    lanes = PLAN_REVIEW_LANES if kind == "design" else CODE_REVIEW_LANES
    for lane in lanes:
        if lane.always:
            pick(lane.key, "always-on lane")
    if kind != "design":
        # Specialized path rules run first: a small diff never drops a lane its paths call for.
        joined = " ".join(files).lower()
        for lane in lanes:
            if lane.pattern and re.search(lane.pattern, joined):
                pick(lane.key, f"changed paths match the {lane.key} rule")
        compact = tier == "tiny" or (tier == "standard" and exec_lines < 50 and bool(files))
        if not compact:
            pick("standards", "gated standards lane")
            if exec_lines >= 150 or tier == "deep":
                pick("maintainability", "large or deep-tier diff maintainability check")
                pick("adversarial", "deep-tier adversarial review")
            if (repo / "docs" / "solutions").is_dir():
                pick("learnings", "docs/solutions/ learnings available", into=optional)
        elif tier != "tiny" and any(not f.lower().endswith(".md") for f in files):
            pick("standards", "gated standards lane (compact diff)")

    if args.artifact_root and args.attempt and args.attempt > 1:
        prior_path = _review_attempt_dir(Path(args.artifact_root), kind, args.attempt - 1) / "ledger.json"
        if prior_path.is_file():
            try:
                prior = _read_json_object(prior_path)
            except ValueError as exc:
                emit_stderr_digest("select-lanes", [f"invalid prior ledger {prior_path}: {exc}"])
                return EXIT_FAIL
            known_lanes = {lane.key for lane in lanes}
            for item in prior.get("findings") or []:
                if isinstance(item, dict) and item.get("status", "open") == "open" and item.get("blocking"):
                    blocker_lane = str(item.get("lane") or "").strip()
                    if blocker_lane in known_lanes:
                        if blocker_lane in optional:
                            optional.remove(blocker_lane)
                        pick(blocker_lane, f"unresolved blocking finding from attempt {args.attempt - 1}")

    skipped = [lane.key for lane in lanes if lane.key not in required and lane.key not in optional]
    manifest: dict[str, Any] = {
        "schema": "gc.evidence.lanes_manifest.v1",
        "workflow_id": args.workflow_id,
        "kind": kind,
        "attempt": args.attempt,
        "candidate_sha": args.head_sha or "",
        "tier": tier,
        "executable_lines": exec_lines,
        "required_lanes": required,
        "optional_lanes": optional,
        "skipped_lanes": skipped,
        "reasons": reasons,
        "recorded_at": utc_now(),
    }
    out = {**manifest, "skipped_steps": [lane.step for lane in lanes if lane.key in skipped]}
    if args.artifact_root:
        if not (args.workflow_id and args.attempt and args.head_sha):
            emit_stderr_digest("select-lanes", ["--artifact-root requires --workflow-id, --attempt, and --head-sha"])
            return EXIT_FAIL
        if not is_git_repo(repo):
            emit_stderr_digest("select-lanes", [f"not a git repository: {repo}"])
            return EXIT_FAIL
        try:
            candidate = _resolve_commit_oid(repo, args.head_sha, "head_sha")
        except ValueError as exc:
            emit_stderr_digest("select-lanes", [str(exc)])
            return EXIT_FAIL
        manifest["candidate_sha"] = out["candidate_sha"] = candidate
        attempt_dir = _review_attempt_dir(Path(args.artifact_root), kind, args.attempt)
        atomic_write_json(attempt_dir / "lanes-manifest.json", manifest)
        out["manifest_path"] = str(attempt_dir / "lanes-manifest.json")
    if args.format == "text":
        print(f"selected={','.join(required + optional)} skipped={','.join(skipped)}")
    else:
        print(json.dumps(out, indent=2, sort_keys=True))
    return EXIT_OK


REVIEW_NON_LANE_FILES = frozenset({"lanes-manifest.json", "ledger.json", "approval.json"})
CODE_REVIEW_OWNERS = ("downstream-resolver", "rig-owner", "human", "release")


def _normalize_finding_title(title: str) -> str:
    return re.sub(r"\s+", " ", title.strip().lower())


def _validate_lane_payload(data: Any, source_name: str, mode: str) -> list[str]:
    if not isinstance(data, dict):
        return [f"{source_name}: root must be a JSON object"]
    errs: list[str] = []
    if not isinstance(data.get("reviewer"), str) or not data.get("reviewer", "").strip():
        errs.append(f"{source_name}: reviewer must be a non-empty string")
    extra_list_key = "deferred_questions" if mode == "plan" else "testing_gaps"
    errs.extend(f"{source_name}: missing required top-level key {k!r}" for k in ("reviewer", "findings", "residual_risks", extra_list_key) if k not in data)
    findings = data.get("findings")
    if not isinstance(findings, list):
        return [*errs, f"{source_name}: findings must be a list"]
    errs.extend(f"{source_name}: {k} must be a list" for k in ("residual_risks", extra_list_key) if not isinstance(data.get(k), list))
    req_fields = (
        ("title", "severity", "section", "why_it_matters", "finding_type", "autofix_class", "confidence", "evidence")
        if mode == "plan"
        else ("title", "severity", "file", "line", "why_it_matters", "autofix_class", "owner", "requires_verification", "confidence", "evidence", "pre_existing")
    )
    for i, f in enumerate(findings):
        p = f"{source_name}: findings[{i}]"
        if not isinstance(f, dict):
            errs.append(f"{p} must be an object")
            continue
        if missing := [rf for rf in req_fields if rf not in f]:
            errs.append(f"{p} missing fields: {missing}")
        if f.get("severity") not in ("P0", "P1", "P2", "P3"):
            errs.append(f"{p}.severity must be P0|P1|P2|P3, got {f.get('severity')!r}")
        if f.get("confidence") not in (0, 25, 50, 75, 100) or isinstance(f.get("confidence"), bool):
            errs.append(f"{p}.confidence must be one of 0,25,50,75,100, got {f.get('confidence')!r}")
        if f.get("autofix_class") not in ("gated_auto", "manual", "advisory"):
            errs.append(f"{p}.autofix_class must be gated_auto|manual|advisory, got {f.get('autofix_class')!r}")
        if not isinstance(f.get("evidence"), list) or len(f["evidence"]) < 1:
            errs.append(f"{p}.evidence must be a non-empty list")
        if mode == "plan":
            errs.extend(f"{p}.{sk} must be a non-empty string" for sk in ("title", "section", "why_it_matters") if sk in f and (not isinstance(f.get(sk), str) or not f.get(sk, "").strip()))
            if f.get("finding_type") not in ("error", "omission"):
                errs.append(f"{p}.finding_type must be error|omission, got {f.get('finding_type')!r}")
            if "suggested_fix" in f and f["suggested_fix"] is not None and not isinstance(f["suggested_fix"], str):
                errs.append(f"{p}.suggested_fix must be a string or null")
        else:
            if f.get("owner") not in CODE_REVIEW_OWNERS:
                errs.append(f"{p}.owner must be {'|'.join(CODE_REVIEW_OWNERS)}, got {f.get('owner')!r}")
            if type(f.get("line")) is not int or f["line"] < 1:
                errs.append(f"{p}.line must be integer >= 1, got {f.get('line')!r}")
            fp = f.get("file")
            if not isinstance(fp, str) or not fp.strip() or fp.startswith("/"):
                errs.append(f"{p}.file must be a non-empty relative path, got {fp!r}")
    return errs


def _lane_identity(data: Mapping[str, Any], fallback_stem: str) -> tuple[str, str, str, str]:
    """Return (logical_name, canonical_id, review_key, agent_template) for a lane JSON payload."""
    raw_review_key = data.get("review_key")
    raw_lane = data.get("lane")
    logical_key = ""
    if isinstance(raw_review_key, str) and raw_review_key.strip():
        logical_key = raw_review_key.strip()
    elif isinstance(raw_lane, str) and raw_lane.strip():
        logical_key = raw_lane.strip()

    raw_reviewer = data.get("reviewer")
    reviewer_str = raw_reviewer.strip() if isinstance(raw_reviewer, str) else ""
    logical_name = logical_key or reviewer_str or fallback_stem
    cid = _canonical_lane_id(logical_name)

    agent = ""
    for k in ("agent", "template"):
        val = data.get(k)
        if isinstance(val, str) and val.strip():
            agent = val.strip()
            break
    if not agent and logical_key and reviewer_str and _canonical_lane_id(reviewer_str) != cid:
        agent = reviewer_str
    return logical_name, cid, logical_key, agent


def _load_manifest(args: argparse.Namespace) -> dict[str, Any]:
    if not args.manifest:
        raise ValueError("--manifest is required")
    manifest = _read_json_object(Path(args.manifest))
    for field_name in ("required_lanes", "optional_lanes", "skipped_lanes"):
        if not isinstance(manifest.get(field_name), list):
            raise ValueError(f"lanes manifest {field_name} must be a list")
    if not manifest["required_lanes"]:
        raise ValueError("lanes manifest requires no lane")
    return manifest


def _lane_binding_errors(data: Mapping[str, Any], name: str, args: argparse.Namespace) -> list[str]:
    """A lane file counts only for the commit and attempt it reviewed."""
    if data.get("reviewed_sha") != args.reviewed_sha:
        return [f"{name}: reviewed_sha {data.get('reviewed_sha')!r} does not match {args.reviewed_sha!r}"]
    return []


def _read_lane_files(
    args: argparse.Namespace, manifest: Mapping[str, Any], *, ignore_skipped: bool
) -> tuple[dict[str, list[tuple[str, dict[str, Any]]]], list[str]]:
    """Validated lane payloads of one attempt, grouped by canonical lane, plus every reason to reject."""
    observed: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    errors: list[str] = []
    allowed = set(manifest["required_lanes"]) | set(manifest["optional_lanes"])
    output = Path(args.output).resolve() if getattr(args, "output", "") else None
    for path in sorted(Path(args.input_dir).glob("*.json")):
        if path.name in REVIEW_NON_LANE_FILES or path.resolve() == output:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            errors.append(f"{path.name}: invalid JSON: {exc}")
            continue
        if not isinstance(data, dict):
            errors.append(f"{path.name}: root must be a JSON object")
            continue
        cid = _lane_identity(data, path.stem)[1]
        if cid in manifest["skipped_lanes"]:
            if not ignore_skipped:
                errors.append(f"{path.name}: lane '{cid}' was skipped for this attempt")
            continue
        if cid not in allowed:
            errors.append(f"{path.name}: lane '{cid}' is not in the lanes manifest")
            continue
        if ignore_skipped:
            # The ledger needs a countable findings list; findings-mechanics owns the full schema.
            findings = data.get("findings", [])
            if not isinstance(findings, list):
                errors.append(f"{path.name}: 'findings' must be a JSON array")
            else:
                errors.extend(
                    f"{path.name}: findings[{i}] must be a JSON object"
                    for i, f in enumerate(findings) if not isinstance(f, dict)
                )
        else:
            errors.extend(_validate_lane_payload(data, path.name, args.mode))
        errors.extend(_lane_binding_errors(data, path.name, args))
        observed.setdefault(cid, []).append((path.name, data))
    errors.extend(
        f"duplicate lane outputs for reviewer '{cid}': {', '.join(n for n, _ in found)}"
        for cid, found in sorted(observed.items()) if len(found) > 1
    )
    return observed, errors


def cmd_findings_mechanics(args: argparse.Namespace) -> int:
    if not Path(args.input_dir).is_dir():
        emit_stderr_digest("findings-mechanics", [f"input dir not found: {args.input_dir}"])
        return EXIT_TEMPFAIL
    try:
        manifest = _load_manifest(args)
    except ValueError as exc:
        emit_stderr_digest("findings-mechanics", [str(exc)])
        return EXIT_FAIL
    observed, errors = _read_lane_files(args, manifest, ignore_skipped=False)
    errors.extend(f"missing required lane output for '{lane}'" for lane in manifest["required_lanes"] if lane not in observed)
    files_checked = sum(len(found) for found in observed.values())
    total_findings = sum(
        len(data["findings"]) for found in observed.values() for _, data in found if isinstance(data.get("findings"), list)
    )
    out = {
        "ok": not errors,
        "files_checked": files_checked,
        "total_findings": total_findings,
        "observed_lanes": sorted(observed),
        "required_lanes": manifest["required_lanes"],
        "errors": errors,
    }
    if args.format == "json":
        print(json.dumps(out, indent=2, sort_keys=True))
    if errors:
        emit_stderr_digest("findings-mechanics", errors)
    elif args.format != "json":
        print(f"findings-mechanics: ok ({files_checked} files, {total_findings} findings)")
    return EXIT_FAIL if errors else EXIT_OK


def _is_blocking_finding(f: dict[str, Any]) -> bool:
    if f.get("pre_existing") is True:
        return False
    if f.get("autofix_class") == "advisory":
        return False
    sev = str(f.get("severity", ""))
    raw_conf = f.get("confidence", 0)
    if raw_conf is None:
        conf = 0
    elif isinstance(raw_conf, bool) or not isinstance(raw_conf, (int, float)):
        raise ValueError(f"confidence must be numeric, got {raw_conf!r}")
    elif isinstance(raw_conf, float) and not math.isfinite(raw_conf):
        raise ValueError(f"confidence must be finite, got {raw_conf!r}")
    else:
        conf = int(raw_conf)
    if sev == "P0" and conf >= 50:
        return True
    return sev == "P1" and conf >= 75


def _load_prior_findings(args: argparse.Namespace, manifest: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    if args.attempt == 1:
        return {}
    if not args.prior_ledger:
        raise ValueError(f"attempt {args.attempt} requires --prior-ledger (the attempt-{args.attempt - 1} ledger.json)")
    prior = _read_json_object(Path(args.prior_ledger))
    findings = prior.get("findings")
    if not isinstance(findings, list) or not all(isinstance(f, dict) and f.get("key") for f in findings):
        raise ValueError("prior ledger 'findings' must be a list of objects with a key")
    return {str(f["key"]): f for f in findings}


def cmd_review_ledger(args: argparse.Namespace) -> int:
    if not Path(args.input_dir).is_dir():
        emit_stderr_digest("review-ledger", [f"input dir not found: {args.input_dir}"])
        return EXIT_TEMPFAIL
    try:
        manifest = _load_manifest(args)
        prior_map = _load_prior_findings(args, manifest)
    except ValueError as exc:
        emit_stderr_digest("review-ledger", [str(exc)])
        return EXIT_FAIL
    observed, errors = _read_lane_files(args, manifest, ignore_skipped=True)
    duplicates = [e for e in errors if e.startswith("duplicate lane outputs")]
    errors = [e for e in errors if e not in duplicates]
    if errors:
        emit_stderr_digest("review-ledger", errors)
        return EXIT_FAIL

    current_map: dict[str, dict[str, Any]] = {}
    for cid, found in sorted(observed.items()):
        for name, data in found:
            logical_name, _cid, review_key, agent = _lane_identity(data, Path(name).stem)
            for idx, item in enumerate(data.get("findings", [])):
                try:
                    is_blocking = _is_blocking_finding(item)
                except (ValueError, OverflowError) as exc:
                    emit_stderr_digest("review-ledger", [f"invalid lane JSON {name}: findings[{idx}] {exc}"])
                    return EXIT_FAIL
                loc = str(item.get("file") or item.get("section") or "").strip()
                key = sha256_text(f"{cid}|{loc}|{_normalize_finding_title(str(item.get('title', '')))}")[:16]
                entry = dict(item)
                entry.update(
                    key=key, lane=cid, reviewer=logical_name, blocking=is_blocking, status="open",
                    carried_forward=False, carried_forward_reason="",
                    first_seen_attempt=prior_map.get(key, {}).get("first_seen_attempt", args.attempt),
                    last_seen_attempt=args.attempt,
                )
                if review_key:
                    entry["review_key"] = review_key
                if agent:
                    entry["agent"] = agent
                # Never downgrade a blocking finding if a duplicate key appears in the same lane.
                if key in current_map and current_map[key]["blocking"] and not is_blocking:
                    continue
                current_map[key] = entry

    merged: list[dict[str, Any]] = list(current_map.values())
    resolved_count = carried_count = 0
    for key, prev in prior_map.items():
        if key in current_map:
            continue
        entry = dict(prev)
        if entry.get("status", "open") == "open":
            # Only the lane that raised a finding can resolve it, by running again without it.
            if entry.get("lane") in observed:
                entry.update(status="resolved", resolved_attempt=args.attempt)
                resolved_count += 1
            else:
                entry.update(status="open", carried_forward=True, carried_forward_reason="unresolved_from_skipped_lane")
                carried_count += 1
        merged.append(entry)

    active = [item for item in merged if item.get("status") == "open"]
    open_blocking = sum(1 for item in active if item.get("blocking"))
    missing = [lane for lane in manifest["required_lanes"] if lane not in observed]
    coverage_errors = list(duplicates)
    if missing:
        coverage_errors.append(f"missing required lane outputs: {', '.join(missing)}")
    if open_blocking == 0 and not coverage_errors:
        verdict = "approved"
    elif args.attempt >= args.max_attempts:
        verdict = "blocked"
    else:
        verdict = "changes_required"
    ledger = {
        "schema": "gc.evidence.ledger.v1",
        "workflow_id": args.workflow_id,
        "kind": manifest.get("kind"),
        "mode": args.mode,
        "attempt": args.attempt,
        "max_attempts": args.max_attempts,
        "candidate_sha": args.reviewed_sha,
        "reviewed_sha": args.reviewed_sha,
        "required_lanes": manifest["required_lanes"],
        "completed_lanes": sorted(observed),
        "skipped_lanes": manifest["skipped_lanes"],
        "missing_lanes": missing,
        "open_blocking": open_blocking,
        "open_advisory": len(active) - open_blocking,
        "resolved_count": resolved_count,
        "carried_forward_count": carried_count,
        "coverage_errors": coverage_errors,
        "total_findings": len(merged),
        "verdict": verdict,
        "findings": sorted(merged, key=lambda x: (x.get("status") != "open", not x.get("blocking", False), x.get("key", ""))),
        "recorded_at": utc_now(),
    }
    atomic_write_json(Path(args.output), ledger)
    if args.format == "text":
        print(f"verdict={verdict} open_blocking={open_blocking} open_advisory={ledger['open_advisory']} resolved={resolved_count}")
    else:
        print(json.dumps(ledger, indent=2, sort_keys=True))
    return EXIT_OK


def cmd_doc_prescan(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        emit_stderr_digest("doc-prescan", [f"repo not found: {repo}"])
        return EXIT_TEMPFAIL
    paths = parse_csv_arg(args.paths) or [
        p for p in _collect_full_repo_files(repo, load_hygiene_config(repo)["ignore_paths"])
        if p.lower().endswith(".md") and not p.startswith("plans/")
        and (args.include_archive or not p.startswith("docs/archive/") or p == "docs/archive/README.md")
        and p not in (CANONICAL_REQ_REL, LEGACY_REQ_REL)
    ]
    stale = run_stale_refs(repo, None, True, paths)
    errors = [f for f in stale if f["severity"] == "blocking"]
    warnings = [f for f in stale if f["severity"] != "blocking"]
    out = {
        "schema": "gc.doc_prescan.v1", "files_scanned": len(paths),
        "error_count": len(errors), "unjustified_error_count": len(errors),
        "warning_count": len(warnings), "flagged_files": sorted({f["file"] for f in errors}),
        "errors": errors, "warnings": warnings,
    }
    if args.output:
        atomic_write_json(Path(args.output), out)
    print(f"doc-prescan: scanned={len(paths)} errors={len(errors)} warnings={len(warnings)}" if args.format == "text" else json.dumps(out, indent=2, sort_keys=True))
    return EXIT_OK


def cmd_validate_context(args: argparse.Namespace) -> int:
    path = Path(args.path)
    if not path.is_file():
        emit_stderr_digest("validate-context", [f"context bundle not found: {path}"])
        return EXIT_TEMPFAIL
    raw = path.read_bytes()
    errors: list[str] = []
    if len(raw) > args.max_bytes:
        errors.append(f"context bundle size {len(raw)}B exceeds max {args.max_bytes}B (ACP 1 MiB safety limit)")
    if not raw.strip():
        errors.append("context bundle is empty")
    if args.request_path:
        rp = Path(args.request_path)
        if not rp.is_file():
            errors.append(f"user request file not found: {rp}")
        elif args.expected_request_sha and (req_sha := sha256_file(rp)) != args.expected_request_sha:
            errors.append(f"request_sha256 mismatch: expected {args.expected_request_sha}, actual {req_sha}")
    out = {"ok": not errors, "path": str(path), "bytes": len(raw), "sha256": sha256_bytes(raw), "errors": errors}
    if args.format == "json":
        print(json.dumps(out, indent=2, sort_keys=True))
    elif errors:
        emit_stderr_digest("validate-context", errors)
    else:
        print(f"validate-context: ok ({len(raw)}B)")
    return EXIT_FAIL if errors else EXIT_OK


def cmd_validate_verdict(args: argparse.Namespace) -> int:
    path = Path(args.path)
    if not path.is_file():
        emit_stderr_digest("validate-verdict", [f"verdict file not found: {path}"])
        return EXIT_TEMPFAIL
    raw = path.read_text(encoding="utf-8", errors="replace")
    try:
        parsed = json.loads(raw) if path.suffix.lower() == ".json" else parse_frontmatter_strict(raw)[0]
    except (ValueError, json.JSONDecodeError, YamlError) as exc:
        emit_stderr_digest("validate-verdict", [f"failed to parse verdict: {exc}"])
        return EXIT_FAIL
    if not isinstance(parsed, dict):
        emit_stderr_digest("validate-verdict", ["failed to parse verdict: verdict JSON must be an object"])
        return EXIT_FAIL

    errors: list[str] = []
    raw_verdict, raw_status = str(parsed.get("verdict") or "").strip().lower(), str(parsed.get("status") or "").strip().lower()
    verdict = raw_verdict or raw_status
    allowed = (*_APPROVING_WORDS, "revise", "needs-fixes", "changes_required", "blocked", "gaps_found", "escalate", "reject")
    if verdict not in allowed:
        errors.append(f"invalid verdict/status {verdict!r}")
    if raw_verdict and raw_status and (raw_verdict in _APPROVING_WORDS) != (raw_status in _APPROVING_WORDS):
        errors.append(f"conflicting verdict={raw_verdict!r} and status={raw_status!r}")
    if args.expected_sha:
        if not _OID_RE.match(args.expected_sha):
            errors.append(f"expected reviewed_sha must be a 40-hex commit OID, got {args.expected_sha!r}")
        elif parsed.get("reviewed_sha") != args.expected_sha:
            errors.append(f"verdict reviewed_sha mismatch: expected {args.expected_sha}, got {parsed.get('reviewed_sha')!r}")
    reviewed, commit = parsed.get("reviewed_sha"), parsed.get("commit_sha")
    if args.expected_sha and commit and commit != args.expected_sha:
        errors.append(f"verdict commit_sha mismatch: expected {args.expected_sha}, got {commit!r}")
    elif not args.expected_sha and reviewed and commit and reviewed != commit:
        errors.append(f"conflicting SHA fields: reviewed_sha={reviewed!r}, commit_sha={commit!r}")
    if args.require_approve and verdict not in _APPROVING_WORDS:
        errors.append(f"verdict must be one of {_APPROVING_WORDS}, got {verdict!r}")
    if "open_blocking" in parsed:
        ob = parsed["open_blocking"]
        if type(ob) is not int or ob < 0:
            errors.append(f"open_blocking must be a non-negative integer, got {ob!r}")
        elif verdict in _APPROVING_WORDS and ob > 0:
            errors.append(f"cannot approve with open_blocking={ob}")
    if verdict in _APPROVING_WORDS and (parsed.get("coverage_errors") or parsed.get("missing_lanes")):
        errors.append("cannot approve with non-empty coverage_errors or missing_lanes")
    out = {"ok": not errors, "verdict": verdict, "mode": args.mode, "errors": errors}
    if args.format == "json":
        print(json.dumps(out, indent=2, sort_keys=True))
    elif errors:
        emit_stderr_digest("validate-verdict", errors)
    else:
        print(f"validate-verdict: ok (verdict={verdict})")
    return EXIT_FAIL if errors else EXIT_OK


def cmd_repo_map(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        emit_stderr_digest("repo-map", [f"repo not found: {repo}"])
        return EXIT_TEMPFAIL
    max_bytes = min(int(args.max_bytes), REPO_MAP_MAX_BYTES)
    lines: list[str] = [f"# Repository Map: {repo.name}", ""]
    manifests = [
        m for m in (
            "README.md", "AGENTS.md", "CLAUDE.md", CANONICAL_REQ_REL, LEGACY_REQ_REL,
            "pyproject.toml", "Cargo.toml", "go.mod", "package.json",
            "Makefile", "Justfile", "BUILD", "BUCK", "CMakeLists.txt", "meson.build", "build.zig",
        )
        if (repo / m).exists()
    ]
    if manifests:
        lines.append("## Key Manifests & Docs")
        lines.extend(f"- `{m}`" for m in manifests)
        lines.append("")
    lines.append("## Structure")
    files = _collect_full_repo_files(repo, load_hygiene_config(repo)["ignore_paths"])
    by_dir: dict[str, list[str]] = {}
    for rel in files:
        parent = str(Path(rel).parent)
        by_dir.setdefault(parent, []).append(Path(rel).name)
    for d in sorted(by_dir):
        names = by_dir[d]
        preview = ", ".join(names[:8]) + (f", ... (+{len(names) - 8} more)" if len(names) > 8 else "")
        lines.append(f"- `{d}/`: {preview}")
        if len("\n".join(lines).encode("utf-8")) >= max_bytes - 200:
            lines.append("- ... (truncated to stay within 40KB ACP budget)")
            break
    content = "\n".join(lines).encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore") + "\n"
    if args.output:
        atomic_write_text(Path(args.output), content)
    if args.format == "json":
        print(json.dumps({"ok": True, "bytes": len(content.encode("utf-8")), "output": args.output or ""}, sort_keys=True))
    elif not args.output:
        sys.stdout.write(content)
    return EXIT_OK


def _latest_verify_evidence(artifact_root: str, mode: str, head_sha: str) -> str:
    """Path of the newest run-gates result for head_sha, preferring integration over narrower modes."""
    if not artifact_root or not head_sha:
        return ""
    for candidate_mode in [mode] if mode else ["integration", "fix-green", "item"]:
        matches: list[tuple[str, int, str]] = []
        for path in (Path(artifact_root) / "evidence" / "checks").glob(f"verify-{candidate_mode}-*.json"):
            try:
                record = _read_json_object(path)
            except ValueError:
                continue
            if record.get("candidate_sha") == head_sha:
                matches.append((str(record.get("recorded_at") or ""), path.stat().st_mtime_ns, str(path)))
        if matches:
            return max(matches)[2]
    return ""


_RECEIPT_INTERNAL_VARS = frozenset({
    "binding_prefix",
    "binding_name",
    "convoy_id",
    "rig_name",
    "artifact_root",
})


def _extract_launch_vars(meta: Mapping[str, Any] | None) -> dict[str, str]:
    """Return sorted, non-empty gc.var.* launch variables minus internal plumbing keys."""
    if not isinstance(meta, Mapping):
        return {}
    prefix = "gc.var."
    out: dict[str, str] = {}
    for key in sorted(k for k in meta if isinstance(k, str) and k.startswith(prefix)):
        name = key[len(prefix):]
        if not name or name in _RECEIPT_INTERNAL_VARS:
            continue
        val = _meta_str(meta, key)
        if val:
            out[name] = val
    return out


def _md_code_span(text: str) -> str:
    """Wrap text in a CommonMark-safe inline code span."""
    longest = max((len(m.group(0)) for m in re.finditer(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    pad = " " if text.startswith(("`", " ")) or text.endswith(("`", " ")) else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def cmd_receipt(args: argparse.Namespace, *, root_meta: Mapping[str, Any] | None = None) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        emit_stderr_digest("receipt", [f"repo not found: {repo}"])
        return EXIT_TEMPFAIL
    head_sha, base_sha = args.head_sha or "", args.base_sha or ""
    rng = f"{base_sha}..{head_sha}" if (base_sha and head_sha) else None
    commits, files_changed = [], []
    if is_git_repo(repo) and rng:
        p = git_run(repo, "log", "--oneline", rng)
        if p.returncode == 0:
            commits = [ln for ln in p.stdout.splitlines() if ln.strip()]
        files_changed = git_changed_files(repo, rng)

    try:
        review = _read_json_object(Path(args.ledger)) if args.ledger and Path(args.ledger).is_file() else {}
        verify_path = _latest_verify_evidence(args.artifact_root, args.verify_mode, head_sha)
        verification = _read_json_object(Path(verify_path)) if verify_path and Path(verify_path).is_file() else {}
    except ValueError as exc:
        emit_stderr_digest("receipt", [str(exc)])
        return EXIT_FAIL

    req_state = resolve_requirements_state(repo)
    warnings: list[str] = []
    publish_outcome = args.publish_outcome or "unknown"
    verify_status = args.verify_status or str(verification.get("status") or "").strip() or "unknown"
    if not base_sha:
        warnings.append("missing base_sha")
    if not head_sha:
        warnings.append("missing head_sha")
    if not review:
        warnings.append("missing review ledger")
    else:
        rev_sha = str(review.get("reviewed_sha") or review.get("approved_sha") or "").strip()
        if head_sha and rev_sha != head_sha:
            warnings.append(f"ledger reviewed_sha ({rev_sha or '<missing>'}) != receipt head_sha ({head_sha})")
        rev_verdict = str(review.get("verdict") or "").strip().lower()
        if rev_verdict not in _APPROVING_WORDS:
            warnings.append(f"review ledger verdict is '{rev_verdict or 'missing'}'")
        if review.get("open_blocking", 0) != 0:
            warnings.append(f"review ledger has open_blocking={review.get('open_blocking')!r}")
        if review.get("coverage_errors"):
            warnings.append("review ledger has coverage_errors")
    if not verification and verify_status == "unknown":
        warnings.append("missing verification evidence")
    elif verification:
        if head_sha and str(verification.get("candidate_sha") or "").strip() != head_sha:
            warnings.append(f"verification candidate_sha ({verification.get('candidate_sha') or '<missing>'}) != receipt head_sha ({head_sha})")
        warnings.extend(f"verification: {err}" for err in _validate_verify_evidence(verification))

    if args.strict and warnings:
        emit_stderr_digest("receipt", warnings)
        return EXIT_FAIL

    if root_meta is None and args.workflow_id:
        try:
            root_meta = _fetch_root_metadata(args.workflow_id, dry_run=True)
        except OpsError:
            root_meta = {}
    launch_vars = _extract_launch_vars(root_meta)

    rec = {
        "schema": "gc.receipt.v1", "workflow_id": args.workflow_id or "", "tier": args.tier or "",
        "publish_mode": args.publish_mode or "ff_local", "publish_outcome": publish_outcome,
        "verify_status": verify_status, "base_sha": base_sha, "head_sha": head_sha,
        "commits": commits, "files_changed": files_changed,
        "requirements": {"status": req_state["status"], "path": req_state["rel_path"], "sha256": req_state["sha256"]},
        "verification": verification,
        "review": {
            k: review.get(k, 0 if k.endswith(("blocking", "advisory", "count")) else "")
            for k in ("verdict", "reviewed_sha", "open_blocking", "open_advisory", "resolved_count")
        } if review else {},
        "vars": launch_vars,
        "warnings": warnings,
    }
    md_lines = [
        f"# Run Receipt: {rec['workflow_id'] or head_sha[:10] or repo.name}", "",
        f"- **Tier:** `{rec['tier'] or 'standard'}`",
        f"- **Publish Mode:** `{rec['publish_mode']}` (outcome: `{publish_outcome}`)",
        f"- **Verification:** `{verify_status}`",
        f"- **Range:** `{base_sha[:10] or '-'}..{head_sha[:10] or '-'}`",
        f"- **Requirements:** `{req_state['status']}` (`{req_state['rel_path'] or 'none'}`)",
        f"- **Commits:** {len(commits)}", f"- **Files Changed:** {len(files_changed)}",
    ]
    if rec["review"]:
        md_lines.append(f"- **Review:** `{rec['review']['verdict']}` (blocking={rec['review']['open_blocking']}, resolved={rec['review']['resolved_count']})")
    if launch_vars:
        formatted = ", ".join(
            _md_code_span(f"{k}={' '.join(v.split())}")
            for k, v in launch_vars.items()
        )
        md_lines.append(f"- **Launch Vars:** {formatted}")
    if warnings:
        md_lines.extend(["", "## Warnings", *[f"- {w}" for w in warnings]])
    if commits:
        md_lines.extend(["", "## Commits", *[f"- {c}" for c in commits]])
    md = "\n".join(md_lines) + "\n"

    if args.artifact_root:
        art = Path(args.artifact_root)
        atomic_write_json(art / "receipt.json", rec)
        atomic_write_text(art / "receipt.md", md)
    sys.stdout.write(md) if args.format == "md" else print(json.dumps(rec, indent=2, sort_keys=True))
    return EXIT_OK


# ---------------------------------------------------------------------------
# teardown: post-settlement receipt and worktree cleanup
# ---------------------------------------------------------------------------

_WORKTREE_KINDS = ("compound-build", "compound-work", "docs-sweep", "docs-sweep-edit", "simplify-sweep", "simplify-sweep-item", "bugfix")


def _list_beads(*selector: str) -> list[dict[str, Any]]:
    proc = _gc_bd_run("list", *selector, "--all", "--include-ephemeral", "--json", "--limit", "0")
    try:
        rows = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise OpsError(f"invalid JSON from gc bd list {' '.join(selector)}") from exc
    if not isinstance(rows, list):
        raise OpsError(f"gc bd list {' '.join(selector)} did not return a list")
    return rows


def _workflow_worktree_claims(root_id: str, root: Mapping[str, Any]) -> tuple[set[str], set[str], dict[str, set[str]]]:
    """Ids of this workflow's beads, recorded worktree paths, and each item worktree's recorded completed SHAs."""
    paths = {
        _meta_str(root, key)
        for key in (
            "gc.build.integration_worktree", "gc.build.integration_work_dir",
            "gc.build.shared_worktree", "gc.docs_sweep.worktree", "gc.simplify_sweep.worktree",
        )
    }
    items: list[dict[str, Any]] = []
    for key in ("gc.build.implementation_convoy_id", "gc.docs_sweep.edit_convoy_id", "gc.simplify_sweep.convoy_id", "gc.input_convoy_id"):
        if _meta_str(root, key):
            items += _list_beads("--parent", _meta_str(root, key))
    for key in ("gc.build.root_bead_id", "gc.docs_sweep.root_bead_id", "gc.simplify_sweep.root_bead_id"):
        items += _list_beads("--metadata-field", f"{key}={root_id}")
    recorded_heads: dict[str, set[str]] = {}
    for item in items:
        meta = item.get("metadata") or {}
        item_paths = [p for p in (_meta_str(meta, "gc.work_dir"), _meta_str(meta, "work_dir")) if p]
        paths.update(item_paths)
        sha = _first_meta(meta, ("commit_sha", "gc.implementation.head_sha", "gc.head_sha", "head_sha"))
        if sha:
            for p in item_paths:
                if os.path.isabs(p):
                    recorded_heads.setdefault(os.path.realpath(p), set()).add(sha)
    # Step beads count for their ids only: their work_dir can be any agent's checkout.
    steps = _list_beads("--metadata-field", f"gc.root_bead_id={root_id}")
    ids = {root_id} | {str(b["id"]) for b in [*items, *steps] if b.get("id")}
    return ids, {os.path.realpath(p) for p in paths if os.path.isabs(p)}, recorded_heads


def _live_session_dirs() -> list[str]:
    """Working directories of every session that is not closed; OpsError when that cannot be known."""
    cmd = [_gc_bin(), "session", "list", "--json"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
        if proc.returncode != 0:
            raise OpsError(f"gc session list failed (exit {proc.returncode}): {proc.stderr.strip()}")
        sessions = json.loads(proc.stdout)["sessions"]
        if not isinstance(sessions, list):
            raise TypeError("sessions is not a list")
        return [
            os.path.realpath(path)
            for row in sessions
            if not (row.get("closed") or row.get("state") == "closed")
            # worker_dir is the process cwd; the supervisor API reports work_dir only.
            for path in (row.get("work_dir"), row.get("worker_dir"))
            if path
        ]
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise OpsError(f"cannot read gc session list --json: {exc}") from exc


def _destination_refs(root: Mapping[str, Any]) -> list[str]:
    """Refs that hold this workflow's published result."""
    default_mode = "branch" if _meta_str(root, "gc.simplify_sweep.base_sha") else "ff_local"
    mode = _meta_str(root, "gc.var.publish_mode") or default_mode
    base = _first_meta(root, ("gc.build.default_branch", "gc.docs_sweep.base_branch", "gc.simplify_sweep.base_branch", "gc.research.base_branch"))
    branch = _first_meta(root, ("gc.build.integration_branch", "gc.docs_sweep.branch", "gc.docs_sweep.sweep_branch", "gc.simplify_sweep.branch"))
    refs = [f"refs/heads/{base}", f"refs/remotes/origin/{base}"] if base else []
    if branch and mode == "push":
        refs.append(f"refs/remotes/origin/{branch}")
    if branch and mode == "branch":
        refs.append(f"refs/heads/{branch}")
    return refs


def _commits_landed(
    git_dir: Path, head: str, refs: Sequence[str], *, detached: bool, allow_patch_match: bool = False
) -> bool:
    for ref in refs:
        if git_run(git_dir, "rev-parse", "--verify", "--quiet", ref).returncode != 0:
            continue
        if git_run(git_dir, "merge-base", "--is-ancestor", head, ref).returncode == 0:
            return True
        # Item worktrees are detached and cherry-picked; only match by patch when detached HEAD
        # still equals the source anchor's recorded completed SHA (never an amended/advanced HEAD).
        if detached and allow_patch_match and not git_run(git_dir, "rev-list", "--merges", f"{ref}..{head}", check=True).stdout.strip():
            marks = git_run(git_dir, "cherry", ref, head, check=True).stdout.split("\n")
            if any(marks) and all(line.startswith("-") for line in marks if line):
                return True
    return False


def _remove_worktree_if_safe(
    git_dir: Path,
    path: str,
    entry: Mapping[str, str],
    refs: Sequence[str],
    busy: Sequence[str],
    *,
    recorded_heads: set[str] | None = None,
) -> str:
    """Remove an owned worktree. Returns why it was preserved, or "" once removed."""
    if "locked" in entry:
        return "locked"
    if any(cwd == path or cwd.startswith(path + os.sep) for cwd in busy):
        return "a session is working in it"
    status = git_run(Path(path), "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none", check=True)
    if status.stdout.strip():
        return "dirty"
    head = entry.get("HEAD", "")
    resolved_recorded: set[str] = set()
    for raw in recorded_heads or ():
        proc = git_run(git_dir, "rev-parse", "--verify", "--quiet", f"{raw}^{{commit}}")
        if proc.returncode == 0 and proc.stdout.strip():
            resolved_recorded.add(proc.stdout.strip())
    allow_patch_match = bool(head and head in resolved_recorded)
    if not _commits_landed(git_dir, head, refs, detached="detached" in entry, allow_patch_match=allow_patch_match):
        return f"unmerged: HEAD {head} is not in {', '.join(refs) or 'any known destination'}"
    git_run(git_dir, "worktree", "remove", path, check=True)  # never --force
    return ""


def _cleanup_worktrees(root_id: str, root: Mapping[str, Any], launcher: Path) -> int:
    common = Path(git_run(launcher, "rev-parse", "--path-format=absolute", "--git-common-dir", check=True).stdout.strip())
    listing = git_run(launcher, "worktree", "list", "--porcelain", "-z", check=True).stdout
    entries = [
        dict(field.partition(" ")[::2] for field in block.split("\0") if field)
        for block in listing.split("\0\0") if block
    ]
    ids, recorded, recorded_heads = _workflow_worktree_claims(root_id, root)
    named = {os.path.realpath(common / "gc-worktrees" / f"{kind}-{i}") for kind in _WORKTREE_KINDS for i in ids}
    protected = {os.path.realpath(launcher), os.path.realpath(entries[0]["worktree"])}
    if _meta_str(root, "gc.build.launcher_root"):
        protected.add(os.path.realpath(_meta_str(root, "gc.build.launcher_root")))
    if _meta_str(root, "gc.docs_sweep.base_sha") or _meta_str(root, "gc.simplify_sweep.base_sha") or _meta_str(root, "gc.research.base_sha"):
        protected.add(os.path.realpath(_meta_str(root, "gc.work_dir") or str(launcher)))
    busy = _live_session_dirs()
    refs = _destination_refs(root)
    # The check that runs this teardown uses the root's work_dir as its cwd, so it goes
    # last and stays if anything failed: a retry could not start without it.
    check_cwd = os.path.realpath(_meta_str(root, "gc.work_dir") or str(launcher))
    os.chdir(common)
    failures: list[str] = []
    for entry in sorted(entries, key=lambda e: os.path.realpath(e["worktree"]) == check_cwd):
        path = os.path.realpath(entry["worktree"])
        if not os.path.isdir(path):
            continue
        if path in protected:
            reason = "launcher checkout"
        elif path not in recorded and path not in named:
            reason = "not owned by this workflow"
        elif path == check_cwd and failures:
            reason = "kept for the retry"
        else:
            try:
                reason = _remove_worktree_if_safe(
                    common, path, entry, refs, busy, recorded_heads=recorded_heads.get(path)
                )
            except OpsError as exc:
                failures.append(str(exc))
                reason = "removal failed"
        print(f"teardown: preserving {path}: {reason}" if reason else f"teardown: removed {path}", file=sys.stderr)
    for path in sorted(recorded - {os.path.realpath(e["worktree"]) for e in entries}):
        if os.path.isdir(path):
            print(f"teardown: preserving {path}: not a registered worktree", file=sys.stderr)
    if failures:
        raise OpsError("; ".join(failures))
    return EXIT_OK


def _publish_outcome(root: Mapping[str, Any]) -> str:
    if _meta_str(root, "gc.publish.outcome"):
        return _meta_str(root, "gc.publish.outcome")
    status = _first_meta(root, ("gc.build.publish_status", "gc.docs_sweep.publish_status", "gc.simplify_sweep.publish_status"))
    if status == "failed" or _meta_str(root, "gc.research.publish_error"):
        return "failed"
    if status in ("published", "noop"):
        return "landed" if status == "published" else "skipped"
    if "true" in (_meta_str(root, "gc.research.pushed"), _meta_str(root, "gc.research.ff_local")):
        return "landed"
    if _meta_str(root, "gc.research.committed"):
        return "skipped"  # publish_mode=branch keeps the commit on its own branch
    return "failed" if _meta_str(root, "gc.outcome") == "fail" else "unknown"


def _teardown_receipt(args: argparse.Namespace, root: Mapping[str, Any], launcher: Path) -> int:
    art = Path(args.artifact_root)
    art = art if art.is_absolute() else launcher / art
    default_mode = "branch" if _meta_str(root, "gc.simplify_sweep.base_sha") else "ff_local"
    argv = [
        "receipt", "--repo", str(launcher), "--artifact-root", str(art), "--workflow-id", args.root_id,
        "--tier", args.tier or _meta_str(root, "gc.var.tier") or "standard",
        "--publish-mode", _meta_str(root, "gc.var.publish_mode") or default_mode,
        "--publish-outcome", _publish_outcome(root),
        "--base-sha", _first_meta(root, (
            "gc.build.base_sha", "gc.docs_sweep.base_sha", "gc.simplify_sweep.base_sha", "gc.bugfix.base_sha", "gc.research.base_sha")),
        "--head-sha", _first_meta(root, (
            "gc.build.integration_sha", "gc.docs_sweep.final_sha", "gc.docs_sweep.head_sha",
            "gc.simplify_sweep.final_sha", "gc.simplify_sweep.head_sha",
            "gc.bugfix.head_sha", "gc.research.final_sha")),
    ]
    # The ledger (for code review) or approval record (for docs-sweep / research) of the latest review.
    found_review = False
    for kind in ("implementation", "report", "simplify-sweep"):
        review = art / "evidence" / "review" / kind
        if not (review / "latest-approval.json").is_file():
            continue
        try:
            attempt = json.loads((review / "latest-approval.json").read_text(encoding="utf-8")).get("attempt")
        except (OSError, ValueError, AttributeError) as exc:
            raise OpsError(f"unreadable {review / 'latest-approval.json'}: {exc}") from exc
        if attempt and (review / f"attempt-{attempt}" / "ledger.json").is_file():
            argv += ["--ledger", str(review / f"attempt-{attempt}" / "ledger.json")]
            if kind == "simplify-sweep":
                argv += ["--verify-status", "not-applicable"]
            found_review = True
            break
    if not found_review:
        for kind in ("docs-sweep", "simplify-sweep", "research"):
            approval = art / "evidence" / "review" / kind / "latest-approval.json"
            if approval.is_file():
                argv += ["--ledger", str(approval), "--verify-status", "not-applicable"]
                found_review = True
                break
    if not found_review and _meta_str(root, "gc.simplify_sweep.no_changes").lower() == "true":
        argv += ["--verify-status", "not-applicable"]
    parsed = build_parser().parse_args(argv)
    with contextlib.redirect_stdout(io.StringIO()):
        return int(cmd_receipt(parsed, root_meta=root))


def cmd_teardown(args: argparse.Namespace) -> int:
    bead = _fetch_anchor(args.root_id)
    root = bead.get("metadata") or {}
    if bead.get("status") != "closed":
        print(f"teardown: workflow root {args.root_id} not yet closed (status={bead.get('status')}); deferring", file=sys.stderr)
        return EXIT_TEMPFAIL
    launcher = Path(_meta_str(root, "gc.build.launcher_root") or args.launcher)
    launcher = launcher if launcher.is_dir() else Path(args.launcher)
    if args.artifact_root and (rc := _teardown_receipt(args, root, launcher)) != EXIT_OK:
        return rc
    return _cleanup_worktrees(args.root_id, root, launcher)


def _gc_bin() -> str:
    return os.environ.get("GC_BIN") or "gc"


def _gc_bd_run(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    cmd = [_gc_bin(), "bd", *args]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OpsError(f"failed to run {' '.join(cmd)}: {exc}") from exc
    if check and proc.returncode != 0:
        raise OpsError(f"{' '.join(cmd)} failed (exit {proc.returncode}): {proc.stderr.strip()}")
    return proc


def _extract_bead_id(output: str) -> str:
    text = output.strip()
    if not text:
        raise OpsError("empty output from gc bd create")
    try:
        obj = json.loads(text)
        if isinstance(obj, list) and obj:
            obj = obj[0]
        if isinstance(obj, dict) and obj.get("id"):
            return str(obj["id"])
    except json.JSONDecodeError:
        pass
    m = re.search(r"\b([a-z][a-z0-9]*-[a-z0-9][a-z0-9.-]*)\b", text, re.IGNORECASE)
    if m:
        return m.group(1)
    raise OpsError(f"could not parse bead ID from output: {text[:200]!r}")


def _fetch_root_metadata(root_id: str, *, dry_run: bool) -> dict[str, Any]:
    proc = _gc_bd_run("show", root_id, "--json", check=not dry_run)
    if proc.returncode != 0 or not proc.stdout.strip():
        return {}
    try:
        obj = json.loads(proc.stdout)
        if isinstance(obj, list) and obj:
            obj = obj[0]
        if isinstance(obj, dict) and isinstance(obj.get("metadata"), dict):
            return obj["metadata"]
    except json.JSONDecodeError as exc:
        if not dry_run:
            raise OpsError(f"invalid JSON from gc bd show {root_id} --json") from exc
    return {}


def _iter_unfenced_md_lines(text: str) -> list[tuple[int, str]]:
    """Yield (0-based index, line) outside fenced code blocks."""
    out: list[tuple[int, str]] = []
    in_fence, fence_char, fence_len = False, "", 0
    for idx, line in enumerate(text.splitlines()):
        if fm := _BUILD_FENCE_RE.match(line):
            marker = fm.group(1)
            if not in_fence:
                in_fence, fence_char, fence_len = True, marker[0], len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len and not line[fm.end():].strip():
                in_fence = False
            continue
        if not in_fence:
            out.append((idx, line))
    return out


def _extract_md_h3_section(body: str, heading_id: str) -> str:
    esc = re.escape(heading_id)
    start_pat = re.compile(rf"^###\s+(?:`{esc}`|{esc})(?:\s|:|$)")
    boundary_pat = re.compile(r"^#{1,3}\s")
    lines = body.splitlines()
    start_idx: int | None = None
    for idx, line in _iter_unfenced_md_lines(body):
        if start_idx is None:
            if start_pat.match(line):
                start_idx = idx + 1
        elif boundary_pat.match(line):
            return "\n".join(lines[start_idx:idx]).strip()
    return "\n".join(lines[start_idx:]).strip() if start_idx is not None else ""


# mint-convoy mode -> (metadata namespace, frontmatter list key, child bead label).
_MINT_MODES = {
    "build": ("build", "work_items", "work_item"),
    "docs-sweep": ("docs_sweep", "edit_units", "edit_unit"),
    "simplify-sweep": ("simplify_sweep", "items", "sweep_item"),
}
_SIMPLIFY_SWEEP_EXCLUDED_DIRS = frozenset({
    ".git", ".beads", ".gc", ".gc-scripts", "plans", "node_modules", "vendor", ".venv",
})
_SIMPLIFY_SWEEP_DISPOSITIONS = frozenset({"simplified", "unnecessary", "deferred"})
_PLAN_LIST_KEYS = ("items", "work_items", "work_units", "edit_units", "tasks")
# Spellings that would otherwise be dropped silently (deps) or hide a second identity.
_UNIT_ALIASES = ("key", "owned_files", "deps", "needs")


def _plan_items(fm: dict[str, Any], list_key: str) -> list[dict[str, Any]]:
    clashing = [k for k in _PLAN_LIST_KEYS if k != list_key and k in fm]
    if clashing:
        raise ValueError(f"plan frontmatter must list its items under {list_key} only; remove {clashing}")
    items = fm.get(list_key)
    if not isinstance(items, list):
        raise TypeError(f"plan frontmatter must contain a {list_key} list")
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise TypeError(f"{list_key}[{idx}] must be a mapping")
        aliases = [a for a in _UNIT_ALIASES if a in item]
        if aliases:
            raise ValueError(f"{list_key}[{idx}]: unsupported keys {aliases} (use id, files, depends_on)")
    return items


def _simplify_sweep_units(fm: Mapping[str, Any], items: list[dict[str, Any]], body: str, max_items: int) -> list[dict[str, Any]]:
    """Validate and parse simplify-sweep.plan.v1 items with disjoint repo-relative files."""
    if fm.get("schema") != "simplify-sweep.plan.v1":
        raise ValueError(f"simplify-sweep plan schema must be 'simplify-sweep.plan.v1', got {fm.get('schema')!r}")
    if len(items) > max_items:
        raise ValueError(f"plan has {len(items)} items, exceeding max_items={max_items}")
    parsed: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    claimed_files: dict[str, str] = {}
    for idx, item in enumerate(items):
        raw_id = item.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise ValueError(f"items[{idx}].id must be a non-empty string")
        uid = raw_id.strip()
        if uid in seen_ids:
            raise ValueError(f"duplicate item id {uid!r}")
        seen_ids.add(uid)
        raw_title = item.get("title")
        if not isinstance(raw_title, str) or not raw_title.strip():
            raise ValueError(f"{uid}: title must be a non-empty string")
        files_raw = item.get("files")
        if not isinstance(files_raw, list) or not files_raw or not all(isinstance(f, str) for f in files_raw):
            raise ValueError(f"{uid}: files must be a non-empty list of repo-relative paths")
        files: list[str] = []
        for f in files_raw:
            rel = posixpath.normpath(f.strip())
            parts = Path(rel).parts
            if not f.strip() or f.strip().startswith("/") or "\\" in f or rel in (".", "..") or ".." in parts:
                raise ValueError(f"{uid}: invalid repo-relative path {f!r}")
            if rel in (CANONICAL_REQ_REL, LEGACY_REQ_REL):
                raise ValueError(f"{uid}: REQUIREMENTS.md is read-only ({rel!r})")
            if any(part in _SIMPLIFY_SWEEP_EXCLUDED_DIRS for part in parts):
                raise ValueError(f"{uid}: path in excluded directory ({rel!r})")
            if rel in claimed_files:
                raise ValueError(f"{uid}: file {rel!r} overlaps with {claimed_files[rel]!r}")
            claimed_files[rel] = uid
            files.append(rel)
        section_body = _extract_md_h3_section(body, uid)
        desc = str(item.get("description") or "").strip() or section_body or str(item.get("rationale") or "").strip() or raw_title.strip()
        extra = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        parsed.append({
            "id": uid,
            "title": raw_title.strip(),
            "files": files,
            "description": desc,
            "metadata": {str(k): str(v) for k, v in extra.items()},
            "_raw_depends_on": item.get("depends_on"),
        })
    return parsed


def _docs_sweep_units(items: list[dict[str, Any]], body: str) -> list[dict[str, Any]]:
    """Units of a plan that validate_docs_sweep.validate_plan already accepted."""
    parsed: list[dict[str, Any]] = []
    for item in items:
        uid = item["id"]
        section_body = _extract_md_h3_section(body, uid)
        if not section_body:
            raise ValueError(f"markdown body is missing '### {uid}' section")
        extra = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        parsed.append({
            "id": uid,
            "title": item["title"].strip(),
            "files": [f.strip() for f in item["files"]],
            "description": str(item.get("description") or "").strip() or section_body,
            "metadata": {str(k): str(v) for k, v in extra.items()},
            "_raw_depends_on": item.get("depends_on"),
        })
    return parsed


def _build_units(items: list[dict[str, Any]], body: str) -> list[dict[str, Any]]:
    """Parse build work_items from frontmatter and markdown sections."""
    parsed: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(items):
        raw_id = item.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise ValueError(f"work_items[{idx}].id must be a non-empty string")
        uid = raw_id.strip()
        if uid in seen_ids:
            raise ValueError(f"duplicate item id {uid!r}")
        seen_ids.add(uid)
        files_raw = item.get("files")
        if not isinstance(files_raw, list) or not files_raw or not all(isinstance(f, str) for f in files_raw):
            raise ValueError(f"{uid}: files must be a non-empty list of repo-relative paths")
        files: list[str] = []
        for f in files_raw:
            rel = f.strip()
            if not rel or rel.startswith("/") or ".." in Path(rel).parts or "\\" in rel:
                raise ValueError(f"{uid}: invalid repo-relative path {rel!r}")
            files.append(rel)
        raw_title = item.get("title")
        if not isinstance(raw_title, str) or not raw_title.strip():
            raise ValueError(f"{uid}: title must be a non-empty string")
        raw_desc = item.get("description")
        if raw_desc is not None and not isinstance(raw_desc, str):
            raise ValueError(f"{uid}: description must be a string when specified")
        section_body = _extract_md_h3_section(body, uid)
        yaml_desc = (raw_desc or "").strip()
        extra = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        raw_pu = extra.get("plan_unit") or item.get("plan_unit")
        if raw_pu is not None and not isinstance(raw_pu, str):
            raise ValueError(f"{uid}: metadata.plan_unit must be a string")
        parsed.append({
            "id": uid,
            "title": raw_title.strip(),
            "files": files,
            "description": yaml_desc or section_body or raw_title.strip(),
            "metadata": {str(k): str(v) for k, v in extra.items()},
            "_raw_depends_on": item.get("depends_on"),
            "_yaml_description": yaml_desc,
            "_section_body": section_body,
            "_raw_plan_unit": (raw_pu or "").strip(),
        })
    return parsed


_BUILD_PLACEHOLDER_VALUES = frozenset({"tbd", "todo", "none", "n/a", "na", "null", "unknown", "-", "pending"})
_PLAN_UNIT_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]*$")
_PLAN_UNIT_HEADING_RE = re.compile(r"^#{2,4}\s+`?([A-Za-z](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)`?(?:\.(?=\s|$)|[\s:]|$)")
_PLAN_UNIT_HEADING_ID_RE = re.compile(r"^(?:U\d+|UNIT[-_]\d+)(?:[._-][A-Za-z0-9]+)*$", re.IGNORECASE)
_BUILD_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")


def _normalize_build_text(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[`*_]+", "", text)).strip().lower()


def _resolve_approved_plan_path(
    decomp_path: Path,
    root_meta: Mapping[str, Any],
) -> tuple[Path | None, str]:
    raw = str(root_meta.get("gc.build.plan_path") or "").strip()
    if not raw:
        return None, ""
    cand = Path(raw)
    if cand.is_absolute():
        return (cand, "") if cand.is_file() else (None, raw)
    bases: list[Path] = []
    work_dir = str(root_meta.get("gc.work_dir") or "").strip()
    if work_dir:
        bases.append(Path(work_dir))
    for env_key in ("GC_RIG_ROOT", "GC_DIR"):
        env_val = os.environ.get(env_key, "").strip()
        if env_val:
            bases.append(Path(env_val))
    bases.extend([decomp_path.parent, Path.cwd()])
    for base in bases:
        resolved = base / cand
        if resolved.is_file():
            return resolved, ""
    return None, raw


def _extract_plan_unit_ids(plan_path: Path) -> set[str]:
    text = plan_path.read_text(encoding="utf-8", errors="replace")
    body, ids = text, set()
    if text.startswith(("---\n", "---\r\n")):
        try:
            fm, body = parse_frontmatter_strict(text)
            for key in ("units", "work_units"):
                for entry in fm.get(key) or []:
                    if isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry["id"].strip():
                        ids.add(entry["id"].strip())
        except YamlError:
            body = text
    for _, line in _iter_unfenced_md_lines(body):
        if (m := _PLAN_UNIT_HEADING_RE.match(line)) and _PLAN_UNIT_HEADING_ID_RE.match(m.group(1)):
            ids.add(m.group(1))
    return ids


def _approved_plan_digest_errors(root_id: str, root_meta: Mapping[str, Any], artifact_root: str, decomp_path: Path) -> list[str]:
    """Require the latest design approval to cover the exact plan bytes about to be minted from."""
    if not artifact_root:
        return ["build minting requires an artifact_root holding the design approval evidence"]
    plan_file, missing_plan_raw = _resolve_approved_plan_path(decomp_path, root_meta)
    if plan_file is None:
        return [f"approved plan file referenced by gc.build.plan_path does not exist: {missing_plan_raw or '<unset>'}"]
    try:
        approval = _load_latest_approval(Path(artifact_root), "design")
    except ValueError as exc:
        return [f"design approval is not usable: {exc}"]
    if approval["verdict"] != "approved":
        return [f"latest design approval verdict is {approval['verdict']!r}, expected 'approved'"]
    actual = sha256_file(plan_file)
    if approval.get("plan_digest") != actual:
        return [
            f"plan {plan_file} changed after design approval "
            f"(approved {str(approval.get('plan_digest') or 'unset')[:12]} != current {actual[:12]})"
        ]
    return []


def _validate_depends_on_graph(units: list[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    batch_ids = {u["id"] for u in units}
    adj: dict[str, list[str]] = {}
    for unit in units:
        uid, raw_deps = unit["id"], unit.get("_raw_depends_on")
        if raw_deps is None:
            adj[uid] = []
            continue
        if not isinstance(raw_deps, list):
            errors.append(f"{uid}: depends_on must be a list of strings")
            adj[uid] = []
            continue
        clean: list[str] = []
        for idx, dep in enumerate(raw_deps):
            if not isinstance(dep, str) or not dep.strip():
                errors.append(f"{uid}: depends_on[{idx}] must be a non-empty string")
            elif dep.strip() == uid:
                errors.append(f"{uid}: self-dependency in depends_on is not allowed")
            elif dep.strip() not in batch_ids:
                errors.append(f"{uid}: depends_on references unknown work item {dep.strip()!r}")
            elif dep.strip() not in clean:
                clean.append(dep.strip())
        unit["depends_on"] = adj[uid] = clean

    state, stack, reported = {uid: 0 for uid in batch_ids}, [], set()

    def dfs(node: str) -> None:
        state[node] = 1
        stack.append(node)
        for nxt in adj.get(node, ()):
            if state.get(nxt, 0) == 0:
                dfs(nxt)
            elif state.get(nxt) == 1:
                cycle = stack[stack.index(nxt):] + [nxt]
                key = tuple(sorted(cycle[:-1]))
                if key not in reported:
                    reported.add(key)
                    errors.append(f"dependency cycle detected: {' -> '.join(cycle)}")
        stack.pop()
        state[node] = 2

    for uid in sorted(batch_ids):
        if state[uid] == 0:
            dfs(uid)
    return errors


def _validate_build_units(
    units: list[dict[str, Any]],
    *,
    decomp_path: Path,
    root_meta: Mapping[str, Any],
) -> list[str]:
    """Validate all build work items atomically before creating any convoy or child bead."""
    errors: list[str] = []
    plan_file, missing_plan_raw = _resolve_approved_plan_path(decomp_path, root_meta)
    if plan_file is None:
        return [f"approved plan file referenced by gc.build.plan_path does not exist: {missing_plan_raw or '<unset>'}"]

    defined_plan_units = _extract_plan_unit_ids(plan_file)
    if not defined_plan_units:
        return [f"approved plan {plan_file} defines no plan units (expected '### U1: <title>' headings)"]

    for unit in units:
        uid = unit["id"]
        title, desc = unit["title"], unit["description"]
        yaml_desc = str(unit.get("_yaml_description") or "")
        section_body = str(unit.get("_section_body") or "")

        raw_plan_unit = str(unit.get("_raw_plan_unit") or "").strip()
        if not raw_plan_unit:
            errors.append(f"{uid}: missing required metadata.plan_unit reference")
        else:
            pu_tokens = [tok.strip() for tok in raw_plan_unit.split(",") if tok.strip()]
            bad_tokens = [tok for tok in pu_tokens if tok.lower() in _BUILD_PLACEHOLDER_VALUES or not _PLAN_UNIT_ID_RE.match(tok)]
            if not pu_tokens or bad_tokens:
                errors.append(f"{uid}: invalid metadata.plan_unit value {raw_plan_unit!r}")
            else:
                missing_pu = [tok for tok in pu_tokens if tok not in defined_plan_units]
                if missing_pu:
                    errors.append(f"{uid}: plan_unit {', '.join(repr(t) for t in missing_pu)} not in {plan_file} (defined: {', '.join(sorted(defined_plan_units))})")
                if not unit["metadata"].get("plan_unit"):
                    unit["metadata"]["plan_unit"] = ", ".join(pu_tokens)

        norm_yaml, norm_sec = _normalize_build_text(yaml_desc), _normalize_build_text(section_body)
        if yaml_desc and section_body and norm_sec not in norm_yaml and len(norm_sec) >= 60 and len(norm_yaml) < int(len(norm_sec) * 0.75):
            errors.append(
                f"{uid}: YAML description ({len(yaml_desc)} chars) truncates '### {uid}' section ({len(section_body)} chars); omit YAML description"
            )

        norm_desc, norm_title, norm_uid = _normalize_build_text(desc), _normalize_build_text(title), _normalize_build_text(uid)
        if not norm_desc or norm_desc in (norm_title, norm_uid, f"{norm_uid} {norm_title}".strip()) or len(norm_desc) < 40:
            errors.append(f"{uid}: rendered description is empty, title-only, or too short ({len(norm_desc)} chars; minimum 40)")

    return errors


def cmd_mint_convoy(args: argparse.Namespace) -> int:
    root_id = args.root.strip()
    plan_path = Path(args.plan)
    mode = args.mode
    ns, list_key, item_label = _MINT_MODES[mode]
    is_build_mode = mode == "build"
    if not root_id:
        emit_stderr_digest("mint-convoy", ["--root is required"])
        return EXIT_USAGE
    if not plan_path.is_file():
        emit_stderr_digest("mint-convoy", [f"plan file not found: {plan_path}"])
        return EXIT_FAIL

    try:
        fm, body = parse_frontmatter_strict(plan_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, YamlError) as exc:
        emit_stderr_digest("mint-convoy", [str(exc)])
        return EXIT_FAIL

    plan_sha256 = sha256_file(plan_path)
    root_meta = _fetch_root_metadata(root_id, dry_run=args.dry_run)
    var_convoy = _meta_str(root_meta, "gc.var.convoy_id")
    artifact_root = args.artifact_root or _first_meta(root_meta, (f"gc.{ns}.artifact_root", "gc.artifact_root"))
    if is_build_mode:
        digest_errors = _approved_plan_digest_errors(root_id, root_meta, artifact_root, plan_path)
        if digest_errors:
            emit_stderr_digest("mint-convoy", digest_errors)
            return EXIT_FAIL

    # gc.input_convoy_id is not proof of an earlier mint: sling may set it.
    candidate_keys = (
        "gc.docs_sweep.edit_convoy_id" if ns == "docs_sweep" else "gc.build.implementation_convoy_id" if ns == "build" else "",
        f"gc.{ns}.convoy_id",
    )
    existing = next((v for ck in candidate_keys if ck and (v := _meta_str(root_meta, ck)) and v != var_convoy), "")
    if existing:
        recorded_plan_sha = _meta_str(root_meta, f"gc.{ns}.plan_sha256")
        if recorded_plan_sha and recorded_plan_sha != plan_sha256:
            emit_stderr_digest("mint-convoy", [f"plan changed after convoy {existing} was minted ({recorded_plan_sha[:12]} != {plan_sha256[:12]})"])
            return EXIT_FAIL
        count_val = _first_meta(root_meta, (f"gc.{ns}.item_count", "gc.docs_sweep.edit_count" if ns == "docs_sweep" else "gc.build.work_item_count")) or "0"
        out = {"convoy_id": existing, "namespace": ns, "count": int(count_val), "plan_sha256": plan_sha256, "short_circuit": False, "idempotent_skip": True}
        print(json.dumps(out, sort_keys=True) if args.format == "json" else f"idempotent convoy_id={existing}")
        return EXIT_OK

    convoy_title = f"{ns}: {root_id}"
    try:
        if mode == "docs-sweep":
            validator = _load_check_module("validate_docs_sweep")
            plan_errors = validator.validate_plan(
                plan_path,
                str(root_meta.get("gc.docs_sweep.include_archive") or "").lower() == "true",
                None,
                str(root_meta.get("gc.docs_sweep.scope") or "all"),
            )
            if plan_errors:
                emit_stderr_digest("mint-convoy", plan_errors)
                return EXIT_FAIL
        items = _plan_items(fm, list_key)
        if mode == "simplify-sweep":
            sweep_mode = _first_meta(root_meta, ("gc.simplify_sweep.mode", "gc.var.mode")) or str(fm.get("mode") or "")
            if sweep_mode == "audit" and items:
                raise ValueError("simplify-sweep mode=audit forbids executable items (items must be [])")
            raw_max = _first_meta(root_meta, ("gc.simplify_sweep.max_items", "gc.var.max_items")) or "5"
            if not raw_max.isdigit() or int(raw_max) < 1:
                raise ValueError(f"invalid max_items {raw_max!r} (expected positive integer)")
            units = _simplify_sweep_units(fm, items, body, int(raw_max))
        else:
            units = (_build_units if is_build_mode else _docs_sweep_units)(items, body)
    except (ValueError, TypeError) as exc:
        emit_stderr_digest("mint-convoy", [str(exc)])
        return EXIT_FAIL

    if not units:
        if is_build_mode:
            emit_stderr_digest("mint-convoy", ["build decomposition must contain at least one work item (empty work_items rejected)"])
            return EXIT_FAIL
        if not args.dry_run:
            empty_meta: dict[str, str] = {f"gc.{ns}.item_count": "0"}
            if ns == "docs_sweep":
                empty_meta["gc.docs_sweep.edit_count"] = "0"
            elif ns == "simplify_sweep":
                empty_meta["gc.simplify_sweep.no_changes"] = "true"
                empty_meta["gc.simplify_sweep.publish_status"] = "noop"
                base_sha = _meta_str(root_meta, "gc.simplify_sweep.base_sha")
                if base_sha:
                    empty_meta["gc.simplify_sweep.final_sha"] = base_sha
            empty_args: list[str] = []
            for k, v in sorted(empty_meta.items()):
                empty_args.extend(["--set-metadata", f"{k}={v}"])
            _gc_bd_run("update", root_id, *empty_args)
        out = {"convoy_id": "", "namespace": ns, "count": 0, "short_circuit": True}
        print(json.dumps(out, sort_keys=True) if args.format == "json" else "short_circuit=true count=0")
        return EXIT_OK

    unit_errors = _validate_build_units(units, decomp_path=plan_path, root_meta=root_meta) if is_build_mode else []
    unit_errors += _validate_depends_on_graph(units)
    if unit_errors:
        emit_stderr_digest("mint-convoy", unit_errors)
        return EXIT_FAIL

    if args.dry_run:
        out = {
            "convoy_id": "dry-run-convoy",
            "namespace": ns,
            "count": len(units),
            "short_circuit": False,
            "dry_run": True,
            "mode": mode,
            "items": [u["id"] for u in units],
        }
        print(json.dumps(out, sort_keys=True) if args.format == "json" else f"dry-run: would mint {len(units)} {ns} beads")
        return EXIT_OK

    convoy_meta: dict[str, str] = {
        "gc.root_bead_id": root_id,
        "gc.mint.mode": mode,
        "gc.mint.namespace": ns,
        f"gc.{ns}.root_bead_id": root_id,
        f"gc.{ns}.plan_path": str(plan_path),
    }
    if artifact_root:
        convoy_meta[f"gc.{ns}.artifact_root"] = artifact_root
    if ns == "build":
        convoy_meta["gc.build.decomposition_path"] = str(plan_path)

    c_out = _gc_bd_run("create", "--json", convoy_title, "-t", "convoy", "--metadata", json.dumps(convoy_meta, sort_keys=True)).stdout
    convoy_id = _extract_bead_id(c_out)

    id_map: dict[str, str] = {}
    for u in units:
        meta: dict[str, str] = {
            item_label: u["id"],
            f"gc.{ns}.root_bead_id": root_id,
            f"gc.{ns}.plan_path": str(plan_path),
            **u.get("metadata", {}),
        }
        if u.get("files"):
            meta["owned_files"] = ",".join(u["files"])
        if artifact_root:
            meta[f"gc.{ns}.artifact_root"] = artifact_root
        if ns == "build":
            meta["gc.build.decomposition_path"] = str(plan_path)
        b_out = _gc_bd_run(
            "create", "--json", f"{u['id']}: {u['title']}", "-t", "task",
            "--description", u["description"], "--metadata", json.dumps(meta, sort_keys=True),
        ).stdout
        bead_id = _extract_bead_id(b_out)
        _gc_bd_run("update", bead_id, "--parent", convoy_id)
        id_map[u["id"]] = bead_id

    for u in units:
        for dep in u.get("depends_on") or []:
            _gc_bd_run("dep", "add", id_map[u["id"]], id_map.get(dep, dep))

    root_update: dict[str, str] = {
        "gc.input_convoy_id": convoy_id,
        f"gc.{ns}.convoy_id": convoy_id,
        f"gc.{ns}.item_count": str(len(units)),
        f"gc.{ns}.plan_sha256": plan_sha256,
    }
    if ns == "build":
        root_update["gc.build.implementation_convoy_id"] = convoy_id
        root_update["gc.build.work_item_count"] = str(len(units))
    elif ns == "docs_sweep":
        root_update["gc.docs_sweep.edit_convoy_id"] = convoy_id
        root_update["gc.docs_sweep.edit_count"] = str(len(units))
    _gc_bd_run("update", root_id, "--metadata", json.dumps(root_update, sort_keys=True))

    out = {"convoy_id": convoy_id, "namespace": ns, "count": len(units), "plan_sha256": plan_sha256, "short_circuit": False}
    print(json.dumps(out, sort_keys=True) if args.format == "json" else f"convoy_id={convoy_id} namespace={ns} count={len(units)}")
    return EXIT_OK


# ---------------------------------------------------------------------------
# docs-sweep integration (integrate-docs)
# ---------------------------------------------------------------------------


def _sweep_worktree(repo: Path, root_id: str, base_sha: str, *, prefix: str = "docs-sweep") -> tuple[Path, str]:
    """Create or reuse the sweep branch and its worktree under the git common dir."""
    common = git_run(repo, "rev-parse", "--path-format=absolute", "--git-common-dir", check=True).stdout.strip()
    branch = f"{prefix}/{root_id}"
    path = Path(common) / "gc-worktrees" / f"{prefix}-{root_id}"
    if not path.is_dir():
        exists = git_run(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").returncode == 0
        where = [str(path), branch] if exists else ["-b", branch, str(path), base_sha]
        git_run(repo, "worktree", "add", *where, check=True)
    current = git_run(path, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
    if current != branch:
        raise ValueError(f"sweep worktree {path} is on {current or 'a detached HEAD'!r}, expected {branch!r}")
    return path, branch


def _closed_edit_units(convoy_id: str, expected: int) -> list[dict[str, Any]]:
    """The convoy's edit beads in EDIT-NN order, all closed with gc.outcome=pass."""
    children: list[Any] = []
    if convoy_id:
        out = _gc_bd_run("list", "--parent", convoy_id, "--all", "--json", "--limit", "0").stdout
        try:
            children = json.loads(out or "[]")
        except json.JSONDecodeError as exc:
            raise OpsError(f"invalid JSON from gc bd list --parent {convoy_id}") from exc
    if len(children) != expected:
        raise ValueError(f"convoy {convoy_id or '<unset>'} has {len(children)} edit beads, expected {expected}")
    units: list[dict[str, Any]] = []
    for bead in children:
        meta = bead.get("metadata") or {}
        unit = {key: _meta_str(meta, key) for key in ("edit_unit", "base_sha", "commit_sha", "owned_files")}
        if bead.get("status") != "closed" or _meta_str(meta, "gc.outcome") != "pass":
            raise ValueError(
                f"edit bead {bead.get('id')} is {bead.get('status')} with "
                f"gc.outcome={_meta_str(meta, 'gc.outcome') or '<unset>'}, expected closed with pass"
            )
        missing = sorted(key for key, value in unit.items() if not value)
        if missing:
            raise ValueError(f"edit bead {bead.get('id')} is missing {missing}")
        units.append({**unit, "id": bead["id"]})
    return sorted(units, key=lambda u: (int(re.sub(r"\D", "", u["edit_unit"]) or 0), u["id"]))


def _picked_commits(worktree: Path, base_sha: str, branch: str) -> set[str]:
    """Source commits already on the sweep branch, read from `cherry-pick -x` trailers.

    Rejects any pre-existing commit on `base_sha..HEAD` that lacks a cherry-pick trailer.
    """
    log = git_run(worktree, "log", "--format=%H%x1f%B%x00", f"{base_sha}..HEAD", check=True).stdout
    picked: set[str] = set()
    for record in log.split("\0"):
        record = record.strip("\n")
        if not record:
            continue
        oid, _, body = record.partition("\x1f")
        trailers = re.findall(r"(?m)^\(cherry picked from commit ([0-9a-f]{40,64})\)$", body)
        if not trailers:
            raise ValueError(f"{branch} holds unexpected commit {oid} without a cherry-pick trailer")
        picked.add(trailers[-1])
    return picked


def _validate_commit_range(
    repo: Path,
    base: str,
    head: str,
    *,
    root_base: str | None = None,
    owned: Sequence[str] | set[str] | frozenset[str] | None = None,
    label: str = "",
) -> list[str]:
    """Validate generic cherry-pick integration invariants for a base..head commit range."""
    prefix = f"{label}: " if label else ""
    errors: list[str] = []
    if root_base is not None and base != root_base:
        errors.append(f"{prefix}base_sha {base} != root base_sha {root_base}")
        return errors
    if head == base or git_run(repo, "merge-base", "--is-ancestor", base, head).returncode != 0:
        errors.append(f"{prefix}commit_sha {head} must advance cleanly above base_sha {base}")
        return errors
    merges = git_run(repo, "rev-list", "--merges", f"{base}..{head}", check=True).stdout.split()
    if merges:
        errors.append(f"{prefix}range {base}..{head} contains merge commit(s): {', '.join(merges)}")
    changed = git_changed_files(repo, f"{base}..{head}")
    if not changed:
        errors.append(f"{prefix}range {base}..{head} has no net file changes (empty or self-cancelling commits)")
    elif owned is not None:
        owned_norm = {posixpath.normpath(f.strip()) for f in owned if f.strip()}
        unowned = [p for p in changed if posixpath.normpath(p) not in owned_norm]
        if unowned:
            errors.append(f"{prefix}touched unowned file(s): {', '.join(unowned)}")
    _, dg_findings = _check_requirements_approval(repo, f"{base}..{head}")
    if dg_findings:
        errors.append(f"{prefix}diff-guard failed: {'; '.join(f['message'] for f in dg_findings)}")
    return errors


def cmd_integrate_docs(args: argparse.Namespace) -> int:
    root_id = args.root.strip()
    meta = _fetch_root_metadata(root_id, dry_run=False)
    repo_raw = args.repo or _meta_str(meta, "gc.work_dir")
    base_sha = _meta_str(meta, "gc.docs_sweep.base_sha")
    artifact_root = _meta_str(meta, "gc.docs_sweep.artifact_root")
    count = _meta_str(meta, "gc.docs_sweep.edit_count")
    if not (repo_raw and base_sha and artifact_root and count.isdigit()):
        emit_stderr_digest("integrate-docs", [
            f"{root_id} needs gc.work_dir and gc.docs_sweep.{{base_sha,artifact_root,edit_count}}"
        ])
        return EXIT_FAIL
    repo = Path(repo_raw)
    validator = _load_check_module("validate_docs_sweep")
    scope = _meta_str(meta, "gc.docs_sweep.scope") or "all"
    include_archive = _meta_str(meta, "gc.docs_sweep.include_archive").lower() == "true"
    try:
        root_base = _resolve_commit_oid(repo, base_sha, "gc.docs_sweep.base_sha")
        units = _closed_edit_units(_meta_str(meta, "gc.docs_sweep.edit_convoy_id"), int(count))
        # Check every unit before the sweep branch changes.
        errors: list[str] = []
        sources: list[str] = []
        for unit in units:
            base = _resolve_commit_oid(repo, unit["base_sha"], "base_sha")
            head = _resolve_commit_oid(repo, unit["commit_sha"], "commit_sha")
            owned = [f.strip() for f in unit["owned_files"].split(",") if f.strip()]
            range_errors = _validate_commit_range(
                repo, base, head, root_base=root_base, owned=owned, label=unit["edit_unit"]
            )
            if range_errors:
                errors.extend(range_errors)
                continue
            found = validator.commit_range_errors(repo, base, head, owned, scope, include_archive)
            errors.extend(f"{unit['edit_unit']}: {err}" for err in found)
            sources += git_run(repo, "rev-list", "--reverse", f"{base}..{head}", check=True).stdout.split()
        if errors:
            emit_stderr_digest("integrate-docs", errors)
            return EXIT_FAIL

        worktree, branch = _sweep_worktree(repo, root_id, base_sha)
        # A killed run may have left a cherry-pick half done.
        if git_run(worktree, "rev-parse", "--verify", "--quiet", "CHERRY_PICK_HEAD").returncode == 0:
            git_run(worktree, "cherry-pick", "--abort", check=True)
        if git_run(worktree, "status", "--porcelain", check=True).stdout.strip():
            raise ValueError(f"sweep worktree {worktree} has uncommitted changes")
        applied = _picked_commits(worktree, base_sha, branch)
        if applied - set(sources):
            raise ValueError(f"{branch} holds commits no edit bead records any more: {sorted(applied - set(sources))}")
        for sha in sources:
            if sha in applied:
                continue
            pick = git_run(worktree, "cherry-pick", "-x", "--allow-empty", "--keep-redundant-commits", sha)
            if pick.returncode != 0:
                git_run(worktree, "cherry-pick", "--abort")
                raise ValueError(f"cherry-pick of {sha} onto {branch} failed: {(pick.stderr or pick.stdout).strip()}")
        final_sha = git_run(worktree, "rev-parse", "HEAD", check=True).stdout.strip()
        final_paths = git_run(
            worktree, "diff", "--name-only", "--no-renames", f"{base_sha}..{final_sha}", check=True
        ).stdout.splitlines()
        boundary_errors = [
            f"{rel}: {err}"
            for rel in final_paths
            if rel and (err := validator.path_rule_error(rel, scope, include_archive))
        ]
        if boundary_errors:
            raise ValueError("docs-sweep boundary violation: " + "; ".join(boundary_errors))
    except ValueError as exc:
        emit_stderr_digest("integrate-docs", [str(exc)])
        return EXIT_FAIL

    diff = git_run(worktree, "diff", f"{base_sha}..{final_sha}", check=True).stdout
    atomic_write_text(Path(artifact_root) / "combined.diff", diff)
    atomic_write_text(Path(artifact_root) / "integration-summary.md", "".join(
        [f"# Integration of {branch} at {final_sha}\n\n"]
        + [f"- {u['edit_unit']} ({u['id']}): {u['commit_sha']} {u['owned_files']}\n" for u in units]
    ))
    _gc_bd_run(
        "update", root_id,
        "--set-metadata", f"gc.docs_sweep.branch={branch}",
        "--set-metadata", f"gc.docs_sweep.worktree={worktree}",
        "--set-metadata", f"gc.docs_sweep.final_sha={final_sha}",
    )
    print(json.dumps({"branch": branch, "worktree": str(worktree), "final_sha": final_sha, "units": len(units)}, sort_keys=True))
    return EXIT_OK


def _closed_simplify_sweep_items(convoy_id: str, expected: int) -> list[dict[str, Any]]:
    """The convoy's simplify-sweep items in plan order, all closed with gc.outcome=pass and valid disposition."""
    children: list[Any] = []
    if convoy_id:
        out = _gc_bd_run("list", "--parent", convoy_id, "--all", "--json", "--limit", "0").stdout
        try:
            children = json.loads(out or "[]")
        except json.JSONDecodeError as exc:
            raise OpsError(f"invalid JSON from gc bd list --parent {convoy_id}") from exc
    if len(children) != expected:
        raise ValueError(f"convoy {convoy_id or '<unset>'} has {len(children)} items, expected {expected}")
    units: list[dict[str, Any]] = []
    for bead in children:
        meta = bead.get("metadata") or {}
        if bead.get("status") != "closed" or _meta_str(meta, "gc.outcome") != "pass":
            raise ValueError(
                f"item bead {bead.get('id')} is {bead.get('status')} with "
                f"gc.outcome={_meta_str(meta, 'gc.outcome') or '<unset>'}, expected closed with pass"
            )
        disp = _meta_str(meta, "disposition")
        if disp not in _SIMPLIFY_SWEEP_DISPOSITIONS:
            raise ValueError(f"item bead {bead.get('id')} has invalid disposition {disp!r}")
        unit = {key: _meta_str(meta, key) for key in ("sweep_item", "base_sha", "commit_sha", "owned_files")}
        missing = sorted(key for key, val in unit.items() if not val)
        if missing:
            raise ValueError(f"item bead {bead.get('id')} is missing {missing}")
        units.append({**unit, "id": bead["id"], "disposition": disp})
    return sorted(units, key=lambda u: (int(re.sub(r"\D", "", u["sweep_item"]) or 0), u["id"]))


def cmd_integrate_code(args: argparse.Namespace) -> int:
    root_id = args.root.strip()
    meta = _fetch_root_metadata(root_id, dry_run=False)
    repo_raw = args.repo or _meta_str(meta, "gc.work_dir")
    base_sha = _meta_str(meta, "gc.simplify_sweep.base_sha")
    artifact_root = _meta_str(meta, "gc.simplify_sweep.artifact_root")
    count = _meta_str(meta, "gc.simplify_sweep.item_count")
    if not (repo_raw and base_sha and artifact_root and count.isdigit()):
        emit_stderr_digest("integrate-code", [
            f"{root_id} needs gc.work_dir and gc.simplify_sweep.{{base_sha,artifact_root,item_count}}"
        ])
        return EXIT_FAIL
    repo = Path(repo_raw)
    try:
        root_base = _resolve_commit_oid(repo, base_sha, "gc.simplify_sweep.base_sha")
        units = _closed_simplify_sweep_items(_meta_str(meta, "gc.simplify_sweep.convoy_id"), int(count))
        errors: list[str] = []
        sources: list[str] = []
        simplified_count = 0
        for u in units:
            base = _resolve_commit_oid(repo, u["base_sha"], "base_sha")
            head = _resolve_commit_oid(repo, u["commit_sha"], "commit_sha")
            if u["disposition"] in ("unnecessary", "deferred"):
                if base != root_base:
                    errors.append(f"{u['sweep_item']}: base_sha {base} != root base_sha {root_base}")
                elif head != base:
                    errors.append(f"{u['sweep_item']}: {u['disposition']} item has commit_sha {head} != base_sha {base}")
                continue
            simplified_count += 1
            owned = [f.strip() for f in u["owned_files"].split(",") if f.strip()]
            range_errors = _validate_commit_range(
                repo, base, head, root_base=root_base, owned=owned, label=u["sweep_item"]
            )
            if range_errors:
                errors.extend(range_errors)
                continue
            sources += git_run(repo, "rev-list", "--reverse", f"{base}..{head}", check=True).stdout.split()
        if errors:
            emit_stderr_digest("integrate-code", errors)
            return EXIT_FAIL

        if not sources:
            atomic_write_text(Path(artifact_root) / "integration-summary.md", "".join(
                [f"# Integration (no changes) at {base_sha}\n\n"]
                + [f"- {u['sweep_item']} ({u['id']}): {u['disposition']} {u['owned_files']}\n" for u in units]
            ))
            _gc_bd_run(
                "update", root_id,
                "--set-metadata", "gc.simplify_sweep.no_changes=true",
                "--set-metadata", f"gc.simplify_sweep.final_sha={base_sha}",
            )
            print(json.dumps({"no_changes": True, "final_sha": base_sha, "simplified": 0, "units": len(units)}, sort_keys=True))
            return EXIT_OK

        worktree, branch = _sweep_worktree(repo, root_id, base_sha, prefix="simplify-sweep")
        if git_run(worktree, "rev-parse", "--verify", "--quiet", "CHERRY_PICK_HEAD").returncode == 0:
            git_run(worktree, "cherry-pick", "--abort", check=True)
        if git_run(worktree, "status", "--porcelain", check=True).stdout.strip():
            raise ValueError(f"sweep worktree {worktree} has uncommitted changes")
        applied = _picked_commits(worktree, base_sha, branch)
        if applied - set(sources):
            raise ValueError(f"{branch} holds unexpected commits: {sorted(applied - set(sources))}")
        for sha in sources:
            if sha in applied:
                continue
            pick = git_run(worktree, "cherry-pick", "-x", "--allow-empty", "--keep-redundant-commits", sha)
            if pick.returncode != 0:
                git_run(worktree, "cherry-pick", "--abort")
                raise ValueError(f"cherry-pick of {sha} onto {branch} failed: {(pick.stderr or pick.stdout).strip()}")
        final_sha = git_run(worktree, "rev-parse", "HEAD", check=True).stdout.strip()
        _, dg_findings = _check_requirements_approval(worktree, f"{base_sha}..{final_sha}")
        if dg_findings:
            raise ValueError("diff-guard failed: " + "; ".join(f["message"] for f in dg_findings))
    except ValueError as exc:
        emit_stderr_digest("integrate-code", [str(exc)])
        return EXIT_FAIL

    diff = git_run(worktree, "diff", f"{base_sha}..{final_sha}", check=True).stdout
    atomic_write_text(Path(artifact_root) / "combined.diff", diff)
    atomic_write_text(Path(artifact_root) / "integration-summary.md", "".join(
        [f"# Integration of {branch} at {final_sha}\n\n"]
        + [f"- {u['sweep_item']} ({u['id']}): {u['disposition']} {u['commit_sha']} {u['owned_files']}\n" for u in units]
    ))
    _gc_bd_run(
        "update", root_id,
        "--set-metadata", f"gc.simplify_sweep.branch={branch}",
        "--set-metadata", f"gc.simplify_sweep.worktree={worktree}",
        "--set-metadata", f"gc.simplify_sweep.final_sha={final_sha}",
        "--set-metadata", "gc.simplify_sweep.no_changes=false",
    )
    print(json.dumps({"branch": branch, "worktree": str(worktree), "final_sha": final_sha, "no_changes": False, "simplified": simplified_count, "units": len(units)}, sort_keys=True))
    return EXIT_OK


def _resolve_local_branch(repo: Path, ref: str) -> str:
    """Return local branch name if ref names a local branch (or attached HEAD), else ''."""
    if ref in ("HEAD", "@"):
        sym = git_run(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
        return sym.stdout.strip() if sym.returncode == 0 else ""
    if ref.startswith("refs/heads/"):
        chk = git_run(repo, "show-ref", "--verify", "--quiet", ref)
        return ref[len("refs/heads/"):] if chk.returncode == 0 else ""
    chk = git_run(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{ref}")
    return ref if chk.returncode == 0 else ""


def cmd_prepare_sweep(args: argparse.Namespace) -> int:
    """Validate simplify-sweep base_ref, mode, compare_ref, and publish_mode, and optionally write scope-diff."""
    repo = Path(args.repo).resolve()
    base_ref = (args.base_ref or "HEAD").strip()
    mode = (args.mode or "sweep").strip()
    compare_ref = (args.compare_ref or "").strip()
    publish_mode = (args.publish_mode or "branch").strip()
    scope_diff_out = (args.scope_diff_output or "").strip()

    try:
        if not is_git_repo(repo):
            raise ValueError(f"not a git repository: {repo}")
        if mode == "diff" and not compare_ref:
            raise ValueError("mode=diff requires non-empty --compare-ref")

        base_res = git_run(repo, "rev-parse", "--verify", "--quiet", f"{base_ref}^{{commit}}")
        if base_res.returncode != 0 or not base_res.stdout.strip():
            raise ValueError(f"base_ref {base_ref!r} does not resolve to a commit")
        base_sha = base_res.stdout.strip()

        base_branch = _resolve_local_branch(repo, base_ref)
        if publish_mode == "ff_local" and not base_branch:
            raise ValueError(
                f"publish_mode=ff_local requires base_ref {base_ref!r} to resolve to a local branch "
                "(got detached HEAD or non-branch ref)"
            )

        compare_sha = ""
        if compare_ref:
            cmp_res = git_run(repo, "rev-parse", "--verify", "--quiet", f"{compare_ref}^{{commit}}")
            if cmp_res.returncode != 0 or not cmp_res.stdout.strip():
                raise ValueError(f"compare_ref {compare_ref!r} does not resolve to a commit")
            compare_sha = cmp_res.stdout.strip()
            if scope_diff_out:
                diff_stat = git_run(repo, "diff", "--stat", f"{compare_sha}..{base_sha}", check=True).stdout
                atomic_write_text(Path(scope_diff_out), diff_stat)
    except ValueError as exc:
        emit_stderr_digest("prepare-sweep", [str(exc)])
        return EXIT_FAIL

    print(
        json.dumps(
            {
                "base_sha": base_sha,
                "base_branch": base_branch,
                "compare_sha": compare_sha,
                "mode": mode,
                "publish_mode": publish_mode,
            },
            sort_keys=True,
        )
    )
    return EXIT_OK


# ---------------------------------------------------------------------------
# Unified execution context resolver (resolve-context)
# ---------------------------------------------------------------------------

_SCOPE_ITER_RE = re.compile(r"\.iteration\.(\d+)(?:\.|$)")


def _meta_str(meta: Mapping[str, Any], key: str) -> str:
    val = meta.get(key)
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    return str(val).strip()


def _first_meta(meta: Mapping[str, Any], keys: Sequence[str]) -> str:
    for k in keys:
        if k and (v := _meta_str(meta, k)):
            return v
    return ""


def _extract_enclosing_attempt(step_meta: Mapping[str, Any]) -> str:
    """Attempt of the innermost enclosing loop, then GC_ITERATION, then the bead's own attempt."""
    matches = _SCOPE_ITER_RE.findall(_meta_str(step_meta, "gc.scope_ref"))
    if not matches:
        # gc v1.5.1 re-spawns a nested ralph's first iteration (outer iteration 2+) without a
        # scope_ref and with gc.attempt=1; only its step_ref names the enclosing iteration.
        matches = _SCOPE_ITER_RE.findall(re.sub(r"\.(?:iteration|attempt)\.\d+$", "", _meta_str(step_meta, "gc.step_ref")))
    if matches:
        return matches[-1]
    return os.environ.get("GC_ITERATION", "").strip() or _meta_str(step_meta, "gc.attempt") or "1"


def _logical_stage(step_meta: Mapping[str, Any]) -> str:
    """Formula-level step name (`review.synthesize-code-review` -> `synthesize-code-review`)."""
    raw = _meta_str(step_meta, "gc.step_id") or _meta_str(step_meta, "gc.step_ref")
    while (stripped := re.sub(r"\.(?:iteration|attempt)\.\d+$", "", raw)) != raw:
        raw = stripped
    return raw.rsplit(".", 1)[-1]


def _resolve_anchor_id(root_meta: Mapping[str, Any], *, strict: bool = False) -> str:
    """Resolve a drained item's source anchor from gc.source_anchor_id or gc.input_convoy_id."""
    source_anchor = _meta_str(root_meta, "gc.source_anchor_id")
    if source_anchor:
        return source_anchor
    input_convoy = _meta_str(root_meta, "gc.input_convoy_id")
    if input_convoy:
        _, convoy_meta = _fetch_bead_meta_with_retry(input_convoy)
        if _meta_str(convoy_meta, "gc.synthetic_kind") == "drain-unit-convoy":
            anchor = _meta_str(convoy_meta, "gc.drain_member_id")
            if anchor:
                return anchor
            if strict:
                raise ValueError(f"drain unit convoy {input_convoy} has no gc.drain_member_id")
        elif strict:
            return input_convoy
    if strict:
        raise ValueError("no source anchor: neither gc.source_anchor_id nor gc.input_convoy_id is set on the workflow root")
    return ""


def _fetch_bead_meta_with_retry(bead_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fetch full bead dict and its metadata dict via gc bd show with 3x retry."""
    last_err = ""
    for attempt in range(1, 4):
        try:
            proc = _gc_bd_run("show", bead_id, "--json")
            parsed = json.loads(proc.stdout)
            obj = parsed[0] if isinstance(parsed, list) and parsed else parsed
            if isinstance(obj, dict):
                meta = obj.get("metadata")
                return obj, dict(meta) if isinstance(meta, dict) else {}
            last_err = f"unexpected JSON shape for {bead_id}"
        except (OpsError, json.JSONDecodeError) as exc:
            last_err = str(exc)
        if attempt < 3:
            time.sleep(attempt)
    raise OpsError(f"gc bd show {bead_id} failed after 3 attempts: {last_err}")


_CTX_WD_KEYS = (
    "gc.context.work_dir", "gc.build.integration_worktree", "gc.build.integration_work_dir",
    "gc.build.shared_worktree", "gc.docs_sweep.worktree", "gc.simplify_sweep.worktree", "gc.work_dir", "work_dir",
)
_CTX_BASE_KEYS = (
    "gc.context.base_sha", "gc.implementation.base_sha", "gc.base_sha",
    "gc.build.base_sha", "gc.bugfix.base_sha", "gc.docs_sweep.base_sha", "gc.simplify_sweep.base_sha", "base_sha",
)
_CTX_HEAD_KEYS = (
    "gc.context.head_sha", "gc.implementation.head_sha", "gc.head_sha",
    "gc.build.integration_sha", "gc.bugfix.head_sha", "gc.docs_sweep.final_sha",
    "gc.docs_sweep.head_sha", "gc.simplify_sweep.final_sha", "gc.simplify_sweep.head_sha", "commit_sha", "head_sha",
)
_CTX_ART_KEYS = (
    "gc.context.artifact_root", "gc.artifact_root", "gc.build.artifact_root",
    "gc.bugfix.artifact_root", "gc.docs_sweep.artifact_root", "gc.simplify_sweep.artifact_root",
    "gc.research.artifact_root", "gc.var.artifact_root",
)


def resolve_execution_context(
    *,
    bead_id: str = "",
    repo_override: str = "",
    base_sha_override: str = "",
    head_sha_override: str = "",
    artifact_root_override: str = "",
    scope: str = "auto",
    fallback_repo: str = "",
    require_clean: bool = False,
    require_committed: bool = False,
    allow_empty_range: bool = False,
    attempt_override: int | None = None,
) -> dict[str, Any]:
    """Resolve execution context via override -> step -> anchor -> root -> fallback."""
    step_meta: dict[str, Any] = {}
    root_meta: dict[str, Any] = {}
    anchor_meta: dict[str, Any] = {}
    root_id = anchor_id = ""

    if bead_id:
        _, step_meta = _fetch_bead_meta_with_retry(bead_id)
        root_id = _meta_str(step_meta, "gc.root_bead_id") or bead_id
        root_meta = step_meta if root_id == bead_id else _fetch_bead_meta_with_retry(root_id)[1]

    eff_scope = scope
    if eff_scope == "auto":
        if _meta_str(step_meta, "gc.transition.action") == "close-anchor":
            eff_scope = "anchor"
        elif _meta_str(step_meta, "gc.guard.bundle") == "integration" or _meta_str(step_meta, "gc.verify.mode") == "integration":
            eff_scope = "integration"
        else:
            eff_scope = "step"

    if bead_id:
        anchor_id = _resolve_anchor_id(root_meta, strict=eff_scope == "anchor")
        if anchor_id and anchor_id not in (bead_id, root_id):
            _, anchor_meta = _fetch_bead_meta_with_retry(anchor_id)
        if eff_scope == "anchor" and not anchor_meta:
            raise ValueError(f"source anchor {anchor_id} is not a distinct bead")
    elif eff_scope == "anchor":
        raise ValueError("--scope anchor requires a step bead")

    sources = {
        "anchor": (anchor_meta,),
        "root": (root_meta,),
        "integration": (step_meta, root_meta),
    }.get(eff_scope, (step_meta, anchor_meta, root_meta))

    def lookup(override: str, keys: Sequence[str], extra: Sequence[Mapping[str, Any]] = ()) -> str:
        if override.strip():
            return override.strip()
        return next((v for src in (*sources, *extra) if (v := _first_meta(src, keys))), "")

    wd_keys = ("gc.context.work_dir", "gc.work_dir", "work_dir") if eff_scope == "root" else _CTX_WD_KEYS
    repo_path = lookup(repo_override, wd_keys) or fallback_repo.strip()
    if eff_scope == "anchor" and not repo_path:
        raise ValueError(f"source anchor {anchor_id} records no work_dir")

    base_sha = lookup(base_sha_override, _CTX_BASE_KEYS)
    claimed_head_sha = lookup(head_sha_override, _CTX_HEAD_KEYS)
    artifact_root = lookup(artifact_root_override, _CTX_ART_KEYS, extra=(root_meta, anchor_meta))
    if artifact_root and not Path(artifact_root).is_absolute():
        launcher = _launcher_repo_root(Path(repo_path)) if (repo_path and is_git_repo(Path(repo_path))) else None
        artifact_root = str((launcher or Path(repo_path or ".")).resolve() / artifact_root)

    attempt = str(attempt_override) if attempt_override is not None else _extract_enclosing_attempt(step_meta)
    logical_step = _meta_str(step_meta, "gc.logical_bead_id") or _meta_str(step_meta, "gc.step_id") or bead_id or "local"

    live_head = resolved_base = ""
    if require_clean or require_committed:
        rp = Path(repo_path) if repo_path else Path()
        if not repo_path or not rp.is_dir() or not is_git_repo(rp):
            raise ValueError(f"not a git worktree: {repo_path or '<unset>'}")
        if require_clean:
            st = git_run(rp, "status", "--porcelain")
            if st.returncode != 0:
                raise OpsError(f"git status failed in {repo_path}: {st.stderr.strip()}")
            if st.stdout.strip():
                raise ValueError(f"dirty worktree in {repo_path}:\n{st.stdout.strip()}")
        hp = git_run(rp, "rev-parse", "--verify", "HEAD^{commit}")
        if hp.returncode != 0 or not hp.stdout.strip():
            raise OpsError(f"git rev-parse HEAD failed in {repo_path}: {hp.stderr.strip()}")
        live_head = hp.stdout.strip()
        if require_committed:
            if not base_sha or not claimed_head_sha:
                raise ValueError("committed check requires both base_sha and recorded head_sha")
            resolved_base = _resolve_commit_oid(rp, base_sha, "base_sha")
            claimed_head_sha = _resolve_commit_oid(rp, claimed_head_sha, "claimed head_sha")
            if claimed_head_sha != live_head:
                raise ValueError(f"claimed head_sha ({claimed_head_sha}) != live HEAD ({live_head}) in {repo_path}")
            if not allow_empty_range and live_head == resolved_base:
                raise ValueError(f"no new commits: HEAD ({live_head}) == base_sha ({resolved_base})")
            if git_run(rp, "merge-base", "--is-ancestor", resolved_base, live_head).returncode != 0:
                raise ValueError(f"base_sha ({resolved_base}) is not an ancestor of HEAD ({live_head})")
    elif repo_path and Path(repo_path).is_dir() and is_git_repo(Path(repo_path)):
        hp = git_run(Path(repo_path), "rev-parse", "--verify", "HEAD^{commit}")
        if hp.returncode == 0:
            live_head = hp.stdout.strip()

    return {
        "ok": True, "bead_id": bead_id, "root_id": root_id, "anchor_id": anchor_id,
        "scope": eff_scope, "repo_path": repo_path, "base_sha": resolved_base or base_sha,
        "claimed_head_sha": claimed_head_sha, "live_head_sha": live_head,
        "head_sha": live_head or claimed_head_sha, "artifact_root": artifact_root,
        "attempt": attempt, "stage": _logical_stage(step_meta),
        "logical_step_key": f"{root_id or 'local'}:{logical_step}",
    }


def cmd_resolve_context(args: argparse.Namespace) -> int:
    try:
        ctx = resolve_execution_context(
            bead_id=args.bead_id or os.environ.get("GC_BEAD_ID", "").strip(),
            repo_override=args.repo, base_sha_override=args.base_sha, head_sha_override=args.head_sha,
            artifact_root_override=args.artifact_root, scope=args.scope, fallback_repo=args.fallback_repo,
            require_clean=args.require_clean, require_committed=args.require_committed,
            allow_empty_range=args.allow_empty_range, attempt_override=args.attempt,
        )
    except ValueError as exc:
        emit_stderr_digest("resolve-context", [str(exc)])
        return EXIT_FAIL
    print(json.dumps(ctx, indent=2, sort_keys=True))
    return EXIT_OK


# ---------------------------------------------------------------------------
# Evidence store: verification validation and approval records
# ---------------------------------------------------------------------------

REVIEW_KINDS = ("design", "implementation", "docs-sweep", "simplify-sweep", "research", "bugfix", "report")
APPROVAL_VERDICTS = ("approved", "changes_required", "blocked")


def _validate_verify_evidence(verify_obj: Mapping[str, Any]) -> list[str]:
    """Pass/fail check for a run-gates evidence JSON."""
    errors: list[str] = []
    status = verify_obj.get("status")
    if status not in ("pass", "no-gates-configured"):
        errors.append(f"verification status {status!r} is not passing")
    cand = verify_obj.get("candidate_sha")
    if not isinstance(cand, str) or not _OID_RE.match(cand):
        errors.append(f"verification evidence has invalid candidate_sha {cand!r}")
    commands = verify_obj.get("commands")
    if not isinstance(commands, list):
        errors.append("verification evidence has no commands list")
        commands = []
    failed = [str(c.get("id")) for c in commands if not isinstance(c, dict) or c.get("exit_code") != 0]
    if failed:
        errors.append(f"verification evidence records failing commands: {', '.join(failed)}")
    if status == "pass" and not commands and not verify_obj.get("repro"):
        errors.append("verification status 'pass' records no executed command")
    return errors


def _verify_evidence_path(artifact_root: Path, mode: str, step_id: str, attempt: int) -> Path:
    return artifact_root / "evidence" / "checks" / f"verify-{mode}-{_safe_step_id(step_id)}-attempt-{attempt}.json"


def cmd_validate_verify_evidence(args: argparse.Namespace) -> int:
    """Check that one run-gates result passed for this step, attempt, and commit."""
    path = _verify_evidence_path(Path(args.artifact_root), args.mode, args.step_id, args.attempt)
    try:
        verify_obj = _read_json_object(path)
        errors = _validate_verify_evidence(verify_obj)
    except ValueError as exc:
        emit_stderr_digest("validate-verify-evidence", [str(exc)])
        return EXIT_FAIL
    if verify_obj.get("candidate_sha") != args.candidate_sha:
        errors.append(f"verification candidate_sha {verify_obj.get('candidate_sha')!r} != {args.candidate_sha!r}")
    if verify_obj.get("mode") != args.mode:
        errors.append(f"verification mode {verify_obj.get('mode')!r} != {args.mode!r}")
    if errors:
        emit_stderr_digest("validate-verify-evidence", errors)
        return EXIT_FAIL
    print(json.dumps({"ok": True, "path": str(path), "status": verify_obj["status"]}, sort_keys=True))
    return EXIT_OK


# Timeout, runner-setup and signal exit codes: the gate did not judge the tree.
_GATE_INFRA_CODES = frozenset({124, 125, 126, 127, 130, 137, 143})
# repro-red additionally refuses pass, usage/interrupt/collection errors and any signal.
_REPRO_RED_REFUSED = frozenset({0, 2, 3, 4, 5, 124, 125, 126, 127})
_REPRO_RED_TIMEOUT = 300
_STREAK_LIMIT = 3


class GateInfraError(OpsError):
    """A gate could not run; retried without consuming an attempt."""


def _run_gate_command(repo: Path, cmd: str, timeout: int | None = None) -> tuple[int, str, int]:
    started = time.monotonic()
    proc = subprocess.Popen(
        ["sh", "-c", cmd], cwd=repo, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        start_new_session=timeout is not None,
    )
    try:
        out, _ = proc.communicate(timeout=timeout)
        rc = proc.returncode if proc.returncode >= 0 else 128 - proc.returncode
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        out, _ = proc.communicate()
        rc = 124
    return rc, out.decode("utf-8", errors="replace"), int((time.monotonic() - started) * 1000)


def _update_streak(artifact_root: Path, key: str, digest: str | None) -> int:
    """Count consecutive identical failure digests for one command; digest None clears it."""
    path = artifact_root / "evidence" / "checks" / "streaks.json"
    if digest is None and not path.exists():
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        entries = dict(_read_json_object(path).get("entries") or {}) if path.exists() else {}
        previous = entries.pop(key, None)
        count = 0
        if digest is not None:
            count = previous["count"] + 1 if previous and previous.get("digest") == digest else 1
            entries[key] = {"digest": digest, "count": count, "updated_at": utc_now()}
        atomic_write_json(path, {"schema": "gc.evidence.streaks.v1", "entries": entries})
    return count


def _stamp_hard_failure(step_id: str, reason: str) -> None:
    if step_id != "cli":
        _gc_bd_run(
            "update", step_id, "--set-metadata", "gc.failure_class=hard",
            "--set-metadata", f"gc.failure_reason={reason[:500]}", check=False,
        )


def _validate_repro_file(repo: Path, rel: str) -> Path:
    if not rel or Path(rel).is_absolute() or ".." in Path(rel).parts:
        raise ValueError(f"repro_file must be a repo-relative path: {rel!r}")
    path = repo / rel
    if not path.is_file() or not path.resolve().is_relative_to(repo):
        raise ValueError(f"repro_file does not exist inside {repo}: {rel}")
    return path


def cmd_run_gates(args: argparse.Namespace) -> int:
    try:
        return _run_gates(args)
    except GateInfraError as exc:
        emit_stderr_digest("verify-project", [f"[infra] {exc}"])
        return EXIT_TEMPFAIL
    except ValueError as exc:
        emit_stderr_digest("verify-project", [str(exc)])
        return EXIT_FAIL


def _run_gates(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        raise GateInfraError(f"repository directory not found: {repo}")
    if not args.artifact_root:
        raise ValueError("run-gates requires an artifact root for the verification evidence")
    artifact_root = Path(args.artifact_root).resolve()
    mode, step_id, attempt = args.mode, args.step_id, args.attempt
    record_path = _verify_evidence_path(artifact_root, mode, step_id, attempt)
    record_path.unlink(missing_ok=True)

    live_head = git_run(repo, "rev-parse", "--verify", "HEAD^{commit}").stdout.strip()
    if not _OID_RE.match(args.candidate_sha) or args.candidate_sha != live_head:
        raise ValueError(f"--candidate-sha {args.candidate_sha!r} is not the checked-out commit {live_head!r}")
    base_sha = _resolve_commit_oid(repo, args.base_sha, "base_sha")

    components = parse_csv_arg(args.components)
    full = discover_gates_for_repo(repo)
    selected = discover_gates_for_repo(repo, components) if components else full
    if selected["uncovered"]:
        print(f"verify-project: UNCOVERED categories: {','.join(sorted(selected['uncovered']))}")

    record: dict[str, Any] = {
        "schema": "gc.evidence.verify.v1",
        "workflow_id": args.workflow_id,
        "step_id": step_id,
        "attempt": attempt,
        "mode": mode,
        "repo": str(repo),
        "base_sha": base_sha,
        "candidate_sha": live_head,
        "anchor_id": args.anchor_id,
        "components": components,
        "uncovered_categories": selected["uncovered"],
        "commands": [],
        "repro": None,
    }

    def finish(status: str) -> None:
        atomic_write_json(record_path, {**record, "status": status, "recorded_at": utc_now()})

    def streak_key(category: str, index: int) -> str:
        return f"{args.workflow_id}|{args.logical_step_key or step_id}|{category}|{category}:{index}"

    def judge(category: str, index: int, rc: int, output: str) -> None:
        if rc in _GATE_INFRA_CODES:
            finish("infra-error")
            raise GateInfraError(f"verify-{category} failed with tool/timeout/interrupt infra error (exit {rc}): {output[:400]}")
        if rc == 0:
            _update_streak(artifact_root, streak_key(category, index), None)
            return
        finish("fail")
        digest = sha256_text(output)
        count = _update_streak(artifact_root, streak_key(category, index), digest)
        if count >= _STREAK_LIMIT:
            reason = f"identical verification failure repeated {count}x consecutively for verify-{category} (digest={digest[:12]}): {output[:400]}"
            _stamp_hard_failure(step_id, reason)
            raise ValueError(f"[hard] {reason}")
        emit_stderr_digest(
            "verify-project", [f"verify-{category} failed (exit {rc})", output],
            artifact_root=artifact_root, overflow_name=f"verify-{category}-{_safe_step_id(step_id)}-iter{attempt}.log",
        )
        raise SystemExit(EXIT_FAIL)

    if mode in ("repro-red", "fix-green"):
        if args.workflow_id == "local":
            raise ValueError(f"{mode} needs a workflow root carrying gc.bugfix.* evidence")
        _, root_meta = _fetch_bead_meta_with_retry(args.workflow_id)
        repro_cmd = _meta_str(root_meta, "gc.bugfix.repro_cmd")
        repro_file = _meta_str(root_meta, "gc.bugfix.repro_file")
        red_sha = _meta_str(root_meta, "gc.bugfix.repro_sha256")
        red_verified = _meta_str(root_meta, "gc.bugfix.repro_red_verified")
        if not repro_cmd:
            raise ValueError("missing gc.bugfix.repro_cmd on workflow root")
        file_sha = sha256_file(_validate_repro_file(repo, repro_file))
        if mode == "fix-green":
            if red_verified != "true" or not red_sha:
                raise ValueError("fix-green requires verified Red phase (gc.bugfix.repro_red_verified=true and repro_sha256)")
            if file_sha != red_sha:
                reason = f"repro file {repro_file} was modified ({file_sha} != {red_sha})"
                _stamp_hard_failure(step_id, reason)
                raise ValueError(f"[hard] {reason}")
        record["repro"] = {"file": repro_file, "sha256": file_sha}
        rc, output, _ = _run_gate_command(repo, repro_cmd, _REPRO_RED_TIMEOUT if mode == "repro-red" else None)
        if mode == "repro-red":
            if rc == 0:
                raise ValueError("repro-red expected reproducer to FAIL, but it passed (exit 0)")
            if rc in _REPRO_RED_REFUSED or rc >= 128:
                raise ValueError(f"repro-red command failed with infra/runner-setup/signal error (exit {rc}): {output[:300]}")
            _gc_bd_run(
                "update", args.workflow_id,
                "--set-metadata", f"gc.bugfix.repro_sha256={file_sha}",
                "--set-metadata", "gc.bugfix.repro_red_verified=true",
            )
            finish("pass")
            print(f"verify-project (repro-red): confirmed reproducer fails (exit {rc}, sha256={file_sha[:12]})")
            return EXIT_OK
        judge("repro", 0, rc, output)
        print("verify-project (fix-green): reproducer passed")

    for category in GATE_CATEGORIES:
        for index, cmd in enumerate(selected["gates"][category]["commands"]):
            print(f"verify-project [{mode}/{category}]: running {cmd}", flush=True)
            rc, output, duration_ms = _run_gate_command(repo, cmd)
            record["commands"].append(
                {"category": category, "id": f"{category}:{index}", "cmd": cmd, "exit_code": rc, "duration_ms": duration_ms}
            )
            judge(category, index, rc, output)

    if git_run(repo, "rev-parse", "--verify", "HEAD^{commit}").stdout.strip() != live_head:
        raise ValueError(f"HEAD moved while running verification gates (expected {live_head})")

    status = "pass" if record["commands"] or mode == "fix-green" else "no-gates-configured"
    if status == "no-gates-configured" and any(_gate_commands(full).values()):
        raise ValueError(f"components {','.join(components)} select no gates although the repository configures some")
    finish(status)
    uncovered = ",".join(sorted(selected["uncovered"])) or "none"
    print(f"verify-project ({mode}): {'passed' if status == 'pass' else status} ({len(record['commands'])} gate command(s) executed; uncovered={uncovered})")
    return EXIT_OK


def cmd_complete_anchor(args: argparse.Namespace) -> int:
    try:
        return _complete_anchor(args)
    except ValueError as exc:
        emit_stderr_digest("complete-anchor", [str(exc)])
        return EXIT_FAIL


def _fetch_anchor(anchor_id: str) -> dict[str, Any]:
    proc = _gc_bd_run("show", anchor_id, "--json", check=False)
    if proc.returncode != 0:
        if "not found" in proc.stderr.lower():
            raise ValueError(f"anchor {anchor_id} does not exist")
        raise OpsError(f"gc bd show {anchor_id} failed (exit {proc.returncode}): {proc.stderr.strip()}")
    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise OpsError(f"invalid JSON from gc bd show {anchor_id}") from exc
    if isinstance(parsed, list):
        parsed = parsed[0] if parsed else None
    if not isinstance(parsed, dict) or parsed.get("id") != anchor_id:
        raise ValueError(f"anchor {anchor_id} does not exist")
    return parsed


def _complete_anchor(args: argparse.Namespace) -> int:
    anchor_id = args.anchor_id
    if anchor_id in (args.root_id, args.step_id):
        raise ValueError(f"source anchor {anchor_id} is not a distinct bead")
    anchor = _fetch_anchor(anchor_id)
    status = str(anchor.get("status") or "")
    meta = anchor.get("metadata") or {}
    held = [label for label in anchor.get("labels") or [] if str(label).startswith("hold:")]
    if status == "failed" or held:
        raise ValueError(f"anchor {anchor_id} cannot be completed (status={status}, holds={','.join(held) or 'none'})")
    if status not in ("open", "closed"):
        raise ValueError(f"anchor {anchor_id} is {status!r}, expected open")

    evidence = ""
    if args.mode == "build":
        if not args.evidence:
            raise ValueError("complete-anchor --mode build requires --evidence")
        record = _read_json_object(Path(args.evidence))
        errors = _validate_verify_evidence(record)
        if record.get("candidate_sha") != args.candidate_sha:
            errors.append(f"evidence candidate_sha {record.get('candidate_sha')!r} != {args.candidate_sha!r}")
        if errors:
            raise ValueError(f"anchor {anchor_id} evidence rejected: {'; '.join(errors)}")
        evidence = str(Path(args.evidence).resolve())
    elif args.mode == "simplify-sweep":
        disp = _meta_str(meta, "disposition")
        if disp not in _SIMPLIFY_SWEEP_DISPOSITIONS:
            raise ValueError(f"anchor {anchor_id} requires disposition in {sorted(_SIMPLIFY_SWEEP_DISPOSITIONS)}, got {disp!r}")
        wt_raw = _first_meta(meta, ("gc.work_dir", "work_dir"))
        base_raw = _meta_str(meta, "base_sha")
        head, dirty = _checkout_state(wt_raw, f"anchor {anchor_id}")
        if dirty:
            raise ValueError(f"anchor {anchor_id} worktree {wt_raw} is dirty")
        wt = Path(wt_raw)
        cand = _resolve_commit_oid(wt, args.candidate_sha, "candidate_sha")
        base = _resolve_commit_oid(wt, base_raw, "base_sha")
        if head != cand:
            raise ValueError(f"anchor {anchor_id} live HEAD {head} != candidate_sha {cand}")
        if disp in ("unnecessary", "deferred"):
            if cand != base:
                raise ValueError(f"anchor {anchor_id} disposition={disp} must keep HEAD == base_sha ({cand} != {base})")
        else:
            owned = [f.strip() for f in _meta_str(meta, "owned_files").split(",") if f.strip()]
            range_errors = _validate_commit_range(wt, base, cand, owned=owned, label=f"anchor {anchor_id}")
            if range_errors:
                raise ValueError("; ".join(range_errors))
    elif args.evidence:
        evidence = str(Path(args.evidence).resolve())

    if status == "closed":
        if _meta_str(meta, "gc.outcome") == "pass":
            print(f"complete-anchor: {anchor_id} already completed")
            return EXIT_OK
        _gc_bd_run("update", anchor_id, "--set-metadata", "gc.outcome=pass")
        print(f"complete-anchor: {anchor_id} stamped pass")
        return EXIT_OK

    if evidence:
        _gc_bd_run("update", anchor_id, "--if-status=open", "--set-metadata", f"gc.anchor.completion_evidence={evidence}")
    _gc_bd_run("close", anchor_id, "--reason", f"Verified anchor {anchor_id} at {args.candidate_sha}")
    _gc_bd_run("update", anchor_id, "--set-metadata", "gc.outcome=pass")
    print(f"complete-anchor: closed {anchor_id} at {args.candidate_sha}")
    return EXIT_OK


def _write_approval(artifact_root: Path, record: dict[str, Any]) -> Path:
    """Write attempt-N/approval.json and latest-approval.json."""
    kind, attempt = record["kind"], record["attempt"]
    rel = Path("evidence") / "review" / kind / f"attempt-{attempt}" / "approval.json"
    full = {
        "schema": "gc.evidence.approval.v1",
        "base_sha": "", "candidate_sha": "", "plan_digest": "", "approved_blob_sha256": "",
        "required_reviews": [], "completed_reviews": [], "open_blocking": 0,
        "approved_sha": "", "verified_sha": "", "owner_step_id": "",
        **record,
        "approval_path": rel.as_posix(),
        "recorded_at": utc_now(),
    }
    atomic_write_json(artifact_root / rel, full)
    atomic_write_json(artifact_root / "evidence" / "review" / kind / "latest-approval.json", full)
    return artifact_root / rel


def _load_latest_approval(artifact_root: Path, kind: str) -> dict[str, Any]:
    record = _read_json_object(artifact_root / "evidence" / "review" / kind / "latest-approval.json")
    if record.get("verdict") not in APPROVAL_VERDICTS:
        raise ValueError(f"approval verdict {record.get('verdict')!r} is not one of {APPROVAL_VERDICTS}")
    return record


# The formula step that owns each kind's verdict (research depth picks its own).
_OWNER_STEPS = {
    "design": "apply-plan-findings",
    "implementation": "apply-review-findings",
    "report": "synthesize-code-review",
    "docs-sweep": "synthesize-review",
    "simplify-sweep": "synthesize-review",
    "bugfix": "review-and-receipt",
}
_RESEARCH_OWNER_STEPS = {"deep": "revise-dossier", "light": "light-verify"}
_APPROVING_WORDS = ("approve", "approved", "pass", "done")


def _list_root_beads(root_id: str) -> list[dict[str, Any]]:
    """Every bead of one workflow, over all four statuses (gc ready, never gc bd list)."""
    beads: dict[str, dict[str, Any]] = {}
    for status in ("open", "in_progress", "blocked", "closed"):
        cmd = [_gc_bin(), "ready", "--metadata-field", f"gc.root_bead_id={root_id}", "--status", status,
               "--limit", "0", "--json"]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False)
            rows = json.loads(proc.stdout) if proc.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
            raise OpsError(f"gc ready --status {status} failed for root {root_id}: {exc}") from exc
        if not isinstance(rows, list):
            raise OpsError(f"gc ready --status {status} failed for root {root_id}: {proc.stderr.strip()}")
        for row in rows:
            if isinstance(row, dict) and row.get("id"):
                beads[str(row["id"])] = row
    return list(beads.values())


def _bead_meta(bead: Mapping[str, Any], key: str) -> str:
    return _meta_str(bead.get("metadata") or {}, key)


def _owner_bead(
    check_meta: Mapping[str, Any], beads: Sequence[dict[str, Any]], leaf: str, attempt: int
) -> dict[str, Any]:
    """The closed bead holding this attempt's verdict, bound by exact gc.step_ref.

    check_meta belongs to the step whose check is running: either the enclosing review loop, or (light
    research, bugfix) the owner step itself. A step with its own check keeps its verdict on its latest
    `.iteration.M` bead, because the ralph control bead never receives the attempt's metadata.
    """
    own_ref, own_step = _meta_str(check_meta, "gc.step_ref"), _meta_str(check_meta, "gc.step_id")
    if not own_ref or not own_step:
        raise ValueError("the check step has no gc.step_ref / gc.step_id to bind the owner step to")
    # gc v1.5.1 prefixes the formula name onto a control's ref but not onto first-iteration bodies,
    # and on attempt >= 2 passes the iteration subject bead whose ref already ends in .iteration.<N>.
    iter_suffix = f".iteration.{attempt}"
    step_id_clean = own_step[: -len(iter_suffix)] if own_step.endswith(iter_suffix) else own_step
    bases = list(dict.fromkeys((own_ref, own_step)))
    own_leaf = step_id_clean.rsplit(".", 1)[-1]
    owner: dict[str, Any] | None = None
    if own_leaf == leaf:
        refs = list(dict.fromkeys(
            base[: -len(iter_suffix)] if base.endswith(iter_suffix) else base for base in bases
        ))
    else:
        namespace = step_id_clean[: len(step_id_clean) - len(own_leaf)]
        wanted = list(dict.fromkeys(
            f"{base if base.endswith(iter_suffix) else f'{base}{iter_suffix}'}.{namespace}{leaf}"
            for base in bases
        ))
        owners = [
            b for b in beads
            if _bead_meta(b, "gc.step_ref") in wanted and _bead_meta(b, "gc.attempt") == str(attempt)
        ]
        if len(owners) != 1:
            raise ValueError(f"expected one {leaf!r} owner step at attempt {attempt} ({' or '.join(wanted)}), found {len(owners)}")
        owner = owners[0]
        if owner.get("status") != "closed":
            raise ValueError(f"owner step {owner['id']} ({leaf}) is not closed")
        refs = [_bead_meta(owner, "gc.step_ref")]
    iterations: list[tuple[int, dict[str, Any]]] = []
    for ref in refs:
        pattern = re.escape(ref) + r"\.iteration\.(\d+)"
        iterations.extend(
            (int(m.group(1)), b) for b in beads if (m := re.fullmatch(pattern, _bead_meta(b, "gc.step_ref")))
        )
    verdict_bead = max(iterations, key=lambda pair: pair[0])[1] if iterations else owner
    if verdict_bead is None:
        raise ValueError(f"no {leaf!r} attempt bead for the running check")
    if verdict_bead.get("status") != "closed":
        raise ValueError(f"owner attempt {verdict_bead['id']} ({leaf}) is not closed")
    return verdict_bead


def _checkout_state(path_str: str, label: str) -> tuple[str, bool]:
    """(HEAD, dirty) of the worktree a review is bound to; a missing one fails closed."""
    if not path_str:
        raise ValueError(f"{label} worktree is not recorded")
    path = Path(path_str)
    if not path.is_dir():
        raise ValueError(f"{label} worktree does not exist: {path}")
    head = git_run(path, "rev-parse", "--verify", "HEAD^{commit}")
    if head.returncode != 0:
        raise ValueError(f"cannot resolve live HEAD in {label} worktree: {path}")
    status = git_run(path, "status", "--porcelain")
    if status.returncode != 0:
        raise OpsError(f"git status failed in {path}: {status.stderr.strip()}")
    return head.stdout.strip(), bool(status.stdout.strip())


def _load_check_module(name: str) -> Any:
    """Import a validator from checks/ without leaving bytecode in the installed scripts."""
    checks_dir = str(Path(__file__).resolve().parent / "checks")
    if checks_dir not in sys.path:
        sys.path.insert(0, checks_dir)
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        return importlib.import_module(name)
    finally:
        sys.dont_write_bytecode = previous


def _review_round(artifact_root: Path, kind: str, attempt: int) -> tuple[dict[str, Any], dict[str, Any]]:
    attempt_dir = _review_attempt_dir(artifact_root, kind, attempt)
    return _read_json_object(attempt_dir / "lanes-manifest.json"), _read_json_object(attempt_dir / "ledger.json")


def _ledger_record(manifest: Mapping[str, Any], ledger: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    required = list(manifest.get("required_lanes") or [])
    completed = list(ledger.get("completed_lanes") or [])
    open_blocking = ledger.get("open_blocking")
    reasons: list[str] = []
    missing = sorted(set(required) - set(completed))
    if not required or missing:
        reasons.append(f"required review lanes did not complete: {', '.join(missing) or '<none required>'}")
    if ledger.get("coverage_errors"):
        reasons.append(f"ledger has coverage errors: {'; '.join(map(str, ledger['coverage_errors']))}")
    if type(open_blocking) is not int or open_blocking != 0:
        reasons.append(f"ledger has open_blocking={open_blocking!r}")
    if ledger.get("verdict") != "approved":
        reasons.append(f"ledger verdict is {ledger.get('verdict')!r}")
    return {
        "required_reviews": required,
        "completed_reviews": completed,
        "open_blocking": open_blocking if type(open_blocking) is int else 0,
        "candidate_sha": str(ledger.get("candidate_sha") or ""),
    }, reasons


def _verify_reasons(artifact_root: Path, mode: str, sha: str) -> list[str]:
    path = _latest_verify_evidence(str(artifact_root), mode, sha)
    if not path:
        return [f"no {mode} verification evidence for {sha or '<unset>'}"]
    return _validate_verify_evidence(_read_json_object(Path(path)))


def _owner_reasons(owner: Mapping[str, Any], verdict_key: str, accepted: Sequence[str]) -> list[str]:
    reasons: list[str] = []
    if _bead_meta(owner, "gc.outcome") != "pass":
        reasons.append(f"owner step {owner['id']} has gc.outcome={_bead_meta(owner, 'gc.outcome') or '<unset>'}")
    if verdict_key:
        value = _bead_meta(owner, verdict_key)
        if value.lower() not in accepted:
            reasons.append(f"owner step {owner['id']} recorded {verdict_key}={value or '<missing>'}")
    return reasons


@dataclass
class _Review:
    root_id: str
    kind: str
    attempt: int
    artifact_root: Path
    root_meta: Mapping[str, Any]
    owner: Mapping[str, Any]

    def root(self, *keys: str) -> str:
        return _first_meta(self.root_meta, keys)


def _reduce_design(review: _Review) -> tuple[dict[str, Any], list[str]]:
    reasons = _owner_reasons(review.owner, "design_review.verdict", _APPROVING_WORDS)
    if review.root("gc.build.plan_review_status").lower() != "approved":
        reasons.append(f"gc.build.plan_review_status is {review.root('gc.build.plan_review_status') or '<missing>'!r}, expected 'approved'")
    plan_file, raw = _resolve_approved_plan_path(review.artifact_root / "plan.md", review.root_meta)
    if plan_file is None:
        raise ValueError(f"plan file recorded in gc.build.plan_path not found: {raw or '<unset>'}")
    record, ledger_reasons = _ledger_record(*_review_round(review.artifact_root, "design", review.attempt))
    record.update(base_sha=review.root("gc.build.base_sha"), plan_digest=sha256_file(plan_file))
    return record, reasons + ledger_reasons


def _reduce_implementation(review: _Review) -> tuple[dict[str, Any], list[str]]:
    reasons = _owner_reasons(review.owner, "code_review.verdict", _APPROVING_WORDS)
    integration = review.root("gc.build.integration_sha")
    reviewed = review.root("gc.build.code_review_sha")
    if not integration or reviewed != integration:
        reasons.append(f"reviewed SHA {reviewed or '<missing>'} does not match integration_sha {integration or '<missing>'}")
    if review.root("gc.build.integration_verified") != "true":
        reasons.append("gc.build.integration_verified is not 'true'")
    head, dirty = _checkout_state(
        review.root("gc.build.integration_worktree", "gc.build.integration_work_dir", "gc.work_dir"), "integration"
    )
    if head != integration:
        reasons.append(f"live HEAD {head} does not match integration_sha {integration or '<missing>'}")
    if dirty:
        reasons.append("integration worktree is dirty")
    record, ledger_reasons = _ledger_record(*_review_round(review.artifact_root, "implementation", review.attempt))
    if record["candidate_sha"] != reviewed:
        ledger_reasons.append(f"ledger reviewed {record['candidate_sha']}, not gc.build.code_review_sha")
    verify_reasons = _verify_reasons(review.artifact_root, "integration", integration)
    record.update(base_sha=review.root("gc.build.base_sha"))
    if not verify_reasons:
        record["verified_sha"] = integration
    return record, reasons + ledger_reasons + verify_reasons


def _reduce_report(review: _Review) -> tuple[dict[str, Any], str]:
    """Report mode records the report's own verdict; only an inconsistent report is rejected."""
    errors = _owner_reasons(review.owner, "", ())
    integration = review.root("gc.build.integration_sha")
    if not integration or review.root("gc.build.code_review_sha") != integration:
        errors.append("report mode SHA mismatch: gc.build.code_review_sha != gc.build.integration_sha")
    if errors:
        raise ValueError("; ".join(errors))
    manifest, ledger = _review_round(review.artifact_root, "report", review.attempt)
    record, ledger_reasons = _ledger_record(manifest, ledger)
    raw = review.root("gc.build.code_review_report_path", "gc.build.review_report_path") or _bead_meta(
        review.owner, "code_review.review_report_path"
    )
    path = Path(raw) if raw else Path()
    if raw and not path.is_absolute():
        path = Path(review.root("gc.work_dir") or ".") / path
    if not raw or not path.is_file():
        raise ValueError(f"report mode requires an existing review report file (got: {raw or '<unset>'})")
    try:
        text = path.read_text(encoding="utf-8")
        report = json.loads(text) if path.suffix == ".json" else parse_frontmatter_strict(text)[0]
    except (OSError, ValueError) as exc:
        raise ValueError(f"unreadable review report {path}: {exc}") from exc
    if not isinstance(report, dict) or report.get("status") not in APPROVAL_VERDICTS:
        raise ValueError(f"invalid review report status in {path}: {report.get('status') if isinstance(report, dict) else '<not a mapping>'!r}")
    verdict = str(report["status"])
    if report.get("reviewed_sha") != integration:
        raise ValueError(f"review report reviewed_sha {report.get('reviewed_sha')!r} != {integration}")
    if verdict == "approved" and ledger_reasons:
        raise ValueError(f"review report says approved but {'; '.join(ledger_reasons)}")
    record.update(base_sha=review.root("gc.build.base_sha"))
    return record, verdict


def _reduce_docs_sweep(review: _Review) -> tuple[dict[str, Any], list[str]]:
    head, dirty = _checkout_state(review.root("gc.docs_sweep.worktree"), "docs-sweep")
    reasons = _owner_reasons(review.owner, "gc.docs_sweep.review_verdict", ("pass",))
    if dirty:
        reasons.append("docs-sweep worktree is dirty")
    validator = _load_check_module("validate_docs_sweep")
    stages = (
        ("fact-check", "gc.docs_sweep.fact_check_path"),
        ("loss-and-style-check", "gc.docs_sweep.loss_style_path"),
        ("synthesize-review", "gc.docs_sweep.review_synthesis_path"),
    )
    completed: list[str] = []
    open_blocking = 0
    for stage, key in stages:
        raw = review.root(key)
        if not raw:
            reasons.append(f"{key} is not recorded")
            continue
        path = Path(raw) if Path(raw).is_absolute() else Path(review.root("gc.work_dir") or ".") / raw
        errors = validator.validate_review(
            path, stage, None, workflow_id=review.root_id, attempt=review.attempt, reviewed_sha=head
        )
        if errors:
            reasons.extend(f"{stage}: {err}" for err in errors)
            continue
        completed.append(stage)
        if stage == "synthesize-review":
            fm = validator.parse_frontmatter(path)[0]
            open_blocking = fm["blocking_count"]
            if fm["verdict"] != "pass":
                reasons.append(f"synthesis verdict is {fm['verdict']!r}")
    return {
        "base_sha": review.root("gc.docs_sweep.base_sha"),
        "candidate_sha": head,
        "required_reviews": [s for s, _ in stages],
        "completed_reviews": completed,
        "open_blocking": open_blocking,
    }, reasons


def _reduce_simplify_sweep(review: _Review) -> tuple[dict[str, Any], list[str]]:
    reasons = _owner_reasons(review.owner, "gc.simplify_sweep.review_verdict", ("pass",))
    base_sha = review.root("gc.simplify_sweep.base_sha")
    if review.root("gc.simplify_sweep.no_changes") == "true":
        return {
            "base_sha": base_sha,
            "candidate_sha": base_sha,
            "required_reviews": [],
            "completed_reviews": [],
            "open_blocking": 0,
        }, reasons
    head, dirty = _checkout_state(review.root("gc.simplify_sweep.worktree"), "simplify-sweep")
    final_sha = review.root("gc.simplify_sweep.final_sha")
    reviewed_sha = review.root("gc.simplify_sweep.reviewed_sha")
    if dirty:
        reasons.append("simplify-sweep worktree is dirty")
    if not final_sha or head != final_sha:
        reasons.append(f"live HEAD {head} does not match gc.simplify_sweep.final_sha {final_sha or '<missing>'}")
    if not reviewed_sha or reviewed_sha != final_sha:
        reasons.append(f"reviewed SHA {reviewed_sha or '<missing>'} does not match final_sha {final_sha or '<missing>'}")
    record, ledger_reasons = _ledger_record(*_review_round(review.artifact_root, "simplify-sweep", review.attempt))
    if record["candidate_sha"] != reviewed_sha:
        ledger_reasons.append(f"ledger reviewed {record['candidate_sha']}, not gc.simplify_sweep.reviewed_sha")
    record.update(base_sha=base_sha, candidate_sha=head)
    return record, reasons + ledger_reasons


def _reduce_research(review: _Review) -> tuple[dict[str, Any], list[str]]:
    depth = review.root("gc.research.depth")
    dossier = review.artifact_root / "dossier.md"
    if not dossier.is_file():
        raise ValueError(f"dossier does not exist: {dossier}")
    digest = sha256_file(dossier)
    validator = _load_check_module("validate_research")
    reasons = _owner_reasons(review.owner, "research_review.verdict" if depth == "deep" else "", ("approved",))
    reasons.extend(f"dossier: {err}" for err in validator.validate_dossier(dossier, depth, review.root("gc.research.slug"), review.root("gc.research.output_mode") or "report"))
    if review.root("gc.research.approved_dossier_sha256") != digest:
        reasons.append("dossier digest mismatch with gc.research.approved_dossier_sha256")
    lanes = [("fact-check", "review-fact-check.md"), ("adversarial-critique", "review-adversarial.md")] if depth == "deep" else [("light-verify", "review-light.md")]
    completed: list[str] = []
    for stage, name in lanes:
        errors = validator.validate_review(review.artifact_root / name, stage, True, str(dossier), review.root_id, review.attempt)
        reasons.extend(f"{stage}: {err}" for err in errors)
        if not errors:
            completed.append(stage)
    if depth == "deep":
        gap_fill = review.artifact_root / "gap-fill.md"
        errors = validator.validate_gap_fill(gap_fill, str(dossier), review.root_id, review.attempt)
        reasons.extend(f"gap-fill: {err}" for err in errors)
        if not errors and validator.parse_frontmatter(gap_fill)[0].get("status") != "skipped":
            reasons.append("gap-fill ran in this attempt: the revised dossier needs an independent review")
    return {
        "base_sha": review.root("gc.research.base_sha"),
        "approved_blob_sha256": digest,
        "required_reviews": [s for s, _ in lanes],
        "completed_reviews": completed,
    }, reasons


def _reduce_bugfix(review: _Review) -> tuple[dict[str, Any], list[str]]:
    reasons = _owner_reasons(review.owner, "", ())
    claimed = review.root("gc.bugfix.head_sha")
    head, dirty = _checkout_state(review.root("gc.work_dir"), "bugfix")
    if head != claimed:
        reasons.append(f"live HEAD {head} does not match gc.bugfix.head_sha {claimed or '<missing>'}")
    if dirty:
        reasons.append("bugfix worktree is dirty")
    verify_reasons = _verify_reasons(review.artifact_root, "fix-green", head)
    record = {"base_sha": review.root("gc.bugfix.base_sha"), "candidate_sha": head}
    if not verify_reasons:
        record["verified_sha"] = head
    return record, reasons + verify_reasons


def _evaluate_approval(args: argparse.Namespace) -> int:
    _, check_meta = _fetch_bead_meta_with_retry(args.step_id)
    if (_meta_str(check_meta, "gc.root_bead_id") or args.step_id) != args.root_id:
        raise ValueError(f"step {args.step_id} does not belong to workflow {args.root_id}")
    _, root_meta = _fetch_bead_meta_with_retry(args.root_id)
    artifact_root = Path(args.artifact_root)
    if args.kind == "research":
        depth = _meta_str(root_meta, "gc.research.depth")
        if depth not in _RESEARCH_OWNER_STEPS:
            raise ValueError(f"gc.research.depth must be light|deep, got {depth!r}")
        leaf = _RESEARCH_OWNER_STEPS[depth]
    else:
        depth, leaf = "", _OWNER_STEPS[args.kind]
    owner = _owner_bead(check_meta, _list_root_beads(args.root_id), leaf, args.attempt)
    review = _Review(args.root_id, args.kind, args.attempt, artifact_root, root_meta, owner)
    if args.kind == "report":
        record, verdict = _reduce_report(review)
        reasons: list[str] = []
    else:
        reducer = {
            "design": _reduce_design,
            "implementation": _reduce_implementation,
            "docs-sweep": _reduce_docs_sweep,
            "simplify-sweep": _reduce_simplify_sweep,
            "research": _reduce_research,
            "bugfix": _reduce_bugfix,
        }[args.kind]
        record, reasons = reducer(review)
        verdict = "approved"
        if reasons:
            owner_values = {str(v).lower() for k, v in (owner.get("metadata") or {}).items() if k.endswith(("verdict",))}
            exhausted = any("verdict is 'blocked'" in r for r in reasons)
            verdict = "blocked" if "blocked" in owner_values or exhausted else "changes_required"
    if verdict == "approved":
        record.setdefault("approved_sha", record.get("candidate_sha", ""))
    path = _write_approval(artifact_root, {
        **record,
        "workflow_id": args.root_id,
        "kind": args.kind,
        # Light research is single-pass, so its one record always sits at attempt 1.
        "attempt": 1 if depth == "light" else args.attempt,
        "verdict": verdict,
        "owner_step_id": str(owner["id"]),
    })
    if reasons:
        emit_stderr_digest("evaluate-approval", [f"not approved ({verdict}):", *reasons])
    print(json.dumps({"ok": not reasons, "verdict": verdict, "path": str(path)}, sort_keys=True))
    return EXIT_FAIL if reasons else EXIT_OK


def cmd_evaluate_approval(args: argparse.Namespace) -> int:
    try:
        return _evaluate_approval(args)
    except ValueError as exc:
        emit_stderr_digest("evaluate-approval", [str(exc)])
        return EXIT_FAIL


# ---------------------------------------------------------------------------
# publish: land an approved commit (branch | ff_local | push) and record it on the workflow root
# ---------------------------------------------------------------------------

PUBLISH_KINDS = ("build", "docs-sweep", "simplify-sweep", "research", "bugfix")
PUBLISH_MODES = ("branch", "ff_local", "push")
_HEX_REV_RE = re.compile(r"^[0-9a-f]{7,40}$")


class PublishError(Exception):
    def __init__(self, message: str, code: int = EXIT_FAIL, *, remote: bool = False):
        super().__init__(message)
        self.code, self.remote = code, remote


@dataclass
class _Publication:
    kind: str
    root_id: str
    meta: Mapping[str, Any]
    mode: str = ""

    def need(self, *keys: str) -> str:
        value = _first_meta(self.meta, keys)
        if not value:
            raise PublishError(f"missing required root metadata {keys[0]}")
        return value

    def launcher(self) -> Path:
        keys = ("gc.work_dir", "work_dir")
        root = Path(self.need(*(("gc.build.launcher_root", *keys) if self.kind == "build" else keys)))
        if not is_git_repo(root):
            raise PublishError(f"launcher root is not a git checkout: {root}")
        return root

    def artifact_root(self, launcher: Path) -> Path:
        ns = self.kind.replace("-", "_")
        root = launcher / self.need(f"gc.{ns}.artifact_root")  # an absolute value replaces launcher
        if root.exists() and not root.is_dir():
            raise PublishError(f"artifact directory is not a directory: {root}")
        return root


def _commit(repo: Path, rev: str, label: str) -> str:
    """Full OID of a recorded SHA; symbolic names such as HEAD are refused."""
    if not _HEX_REV_RE.match(rev):
        raise PublishError(f"{label} must be a commit SHA (got {rev or '<missing>'!r})")
    return _resolve_commit_oid(repo, rev, label)


def _ref_oid(repo: Path, ref: str) -> str:
    return git_run(repo, "rev-parse", "--verify", "--quiet", ref).stdout.strip()


def _git_must(repo: Path, *args: str) -> str:
    proc = git_run(repo, *args)
    if proc.returncode != 0:
        raise PublishError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout.strip()


def _require_clean(repo: Path, label: str, *, untracked: str = "all") -> None:
    status = _git_must(repo, "status", "--porcelain", f"--untracked-files={untracked}")
    if status:
        raise PublishError(f"{label} {repo} is dirty: {'; '.join(status.splitlines())}")


def _require_diff_guard(repo: Path, base: str, sha: str) -> None:
    _, findings = _check_requirements_approval(repo, f"{base}..{sha}")
    if findings:
        raise PublishError(f"diff-guard failed for {base}..{sha}: {'; '.join(f['message'] for f in findings)}")


def _approval(pub: _Publication, launcher: Path, kind: str) -> dict[str, Any]:
    record = _load_latest_approval(pub.artifact_root(launcher), kind)
    # A report records its own verdict; report mode only ever keeps a branch.
    if kind != "report" and record["verdict"] != "approved":
        raise PublishError(f"latest {kind} approval verdict is {record['verdict']!r}, not 'approved'")
    return record


def _ff_local(launcher: Path, target: str, sha: str) -> None:
    if _ref_oid(launcher, f"refs/heads/{target}") == sha:
        return  # already landed by an earlier attempt
    # Untracked files (run artifacts the repo may not ignore) are left alone; Git refuses to overwrite one.
    _require_clean(launcher, "launcher checkout", untracked="no")
    current = git_run(launcher, "symbolic-ref", "-q", "--short", "HEAD").stdout.strip()
    if current != target:
        raise PublishError(f"launcher is on '{current or 'detached'}', expected frozen base_branch '{target}'")
    if git_run(launcher, "merge-base", "--is-ancestor", "HEAD", sha).returncode != 0:
        raise PublishError(f"launcher branch '{target}' diverged from {sha}; refusing non-fast-forward merge")
    merge = git_run(launcher, "merge", "--ff-only", sha)
    if merge.returncode != 0:
        raise PublishError(f"git refused to fast-forward '{target}' in {launcher}: {merge.stderr.strip()}")
    if _ref_oid(launcher, "HEAD") != sha:
        raise PublishError(f"post-merge HEAD does not match {sha}")


def _remote_oid(repo: Path, ref: str) -> str:
    if git_run(repo, "remote", "get-url", "origin").returncode != 0:
        raise PublishError("push failed: origin remote is unavailable", remote=True)
    proc = git_run(repo, "ls-remote", "origin", ref)
    if proc.returncode != 0:
        raise PublishError(f"git ls-remote origin failed: {proc.stderr.strip()}", EXIT_TEMPFAIL, remote=True)
    return next((oid for oid, _, name in (row.partition("\t") for row in proc.stdout.splitlines()) if name == ref), "")


def _push(repo: Path, sha: str, branch: str, *, expected_old: str | None = None) -> None:
    """Never forced. Only an exact ls-remote match proves success."""
    ref = f"refs/heads/{branch}"
    current = _remote_oid(repo, ref)
    if current == sha:
        return
    if expected_old is not None and current != expected_old:
        raise PublishError(f"origin/{branch} diverged (at {current or '<missing>'}, expected {expected_old})", remote=True)
    proc = git_run(repo, "push", "origin", f"{sha}:{ref}")
    current = _remote_oid(repo, ref)
    if current == sha:
        return
    hard = proc.returncode == 0 or "rejected" in proc.stderr
    raise PublishError(
        f"push to origin {ref} failed (remote at {current or '<missing>'}): {proc.stderr.strip()}",
        EXIT_FAIL if hard else EXIT_TEMPFAIL, remote=True,
    )


def _require_publish_hygiene(repo: Path, launcher: Path, base: str, sha: str, artifact_root: Path) -> None:
    """Reject Gas City state/artifacts and force-added gitignored files in any published range."""
    changed = [p for p in _git_must(repo, "diff", "--name-only", "--no-renames", f"{base}..{sha}").splitlines() if p]
    added = [p for p in _git_must(repo, "diff", "--name-only", "--no-renames", "--diff-filter=A", f"{base}..{sha}").splitlines() if p]
    art_prefix = ""
    art_res = artifact_root.resolve()
    for root in (repo.resolve(), launcher.resolve()):
        if art_res.is_relative_to(root) and art_res != root:
            art_prefix = art_res.relative_to(root).as_posix().rstrip("/") + "/"
            break
    bad: list[str] = []
    for rel in changed:
        norm = posixpath.normpath(rel)
        parts = Path(norm).parts
        if any(p in (".beads", ".gc") for p in parts):
            bad.append(f"{norm}: Gas City state directory")
        elif art_prefix and (norm + "/").startswith(art_prefix):
            bad.append(f"{norm}: workflow artifact_root")
    for rel in added:
        norm = posixpath.normpath(rel)
        if ".gc-scripts" in Path(norm).parts:
            bad.append(f"{norm}: newly added .gc-scripts overlay")
    if added:
        chk = git_run(repo, "check-ignore", "--no-index", "--", *added)
        if chk.returncode == 0 and chk.stdout.strip():
            for ign in chk.stdout.splitlines():
                if ign.strip():
                    bad.append(f"{ign.strip()}: matches .gitignore")
    if bad:
        raise PublishError("publish hygiene violation: " + "; ".join(bad[:5]))


def _publish_reviewed(pub: _Publication) -> list[str]:
    """build, docs-sweep, simplify-sweep, bugfix: the commit already exists in a workflow worktree on its own branch."""
    launcher = pub.launcher()
    ns = pub.kind.replace("-", "_")
    approval_kind = pub.kind
    if pub.kind == "simplify-sweep" and _meta_str(pub.meta, "gc.simplify_sweep.no_changes") == "true":
        _approval(pub, launcher, "simplify-sweep")
        base_sha = _commit(launcher, pub.need("gc.simplify_sweep.base_sha"), "base_sha")
        return [
            "gc.simplify_sweep.publish_status=noop", "gc.simplify_sweep.publish_action=no_changes",
            f"gc.simplify_sweep.published_sha={base_sha}", f"gc.simplify_sweep.final_sha={base_sha}",
            "gc.simplify_sweep.pushed=false", "gc.simplify_sweep.publish_error=",
        ]
    if pub.kind == "build":
        review_mode = _meta_str(pub.meta, "gc.var.review_mode") or "agent"
        if review_mode not in ("agent", "report"):
            raise PublishError(f"invalid review_mode '{review_mode}' (expected agent|report)")
        if review_mode == "report" and pub.mode != "branch":
            raise PublishError(f"review_mode=report is read-only; publish_mode={pub.mode} is forbidden (use branch)")
        approval_kind = "report" if review_mode == "report" else "implementation"
        sha_key, recorded = "integration_sha", pub.need("gc.build.integration_sha")
        if _meta_str(pub.meta, "gc.build.integration_verified") != "true":
            raise PublishError("gc.build.integration_verified is not 'true'")
        branch, worktree, target_key = pub.need("gc.build.integration_branch"), pub.need("gc.build.integration_worktree"), "gc.build.default_branch"
    elif pub.kind == "docs-sweep":
        if _meta_str(pub.meta, "gc.docs_sweep.review_verdict") != "pass":
            raise PublishError("gc.docs_sweep.review_verdict is not 'pass'")
        sha_key, recorded = "final_sha", pub.need("gc.docs_sweep.final_sha", "gc.docs_sweep.head_sha")
        branch, worktree, target_key = pub.need("gc.docs_sweep.branch", "gc.docs_sweep.sweep_branch"), pub.need("gc.docs_sweep.worktree"), "gc.docs_sweep.base_branch"
    elif pub.kind == "simplify-sweep":
        if _meta_str(pub.meta, "gc.simplify_sweep.review_verdict") != "pass":
            raise PublishError("gc.simplify_sweep.review_verdict is not 'pass'")
        sha_key, recorded = "final_sha", pub.need("gc.simplify_sweep.final_sha", "gc.simplify_sweep.head_sha")
        branch, worktree, target_key = pub.need("gc.simplify_sweep.branch"), pub.need("gc.simplify_sweep.worktree"), "gc.simplify_sweep.base_branch"
    else:
        sha_key, recorded = "head_sha", pub.need("gc.bugfix.head_sha")
        branch, worktree = pub.need("gc.bugfix.branch"), str(launcher)
        launcher = _launcher_repo_root(launcher) or launcher
        target_key = "gc.var.base_ref"
    target = pub.need(target_key) if pub.mode == "ff_local" or pub.kind == "build" else _meta_str(pub.meta, target_key)

    repo = Path(worktree)
    if not is_git_repo(repo):
        raise PublishError(f"worktree does not exist or is not a git checkout: {repo}")
    sha = _commit(repo, recorded, sha_key)
    if _ref_oid(repo, "HEAD") != sha:
        raise PublishError(f"worktree HEAD does not match {sha_key} {sha}")
    approval = _approval(pub, launcher, approval_kind)
    approved_key = "candidate_sha" if approval_kind == "report" else "approved_sha"
    if _commit(repo, str(approval.get(approved_key) or ""), approved_key) != sha:
        raise PublishError(f"approval covers {approval.get(approved_key)}, not {sha}")
    _require_clean(repo, "worktree")
    if _ref_oid(repo, f"refs/heads/{branch}") != sha:
        raise PublishError(f"branch 'refs/heads/{branch}' does not exist at {sha}")
    base = _commit(repo, pub.need(f"gc.{ns}.base_sha"), "base_sha")
    _require_diff_guard(repo, base, sha)
    _require_publish_hygiene(repo, launcher, base, sha, pub.artifact_root(launcher))
    if pub.kind == "docs-sweep":
        validator = _load_check_module("validate_docs_sweep")
        scope = _meta_str(pub.meta, "gc.docs_sweep.scope") or "all"
        include_archive = _meta_str(pub.meta, "gc.docs_sweep.include_archive").lower() == "true"
        changed = _git_must(repo, "diff", "--name-only", "--no-renames", f"{base}..{sha}").splitlines()
        bad = [f"{rel}: {err}" for rel in changed if rel and (err := validator.path_rule_error(rel, scope, include_archive))]
        if bad:
            raise PublishError("docs-sweep boundary violation: " + "; ".join(bad))

    artifact = pub.artifact_root(launcher) / "publish-result.md" if pub.kind == "build" else None
    if artifact and artifact.is_dir():
        raise PublishError(f"publish artifact path is a directory: {artifact}")
    if pub.mode == "ff_local":
        _ff_local(launcher, target, sha)
    elif pub.mode == "push":
        _push(repo, sha, branch)

    status = "noop" if pub.mode == "branch" else "published"
    action = "branch_kept" if pub.mode == "branch" else pub.mode
    if pub.kind == "bugfix":
        return [f"gc.publish.outcome={'retained' if pub.mode == 'branch' else 'landed'}", "gc.bugfix.publish_error="]
    if pub.kind in ("docs-sweep", "simplify-sweep"):
        return [
            f"gc.{ns}.publish_status={status}", f"gc.{ns}.publish_action={action}",
            f"gc.{ns}.published_sha={sha}", f"gc.{ns}.final_sha={sha}",
            f"gc.{ns}.pushed={'true' if pub.mode == 'push' else 'false'}", f"gc.{ns}.publish_error=",
        ]
    reason = {
        "branch": f"Preserved integration branch {branch} at {sha}",
        "ff_local": f"Fast-forwarded {target} to {sha}",
        "push": f"Pushed {sha} to origin/refs/heads/{branch}",
    }[pub.mode]
    now = utc_now()
    remote_status = "pushed" if pub.mode == "push" else ""
    fields = {
        "schema": "gc.build.publish-result.v1", "status": status, "action": action, "publish_mode": pub.mode,
        "review_mode": review_mode, "integration_branch": branch, "default_branch": target,
        "published_sha": sha, "remote_status": remote_status, "recorded_at": now,
    }
    frontmatter = "".join(f"{k}: {v}\n" for k, v in fields.items() if v)
    atomic_write_text(artifact, f"---\n{frontmatter}---\n\n# Publish Result\n\n{reason}\n")
    return [
        f"gc.build.publish_status={status}", f"gc.build.publish_action={action}", f"gc.build.published_sha={sha}",
        f"gc.build.publish_reason={reason}", f"gc.build.publish_recorded_at={now}",
        f"gc.build.publish_remote_status={remote_status}", f"gc.build.publish_artifact_path={artifact}",
        "gc.build.publish_error=",
    ]


def _is_dossier_commit(repo: Path, sha: str, base: str, rel: str, digest: str) -> bool:
    """Exactly one commit above base, touching only the dossier, holding the approved bytes."""
    if git_run(repo, "rev-list", "--parents", "-n", "1", sha).stdout.split() != [sha, base]:
        return False
    if git_run(repo, "diff-tree", "--no-commit-id", "--name-only", "--no-renames", "-r", sha).stdout.split("\n") != [rel, ""]:
        return False
    blob = subprocess.run(["git", "-C", str(repo), "show", f"{sha}:{rel}"], capture_output=True, check=False)
    return blob.returncode == 0 and sha256_bytes(blob.stdout) == digest


def _commit_dossier(launcher: Path, base: str, rel: str, content: bytes, message: str) -> str:
    """Commit the dossier alone on top of base, in a throwaway worktree outside the launcher tree."""
    tmp = Path(tempfile.mkdtemp(prefix="gc-publish-"))
    try:
        _git_must(launcher, "worktree", "add", "--detach", str(tmp), base)
        cur = tmp
        for part in Path(rel).parts:
            cur = cur / part
            if cur.is_symlink():
                raise PublishError(f"refusing symlink component in {rel}")
        cur.parent.mkdir(parents=True, exist_ok=True)
        cur.write_bytes(content)
        _git_must(tmp, "add", "--", rel)
        _git_must(tmp, "commit", "-m", message)
        return _git_must(tmp, "rev-parse", "HEAD")
    finally:
        git_run(launcher, "worktree", "remove", "--force", str(tmp))
        shutil.rmtree(tmp, ignore_errors=True)


def _publish_research(pub: _Publication) -> list[str]:
    launcher = pub.launcher()
    scratch = pub.artifact_root(launcher)
    rel, slug = pub.need("gc.research.output_path"), pub.need("gc.research.slug")
    depth, target = pub.need("gc.research.depth"), pub.need("gc.research.base_branch")
    if ("\\" in rel or posixpath.normpath(rel) != rel or ".git" in rel.split("/")
            or not rel.startswith("docs/research/") or not rel.endswith(".md")):
        raise PublishError(f"output path must be canonical under docs/research/*.md: {rel!r}")
    base = _commit(launcher, pub.need("gc.research.base_sha"), "base_sha")
    digest = _approval(pub, launcher, "research").get("approved_blob_sha256") or ""
    dossier = scratch / "dossier.md"
    content = dossier.read_bytes() if dossier.is_file() else b""
    if not digest or sha256_bytes(content) != digest:
        raise PublishError(f"dossier digest mismatch: {dossier} is not the approved dossier")
    if _git_must(launcher, "status", "--porcelain", "--untracked-files=all", "--", rel):
        raise PublishError(f"unexpected changes at destination {rel} in the launcher checkout")

    # An earlier attempt's commit is found by the recorded SHA, or by the branch set before it was recorded.
    ref = f"refs/heads/research/{slug}-{pub.root_id}"
    recorded, at_ref = _meta_str(pub.meta, "gc.research.final_sha"), _ref_oid(launcher, ref)
    sha = next((c for c in (recorded, at_ref) if c and _is_dossier_commit(launcher, c, base, rel, digest)), "")
    committed = not sha
    if committed:
        sha = _commit_dossier(launcher, base, rel, content, f"docs(research): {slug} ({depth})")
        if not _is_dossier_commit(launcher, sha, base, rel, digest):
            raise PublishError(f"could not verify a dossier-only commit of the approved bytes above {base}")
    _require_diff_guard(launcher, base, sha)
    if at_ref != sha:
        if at_ref and at_ref != recorded:
            raise PublishError(f"retention branch {ref} is at unexpected commit {at_ref}; refusing to overwrite")
        _git_must(launcher, "update-ref", ref, sha, at_ref or "0" * 40)
    _set_root_meta(pub.root_id, [f"gc.research.final_sha={sha}"])

    if pub.mode == "ff_local":
        _ff_local(launcher, target, sha)
    elif pub.mode == "push":
        _push(launcher, sha, target, expected_old=base)
        _git_must(launcher, "update-ref", "-d", ref, sha)
    return [
        f"gc.research.committed={'true' if committed else 'false'}",
        f"gc.research.pushed={'true' if pub.mode == 'push' else 'false'}",
        f"gc.research.ff_local={'true' if pub.mode == 'ff_local' else 'false'}",
        f"gc.research.publish_mode={pub.mode}", f"gc.research.final_sha={sha}",
        f"gc.research.final_output_path={rel}", "gc.research.publish_error=",
    ]


def _set_root_meta(root_id: str, updates: Sequence[str]) -> None:
    _gc_bd_run("update", root_id, *(arg for pair in updates for arg in ("--set-metadata", pair)))


def _publish_failure_meta(kind: str, message: str, remote: bool) -> list[str]:
    if kind == "research":
        return [f"gc.research.publish_error={message}"]
    if kind == "bugfix":
        return ["gc.publish.outcome=failed", f"gc.bugfix.publish_error={message}"]
    if kind in ("docs-sweep", "simplify-sweep"):
        ns = kind.replace("-", "_")
        return [
            f"gc.{ns}.publish_status=failed", f"gc.{ns}.publish_action=failed",
            f"gc.{ns}.publish_error={message}", *([f"gc.{ns}.pushed=false"] if remote else []),
        ]
    return [
        "gc.build.publish_status=failed", "gc.build.publish_action=failed", f"gc.build.publish_error={message}",
        f"gc.build.publish_reason={message}", f"gc.build.publish_recorded_at={utc_now()}",
        *(["gc.build.publish_remote_status=failed"] if remote else []),
    ]


def _current_root_id() -> str:
    proc = subprocess.run(
        [str(Path(__file__).resolve().parent / "current-bead"), "--json"], capture_output=True, text=True, check=False
    )
    try:
        return str(json.loads(proc.stdout)["metadata"]["gc.root_bead_id"])
    except (ValueError, KeyError, TypeError) as exc:
        raise OpsError(f"could not resolve the workflow root bead: {proc.stderr.strip()}") from exc


def cmd_publish(args: argparse.Namespace) -> int:
    root_id = args.root_id or os.environ.get("GC_ROOT_BEAD_ID") or _current_root_id()
    pub = _Publication(args.kind, root_id, _fetch_bead_meta_with_retry(root_id)[1])
    try:
        keys = ("gc.research.publish_mode", "gc.var.publish_mode") if args.kind == "research" else ("gc.var.publish_mode",)
        pub.mode = pub.need(*keys)
        if pub.mode not in PUBLISH_MODES:
            raise PublishError(f"invalid publish_mode '{pub.mode}' (expected {'|'.join(PUBLISH_MODES)})")
        updates = _publish_research(pub) if args.kind == "research" else _publish_reviewed(pub)
        _set_root_meta(root_id, updates)
    except (PublishError, ValueError, OpsError, OSError) as exc:
        if isinstance(exc, PublishError):
            code, remote = exc.code, exc.remote
        else:
            code, remote = EXIT_FAIL if isinstance(exc, ValueError) else EXIT_TEMPFAIL, False
        message = " ".join(str(exc).split())[:500]
        with contextlib.suppress(OpsError):
            _set_root_meta(root_id, _publish_failure_meta(args.kind, message, remote))
        emit_stderr_digest(f"publish-{args.kind}", [message])
        return code
    print(f"publish-{args.kind}: ok (mode={pub.mode})")
    return EXIT_OK


# ---------------------------------------------------------------------------
# Argument parser wiring
# ---------------------------------------------------------------------------


def _positive_int(raw: str) -> int:
    value = int(raw)
    if value < 1:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got {raw!r}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gc_ops.py", description="Unified operational CLI for x-pack workflows, requirements, hygiene, and gates.")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_sub(name: str, func: Any, help_text: str, *opts: tuple[Any, ...]) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text)
        for opt in opts:
            flag, kw = opt[0], opt[1] if len(opt) > 1 else {}
            p.add_argument(flag, **kw)
        p.set_defaults(func=func)
        return p

    def add_repo_fmt(p: argparse.ArgumentParser, fmt: str = "text") -> None:
        p.add_argument("--repo", default=".")
        p.add_argument("--format", choices=("text", "json"), default=fmt)

    def add_lane_flags(p: argparse.ArgumentParser) -> None:
        for flag in ("--input-dir", "--workflow-id", "--reviewed-sha"):
            p.add_argument(flag, required=True)
        p.add_argument("--manifest", default="")
        p.add_argument("--attempt", type=_positive_int, required=True)
        p.add_argument("--mode", choices=("code", "plan"), required=True)

    p = add_sub("resolve", cmd_resolve, "Resolve canonical docs/REQUIREMENTS.md status", ("--strict", {"action": "store_true"}))
    add_repo_fmt(p, "json")

    p = add_sub("validate", cmd_validate, "Validate requirements.v1 contract", ("--path", {"default": ""}), ("--strict", {"action": "store_true"}))
    add_repo_fmt(p, "text")

    add_sub("query", cmd_query, "Query active requirements by component or path",
            ("--repo", {"default": "."}), ("--component", {"default": ""}), ("--paths", {"default": ""}),
            ("--diff", {"default": None}), ("--compact", {"action": "store_true"}),
            ("--format", {"choices": ("yaml", "json", "text"), "default": "yaml"}))

    p = add_sub("diff-guard", cmd_diff_guard, "Reject unapproved REQUIREMENTS.md mutations",
                ("--diff", {"default": None}), ("--base-sha", {"default": None}), ("--head-sha", {"default": None}),
                ("--expected-sha", {"default": None}), ("--approval", {"default": None}))
    add_repo_fmt(p, "text")

    p = add_sub("stale-refs", cmd_stale_refs, "Check Markdown links, anchors, and backticked paths",
                ("--diff", {"default": None}), ("--files", {"default": ""}), ("--full", {"action": "store_true"}),
                ("--output", {"default": ""}), ("--no-fail-on-findings", {"action": "store_true"}))
    add_repo_fmt(p, "text")

    p = add_sub("gate", cmd_gate, "Run consolidated diff-guard + hygiene gate bundle",
                ("--diff", {"default": None}), ("--base-sha", {"default": None}), ("--head-sha", {"default": None}),
                ("--files", {"default": ""}), ("--full", {"action": "store_true"}),
                ("--bundle", {"choices": ("work", "integration", "docs", "all"), "default": "work"}),
                ("--artifact-root", {"default": ""}), ("--approval", {"default": ""}), ("--expected-sha", {"default": ""}),
                ("--skip-diff-guard", {"action": "store_true"}), ("--strict", {"action": "store_true"}))
    add_repo_fmt(p, "text")

    p = add_sub("audit", cmd_audit, "Read-only repository requirements & hygiene audit", ("--summary", {"action": "store_true"}))
    add_repo_fmt(p, "json")

    add_sub("run-gates", cmd_run_gates, "Execute discovered quality gates and record evidence",
            ("--mode", {"required": True, "choices": VERIFY_MODES}), ("--repo", {"required": True}),
            ("--artifact-root", {"required": True}), ("--workflow-id", {"required": True}),
            ("--step-id", {"required": True}), ("--attempt", {"required": True, "type": _positive_int}),
            ("--base-sha", {"required": True}), ("--candidate-sha", {"required": True}),
            ("--components", {"default": ""}), ("--logical-step-key", {"default": ""}), ("--anchor-id", {"default": ""}))

    add_sub("complete-anchor", cmd_complete_anchor, "Close a verified source anchor and stamp pass",
            ("--anchor-id", {"required": True}), ("--root-id", {"required": True}), ("--step-id", {"required": True}),
            ("--mode", {"required": True, "choices": ("build", "docs-sweep", "simplify-sweep")}), ("--candidate-sha", {"required": True}),
            ("--evidence", {"default": ""}))

    add_sub("discover-gates", cmd_discover_gates, "Discover language-agnostic quality gates",
            ("--repo", {"default": "."}), ("--components", {"default": ""}),
            ("--format", {"choices": ("yaml", "json"), "default": "yaml"}))

    for name, fn, desc in (("hook-pre", cmd_hook_pre, "PreToolUse hook guard"), ("hook-post", cmd_hook_post, "PostToolUse advisory hook")):
        add_sub(name, fn, desc, ("--repo", {"default": ""}), ("--input", {"default": ""}))

    p = add_sub("select-lanes", cmd_select_lanes, "Deterministic reviewer lane selection",
                ("--diff", {"default": None}), ("--base-sha", {"default": None}), ("--head-sha", {"default": None}),
                ("--files", {"default": ""}), ("--tier", {"choices": ("tiny", "standard", "deep"), "default": "standard"}),
                ("--mode", {"choices": ("lite", "tiny", "standard", "deep"), "default": None}),
                ("--kind", {"choices": LANE_KINDS, "default": "implementation"}), ("--workflow-id", {"default": ""}),
                ("--attempt", {"type": _positive_int, "default": None}), ("--artifact-root", {"default": ""}))
    add_repo_fmt(p, "json")

    p = add_sub("review-ledger", cmd_review_ledger, "Merge lane JSON findings and enforce blocking gate",
                ("--prior-ledger", {"default": ""}), ("--output", {"required": True}),
                ("--max-attempts", {"type": _positive_int, "required": True}),
                ("--format", {"choices": ("json", "text"), "default": "json"}))
    add_lane_flags(p)

    p = add_sub("doc-prescan", cmd_doc_prescan, "Deterministic documentation pre-scanner",
                ("--output", {"default": ""}), ("--include-archive", {"action": "store_true"}), ("--paths", {"default": ""}))
    add_repo_fmt(p, "json")

    add_sub("validate-context", cmd_validate_context, "Validate review context bundle size & SHA",
            ("--path", {"required": True}), ("--max-bytes", {"type": int, "default": CONTEXT_MAX_BYTES}),
            ("--request-path", {"default": ""}), ("--expected-request-sha", {"default": ""}),
            ("--format", {"choices": ("json", "text"), "default": "json"}))

    add_sub("validate-verdict", cmd_validate_verdict, "Validate JSON or MD-frontmatter verdict",
            ("--path", {"required": True}), ("--mode", {"choices": ("generic", "plan", "code", "research"), "default": "generic"}),
            ("--expected-sha", {"default": ""}), ("--require-approve", {"action": "store_true"}),
            ("--format", {"choices": ("json", "text"), "default": "json"}))

    p = add_sub("findings-mechanics", cmd_findings_mechanics, "Validate lane JSON files against findings schema",
                ("--format", {"choices": ("json", "text"), "default": "json"}))
    add_lane_flags(p)

    p = add_sub("repo-map", cmd_repo_map, "Generate bounded <=40KB Markdown repo map",
                ("--output", {"default": ""}), ("--max-bytes", {"type": int, "default": REPO_MAP_MAX_BYTES}))
    add_repo_fmt(p, "text")

    add_sub("receipt", cmd_receipt, "Generate local/branch receipt.json and receipt.md",
            ("--repo", {"default": "."}), ("--artifact-root", {"default": ""}), ("--base-sha", {"default": ""}),
            ("--head-sha", {"default": ""}), ("--ledger", {"default": ""}),
            ("--verify-mode", {"default": "", "choices": ("", "item", "integration", "fix-green")}),
            ("--tier", {"default": ""}), ("--publish-mode", {"default": "ff_local"}),
            ("--publish-outcome", {"default": "unknown"}), ("--verify-status", {"default": ""}),
            ("--strict", {"action": "store_true"}), ("--workflow-id", {"default": ""}),
            ("--format", {"choices": ("json", "md"), "default": "json"}))

    add_sub("teardown", cmd_teardown, "Write receipt and remove safe worktrees after root closes",
            ("--root-id", {"required": True}), ("--launcher", {"required": True}),
            ("--artifact-root", {"default": ""}), ("--tier", {"default": ""}))

    add_sub("mint-convoy", cmd_mint_convoy, "Idempotent convoy & child bead minter",
            ("--root", {"required": True}), ("--plan", {"required": True}),
            ("--mode", {"required": True, "choices": sorted(_MINT_MODES)}), ("--artifact-root", {"default": ""}),
            ("--dry-run", {"action": "store_true"}), ("--format", {"choices": ("json", "text"), "default": "json"}))

    add_sub("integrate-docs", cmd_integrate_docs, "Cherry-pick docs-sweep edit commits onto sweep branch",
            ("--root", {"required": True}), ("--repo", {"default": ""}))

    add_sub("integrate-code", cmd_integrate_code, "Cherry-pick simplified simplify-sweep commits onto sweep branch",
            ("--root", {"required": True}), ("--repo", {"default": ""}))

    add_sub("prepare-sweep", cmd_prepare_sweep, "Validate simplify-sweep base_ref, mode, compare_ref, and publish_mode",
            ("--repo", {"default": "."}), ("--base-ref", {"default": "HEAD"}),
            ("--mode", {"choices": ("audit", "sweep", "diff"), "default": "sweep"}),
            ("--compare-ref", {"default": ""}),
            ("--publish-mode", {"choices": ("branch", "ff_local", "push"), "default": "branch"}),
            ("--scope-diff-output", {"default": ""}))

    add_sub("resolve-context", cmd_resolve_context, "Formula-agnostic fail-closed execution context resolver",
            ("--bead-id", {"default": ""}), ("--repo", {"default": ""}), ("--base-sha", {"default": ""}),
            ("--head-sha", {"default": ""}), ("--artifact-root", {"default": ""}),
            ("--scope", {"choices": ("auto", "step", "integration", "root", "anchor"), "default": "auto"}),
            ("--attempt", {"type": _positive_int, "default": None}), ("--fallback-repo", {"default": ""}),
            ("--require-clean", {"action": "store_true"}), ("--require-committed", {"action": "store_true"}),
            ("--allow-empty-range", {"action": "store_true"}))

    add_sub("validate-verify-evidence", cmd_validate_verify_evidence, "Check run-gates result for step, attempt, and commit",
            ("--artifact-root", {"required": True}), ("--workflow-id", {"required": True}),
            ("--step-id", {"required": True}), ("--attempt", {"type": _positive_int, "required": True}),
            ("--mode", {"choices": VERIFY_MODES, "required": True}), ("--repo", {"required": True}),
            ("--candidate-sha", {"required": True}))

    add_sub("evaluate-approval", cmd_evaluate_approval, "Reduce review evidence to one approval record",
            ("--kind", {"choices": REVIEW_KINDS, "required": True}), ("--root-id", {"required": True}),
            ("--step-id", {"required": True}), ("--attempt", {"type": _positive_int, "required": True}),
            ("--artifact-root", {"required": True}))

    add_sub("publish", cmd_publish, "Land approved commit per publish_mode and record on workflow root",
            ("--kind", {"choices": PUBLISH_KINDS, "required": True}), ("--root-id", {"default": ""}))

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except OpsError as exc:
        emit_stderr_digest(args.command, [str(exc)])
        return EXIT_TEMPFAIL
    except Exception as exc:  # noqa: BLE001 — top-level CLI maps unexpected errors to EX_TEMPFAIL  # pragma: no cover
        emit_stderr_digest(args.command, [f"unexpected error: {exc}"])
        return EXIT_TEMPFAIL


if __name__ == "__main__":
    raise SystemExit(main())
