#!/usr/bin/env python3
"""Unified pure-stdlib operational CLI for x-pack workflows, hygiene, and gates.

Uses Python 3 standard library only (zero PyYAML, zero third-party packages,
zero uv dependency for Gas City operational execution).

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
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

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

SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".beads",
    ".gc",
    ".gc-scripts",
    ".claude",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    "target",
    "dist",
    "build",
    "buck-out",
    ".next",
    ".cache",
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

# Active reviewer lanes (deleted PR/Swift/arch lanes intentionally absent).
ALL_REVIEW_LANES = (
    "ce-corr-rev",
    "ce-std-rev",
    "ce-sec-rev",
    "ce-api-rev",
    "ce-mig-rev",
    "ce-perf-rev",
    "ce-rel-rev",
    "ce-fe-race-rev",
    "ce-test-rev",
    "ce-maint-rev",
    "ce-deploy-ver",
    "ce-adv-rev",
    "ce-agent-rev",
    "ce-learnings",
)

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
# Strict pure-stdlib YAML parser (rejects duplicate mapping keys) & dumper
# ---------------------------------------------------------------------------

_INT_RE = re.compile(r"^[+-]?(?:0|[1-9][0-9_]*)$")
_HEX_RE = re.compile(r"^[+-]?0x[0-9a-fA-F_]+$")
_OCT_RE = re.compile(r"^[+-]?0o[0-7_]+$")
_FLOAT_RE = re.compile(
    r"^[+-]?(?:[0-9][0-9_]*\.[0-9_]*(?:[eE][+-]?[0-9_]+)?|\.[0-9_]+(?:[eE][+-]?[0-9_]+)?|[0-9][0-9_]*[eE][+-]?[0-9_]+)$"
)


def _strip_yaml_comment(line: str) -> str:
    """Strip inline `# ...` comment outside single/double quotes."""
    in_sq = False
    in_dq = False
    i = 0
    n = len(line)
    while i < n:
        c = line[i]
        if in_sq:
            if c == "'":
                if i + 1 < n and line[i + 1] == "'":
                    i += 2
                    continue
                in_sq = False
        elif in_dq:
            if c == "\\":
                i += 2
                continue
            if c == '"':
                in_dq = False
        else:
            if c == "'":
                in_sq = True
            elif c == '"':
                in_dq = True
            elif c == "#" and (i == 0 or line[i - 1] in (" ", "\t")):
                return line[:i].rstrip()
        i += 1
    return line


def _unescape_dq(s: str, lineno: int) -> str:
    out: list[str] = []
    i = 0
    n = len(s)
    escapes = {
        "n": "\n",
        "r": "\r",
        "t": "\t",
        "\\": "\\",
        '"': '"',
        "/": "/",
        "0": "\0",
        "a": "\a",
        "b": "\b",
        "f": "\f",
        "v": "\v",
        " ": " ",
    }
    while i < n:
        c = s[i]
        if c != "\\":
            out.append(c)
            i += 1
            continue
        if i + 1 >= n:
            raise YamlError(f"line {lineno}: trailing backslash in double-quoted string")
        nxt = s[i + 1]
        if nxt in escapes:
            out.append(escapes[nxt])
            i += 2
        elif nxt == "x" and i + 3 < n:
            out.append(chr(int(s[i + 2 : i + 4], 16)))
            i += 4
        elif nxt == "u" and i + 5 < n:
            out.append(chr(int(s[i + 2 : i + 6], 16)))
            i += 6
        elif nxt == "U" and i + 9 < n:
            out.append(chr(int(s[i + 2 : i + 10], 16)))
            i += 10
        else:
            raise YamlError(f"line {lineno}: unsupported escape \\{nxt} in double-quoted string")
    return "".join(out)


def _parse_scalar(raw: str, lineno: int) -> Any:
    s = raw.strip()
    if s == "" or s in ("null", "Null", "NULL", "~"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if s.startswith('"'):
        if len(s) < 2 or not s.endswith('"'):
            raise YamlError(f"line {lineno}: unclosed double-quoted string")
        # Verify closing quote is not escaped.
        bs = 0
        j = len(s) - 2
        while j >= 0 and s[j] == "\\":
            bs += 1
            j -= 1
        if bs % 2 == 1:
            raise YamlError(f"line {lineno}: unclosed double-quoted string")
        return _unescape_dq(s[1:-1], lineno)
    if s.startswith("'"):
        if len(s) < 2 or not s.endswith("'"):
            raise YamlError(f"line {lineno}: unclosed single-quoted string")
        return s[1:-1].replace("''", "'")
    if s.startswith(("&", "*")):
        raise YamlError(f"line {lineno}: YAML anchors/aliases are not supported")
    if _INT_RE.match(s):
        return int(s.replace("_", ""))
    if _HEX_RE.match(s):
        return int(s.replace("_", ""), 16)
    if _OCT_RE.match(s):
        return int(s.replace("_", ""), 8)
    if _FLOAT_RE.match(s):
        return float(s.replace("_", ""))
    if s in (".inf", "+.inf", ".Inf", ".INF"):
        return float("inf")
    if s in ("-.inf", "-.Inf", "-.INF"):
        return float("-inf")
    if s in (".nan", ".NaN", ".NAN"):
        return float("nan")
    return s


class _FlowParser:
    def __init__(self, text: str, lineno: int) -> None:
        self.text = text
        self.lineno = lineno
        self.i = 0
        self.n = len(text)

    def _ws(self) -> None:
        while self.i < self.n and self.text[self.i] in " \t\r\n":
            if self.text[self.i] == "\n":
                self.lineno += 1
            self.i += 1
            if self.i < self.n and self.text[self.i] == "#":
                while self.i < self.n and self.text[self.i] != "\n":
                    self.i += 1

    def parse(self) -> Any:
        self._ws()
        if self.i >= self.n:
            return None
        val = self._value()
        self._ws()
        if self.i < self.n:
            raise YamlError(f"line {self.lineno}: unexpected trailing content in flow value: {self.text[self.i:]!r}")
        return val

    def _value(self) -> Any:
        self._ws()
        if self.i >= self.n:
            raise YamlError(f"line {self.lineno}: unexpected end of flow value")
        c = self.text[self.i]
        if c == "[":
            return self._seq()
        if c == "{":
            return self._map()
        if c == '"':
            return self._dq()
        if c == "'":
            return self._sq()
        start = self.i
        while self.i < self.n and self.text[self.i] not in ",]}:\n":
            self.i += 1
        token = self.text[start : self.i].strip()
        if not token:
            raise YamlError(f"line {self.lineno}: empty flow token")
        return _parse_scalar(token, self.lineno)

    def _dq(self) -> str:
        self.i += 1
        start = self.i
        while self.i < self.n:
            c = self.text[self.i]
            if c == "\\":
                self.i += 2
                continue
            if c == '"':
                val = _unescape_dq(self.text[start : self.i], self.lineno)
                self.i += 1
                return val
            self.i += 1
        raise YamlError(f"line {self.lineno}: unclosed double-quoted string in flow value")

    def _sq(self) -> str:
        self.i += 1
        out: list[str] = []
        while self.i < self.n:
            c = self.text[self.i]
            if c == "'":
                if self.i + 1 < self.n and self.text[self.i + 1] == "'":
                    out.append("'")
                    self.i += 2
                    continue
                self.i += 1
                return "".join(out)
            out.append(c)
            self.i += 1
        raise YamlError(f"line {self.lineno}: unclosed single-quoted string in flow value")

    def _seq(self) -> list[Any]:
        self.i += 1
        out: list[Any] = []
        self._ws()
        if self.i < self.n and self.text[self.i] == "]":
            self.i += 1
            return out
        while True:
            self._ws()
            if self.i < self.n and self.text[self.i] == "]":
                self.i += 1
                return out
            out.append(self._value())
            self._ws()
            if self.i >= self.n:
                raise YamlError(f"line {self.lineno}: unclosed '[' in flow sequence")
            c = self.text[self.i]
            if c == ",":
                self.i += 1
                continue
            if c == "]":
                self.i += 1
                return out
            raise YamlError(f"line {self.lineno}: expected ',' or ']' in flow sequence, got {c!r}")

    def _map(self) -> dict[Any, Any]:
        self.i += 1
        out: dict[Any, Any] = {}
        self._ws()
        if self.i < self.n and self.text[self.i] == "}":
            self.i += 1
            return out
        while True:
            self._ws()
            if self.i < self.n and self.text[self.i] == "}":
                self.i += 1
                return out
            key = self._map_key()
            self._ws()
            if self.i >= self.n or self.text[self.i] != ":":
                raise YamlError(f"line {self.lineno}: expected ':' in flow mapping after key {key!r}")
            self.i += 1
            self._ws()
            if self.i < self.n and self.text[self.i] in (",", "}"):
                val: Any = None
            else:
                val = self._value()
            if key in out:
                raise YamlError(f"line {self.lineno}: duplicate mapping key {key!r}")
            out[key] = val
            self._ws()
            if self.i >= self.n:
                raise YamlError(f"line {self.lineno}: unclosed '{{' in flow mapping")
            c = self.text[self.i]
            if c == ",":
                self.i += 1
                continue
            if c == "}":
                self.i += 1
                return out
            raise YamlError(f"line {self.lineno}: expected ',' or '}}' in flow mapping, got {c!r}")

    def _map_key(self) -> Any:
        self._ws()
        if self.i >= self.n:
            raise YamlError(f"line {self.lineno}: unexpected end in flow mapping key")
        c = self.text[self.i]
        if c == '"':
            return self._dq()
        if c == "'":
            return self._sq()
        start = self.i
        while self.i < self.n and self.text[self.i] not in ":,}\n":
            self.i += 1
        token = self.text[start : self.i].strip()
        if not token:
            raise YamlError(f"line {self.lineno}: empty key in flow mapping")
        return _parse_scalar(token, self.lineno)


def _split_mapping_kv(content: str, lineno: int) -> tuple[Any, str] | None:
    """Split `key: value` outside quotes/brackets; return None if not a mapping entry."""
    in_sq = False
    in_dq = False
    depth = 0
    i = 0
    n = len(content)
    while i < n:
        c = content[i]
        if in_sq:
            if c == "'":
                if i + 1 < n and content[i + 1] == "'":
                    i += 2
                    continue
                in_sq = False
        elif in_dq:
            if c == "\\":
                i += 2
                continue
            if c == '"':
                in_dq = False
        else:
            if c == "'":
                in_sq = True
            elif c == '"':
                in_dq = True
            elif c in "[{":
                depth += 1
            elif c in "]}":
                depth = max(0, depth - 1)
            elif c == ":" and depth == 0 and (i + 1 == n or content[i + 1] in (" ", "\t")):
                key_raw = content[:i].strip()
                if not key_raw:
                    raise YamlError(f"line {lineno}: empty mapping key")
                val_raw = content[i + 1 :].strip()
                return _parse_scalar(key_raw, lineno), val_raw
        i += 1
    return None


def _is_flow_balanced(text: str) -> bool:
    in_sq = False
    in_dq = False
    stack: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if in_sq:
            if c == "'":
                if i + 1 < n and text[i + 1] == "'":
                    i += 2
                    continue
                in_sq = False
        elif in_dq:
            if c == "\\":
                i += 2
                continue
            if c == '"':
                in_dq = False
        else:
            if c == "'":
                in_sq = True
            elif c == '"':
                in_dq = True
            elif c in "[{":
                stack.append(c)
            elif c in "]}":
                if not stack:
                    return False
                top = stack.pop()
                if (top == "[" and c != "]") or (top == "{" and c != "}"):
                    return False
        i += 1
    return not stack and not in_sq and not in_dq


class _BlockYamlParser:
    def __init__(self, text: str) -> None:
        self.lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        self.idx = 0
        self.n = len(self.lines)

    def _indent_of(self, line: str, lineno: int) -> int:
        count = 0
        for c in line:
            if c == " ":
                count += 1
            elif c == "\t":
                raise YamlError(f"line {lineno}: tab indentation is not allowed in YAML")
            else:
                break
        return count

    def _skip_ignorable(self) -> None:
        while self.idx < self.n:
            stripped = self.lines[self.idx].strip()
            if not stripped or stripped.startswith("#"):
                self.idx += 1
                continue
            break

    def parse_document(self) -> Any:
        self._skip_ignorable()
        if self.idx < self.n and self.lines[self.idx].strip() == "---":
            self.idx += 1
        self._skip_ignorable()
        if self.idx >= self.n or self.lines[self.idx].strip() == "...":
            return None
        val = self._parse_node(self._indent_of(self.lines[self.idx], self.idx + 1))
        self._skip_ignorable()
        if self.idx < self.n and self.lines[self.idx].strip() == "...":
            return val
        if self.idx < self.n:
            raise YamlError(f"line {self.idx + 1}: unexpected indentation or trailing content: {self.lines[self.idx]!r}")
        return val

    def _collect_flow(self, initial: str, lineno: int) -> str:
        buf = initial
        while not _is_flow_balanced(buf):
            self.idx += 1
            if self.idx >= self.n:
                raise YamlError(f"line {lineno}: unclosed flow collection")
            buf += "\n" + _strip_yaml_comment(self.lines[self.idx])
        return buf

    def _parse_block_scalar(self, header: str, parent_indent: int, lineno: int) -> str:
        m = re.fullmatch(r"([|>])([+-]?)([1-9]?)", header.strip())
        if not m:
            raise YamlError(f"line {lineno}: invalid block scalar header {header!r}")
        style, chomp, indent_digit = m.groups()
        self.idx += 1
        raw_lines: list[str] = []
        scalar_indent: int | None = parent_indent + int(indent_digit) if indent_digit else None
        while self.idx < self.n:
            line = self.lines[self.idx]
            if line.strip() == "":
                raw_lines.append("")
                self.idx += 1
                continue
            ind = self._indent_of(line, self.idx + 1)
            if scalar_indent is None:
                if ind <= parent_indent:
                    break
                scalar_indent = ind
            if ind < scalar_indent:
                break
            raw_lines.append(line[scalar_indent:])
            self.idx += 1

        # Separate trailing blank lines for chomping.
        trailing_blanks = 0
        while raw_lines and raw_lines[-1] == "":
            raw_lines.pop()
            trailing_blanks += 1

        if style == "|":
            body = "\n".join(raw_lines)
        else:
            parts: list[str] = []
            for k, ln in enumerate(raw_lines):
                if k == 0:
                    parts.append(ln)
                elif ln == "" or raw_lines[k - 1] == "":
                    parts.append("\n" + ln)
                else:
                    parts.append(" " + ln)
            body = "".join(parts)

        if chomp == "-":
            return body
        if chomp == "+":
            if not raw_lines and trailing_blanks == 0:
                return ""
            return body + "\n" * (1 + trailing_blanks if raw_lines else trailing_blanks)
        return body + ("\n" if raw_lines else "")

    def _parse_inline_or_block(self, val_raw: str, parent_indent: int, lineno: int) -> Any:
        if val_raw == "":
            self.idx += 1
            self._skip_ignorable()
            if self.idx >= self.n or self.lines[self.idx].strip() == "...":
                return None
            next_indent = self._indent_of(self.lines[self.idx], self.idx + 1)
            next_stripped = self.lines[self.idx].lstrip()
            if next_indent > parent_indent:
                return self._parse_node(next_indent)
            if next_indent == parent_indent and (next_stripped == "-" or next_stripped.startswith("- ")):
                return self._parse_seq(next_indent)
            return None
        if re.fullmatch(r"[|>][+-]?[1-9]?", val_raw):
            return self._parse_block_scalar(val_raw, parent_indent, lineno)
        if val_raw.startswith(("[", "{")):
            full = self._collect_flow(val_raw, lineno)
            self.idx += 1
            return _FlowParser(full, lineno).parse()
        self.idx += 1
        return _parse_scalar(val_raw, lineno)

    def _parse_node(self, min_indent: int) -> Any:
        self._skip_ignorable()
        lineno = self.idx + 1
        line = self.lines[self.idx]
        indent = self._indent_of(line, lineno)
        content = _strip_yaml_comment(line[indent:]).strip()
        if content == "-" or content.startswith("- "):
            return self._parse_seq(indent)
        if content.startswith(("[", "{")):
            full = self._collect_flow(content, lineno)
            self.idx += 1
            return _FlowParser(full, lineno).parse()
        kv = _split_mapping_kv(content, lineno)
        if kv is not None:
            return self._parse_map(indent)
        self.idx += 1
        return _parse_scalar(content, lineno)

    def _parse_map(self, map_indent: int) -> dict[Any, Any]:
        result: dict[Any, Any] = {}
        while True:
            self._skip_ignorable()
            if self.idx >= self.n or self.lines[self.idx].strip() == "...":
                break
            lineno = self.idx + 1
            line = self.lines[self.idx]
            indent = self._indent_of(line, lineno)
            if indent < map_indent:
                break
            if indent > map_indent:
                raise YamlError(f"line {lineno}: unexpected indentation (got {indent}, expected {map_indent})")
            content = _strip_yaml_comment(line[indent:]).strip()
            kv = _split_mapping_kv(content, lineno)
            if kv is None:
                raise YamlError(f"line {lineno}: expected mapping entry, got {content!r}")
            key, val_raw = kv
            if key in result:
                raise YamlError(f"line {lineno}: duplicate mapping key {key!r}")
            val = self._parse_inline_or_block(val_raw, map_indent, lineno)
            result[key] = val
        return result

    def _parse_seq(self, seq_indent: int) -> list[Any]:
        result: list[Any] = []
        while True:
            self._skip_ignorable()
            if self.idx >= self.n or self.lines[self.idx].strip() == "...":
                break
            lineno = self.idx + 1
            line = self.lines[self.idx]
            indent = self._indent_of(line, lineno)
            if indent < seq_indent:
                break
            if indent > seq_indent:
                raise YamlError(f"line {lineno}: unexpected indentation in sequence (got {indent}, expected {seq_indent})")
            stripped = _strip_yaml_comment(line[indent:])
            if stripped != "-" and not stripped.startswith("- "):
                break
            after = stripped[1:]
            after_ws = len(after) - len(after.lstrip(" "))
            item_text = after.strip()
            item_col = indent + 1 + max(1, after_ws) if item_text else indent + 2
            if item_text == "":
                self.idx += 1
                self._skip_ignorable()
                if self.idx >= self.n or self._indent_of(self.lines[self.idx], self.idx + 1) <= seq_indent:
                    result.append(None)
                else:
                    result.append(self._parse_node(self._indent_of(self.lines[self.idx], self.idx + 1)))
            elif item_text == "-" or item_text.startswith("- "):
                # Inline nested sequence: rewrite current line virtually by parsing tail.
                saved = self.lines[self.idx]
                self.lines[self.idx] = " " * item_col + item_text
                try:
                    result.append(self._parse_seq(item_col))
                finally:
                    self.lines[self.idx] = saved if self.idx == lineno - 1 else self.lines[self.idx]
            elif item_text.startswith(("[", "{")):
                full = self._collect_flow(item_text, lineno)
                self.idx += 1
                result.append(_FlowParser(full, lineno).parse())
            elif re.fullmatch(r"[|>][+-]?[1-9]?", item_text):
                result.append(self._parse_block_scalar(item_text, seq_indent, lineno))
            else:
                kv = _split_mapping_kv(item_text, lineno)
                if kv is not None:
                    key, val_raw = kv
                    entry: dict[Any, Any] = {}
                    val = self._parse_inline_or_block(val_raw, item_col, lineno)
                    entry[key] = val
                    # Parse sibling keys indented at item_col.
                    while True:
                        self._skip_ignorable()
                        if self.idx >= self.n or self.lines[self.idx].strip() == "...":
                            break
                        n_lineno = self.idx + 1
                        n_line = self.lines[self.idx]
                        n_indent = self._indent_of(n_line, n_lineno)
                        if n_indent < item_col:
                            break
                        if n_indent > item_col:
                            raise YamlError(
                                f"line {n_lineno}: unexpected indentation inside sequence mapping "
                                f"(got {n_indent}, expected {item_col})"
                            )
                        n_content = _strip_yaml_comment(n_line[n_indent:]).strip()
                        n_kv = _split_mapping_kv(n_content, n_lineno)
                        if n_kv is None:
                            break
                        n_key, n_val_raw = n_kv
                        if n_key in entry:
                            raise YamlError(f"line {n_lineno}: duplicate mapping key {n_key!r}")
                        entry[n_key] = self._parse_inline_or_block(n_val_raw, item_col, n_lineno)
                    result.append(entry)
                else:
                    self.idx += 1
                    result.append(_parse_scalar(item_text, lineno))
        return result


def parse_yaml_strict(text: str) -> Any:
    """Parse YAML subset strictly, rejecting duplicate mapping keys."""
    return _BlockYamlParser(text).parse_document()


def parse_frontmatter_strict(text: str) -> tuple[dict[str, Any], str]:
    """Split and strictly parse YAML frontmatter from a Markdown document."""
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        raise YamlError("missing opening YAML frontmatter delimiter '---'")
    lines = normalized.split("\n")
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise YamlError("missing closing YAML frontmatter delimiter '---'")
    fm_raw = "\n".join(lines[1:end_idx])
    body = "\n".join(lines[end_idx + 1 :])
    data = parse_yaml_strict(fm_raw)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise YamlError("YAML frontmatter must be a mapping")
    return data, body


def _yaml_scalar_str(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    s = str(val)
    if (
        s == ""
        or s in ("true", "false", "null", "True", "False", "Null", "TRUE", "FALSE", "NULL", "~")
        or s != s.strip()
        or any(ch in s for ch in (":", "#", "[", "]", "{", "}", ",", "\n", '"', "'", "\t"))
        or _INT_RE.match(s)
        or _FLOAT_RE.match(s)
    ):
        return json.dumps(s)
    return s


def dump_yaml(data: Any, indent: int = 0) -> str:
    pad = " " * indent
    if isinstance(data, dict):
        if not data:
            return "{}"
        lines: list[str] = []
        for k, v in data.items():
            ks = _yaml_scalar_str(k)
            if isinstance(v, (dict, list)) and v:
                lines.append(f"{pad}{ks}:")
                lines.append(dump_yaml(v, indent + 2))
            else:
                lines.append(f"{pad}{ks}: {dump_yaml(v, 0) if isinstance(v, (dict, list)) else _yaml_scalar_str(v)}")
        return "\n".join(lines)
    if isinstance(data, list):
        if not data:
            return "[]"
        lines = []
        for item in data:
            if isinstance(item, dict) and item:
                sub = dump_yaml(item, indent + 2).splitlines()
                lines.append(f"{pad}- {sub[0].lstrip()}")
                lines.extend(sub[1:])
            elif isinstance(item, list) and item:
                lines.append(f"{pad}-")
                lines.append(dump_yaml(item, indent + 2))
            else:
                lines.append(f"{pad}- {_yaml_scalar_str(item)}")
        return "\n".join(lines)
    return _yaml_scalar_str(data)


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


def load_hygiene_config(repo: Path) -> dict[str, Any]:
    raw = load_toml_optional(repo / ".gc-hygiene.toml")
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
    return load_toml_optional(repo / ".gc-verify.toml")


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
        proc = git_run(repo, "diff", "--no-renames", "--name-only", safe_range, "--")
        if proc.returncode != 0:
            raise OpsError(f"git diff --name-only {safe_range} failed: {proc.stderr.strip()}")
        for ln in proc.stdout.splitlines():
            if ln.strip():
                files.add(ln.strip())
    else:
        for cmd in (
            ("diff", "--no-renames", "--name-only"),
            ("diff", "--cached", "--no-renames", "--name-only"),
            ("ls-files", "--others", "--exclude-standard"),
        ):
            proc = git_run(repo, *cmd)
            if proc.returncode != 0:
                raise OpsError(f"git {' '.join(cmd)} failed: {proc.stderr.strip()}")
            for ln in proc.stdout.splitlines():
                if ln.strip():
                    files.add(ln.strip())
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
    canonical = repo / CANONICAL_REQ_REL
    legacy = repo / LEGACY_REQ_REL
    can_exists = canonical.exists() or canonical.is_symlink()
    leg_exists = legacy.exists() or legacy.is_symlink()

    state: dict[str, Any] = {
        "schema": "gc.requirements_resolve.v1",
        "repo": str(repo),
        "status": "missing",
        "path": "",
        "rel_path": "",
        "sha256": "",
        "mode": "bootstrap",
        "location_policy": "canonical",
        "git_tracked": False,
        "errors": [],
    }

    if can_exists and has_symlink_component(repo, CANONICAL_REQ_REL):
        state["status"] = "symlink_escape"
        state["errors"].append(f"{CANONICAL_REQ_REL} contains a symlink component")
        return state
    if leg_exists and has_symlink_component(repo, LEGACY_REQ_REL):
        state["status"] = "symlink_escape"
        state["errors"].append(f"{LEGACY_REQ_REL} contains a symlink component")
        return state

    if can_exists and leg_exists:
        can_sha = sha256_file(canonical)
        leg_sha = sha256_file(legacy)
        if can_sha == leg_sha:
            state.update(
                status="duplicate_identical",
                path=str(canonical),
                rel_path=CANONICAL_REQ_REL,
                sha256=can_sha,
                git_tracked=git_is_tracked(repo, CANONICAL_REQ_REL) if is_git_repo(repo) else False,
            )
            state["errors"].append(
                f"duplicate identical requirements files at {CANONICAL_REQ_REL} and {LEGACY_REQ_REL}; remove {LEGACY_REQ_REL}"
            )
        else:
            state.update(status="conflict", path=str(canonical), rel_path=CANONICAL_REQ_REL, sha256=can_sha)
            state["errors"].append(
                f"divergent requirements files at {CANONICAL_REQ_REL} ({can_sha[:12]}) and {LEGACY_REQ_REL} ({leg_sha[:12]})"
            )
        return state

    target_rel = ""
    if can_exists:
        target_rel = CANONICAL_REQ_REL
        state["status"] = "canonical"
    elif leg_exists:
        target_rel = LEGACY_REQ_REL
        state["status"] = "legacy_root"
    else:
        return state

    target = repo / target_rel
    text = target.read_text(encoding="utf-8", errors="replace")
    state["path"] = str(target)
    state["rel_path"] = target_rel
    state["sha256"] = sha256_text(text)
    state["git_tracked"] = git_is_tracked(repo, target_rel) if is_git_repo(repo) else False

    try:
        fm, _ = parse_frontmatter_strict(text)
        enforce = str(fm.get("enforce_mode", "bootstrap")).strip().lower()
        state["mode"] = enforce if enforce in ("bootstrap", "strict") else "bootstrap"
        loc_policy = str(fm.get("location_policy", "canonical")).strip().lower()
        state["location_policy"] = loc_policy
        if target_rel == LEGACY_REQ_REL and (loc_policy != "root-legacy" or not str(fm.get("legacy_reason", "")).strip()):
            state["errors"].append(
                "root REQUIREMENTS.md requires location_policy: root-legacy and non-empty legacy_reason"
            )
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

    errors, info = validate_requirements_file(repo, target, require_tracked=not args.allow_untracked)
    out = {"ok": not errors, "path": info["path"], "sha256": info["sha256"], "ids": info["ids"], "errors": errors}
    if args.format == "json":
        print(json.dumps(out, indent=2, sort_keys=True))
    else:
        if errors:
            emit_stderr_digest("validate", errors)
        else:
            print(f"ok: {target} ({len(info['ids'])} ids, sha256={info['sha256'][:12]})")
    return EXIT_FAIL if errors else EXIT_OK


def _match_any_glob(path: str, globs: list[str]) -> bool:
    for g in globs:
        if fnmatch.fnmatch(path, g) or (g.endswith("/**") and path.startswith(g[:-2])):
            return True
    return False


def cmd_query(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    state = resolve_requirements_state(repo)
    if state["status"] == "missing":
        out = {"status": "missing", "mode": "bootstrap", "requirements": [], "components": {}}
        if args.format == "json":
            print(json.dumps(out, indent=2, sort_keys=True))
        elif args.format == "yaml":
            print(dump_yaml(out))
        else:
            print("REQUIREMENTS: bootstrap (missing)")
        return EXIT_OK
    if state["status"] in ("conflict", "duplicate_identical", "symlink_escape", "schema_invalid"):
        emit_stderr_digest("query", state["errors"])
        return EXIT_FAIL

    text = Path(state["path"]).read_text(encoding="utf-8", errors="replace")
    try:
        _, contract = extract_requirements_contract(text)
    except YamlError as exc:
        emit_stderr_digest("query", [str(exc)])
        return EXIT_FAIL

    paths = parse_csv_arg(args.paths)
    if args.diff:
        paths.extend(git_changed_files(repo, args.diff))
    comp_filter = set(parse_csv_arg(args.component))
    id_filter = set(parse_csv_arg(args.ids))

    components = contract.get("components") or {}
    matched_comps: dict[str, Any] = {}
    if isinstance(components, dict):
        for name, cfg in components.items():
            if not isinstance(cfg, dict):
                continue
            globs = [str(g) for g in (cfg.get("paths") or cfg.get("globs") or [])]
            if comp_filter and name not in comp_filter:
                continue
            if paths and globs and not any(_match_any_glob(p, globs) for p in paths):
                continue
            matched_comps[name] = cfg

    reqs = contract.get("requirements") or []
    matched_reqs: list[dict[str, Any]] = []
    if isinstance(reqs, list):
        for r in reqs:
            if not isinstance(r, dict):
                continue
            rid = str(r.get("id", ""))
            if id_filter and rid not in id_filter:
                continue
            if (
                (comp_filter or paths)
                and r.get("component")
                and str(r["component"]) not in matched_comps
                and not rid.startswith(("SYS-", "NG-"))
            ):
                # Always keep SYS-* and NG-* active.
                continue
            matched_reqs.append(r)

    payload: dict[str, Any] = {
        "path": state["rel_path"],
        "sha256": state["sha256"],
        "mode": state["mode"],
        "requirements": matched_reqs,
        "components": matched_comps,
    }
    if args.compact:
        lines = [f"REQUIREMENTS ({state['rel_path']} sha256={state['sha256'][:12]} mode={state['mode']}):"]
        for r in matched_reqs:
            summary = str(r.get("statement") or r.get("title") or r.get("summary") or "").strip()
            lines.append(f"- {r.get('id')}: {summary}")
        print("\n".join(lines))
    elif args.format == "yaml":
        print(dump_yaml(payload))
    else:
        print(json.dumps(payload, indent=2, sort_keys=True))
    return EXIT_OK


_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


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
    touched = _req_touched_in_git(repo, diff_range)
    if not touched:
        return [], []
    target_rev = _target_rev_from_diff_range(diff_range)
    findings: list[dict[str, Any]] = []
    for rel in touched:
        approved_shas, malformed = _approved_shas_for_target(
            repo,
            rel,
            approval_file=approval_file,
            expected_sha=expected_sha,
        )
        detail = f" (malformed proposals: {'; '.join(malformed[:2])})" if malformed else ""
        if target_rev is not None:
            cur_sha = _sha256_at_rev_or_worktree(repo, rel, target_rev)
            if not cur_sha:
                findings.append({
                    "check": "diff-guard",
                    "severity": "blocking",
                    "file": rel,
                    "line": 1,
                    "rule": "unapproved_requirements_mutation",
                    "message": f"{rel} (deleted without matching approval)",
                })
            elif cur_sha not in approved_shas:
                findings.append({
                    "check": "diff-guard",
                    "severity": "blocking",
                    "file": rel,
                    "line": 1,
                    "rule": "unapproved_requirements_mutation",
                    "message": f"{rel} (sha256={cur_sha[:12]} has no matching approved SHA{detail})",
                })
            continue

        wt_sha, wt_is_link = _worktree_blob_sha256(repo, rel)
        staged = _is_staged_change(repo, rel)
        idx_sha, idx_is_link = _staged_blob_sha256(repo, rel) if staged else (None, False)
        if wt_is_link or idx_is_link:
            findings.append({
                "check": "diff-guard",
                "severity": "blocking",
                "file": rel,
                "line": 1,
                "rule": "unapproved_requirements_mutation",
                "message": f"{rel} (symlink rejected)",
            })
            continue
        if staged and idx_sha != wt_sha:
            if not idx_sha:
                findings.append({
                    "check": "diff-guard",
                    "severity": "blocking",
                    "file": rel,
                    "line": 1,
                    "rule": "unapproved_requirements_mutation",
                    "message": f"{rel} (staged deletion without matching approval)",
                })
            elif idx_sha not in approved_shas:
                findings.append({
                    "check": "diff-guard",
                    "severity": "blocking",
                    "file": rel,
                    "line": 1,
                    "rule": "unapproved_requirements_mutation",
                    "message": f"{rel} (staged sha256={idx_sha[:12]} has no matching approved SHA{detail})",
                })
        if not wt_sha:
            findings.append({
                "check": "diff-guard",
                "severity": "blocking",
                "file": rel,
                "line": 1,
                "rule": "unapproved_requirements_mutation",
                "message": f"{rel} (deleted without matching approval)",
            })
        elif wt_sha not in approved_shas:
            findings.append({
                "check": "diff-guard",
                "severity": "blocking",
                "file": rel,
                "line": 1,
                "rule": "unapproved_requirements_mutation",
                "message": f"{rel} (sha256={wt_sha[:12]} has no matching approved SHA{detail})",
            })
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


def cmd_approve(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    state = resolve_requirements_state(repo)
    if not state["path"]:
        emit_stderr_digest("approve", ["no REQUIREMENTS.md found to approve"])
        return EXIT_FAIL
    target = Path(state["path"])
    sha = sha256_file(target)
    slug = re.sub(r"[^a-z0-9-]+", "-", (args.slug or f"approve-{sha[:8]}").lower()).strip("-") or f"approve-{sha[:8]}"
    out_path = repo / PROPOSALS_DIR_REL / f"{slug}.yaml"
    doc = {
        "schema": "requirements-approval.v1",
        "status": "approved",
        "target_path": state["rel_path"],
        "approved_sha256": sha,
        "approved_by": args.by or "owner",
        "approval_ref": args.ref or "direct-owner-cli",
    }
    if not args.dry_run:
        atomic_write_text(out_path, dump_yaml(doc) + "\n")
    result = {"ok": True, "path": str(out_path), "approved_sha256": sha, "dry_run": bool(args.dry_run)}
    print(json.dumps(result, indent=2, sort_keys=True) if args.format == "json" else f"approved {state['rel_path']} ({sha[:12]}) -> {out_path}")
    return EXIT_OK


def _replace_yaml_contract_block(text: str, new_yaml: str) -> str:
    """Replace the single fenced yaml contract block while preserving surrounding prose."""
    normalized = text.replace("\r\n", "\n")
    m_sec = re.search(r"(?ms)^##\s+Canonical Contract\s*$(.*?)(?=^##\s|\Z)", normalized)
    if m_sec:
        sec_start = m_sec.start(1)
        sec_text = m_sec.group(1)
        matches = list(_FENCED_YAML_RE.finditer(sec_text))
        if len(matches) != 1:
            raise YamlError(f"expected exactly 1 fenced yaml contract block, found {len(matches)}")
        m = matches[0]
        abs_start = sec_start + m.start(1)
        abs_end = sec_start + m.end(1)
    else:
        matches = list(_FENCED_YAML_RE.finditer(normalized))
        if len(matches) != 1:
            raise YamlError(f"expected exactly 1 fenced yaml contract block, found {len(matches)}")
        m = matches[0]
        abs_start = m.start(1)
        abs_end = m.end(1)
    return normalized[:abs_start] + new_yaml + normalized[abs_end:]


def _replace_frontmatter_block(text: str, new_fm: dict[str, Any]) -> str:
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        raise YamlError("missing opening YAML frontmatter delimiter '---'")
    lines = normalized.split("\n")
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise YamlError("missing closing YAML frontmatter delimiter '---'")
    body = "\n".join(lines[end_idx + 1 :])
    return "---\n" + dump_yaml(new_fm) + "\n---\n" + body


def _merge_requirement_entries(
    existing: list[Any],
    proposal: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[str], list[str], list[str]]:
    """Merge remove/requirements/add/update lists from proposal into existing entries."""
    entries: list[dict[str, Any]] = [dict(e) for e in existing if isinstance(e, dict)]
    index_by_id: dict[str, int] = {}
    for idx, e in enumerate(entries):
        rid = str(e.get("id", "")).strip()
        if rid:
            index_by_id[rid] = idx

    removed_ids: list[str] = []
    added_ids: list[str] = []
    updated_ids: list[str] = []

    raw_remove = proposal.get("remove")
    if raw_remove is not None:
        if not isinstance(raw_remove, list):
            raise YamlError("proposal.remove must be a list")
        remove_set: set[str] = set()
        for item in raw_remove:
            if isinstance(item, dict):
                rid = str(item.get("id", "")).strip()
            else:
                rid = str(item).strip()
            if rid:
                remove_set.add(rid)
        if remove_set:
            kept: list[dict[str, Any]] = []
            for e in entries:
                rid = str(e.get("id", "")).strip()
                if rid in remove_set:
                    removed_ids.append(rid)
                else:
                    kept.append(e)
            entries = kept
            index_by_id = {
                str(e.get("id", "")).strip(): idx
                for idx, e in enumerate(entries)
                if str(e.get("id", "")).strip()
            }

    for key in ("requirements", "add", "update"):
        raw_items = proposal.get(key)
        if raw_items is None:
            continue
        if not isinstance(raw_items, list):
            raise YamlError(f"proposal.{key} must be a list")
        for idx, item in enumerate(raw_items):
            if not isinstance(item, dict):
                raise YamlError(f"proposal.{key}[{idx}] must be a mapping")
            rid = str(item.get("id", "")).strip()
            if not rid:
                raise YamlError(f"proposal.{key}[{idx}].id is required")
            if rid in index_by_id:
                pos = index_by_id[rid]
                merged = dict(entries[pos])
                merged.update(item)
                entries[pos] = merged
                if rid not in updated_ids:
                    updated_ids.append(rid)
            else:
                entries.append(dict(item))
                index_by_id[rid] = len(entries) - 1
                if rid not in added_ids:
                    added_ids.append(rid)

    return entries, added_ids, updated_ids, removed_ids


def cmd_apply_proposal(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        emit_stderr_digest("apply-proposal", [f"repo not found: {repo}"])
        return EXIT_TEMPFAIL

    prop_arg = Path(args.proposal)
    if prop_arg.is_absolute():
        proposal_path = prop_arg
    else:
        cand = repo / prop_arg
        proposal_path = cand if cand.exists() else prop_arg.resolve()
    if not proposal_path.is_file():
        emit_stderr_digest("apply-proposal", [f"proposal file not found: {proposal_path}"])
        return EXIT_FAIL

    try:
        proposal = parse_yaml_strict(proposal_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, YamlError) as exc:
        emit_stderr_digest("apply-proposal", [f"invalid proposal YAML {proposal_path}: {exc}"])
        return EXIT_FAIL
    if not isinstance(proposal, dict):
        emit_stderr_digest("apply-proposal", ["proposal file must be a YAML mapping"])
        return EXIT_FAIL

    state = resolve_requirements_state(repo)
    if state["status"] in ("conflict", "duplicate_identical", "symlink_escape", "schema_invalid"):
        emit_stderr_digest("apply-proposal", state["errors"])
        return EXIT_FAIL

    bootstrapped = state["status"] == "missing"
    if bootstrapped:
        rel_target = CANONICAL_REQ_REL
        target = repo / rel_target
        fm: dict[str, Any] = {
            "schema": "requirements.v1",
            "enforce_mode": str(proposal.get("enforce_mode") or "bootstrap"),
            "location_policy": "canonical",
        }
        if proposal.get("ratified_by"):
            fm["ratified_by"] = str(proposal["ratified_by"]).strip()
        contract: dict[str, Any] = {"requirements": [], "components": {}}
        existing_text = ""
        fm_changed = True
    else:
        rel_target = state["rel_path"]
        target = Path(state["path"])
        existing_text = target.read_text(encoding="utf-8", errors="replace")
        try:
            fm, contract = extract_requirements_contract(existing_text)
        except YamlError as exc:
            emit_stderr_digest("apply-proposal", [f"cannot parse existing {rel_target}: {exc}"])
            return EXIT_FAIL
        fm = dict(fm)
        fm_changed = False
        if proposal.get("enforce_mode") is not None:
            fm["enforce_mode"] = str(proposal["enforce_mode"]).strip()
            fm_changed = True
        if proposal.get("ratified_by") is not None:
            fm["ratified_by"] = str(proposal["ratified_by"]).strip()
            fm_changed = True

    def _build_proposal_text() -> tuple[str, list[str], list[str], list[str]]:
        raw_reqs = contract.get("requirements")
        if raw_reqs is None:
            raw_reqs = []
        if not isinstance(raw_reqs, list):
            raise YamlError("existing contract.requirements must be a list")
        merged_reqs, added, updated, removed = _merge_requirement_entries(raw_reqs, proposal)
        new_contract = dict(contract)
        new_contract["requirements"] = merged_reqs

        if "components" in proposal:
            prop_comps = proposal.get("components")
            if not isinstance(prop_comps, dict):
                raise YamlError("proposal.components must be a mapping")
            cur_comps = new_contract.get("components")
            if cur_comps is None:
                cur_comps = {}
            if not isinstance(cur_comps, dict):
                raise YamlError("existing contract.components must be a mapping")
            merged_comps = dict(cur_comps)
            for cname, cval in prop_comps.items():
                if isinstance(cval, dict) and isinstance(merged_comps.get(cname), dict):
                    mc = dict(merged_comps[cname])
                    mc.update(cval)
                    merged_comps[cname] = mc
                else:
                    merged_comps[cname] = cval
            new_contract["components"] = merged_comps

        extra_body = proposal.get("body") if proposal.get("body") is not None else proposal.get("markdown")
        extra_md = ""
        if extra_body is not None:
            if not isinstance(extra_body, str):
                raise YamlError("proposal.body/markdown must be a string")
            extra_md = extra_body.strip()

        new_yaml = dump_yaml(new_contract)
        if bootstrapped:
            title = str(proposal.get("title") or "Requirements").strip()
            parts = [
                "---",
                dump_yaml(fm),
                "---",
                "",
                f"# {title}",
                "",
                "## Canonical Contract",
                "",
                "```yaml",
                new_yaml,
                "```",
            ]
            if extra_md:
                parts.extend(["", extra_md])
            rendered = "\n".join(parts) + "\n"
        else:
            rendered = _replace_yaml_contract_block(existing_text, new_yaml)
            if fm_changed:
                rendered = _replace_frontmatter_block(rendered, fm)
            if extra_md:
                base = rendered.rstrip("\n")
                rendered = f"{base}\n\n{extra_md}\n"
            elif not rendered.endswith("\n"):
                rendered += "\n"
        return rendered, added, updated, removed

    try:
        new_text, added_ids, updated_ids, removed_ids = _build_proposal_text()
    except YamlError as exc:
        emit_stderr_digest("apply-proposal", [str(exc)])
        return EXIT_FAIL

    # Validate candidate before any atomic write.
    with tempfile.TemporaryDirectory(prefix="gc-req-validate-") as td:
        cand_path = Path(td) / ".requirements-candidate.md"
        cand_path.write_text(new_text, encoding="utf-8")
        errors, info = validate_requirements_file(repo, cand_path, require_tracked=False)
    if errors:
        emit_stderr_digest("apply-proposal", errors)
        return EXIT_FAIL

    new_sha = sha256_text(new_text)
    approver = (args.by or str(proposal.get("approved_by") or "") or str(proposal.get("ratified_by") or "") or "owner").strip()
    approval_ref = (args.ref or str(proposal.get("approval_ref") or "") or "apply-proposal-cli").strip()

    updated_proposal = dict(proposal)
    if str(updated_proposal.get("schema") or "").strip() not in ("requirements-approval.v1", "requirements.proposal.v1"):
        updated_proposal["schema"] = "requirements-approval.v1"
    updated_proposal["status"] = "approved"
    updated_proposal["target_path"] = rel_target
    updated_proposal["approved_sha256"] = new_sha
    updated_proposal["approved_by"] = approver
    updated_proposal["approval_ref"] = approval_ref

    proposals_dir = (repo / PROPOSALS_DIR_REL).resolve()
    prop_resolved = proposal_path.resolve()
    approval_path = prop_resolved
    extra_approval_path: Path | None = None
    if prop_resolved.parent != proposals_dir or prop_resolved.suffix != ".yaml":
        slug = re.sub(r"[^a-z0-9-]+", "-", proposal_path.stem.lower()).strip("-") or f"approve-{new_sha[:8]}"
        extra_approval_path = repo / PROPOSALS_DIR_REL / f"{slug}.yaml"
        approval_path = extra_approval_path

    if not args.dry_run:
        atomic_write_text(target, new_text)
        atomic_write_text(proposal_path, dump_yaml(updated_proposal) + "\n")
        if extra_approval_path is not None:
            approval_doc = {
                "schema": "requirements-approval.v1",
                "status": "approved",
                "target_path": rel_target,
                "approved_sha256": new_sha,
                "approved_by": approver,
                "approval_ref": approval_ref,
            }
            atomic_write_text(extra_approval_path, dump_yaml(approval_doc) + "\n")

    result = {
        "ok": True,
        "path": str(target),
        "rel_path": rel_target,
        "proposal_path": str(proposal_path),
        "approval_path": str(approval_path),
        "approved_sha256": new_sha,
        "bootstrapped": bootstrapped,
        "added": added_ids,
        "updated": updated_ids,
        "removed": removed_ids,
        "ids": info["ids"],
        "dry_run": bool(args.dry_run),
    }
    if args.format == "json":
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        action = "bootstrapped" if bootstrapped else "updated"
        prefix = "dry-run: would have " if args.dry_run else ""
        print(
            f"{prefix}{action} {rel_target} (sha256={new_sha[:12]}, "
            f"added={len(added_ids)}, updated={len(updated_ids)}, removed={len(removed_ids)}) -> {approval_path}"
        )
    return EXIT_OK


def cmd_migrate(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    legacy = repo / LEGACY_REQ_REL
    canonical = repo / CANONICAL_REQ_REL
    if canonical.exists() and not legacy.exists():
        print(json.dumps({"ok": True, "action": "noop", "path": CANONICAL_REQ_REL}) if args.format == "json" else "already canonical")
        return EXIT_OK
    if not legacy.exists():
        emit_stderr_digest("migrate", ["no root REQUIREMENTS.md found to migrate"])
        return EXIT_FAIL
    if canonical.exists():
        emit_stderr_digest("migrate", [f"both {LEGACY_REQ_REL} and {CANONICAL_REQ_REL} exist; resolve conflict manually"])
        return EXIT_FAIL
    if args.apply:
        canonical.parent.mkdir(parents=True, exist_ok=True)
        if is_git_repo(repo) and git_is_tracked(repo, LEGACY_REQ_REL):
            git_run(repo, "mv", LEGACY_REQ_REL, CANONICAL_REQ_REL, check=True)
        else:
            os.replace(legacy, canonical)
        msg = f"migrated {LEGACY_REQ_REL} -> {CANONICAL_REQ_REL}"
    else:
        msg = f"dry-run: would move {LEGACY_REQ_REL} -> {CANONICAL_REQ_REL} (pass --apply to execute)"
    print(json.dumps({"ok": True, "applied": bool(args.apply), "from": LEGACY_REQ_REL, "to": CANONICAL_REQ_REL}) if args.format == "json" else msg)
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
    # Real bead IDs are usually mixed consonant-heavy tokens or contain digits.
    if any(ch.isdigit() for ch in right):
        return True
    vowels = sum(1 for ch in right if ch in "aeiou")
    return vowels <= 1 and len(right) >= 4


def _load_canonical_allow_ids(repo: Path) -> set[str]:
    state = resolve_requirements_state(repo)
    if not state["path"] or state["status"] in ("conflict", "schema_invalid", "symlink_escape"):
        return set()
    try:
        _, info = validate_requirements_file(repo, Path(state["path"]), require_tracked=False)
        return set(info["ids"])
    except OSError:
        return set()


def _scan_text_for_provenance(
    rel_path: str,
    lines: list[tuple[int, str]],
    allow_ids: set[str],
    allow_prefixes: list[str],
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    # Exempt workflow/requirements/plan artifacts themselves from provenance noise.
    if rel_path.startswith("plans/") or rel_path in (CANONICAL_REQ_REL, LEGACY_REQ_REL):
        return findings
    for lineno, text in lines:
        for m in _EXPLICIT_WORKFLOW_ID_RE.finditer(text):
            tok = m.group(0)
            prefix = tok.split("-", 1)[0]
            if tok in allow_ids or prefix in allow_prefixes:
                continue
            findings.append({"check": "provenance", "severity": "blocking", "file": rel_path, "line": lineno, "rule": "workflow_id", "message": f"leaked workflow ID {tok!r}"})
        if _PLANS_REF_RE.search(text) and not rel_path.endswith((".gitignore", ".gc-hygiene.toml")):
            findings.append({"check": "provenance", "severity": "blocking", "file": rel_path, "line": lineno, "rule": "plans_ref", "message": "tracked file references ephemeral plans/ or {artifact_root}/"})
        if _AI_CHATTER_RE.search(text):
            findings.append({"check": "provenance", "severity": "blocking", "file": rel_path, "line": lineno, "rule": "ai_chatter", "message": "AI meta-chatter phrase detected"})
        for m in _BEAD_LIKE_RE.finditer(text):
            tok = m.group(0)
            if tok in allow_ids or m.group(1) in allow_prefixes:
                continue
            # Ignore URLs and git SHAs/versions like v1-beta or utf-8.
            if _looks_like_bead_id(tok):
                findings.append({"check": "provenance", "severity": "blocking", "file": rel_path, "line": lineno, "rule": "bead_id", "message": f"possible bead ID leak {tok!r}"})
    return findings


def _collect_full_repo_files(repo: Path, ignore_paths: list[str]) -> list[str]:
    out: list[str] = []
    for root, dirs, files in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for fname in sorted(files):
            p = Path(root) / fname
            rel = p.relative_to(repo).as_posix()
            if ignore_paths and _match_any_glob(rel, ignore_paths):
                continue
            out.append(rel)
    return out


def _read_lines_numbered(path: Path) -> list[tuple[int, str]]:
    try:
        raw = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    return [(i + 1, ln) for i, ln in enumerate(raw.splitlines())]


def run_provenance(repo: Path, diff_range: str | None, full: bool, explicit_files: list[str]) -> list[dict[str, Any]]:
    cfg = load_hygiene_config(repo)
    allow_ids = _load_canonical_allow_ids(repo)
    allow_prefixes = [str(p) for p in cfg["allow_id_prefixes"]]
    ignore = cfg["ignore_paths"]
    findings: list[dict[str, Any]] = []

    if full or explicit_files:
        targets = explicit_files or _collect_full_repo_files(repo, ignore)
        for rel in targets:
            if ignore and _match_any_glob(rel, ignore):
                continue
            p = repo / rel
            if not p.is_file():
                continue
            findings.extend(_scan_text_for_provenance(rel, _read_lines_numbered(p), allow_ids, allow_prefixes))
    else:
        added = git_added_lines_by_file(repo, diff_range)
        for rel, lines in added.items():
            if ignore and _match_any_glob(rel, ignore):
                continue
            findings.extend(_scan_text_for_provenance(rel, lines, allow_ids, allow_prefixes))
    return findings


_UNSOLICITED_DOC_DIRS = (
    "docs/solutions/",
    "docs/brainstorms/",
    "docs/plans/",
    "docs/residual-review-findings/",
)
_EXEMPT_DOCS = {
    "README.md",
    "AGENTS.md",
    "CLAUDE.md",
    "CONTRIBUTING.md",
    "LICENSE",
    "baseline.txt",
    CANONICAL_REQ_REL,
    LEGACY_REQ_REL,
}


def run_doc_bloat(repo: Path, diff_range: str | None, full: bool, explicit_files: list[str]) -> list[dict[str, Any]]:
    cfg = load_hygiene_config(repo)
    exempt = _EXEMPT_DOCS | set(cfg["exempt_doc_paths"])
    allow_dirs = set(cfg["allow_doc_dirs"])
    findings: list[dict[str, Any]] = []

    targets = explicit_files or (_collect_full_repo_files(repo, cfg["ignore_paths"]) if full else git_changed_files(repo, diff_range))
    for rel in targets:
        if rel in exempt or Path(rel).name in ("baseline.txt",):
            continue
        if cfg["ignore_paths"] and _match_any_glob(rel, cfg["ignore_paths"]):
            continue
        for d in _UNSOLICITED_DOC_DIRS:
            if d in allow_dirs:
                continue
            if rel.startswith(d):
                findings.append({"check": "doc-bloat", "severity": "blocking", "file": rel, "line": 1, "rule": "unsolicited_doc_dir", "message": f"unsolicited documentation directory {d}"})
                break
        if (
            rel.startswith("docs/archive/")
            and not cfg["include_archive"]
            and "docs/archive/" not in allow_dirs
            and rel != "docs/archive/README.md"
        ):
            findings.append({"check": "doc-bloat", "severity": "advisory", "file": rel, "line": 1, "rule": "archive_hoarding", "message": "new/changed file under docs/archive/ without opt-in"})
    # Check plans/ gitignore preflight when plans/ exists.
    if (
        (repo / "plans").exists()
        and is_git_repo(repo)
        and not git_is_ignored(repo, "plans/")
        and not git_is_ignored(repo, "plans/_probe")
    ):
        findings.append({"check": "doc-bloat", "severity": "blocking", "file": ".gitignore", "line": 1, "rule": "plans_not_gitignored", "message": "plans/ directory exists but is not gitignored"})
    # Check doc line growth on diff.
    if not full and is_git_repo(repo):
        added = git_added_lines_by_file(repo, diff_range)
        limit = cfg["max_doc_line_growth"]
        for rel, lines in added.items():
            if rel in exempt or not rel.lower().endswith((".md", ".rst", ".txt")):
                continue
            if len(lines) > limit:
                findings.append({"check": "doc-bloat", "severity": "advisory", "file": rel, "line": 1, "rule": "doc_line_inflation", "message": f"added {len(lines)} doc lines (> threshold {limit})"})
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
    s = line.lstrip()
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
        c = _find_line_comment(line, "//")
        if c is not None:
            return c
        if "/*" in s:
            m = re.search(r"/\*(.*?)(?:\*/|$)", line)
            return m.group(1).strip() if m else None
        return None
    if ext in _COMMENT_FAMILIES["semi"]:
        return _find_line_comment(line, ";")
    if ext in _COMMENT_FAMILIES["dash"]:
        return _find_line_comment(line, "--")
    if ext in _COMMENT_FAMILIES["html"]:
        m = re.search(r"<!--(.*?)-->", line)
        return m.group(1).strip() if m else None
    return None


def _find_line_comment(line: str, marker: str) -> str | None:
    in_sq = False
    in_dq = False
    mlen = len(marker)
    i = 0
    n = len(line)
    while i < n:
        c = line[i]
        if in_sq:
            if c == "\\":
                i += 2
                continue
            if c == "'":
                in_sq = False
        elif in_dq:
            if c == "\\":
                i += 2
                continue
            if c == '"':
                in_dq = False
        else:
            if c == "'":
                in_sq = True
            elif c == '"':
                in_dq = True
            elif line[i : i + mlen] == marker:
                # Ignore URL schemes like http:// or https://
                if marker == "//" and i > 0 and line[i - 1] == ":":
                    i += mlen
                    continue
                return line[i + mlen :].strip()
        i += 1
    return None


def run_comments(repo: Path, diff_range: str | None, full: bool, explicit_files: list[str]) -> list[dict[str, Any]]:
    cfg = load_hygiene_config(repo)
    custom_styles = {str(k): str(v) for k, v in cfg["comment_styles"].items()}
    ignore = cfg["ignore_paths"]
    findings: list[dict[str, Any]] = []

    def check_file(rel: str, lines: list[tuple[int, str]]) -> None:
        if ignore and _match_any_glob(rel, ignore):
            return
        ext = Path(rel).suffix.lower()
        for lineno, line in lines:
            comment = _extract_comment_text(ext, line, custom_styles)
            if not comment or _DIRECTIVE_RE.search(comment):
                continue
            if re.search(r"copyright|license", comment, re.IGNORECASE):
                continue
            m = _BAD_COMMENT_RE.search(comment)
            if m:
                findings.append({
                    "check": "comments",
                    "severity": "blocking",
                    "file": rel,
                    "line": lineno,
                    "rule": "comment_hygiene",
                    "message": f"hack-justifying/hedging/AI comment ({m.group(0)!r})",
                })

    if full or explicit_files:
        for rel in (explicit_files or _collect_full_repo_files(repo, ignore)):
            p = repo / rel
            if p.is_file():
                check_file(rel, _read_lines_numbered(p))
    else:
        for rel, lines in git_added_lines_by_file(repo, diff_range).items():
            check_file(rel, lines)
    return findings


_DEFAULT_PATH_EXTS = (
    "md|rst|txt|py|sh|bash|go|rs|ts|tsx|js|jsx|mjs|cjs|c|h|cc|cpp|hpp|zig|"
    "toml|yaml|yml|json|sql|lua|asm|s|bzl|buck|cmake|mk|css|html|xml|proto|tf|hcl"
)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
_BACKTICK_RE = re.compile(r"`([^`\n]+)`")


def _slugify_heading(text: str) -> str:
    s = re.sub(r"`([^`]*)`", r"\1", text.strip().lower())
    s = re.sub(r"[^\w\s-]", "", s)
    s = re.sub(r"\s+", "-", s.strip())
    return s


def _collect_md_anchors(path: Path) -> set[str]:
    anchors: set[str] = set()
    in_fence = False
    for _, line in _read_lines_numbered(path):
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = re.match(r"^#{1,6}\s+(.+)$", stripped)
        if m:
            anchors.add(_slugify_heading(m.group(1)))
    return anchors


def run_stale_refs(repo: Path, diff_range: str | None, full: bool, explicit_files: list[str]) -> list[dict[str, Any]]:
    cfg = load_hygiene_config(repo)
    ignore = cfg["ignore_paths"]
    extra_exts = [e.lstrip(".").lower() for e in cfg["path_extensions"]]
    ext_alt = _DEFAULT_PATH_EXTS + ("|" + "|".join(re.escape(e) for e in extra_exts) if extra_exts else "")
    backtick_path_re = re.compile(rf"^(?:\./)?((?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+|\.?[A-Za-z0-9_-]+\.(?:{ext_alt}))$")

    if explicit_files:
        targets = explicit_files
    elif full:
        targets = [r for r in _collect_full_repo_files(repo, ignore) if r.lower().endswith(".md")]
    else:
        targets = [r for r in git_changed_files(repo, diff_range) if r.lower().endswith(".md")]

    findings: list[dict[str, Any]] = []
    anchor_cache: dict[Path, set[str]] = {}

    for rel in targets:
        if ignore and _match_any_glob(rel, ignore):
            continue
        md_path = repo / rel
        if not md_path.is_file():
            continue
        in_fence = False
        for lineno, line in _read_lines_numbered(md_path):
            stripped = line.lstrip()
            if stripped.startswith(("```", "~~~")):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            # Markdown links
            for m in _MD_LINK_RE.finditer(line):
                label, target = m.group(1).strip(), m.group(2).strip()
                if target.startswith(("http://", "https://", "mailto:", "file://", "conversation://", "data:")):
                    continue
                if "#" in target:
                    fpath_part, anchor = target.split("#", 1)
                else:
                    fpath_part, anchor = target, ""
                if fpath_part == "":
                    resolved = md_path
                else:
                    resolved = (md_path.parent / fpath_part).resolve()
                    if not resolved.exists():
                        findings.append({
                            "check": "stale-refs",
                            "severity": "blocking",
                            "file": rel,
                            "line": lineno,
                            "rule": "broken_link",
                            "message": f"broken link target {target!r}",
                        })
                        continue
                    if label.endswith("/") and resolved.is_file():
                        findings.append({
                            "check": "stale-refs",
                            "severity": "blocking",
                            "file": rel,
                            "line": lineno,
                            "rule": "dir_label_to_file",
                            "message": f"directory label {label!r} points to file {target!r}",
                        })
                if anchor and resolved.is_file() and resolved.suffix.lower() == ".md":
                    if resolved not in anchor_cache:
                        anchor_cache[resolved] = _collect_md_anchors(resolved)
                    if anchor.lower() not in anchor_cache[resolved]:
                        findings.append({
                            "check": "stale-refs",
                            "severity": "blocking",
                            "file": rel,
                            "line": lineno,
                            "rule": "broken_anchor",
                            "message": f"broken heading anchor '#{anchor}' in {resolved.name}",
                        })
            # Backticked repo paths (only obvious paths with `/` to minimize FPs)
            for m in _BACKTICK_RE.finditer(line):
                tok = m.group(1).strip()
                if any(ch in tok for ch in (" ", "<", ">", "*", "{", "}", "$", "|", ":")):
                    continue
                if "/" not in tok:
                    continue
                if tok.startswith(("http://", "https://", "plans/", "refs/")):
                    continue
                if not backtick_path_re.match(tok):
                    continue
                clean = tok.rstrip("/")
                if not (repo / clean).exists() and not (md_path.parent / clean).exists():
                    findings.append({
                        "check": "stale-refs",
                        "severity": "advisory",
                        "file": rel,
                        "line": lineno,
                        "rule": "dead_path_ref",
                        "message": f"backticked path does not exist: {tok!r}",
                    })
    return findings


def _check_commit_message(msg: str, allow_ids: set[str], allow_prefixes: list[str], label: str) -> list[dict[str, Any]]:
    lines = [(i + 1, ln) for i, ln in enumerate(msg.splitlines())]
    findings = _scan_text_for_provenance(label, lines, allow_ids, allow_prefixes)
    for f in findings:
        f["check"] = "commits"
    return findings


def run_commits(repo: Path, diff_range: str | None, message: str | None, message_file: Path | None) -> list[dict[str, Any]]:
    cfg = load_hygiene_config(repo)
    allow_ids = _load_canonical_allow_ids(repo)
    allow_prefixes = [str(p) for p in cfg["allow_id_prefixes"]]
    findings: list[dict[str, Any]] = []

    if message is not None:
        return _check_commit_message(message, allow_ids, allow_prefixes, "<commit-message>")
    if message_file is not None:
        if not message_file.is_file():
            raise OpsError(f"commit message file not found: {message_file}")
        return _check_commit_message(message_file.read_text(encoding="utf-8", errors="replace"), allow_ids, allow_prefixes, str(message_file))
    if not is_git_repo(repo):
        return findings
    rng = diff_range or "HEAD~1..HEAD"
    proc = git_run(repo, "log", "--format=%H%x00%B%x1e", rng)
    if proc.returncode != 0:
        return findings
    for raw_rec in proc.stdout.split("\x1e"):
        rec = raw_rec.strip()
        if not rec or "\x00" not in rec:
            continue
        sha, body = rec.split("\x00", 1)
        findings.extend(_check_commit_message(body, allow_ids, allow_prefixes, f"commit:{sha[:10]}"))
    return findings


def _format_findings(findings: list[dict[str, Any]], fmt: str) -> str:
    if fmt == "json":
        blocking = sum(1 for f in findings if f.get("severity") == "blocking")
        return json.dumps(
            {"ok": blocking == 0, "blocking_count": blocking, "total": len(findings), "findings": findings},
            indent=2,
            sort_keys=True,
        )
    return "\n".join(f"[{f['check']}/{f['severity']}] {f['file']}:{f['line']} {f['rule']}: {f['message']}" for f in findings)


def _emit_check_result(check_name: str, findings: list[dict[str, Any]], fmt: str, max_stderr: int, artifact_root: Path | None = None) -> int:
    blocking = [f for f in findings if f.get("severity") == "blocking"]
    if fmt == "json":
        print(_format_findings(findings, "json"))
    elif blocking:
        emit_stderr_digest(
            check_name,
            [f"{f['file']}:{f['line']} [{f['check']}/{f['rule']}] {f['message']}" for f in blocking],
            max_bytes=max_stderr,
            artifact_root=artifact_root,
            overflow_name=f"{check_name}.log",
        )
    elif findings:
        print(f"{check_name}: ok ({len(findings)} advisory)")
    else:
        print(f"{check_name}: ok")
    return EXIT_FAIL if blocking else EXIT_OK


def cmd_provenance(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    try:
        findings = run_provenance(repo, resolve_diff_range(repo, args.diff, args.base_sha, args.head_sha), args.full, parse_csv_arg(args.files))
    except OpsError as exc:
        emit_stderr_digest("provenance", [str(exc)])
        return EXIT_TEMPFAIL
    return _emit_check_result("provenance", findings, args.format, args.max_stderr)


def cmd_doc_bloat(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    try:
        findings = run_doc_bloat(repo, resolve_diff_range(repo, args.diff, args.base_sha, args.head_sha), args.full, parse_csv_arg(args.files))
    except OpsError as exc:
        emit_stderr_digest("doc-bloat", [str(exc)])
        return EXIT_TEMPFAIL
    return _emit_check_result("doc-bloat", findings, args.format, args.max_stderr)


def cmd_comments(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    try:
        findings = run_comments(repo, resolve_diff_range(repo, args.diff, args.base_sha, args.head_sha), args.full, parse_csv_arg(args.files))
    except OpsError as exc:
        emit_stderr_digest("comments", [str(exc)])
        return EXIT_TEMPFAIL
    return _emit_check_result("comments", findings, args.format, args.max_stderr)


def cmd_stale_refs(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    try:
        findings = run_stale_refs(repo, args.diff, args.full, parse_csv_arg(args.files))
    except OpsError as exc:
        emit_stderr_digest("stale-refs", [str(exc)])
        return EXIT_TEMPFAIL
    return _emit_check_result("stale-refs", findings, args.format, args.max_stderr)


def cmd_commits(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    try:
        msg_file = Path(args.message_file) if args.message_file else None
        findings = run_commits(repo, args.diff, args.message, msg_file)
    except OpsError as exc:
        emit_stderr_digest("commits", [str(exc)])
        return EXIT_TEMPFAIL
    return _emit_check_result("commits", findings, args.format, args.max_stderr)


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
            _, req_findings = _check_requirements_approval(
                repo,
                diff_range,
                approval_file=getattr(args, "approval", None),
                expected_sha=getattr(args, "expected_sha", None),
            )
            findings.extend(req_findings)
        bundle = args.bundle
        if bundle in ("work", "integration", "docs", "all"):
            findings.extend(run_provenance(repo, diff_range, args.full, files))
            findings.extend(run_doc_bloat(repo, diff_range, args.full, files))
        if bundle in ("work", "integration", "all"):
            findings.extend(run_comments(repo, diff_range, args.full, files))
        if bundle in ("docs", "integration", "all") or any(f.lower().endswith(".md") for f in files):
            findings.extend(run_stale_refs(repo, diff_range, args.full, files))
        if bundle in ("work", "integration", "all") and diff_range:
            findings.extend(run_commits(repo, diff_range, None, None))
        if args.strict:
            for f in findings:
                if f.get("severity") == "advisory":
                    f["severity"] = "blocking"
    except OpsError as exc:
        emit_stderr_digest("gate", [str(exc)])
        return EXIT_TEMPFAIL

    return _emit_check_result("gate", findings, args.format, args.max_stderr, artifact_root)


def cmd_audit(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        emit_stderr_digest("audit", [f"repo not found: {repo}"])
        return EXIT_TEMPFAIL
    try:
        req_state = resolve_requirements_state(repo)
        prov = run_provenance(repo, None, True, [])
        bloat = run_doc_bloat(repo, None, True, [])
        stale = run_stale_refs(repo, None, True, [])
        comments = run_comments(repo, None, True, [])
    except OpsError as exc:
        emit_stderr_digest("audit", [str(exc)])
        return EXIT_TEMPFAIL

    summary = {
        "schema": "gc.audit.v1",
        "repo": str(repo),
        "requirements": {
            "status": req_state["status"],
            "mode": req_state["mode"],
            "path": req_state["rel_path"],
            "git_tracked": req_state["git_tracked"],
            "sha256": req_state["sha256"][:12] if req_state["sha256"] else "",
            "errors": req_state["errors"],
        },
        "counts": {
            "provenance_blocking": sum(1 for f in prov if f["severity"] == "blocking"),
            "doc_bloat_blocking": sum(1 for f in bloat if f["severity"] == "blocking"),
            "stale_refs_blocking": sum(1 for f in stale if f["severity"] == "blocking"),
            "stale_refs_advisory": sum(1 for f in stale if f["severity"] == "advisory"),
            "comments_blocking": sum(1 for f in comments if f["severity"] == "blocking"),
        },
    }
    if args.format == "json" and not args.summary:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        c = summary["counts"]
        r = summary["requirements"]
        print(
            f"audit: req={r['status']}({r['mode']},tracked={r['git_tracked']}) "
            f"provenance={c['provenance_blocking']} doc_bloat={c['doc_bloat_blocking']} "
            f"stale_refs={c['stale_refs_blocking']}(+{c['stale_refs_advisory']}adv) comments={c['comments_blocking']}"
        )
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
    if vcfg:
        gates_tbl = vcfg.get("gates") if isinstance(vcfg.get("gates"), dict) else {}
        for cat in GATE_CATEGORIES:
            if cat in vcfg:
                val = vcfg[cat]
            elif cat in gates_tbl:
                val = gates_tbl[cat]
            else:
                continue
            if isinstance(val, str) and val.strip():
                _add_gate(gates, cat, val.strip(), ".gc-verify.toml")
            elif isinstance(val, list):
                for item in val:
                    if isinstance(item, str) and item.strip():
                        _add_gate(gates, cat, item.strip(), ".gc-verify.toml")
            locked.add(cat)

    # Priority 2: REQUIREMENTS.md verify commands
    req_state = resolve_requirements_state(repo)
    if req_state["path"] and req_state["status"] not in ("conflict", "schema_invalid", "symlink_escape"):
        try:
            _, contract = extract_requirements_contract(Path(req_state["path"]).read_text(encoding="utf-8", errors="replace"))
            comp_map = contract.get("components") or {}
            if isinstance(comp_map, dict):
                for name, cfg in comp_map.items():
                    if components and name not in components:
                        continue
                    if not isinstance(cfg, dict):
                        continue
                    verify = cfg.get("verify")
                    if isinstance(verify, str) and verify.strip():
                        add_if_unlocked("test", verify.strip(), f"{req_state['rel_path']}:{name}")
                    elif isinstance(verify, list):
                        for cmd in verify:
                            if isinstance(cmd, str) and cmd.strip():
                                add_if_unlocked("test", cmd.strip(), f"{req_state['rel_path']}:{name}")
                    elif isinstance(verify, dict):
                        for cat in GATE_CATEGORIES:
                            cv = verify.get(cat)
                            if isinstance(cv, str) and cv.strip():
                                add_if_unlocked(cat, cv.strip(), f"{req_state['rel_path']}:{name}")
                            elif isinstance(cv, list):
                                for cmd in cv:
                                    if isinstance(cmd, str) and cmd.strip():
                                        add_if_unlocked(cat, cmd.strip(), f"{req_state['rel_path']}:{name}")
        except (OSError, YamlError):
            pass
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
    if (repo / "Makefile").is_file():
        mk = (repo / "Makefile").read_text(encoding="utf-8", errors="ignore")
        for cat, targets in (
            ("format", ("fmt-check", "fmt")),
            ("lint", ("lint",)),
            ("typecheck", ("typecheck",)),
            ("test", ("test",)),
            ("coverage", ("coverage",)),
        ):
            for target in targets:
                if re.search(rf"(?m)^{re.escape(target)}\s*:", mk):
                    add_if_unlocked(cat, f"make {target}", f"Makefile:{target}")
                    break

    if (repo / "Justfile").is_file() or (repo / "justfile").is_file():
        jf = repo / ("Justfile" if (repo / "Justfile").is_file() else "justfile")
        jt = jf.read_text(encoding="utf-8", errors="ignore")
        for cat, targets in (
            ("format", ("fmt-check", "fmt")),
            ("lint", ("lint",)),
            ("typecheck", ("typecheck",)),
            ("test", ("test",)),
            ("coverage", ("coverage",)),
        ):
            for target in targets:
                if re.search(rf"(?m)^{re.escape(target)}(?:\s|:)", jt):
                    add_if_unlocked(cat, f"just {target}", f"{jf.name}:{target}")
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

    if (repo / "Cargo.toml").is_file():
        add_if_unlocked("format", "cargo fmt --check", "Cargo.toml")
        add_if_unlocked("lint", "cargo clippy --all-targets -- -D warnings", "Cargo.toml")
        add_if_unlocked("test", "cargo test", "Cargo.toml")

    if (repo / "go.mod").is_file():
        add_if_unlocked("format", "gofmt -l .", "go.mod")
        add_if_unlocked("lint", "go vet ./...", "go.mod")
        add_if_unlocked("test", "go test ./...", "go.mod")
        add_if_unlocked("coverage", "go test -cover ./...", "go.mod")

    if (repo / "package.json").is_file():
        try:
            pkg = json.loads((repo / "package.json").read_text(encoding="utf-8", errors="ignore"))
            scripts = pkg.get("scripts", {}) if isinstance(pkg, dict) else {}
            pm = "pnpm" if (repo / "pnpm-lock.yaml").is_file() else ("yarn" if (repo / "yarn.lock").is_file() else "npm")
            run_p = f"{pm} run"
            for cat, keys in (
                ("format", ("format:check", "fmt:check")),
                ("lint", ("lint",)),
                ("typecheck", ("typecheck", "type-check", "check:types")),
                ("test", ("test",)),
                ("coverage", ("test:coverage", "coverage")),
            ):
                for k in keys:
                    if k in scripts:
                        add_if_unlocked(cat, f"{run_p} {k}", f"package.json:{k}")
        except json.JSONDecodeError:
            notes.append("package.json could not be parsed")

    if (repo / "BUCK").is_file() or (repo / ".buckroot").is_file():
        notes.append("Buck2 manifest detected (BUCK/.buckroot)")
        if (repo / "tests").is_dir() or (repo / "BUCK").is_file():
            add_if_unlocked("test", "buck2 test //...", "BUCK")

    if (repo / "BUILD").is_file() or (repo / "BUILD.bazel").is_file():
        add_if_unlocked("test", "bazel test //...", "BUILD")

    if (repo / "CMakeLists.txt").is_file():
        add_if_unlocked("test", "ctest --output-on-failure", "CMakeLists.txt")

    if (repo / "meson.build").is_file():
        add_if_unlocked("test", "meson test", "meson.build")

    if (repo / "build.zig").is_file():
        add_if_unlocked("test", "zig build test", "build.zig")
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


def cmd_discover_gates(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        emit_stderr_digest("discover-gates", [f"repo not found: {repo}"])
        return EXIT_TEMPFAIL
    try:
        result = discover_gates_for_repo(repo, parse_csv_arg(args.components) or None)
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
        if not raw.strip():
            return None
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _is_requirements_path(path_str: str) -> bool:
    norm = path_str.replace("\\", "/").strip().lower()
    return (
        norm == LEGACY_REQ_REL.lower()
        or norm == CANONICAL_REQ_REL.lower()
        or norm.endswith("/" + CANONICAL_REQ_REL.lower())
        or (norm.endswith("/" + LEGACY_REQ_REL.lower()) and not norm.endswith("/docs/" + LEGACY_REQ_REL.lower()))
    )


def _split_shell_segments(cmd: str) -> list[list[tuple[bool, str]]]:
    """Split a shell command into segments on &&, ||, ;, |, newlines, and parens, respecting quotes.

    Returns a list of segments, each containing (is_op, value) tuples where is_op=True
    indicates a redirection operator token (e.g. '>', '>>', '<', '<<', '&>').
    """
    segments: list[list[tuple[bool, str]]] = []
    cur: list[tuple[bool, str]] = []
    word: str | None = None
    i, n = 0, len(cmd)

    def flush_word() -> None:
        nonlocal word
        if word is not None:
            cur.append((False, word))
            word = None

    def flush_seg() -> None:
        nonlocal cur
        flush_word()
        if cur:
            segments.append(cur)
            cur = []

    def _scan_quoted() -> None:
        nonlocal cur, word, i
        while i < n:
            c = cmd[i]
            if c == "\\":
                nxt = cmd[i + 1 : i + 2]
                if nxt != "\n":
                    word = (word or "") + nxt
                i += 2
            elif c == "'":
                end = cmd.index("'", i + 1)
                word = (word or "") + cmd[i + 1 : end]
                i = end + 1
            elif c == '"':
                word = word or ""
                i += 1
                while i < n and cmd[i] != '"':
                    if cmd[i] == "\\" and cmd[i + 1 : i + 2] in ("\\", '"', "$", "`", "\n"):
                        i += 1
                        if cmd[i] == "\n":
                            i += 1
                            continue
                    word += cmd[i]
                    i += 1
                if i >= n:
                    raise ValueError("unterminated quote")
                i += 1
            elif c in " \t\r":
                flush_word()
                i += 1
            elif c == "#" and word is None:
                while i < n and cmd[i] != "\n":
                    i += 1
            elif c == "\n":
                flush_seg()
                i += 1
            elif c in ";&|()":
                flush_seg()
                j = i + 1
                if c in ";&|" and j < n and cmd[j] == c:
                    j += 1
                i = j
            elif c in "<>":
                if word == "&" and c == ">":
                    word = None
                    j = i + 1
                    if j < n and cmd[j] == ">":
                        j += 1
                    cur.append((True, "&" + cmd[i:j]))
                    i = j
                elif word is not None and word.isdigit():
                    fd = word
                    word = None
                    j = i + 1
                    while j < n and cmd[j] in "<>&-":
                        j += 1
                    cur.append((True, fd + cmd[i:j]))
                    i = j
                else:
                    flush_word()
                    j = i + 1
                    while j < n and cmd[j] in "<>|&":
                        j += 1
                    cur.append((True, cmd[i:j]))
                    i = j
            else:
                word = (word or "") + c
                i += 1
        flush_seg()

    try:
        _scan_quoted()
    except ValueError:
        # Unbalanced quotes: fall back to line-based splitting so nothing is hidden.
        segments = []
        for line in cmd.split("\n"):
            if not line.strip():
                continue
            seg: list[tuple[bool, str]] = []
            for tok in re.split(r"(\s+|&&|\|\||[;|]|>>|>)", line):
                if not tok or tok.isspace():
                    continue
                if tok in ("&&", "||", ";", "|"):
                    if seg:
                        segments.append(seg)
                        seg = []
                elif tok in (">>", ">"):
                    seg.append((True, tok))
                else:
                    seg.append((False, tok.strip("\"'")))
            if seg:
                segments.append(seg)
    return segments


def _segment_words_and_redirects(seg: list[tuple[bool, str]]) -> tuple[list[str], list[str]]:
    """Separate plain argv words from output redirection targets."""
    words: list[str] = []
    redir_targets: list[str] = []
    skip_next_redir = False
    is_out_redir = False
    for is_op, val in seg:
        if is_op:
            if ">" in val:
                is_out_redir = True
                skip_next_redir = True
            elif "<" in val:
                is_out_redir = False
                skip_next_redir = True
        elif skip_next_redir:
            if is_out_redir:
                redir_targets.append(val)
            skip_next_redir = False
            is_out_redir = False
        else:
            words.append(val)
    return words, redir_targets


_HOOK_WRAPPER_WORDS = {"env", "command", "exec", "nohup", "time", "sudo", "nice"}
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
    "apply-proposal", "approve", "migrate",
    "resolve", "validate", "query", "diff-guard", "audit", "discover-gates",
    "doc-prescan", "stale-refs", "provenance", "comments", "doc-bloat", "gate",
    "receipt", "verify-anchors", "repo-map", "classify-tier", "tier",
}
_INLINE_WRITE_RE = re.compile(
    r"""(?:open\s*\([^)]*['"](?:w|a|x|wb|ab|r\+|w\+|a\+|rb\+|wb\+|ab\+)['"]|"""
    r"""mode\s*=\s*['"][wax+]|"""
    r"""\.write(?:_text|_bytes|lines)?\s*\(|"""
    r"""\.unlink\s*\(|"""
    r"""\.rename\s*\(|"""
    r"""\.replace\s*\(|"""
    r"""os\.(?:remove|unlink|rename|replace|truncate)\s*\(|"""
    r"""shutil\.(?:copy|copy2|copyfile|move)\s*\(|"""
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
        if base in _HOOK_WRAPPER_WORDS:
            i += 1
            while i < len(words) and words[i].startswith("-"):
                f = words[i]
                if (
                    (base == "nice" and f in ("-n", "--adjustment"))
                    or (base == "env" and f in ("-u", "-C", "--unset", "--chdir"))
                    or (base == "sudo" and f in ("-u", "-g", "-C", "-D", "-R", "-T", "-h", "-p", "-U"))
                ) and i + 1 < len(words):
                    i += 2
                else:
                    i += 1
            continue
        if base == "timeout":
            i += 1
            while i < len(words) and words[i].startswith("-"):
                i += 1
            if i < len(words):
                i += 1
            continue
        break
    return words[i:]


def _skip_git_globals(words: list[str], start: int, base_cwd: Path | None) -> tuple[int, Path | None]:
    """Skip git global flags after 'git' and return (subcommand_idx, effective_cwd)."""
    j = start
    git_cwd = base_cwd
    while j < len(words) and words[j].startswith("-"):
        f = words[j]
        if f == "--":
            j += 1
            break
        if f in _GIT_GLOBAL_VAL_FLAGS and j + 1 < len(words):
            if f == "-C":
                cand = Path(words[j + 1])
                git_cwd = cand if cand.is_absolute() else ((git_cwd or Path.cwd()) / cand)
            j += 2
            continue
        if f.startswith("-C") and len(f) > 2:
            val = f[2:].lstrip("=") if f.startswith("-C=") else f[2:]
            if val:
                cand = Path(val)
                git_cwd = cand if cand.is_absolute() else ((git_cwd or Path.cwd()) / cand)
            j += 1
            continue
        if f.startswith("-c") and len(f) > 2:
            j += 1
            continue
        j += 1
    return j, git_cwd


def _extract_git_commit_msg(cmd: str, repo: Path | None = None) -> str | None:
    if "git" not in cmd or "commit" not in cmd:
        return None
    msgs: list[str] = []
    for seg in _split_shell_segments(cmd):
        raw_words, _ = _segment_words_and_redirects(seg)
        words = _strip_command_wrappers(raw_words)
        if not words:
            continue
        head = Path(words[0]).name
        if head in ("sh", "bash", "dash", "zsh", "ksh"):
            j = 1
            while j < len(words) and words[j].startswith(("-", "+")):
                f = words[j]
                if f == "--":
                    break
                if f in ("-o", "+o") and j + 1 < len(words):
                    j += 2
                    continue
                if f.startswith("-") and not f.startswith("--") and "c" in f[1:] and j + 1 < len(words):
                    nested = _extract_git_commit_msg(words[j + 1], repo)
                    if nested:
                        msgs.append(nested)
                    break
                j += 1
            continue
        if head != "git":
            continue
        sub_idx, git_cwd = _skip_git_globals(words, 1, repo)
        if sub_idx >= len(words) or words[sub_idx] != "commit":
            continue

        def _read_msg_file(fpath: str, cwd: Path | None = git_cwd) -> str | None:
            try:
                p = Path(fpath)
                if not p.is_absolute():
                    p = (cwd or Path.cwd()) / p
                if p.is_file():
                    return p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return None
            return None

        j = sub_idx + 1
        end_of_opts = False
        while j < len(words):
            t = words[j]
            if end_of_opts:
                j += 1
                continue
            if t == "--":
                end_of_opts = True
                j += 1
                continue
            if t in ("-m", "--message") and j + 1 < len(words):
                msgs.append(words[j + 1])
                j += 2
                continue
            if t.startswith("--message="):
                msgs.append(t.split("=", 1)[1])
                j += 1
                continue
            if t in ("-F", "--file") and j + 1 < len(words):
                content = _read_msg_file(words[j + 1])
                if content is not None:
                    msgs.append(content)
                j += 2
                continue
            if t.startswith("--file="):
                content = _read_msg_file(t.split("=", 1)[1])
                if content is not None:
                    msgs.append(content)
                j += 1
                continue
            if t.startswith("-") and not t.startswith("--") and len(t) > 1:
                short = t[1:]
                consumed_next = False
                for k, ch in enumerate(short):
                    if ch == "m":
                        rest = short[k + 1 :]
                        if rest.startswith("="):
                            msgs.append(rest[1:])
                        elif rest:
                            msgs.append(rest)
                        elif j + 1 < len(words):
                            msgs.append(words[j + 1])
                            consumed_next = True
                        break
                    if ch == "F":
                        rest = short[k + 1 :]
                        fpath = ""
                        if rest.startswith("="):
                            fpath = rest[1:]
                        elif rest:
                            fpath = rest
                        elif j + 1 < len(words):
                            fpath = words[j + 1]
                            consumed_next = True
                        if fpath:
                            content = _read_msg_file(fpath)
                            if content is not None:
                                msgs.append(content)
                        break
                    if ch in ("C", "c", "t"):
                        if not short[k + 1 :] and j + 1 < len(words):
                            consumed_next = True
                        break
                j += 2 if consumed_next else 1
                continue
            j += 1
    return "\n\n".join(msgs) if msgs else None


def _is_sanctioned_gc_ops_segment(words: list[str]) -> bool:
    """Return True if segment runs python[3] .../gc_ops.py <safe-subcommand>."""
    if not words:
        return False
    idx = 0
    head = Path(words[0]).name.lower()
    if head in ("python", "python3") or re.fullmatch(r"python3\.\d+", head):
        idx = 1
        while idx < len(words) and words[idx].startswith("-"):
            f = words[idx]
            if f in ("-c", "-m"):
                return False
            if f in ("-W", "-X") and idx + 1 < len(words):
                idx += 2
            else:
                idx += 1
        if idx >= len(words):
            return False
    if Path(words[idx]).name != "gc_ops.py":
        return False
    sub_idx = idx + 1
    while sub_idx < len(words) and words[sub_idx].startswith("-"):
        sub_idx += 1
    return sub_idx < len(words) and words[sub_idx] in _GC_OPS_SAFE_SUBCOMMANDS


def _bash_mutates_requirements(cmd: str) -> bool:
    """Return True if any shell segment mutates REQUIREMENTS.md or docs/REQUIREMENTS.md."""
    if "requirements.md" not in cmd.lower():
        return False
    for seg in _split_shell_segments(cmd):
        seg_text = " ".join(val for _, val in seg)
        if "requirements.md" not in seg_text.lower():
            continue
        raw_words, redir_targets = _segment_words_and_redirects(seg)
        # 1. Check output redirection targets first (applies even to sanctioned commands).
        if any(_is_requirements_path(t) for t in redir_targets):
            return True
        words = _strip_command_wrappers(raw_words)
        if not words:
            continue
        # 2. Explicitly allow sanctioned gc_ops.py invocations.
        if _is_sanctioned_gc_ops_segment(words):
            continue
        head = Path(words[0]).name.lower()
        args_tail = words[1:]
        # 3. Unwrap nested shell / eval invocations.
        if head in ("sh", "bash", "dash", "zsh", "ksh"):
            j = 0
            while j < len(args_tail) and args_tail[j].startswith(("-", "+")):
                f = args_tail[j]
                if f == "--":
                    break
                if f in ("-o", "+o") and j + 1 < len(args_tail):
                    j += 2
                    continue
                if f.startswith("-") and not f.startswith("--") and "c" in f[1:] and j + 1 < len(args_tail):
                    if _bash_mutates_requirements(args_tail[j + 1]):
                        return True
                    break
                j += 1
            continue
        if head == "eval":
            if _bash_mutates_requirements(" ".join(args_tail)):
                return True
            continue
        # 4. Read-only commands are always allowed (redirects already checked above).
        if head in _REQ_RO_COMMANDS:
            continue
        # 5. git subcommands
        if head == "git":
            sub_idx, _ = _skip_git_globals(words, 1, None)
            if sub_idx >= len(words):
                continue
            subcmd = words[sub_idx].lower()
            if subcmd in _GIT_RO_SUBCOMMANDS:
                continue
            if subcmd in ("checkout", "restore", "reset", "rm", "mv", "clean") and any(
                _is_requirements_path(t) for t in words[sub_idx + 1 :]
            ):
                return True
            continue
        # 6. tee / rm / truncate / etc.
        if head in ("tee", "rm", "truncate", "unlink", "shred", "touch", "chmod", "chown", "ln", "patch", "ed", "ex", "vim", "vi", "nano"):
            if any(_is_requirements_path(t) for t in args_tail if not t.startswith("-")):
                return True
            continue
        # 7. sed -i / perl -i / ruby -i
        if head == "sed":
            has_inplace = any(
                a == "--in-place" or a.startswith("--in-place=") or (a.startswith("-") and not a.startswith("--") and "i" in a[1:])
                for a in args_tail
                if a != "--"
            )
            if has_inplace and any(_is_requirements_path(t) for t in args_tail):
                return True
            continue
        if head in ("perl", "ruby"):
            has_inplace = any(a.startswith("-") and not a.startswith("--") and "i" in a[1:] for a in args_tail)
            if has_inplace and any(_is_requirements_path(t) for t in args_tail):
                return True
            if "requirements.md" in seg_text.lower() and _INLINE_WRITE_RE.search(seg_text):
                return True
            continue
        # 8. cp / mv / install: check target (and source for mv since mv removes source).
        if head in ("cp", "mv", "install"):
            operands: list[str] = []
            target_dir = ""
            end_opts = False
            j = 0
            while j < len(args_tail):
                a = args_tail[j]
                if not end_opts:
                    if a == "--":
                        end_opts = True
                        j += 1
                        continue
                    if a in ("-t", "--target-directory") and j + 1 < len(args_tail):
                        target_dir = args_tail[j + 1]
                        j += 2
                        continue
                    if a.startswith("--target-directory="):
                        target_dir = a.split("=", 1)[1]
                        j += 1
                        continue
                    if a.startswith("-"):
                        j += 1
                        continue
                operands.append(a)
                j += 1
            if head == "mv":
                if any(_is_requirements_path(op) for op in operands):
                    return True
                if target_dir:
                    norm_td = target_dir.replace("\\", "/").rstrip("/").lower()
                    if any(Path(op).name.lower() == "requirements.md" for op in operands) and (
                        norm_td in (".", "docs") or norm_td.endswith("/docs")
                    ):
                        return True
            else:
                if target_dir:
                    norm_td = target_dir.replace("\\", "/").rstrip("/").lower()
                    if any(Path(op).name.lower() == "requirements.md" for op in operands) and (
                        norm_td in (".", "docs") or norm_td.endswith("/docs")
                    ):
                        return True
                elif len(operands) >= 2:
                    dest = operands[-1]
                    if _is_requirements_path(dest):
                        return True
                    norm_dest = dest.replace("\\", "/").rstrip("/").lower()
                    if (norm_dest in (".", "docs") or norm_dest.endswith("/docs")) and any(
                        Path(op).name.lower() == "requirements.md" for op in operands[:-1]
                    ):
                        return True
            continue
        # 9. dd of=...
        if head == "dd":
            for a in args_tail:
                if a.startswith("of=") and _is_requirements_path(a[3:]):
                    return True
            continue
        # 10. python/node inline scripts writing to REQUIREMENTS.md
        if head in ("python", "python3", "node", "deno", "bun") or re.fullmatch(r"python3\.\d+", head):
            if any(a in ("-c", "-e", "--eval") for a in args_tail) and _INLINE_WRITE_RE.search(seg_text):
                return True
            continue
    return False


def cmd_hook_pre(args: argparse.Namespace) -> int:
    payload = _read_hook_payload(args)
    if payload is None:
        return EXIT_OK  # fail-open
    tool = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        return EXIT_OK
    repo = Path(args.repo or payload.get("cwd") or ".").resolve()

    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        fp = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
        if fp and _is_requirements_path(fp):
            sys.stderr.write(
                f"BLOCKED: direct edit to {fp} is forbidden. "
                f"Write a proposal under {PROPOSALS_DIR_REL}/<slug>.yaml instead.\n"
            )
            return EXIT_USAGE
        return EXIT_OK

    if tool == "Bash":
        cmd = str(tool_input.get("command") or "")
        if not cmd:
            return EXIT_OK
        if _bash_mutates_requirements(cmd):
            sys.stderr.write(
                f"BLOCKED: shell mutation of REQUIREMENTS.md is forbidden. "
                f"Write a proposal under {PROPOSALS_DIR_REL}/<slug>.yaml instead.\n"
            )
            return EXIT_USAGE
        msg = _extract_git_commit_msg(cmd, repo)
        if msg is not None:
            try:
                allow_ids = _load_canonical_allow_ids(repo)
                cfg = load_hygiene_config(repo)
                findings = _check_commit_message(msg, allow_ids, cfg["allow_id_prefixes"], "git-commit")
                blocking = [f for f in findings if f["severity"] == "blocking"]
                if blocking:
                    reasons = "; ".join(f"{f['rule']}: {f['message']}" for f in blocking[:5])
                    sys.stderr.write(f"BLOCKED: commit message violates hygiene ({reasons})\n")
                    return EXIT_USAGE
            except Exception:  # noqa: BLE001 — PreToolUse hook must fail open
                return EXIT_OK  # fail-open
    return EXIT_OK


def cmd_hook_post(args: argparse.Namespace) -> int:
    payload = _read_hook_payload(args)
    if payload is None:
        return EXIT_OK
    tool_input = payload.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        return EXIT_OK
    fp = str(tool_input.get("file_path") or "")
    if not fp:
        return EXIT_OK
    repo = Path(args.repo or payload.get("cwd") or ".").resolve()
    try:
        p = Path(fp)
        if not p.is_absolute():
            p = repo / p
        rel = str(p.resolve().relative_to(repo)) if p.exists() else fp
        findings: list[dict[str, Any]] = []
        if p.is_file():
            findings.extend(run_provenance(repo, None, False, [rel]))
            findings.extend(run_comments(repo, None, False, [rel]))
        if findings:
            note = "; ".join(f"L{f['line']} {f['rule']}: {f['message']}" for f in findings[:5])
            print(json.dumps({
                "hookSpecificOutput": {
                    "hookEventName": "PostToolUse",
                    "additionalContext": f"hygiene advisory on {rel}: {note}",
                }
            }))
    except Exception:  # noqa: BLE001, S110 — PostToolUse advisory hook must fail open
        pass
    return EXIT_OK


# ---------------------------------------------------------------------------
# Formula / Review / Workflow subcommands
# ---------------------------------------------------------------------------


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
    diff_range = resolve_diff_range(repo, args.diff, args.base_sha, args.head_sha)
    files = parse_csv_arg(args.files) or (git_changed_files(repo, diff_range) if is_git_repo(repo) else [])
    tier = (args.mode or args.tier or "standard").lower()
    if tier == "lite":
        tier = "tiny"
    exec_lines = args.diff_lines if args.diff_lines is not None else _count_executable_lines(repo, diff_range)
    available = parse_csv_arg(args.available_lanes) or list(ALL_REVIEW_LANES)
    avail_set = set(available)

    selected: list[str] = []
    reasons: dict[str, str] = {}

    def pick(lane: str, reason: str) -> None:
        if lane in avail_set and lane not in selected:
            selected.append(lane)
            reasons[lane] = reason

    # Always-on lane
    pick("ce-corr-rev", "always-on correctness review")

    joined = " ".join(files).lower()
    sensitive = bool(re.search(r"(auth|crypto|secret|token|perm|security|sql|migrat|schema|deploy|ci|docker|k8s|prod|payment|billing)", joined))

    if tier == "tiny" or (tier == "standard" and exec_lines < 50 and not sensitive and files):
        # Fast path: only correctness (+ standards if non-doc code > 0)
        if any(not f.lower().endswith(".md") for f in files) and tier != "tiny":
            pick("ce-std-rev", "gated standards lane (compact diff)")
    else:
        pick("ce-std-rev", "gated standards lane")
        if re.search(r"(auth|crypto|secret|token|perm|security|exec|subprocess|shell|sql|eval|hook|guard)", joined):
            pick("ce-sec-rev", "security-sensitive paths changed")
        if re.search(r"(api|route|handler|endpoint|grpc|proto|openapi|graphql|schema|cli|command)", joined):
            pick("ce-api-rev", "API/CLI/schema contract paths changed")
        if re.search(r"(migrat|schema|sql|alembic|dolt|store|db)", joined):
            pick("ce-mig-rev", "migration/storage paths changed")
        if re.search(r"(perf|cache|bench|async|thread|pool|queue|order|loop|sim|kernel)", joined):
            pick("ce-perf-rev", "performance/concurrency paths changed")
        if re.search(r"(retry|timeout|lock|race|atomic|recover|cleanup|teardown|order|daemon|supervisor)", joined):
            pick("ce-rel-rev", "reliability/recovery paths changed")
        if re.search(r"(\.tsx|\.jsx|\.vue|\.svelte|frontend|ui/|browser|dom|component)", joined):
            pick("ce-fe-race-rev", "frontend state/race paths changed")
        if re.search(r"(test|spec|_test\.)", joined):
            pick("ce-test-rev", "test files changed")
        if re.search(r"(agent|prompt|skill|template|mcp|tool)", joined):
            pick("ce-agent-rev", "agent/prompt/skill paths changed")
        if re.search(r"(deploy|docker|container|systemd|helm|terraform|k8s|release|install|overlay)", joined):
            pick("ce-deploy-ver", "deployment/overlay paths changed")
        if exec_lines >= 150 or tier == "deep":
            pick("ce-maint-rev", "large or deep-tier diff maintainability check")
            pick("ce-adv-rev", "deep-tier adversarial review")
        if (repo / "docs" / "solutions").is_dir():
            pick("ce-learnings", "docs/solutions/ learnings available")

    skipped = [lane for lane in available if lane not in selected]
    out = {
        "schema": "gc.select_lanes.v1",
        "tier": tier,
        "executable_lines": exec_lines,
        "sensitive": sensitive,
        "files_count": len(files),
        "selected": selected,
        "skipped": skipped,
        "reasons": reasons,
    }
    if args.output:
        atomic_write_json(Path(args.output), out)
    if args.format == "text":
        print(f"selected={','.join(selected)} skipped={','.join(skipped)}")
    else:
        print(json.dumps(out, indent=2, sort_keys=True))
    return EXIT_OK


REVIEW_NON_LANE_FILES = frozenset({
    "findings-ledger.json",
    "ledger-summary.json",
    "lanes.json",
    "verdict.json",
    "receipt.json",
    "pre-scan.json",
})

PLAN_REVIEW_LANE_PREFIXES = ("ce-scope-rev", "ce-feas-rev", "ce-coher-rev")
CODE_REVIEW_OWNERS = ("downstream-resolver", "rig-owner", "human", "release")


def _normalize_finding_title(title: str) -> str:
    return re.sub(r"\s+", " ", title.strip().lower())


def _detect_lane_mode(data: dict[str, Any], mode: str) -> str:
    if mode in ("code", "plan", "generic"):
        return mode
    findings = data.get("findings")
    if isinstance(findings, list) and findings:
        has_plan = any(
            isinstance(f, dict) and (("section" in f or "finding_type" in f) and "file" not in f and "line" not in f)
            for f in findings
        )
        has_code = any(
            isinstance(f, dict) and ("file" in f or "line" in f)
            for f in findings
        )
        if has_plan and not has_code:
            return "plan"
        if has_code:
            return "code"
    reviewer = str(data.get("reviewer") or "").strip().lower()
    if any(reviewer == p or reviewer.startswith(f"{p}-") for p in PLAN_REVIEW_LANE_PREFIXES):
        return "plan"
    if "deferred_questions" in data and "testing_gaps" not in data:
        return "plan"
    return "code"


def _validate_lane_payload(data: Any, source_name: str, mode: str = "auto") -> list[str]:
    errs: list[str] = []
    if not isinstance(data, dict):
        return [f"{source_name}: root must be a JSON object"]
    eff_mode = _detect_lane_mode(data, mode)
    if not isinstance(data.get("reviewer"), str) or not data.get("reviewer", "").strip():
        errs.append(f"{source_name}: reviewer must be a non-empty string")
    findings = data.get("findings")
    if eff_mode == "generic":
        if "reviewer" not in data:
            errs.append(f"{source_name}: missing required top-level key 'reviewer'")
        if not isinstance(findings, list):
            errs.append(f"{source_name}: findings must be a list")
            return errs
        for i, f in enumerate(findings):
            p = f"{source_name}: findings[{i}]"
            if not isinstance(f, dict):
                errs.append(f"{p} must be an object")
                continue
            title = f.get("title")
            if not isinstance(title, str) or not title.strip():
                errs.append(f"{p}.title must be a non-empty string")
            if f.get("severity") not in ("P0", "P1", "P2", "P3"):
                errs.append(f"{p}.severity must be P0|P1|P2|P3, got {f.get('severity')!r}")
            if "confidence" in f and (f.get("confidence") not in (0, 25, 50, 75, 100) or isinstance(f.get("confidence"), bool)):
                errs.append(f"{p}.confidence must be one of 0,25,50,75,100, got {f.get('confidence')!r}")
            if "evidence" in f and (not isinstance(f.get("evidence"), list) or len(f.get("evidence")) < 1):
                errs.append(f"{p}.evidence must be a non-empty list")
        return errs

    if eff_mode == "plan":
        errs.extend(
            f"{source_name}: missing required top-level key {req!r}"
            for req in ("reviewer", "findings", "residual_risks", "deferred_questions")
            if req not in data
        )
        if not isinstance(findings, list):
            errs.append(f"{source_name}: findings must be a list")
            return errs
        errs.extend(
            f"{source_name}: {k} must be a list"
            for k in ("residual_risks", "deferred_questions")
            if not isinstance(data.get(k), list)
        )
        req_fields = (
            "title", "severity", "section", "why_it_matters", "finding_type",
            "autofix_class", "confidence", "evidence",
        )
        for i, f in enumerate(findings):
            p = f"{source_name}: findings[{i}]"
            if not isinstance(f, dict):
                errs.append(f"{p} must be an object")
                continue
            missing = [rf for rf in req_fields if rf not in f]
            if missing:
                errs.append(f"{p} missing fields: {missing}")
            errs.extend(
                f"{p}.{sk} must be a non-empty string"
                for sk in ("title", "section", "why_it_matters")
                if sk in f and (not isinstance(f.get(sk), str) or not f.get(sk, "").strip())
            )
            if f.get("severity") not in ("P0", "P1", "P2", "P3"):
                errs.append(f"{p}.severity must be P0|P1|P2|P3, got {f.get('severity')!r}")
            if f.get("finding_type") not in ("error", "omission"):
                errs.append(f"{p}.finding_type must be error|omission, got {f.get('finding_type')!r}")
            if f.get("autofix_class") not in ("gated_auto", "manual", "advisory"):
                errs.append(f"{p}.autofix_class must be gated_auto|manual|advisory, got {f.get('autofix_class')!r}")
            if f.get("confidence") not in (0, 25, 50, 75, 100) or isinstance(f.get("confidence"), bool):
                errs.append(f"{p}.confidence must be one of 0,25,50,75,100, got {f.get('confidence')!r}")
            if "suggested_fix" in f and f["suggested_fix"] is not None and not isinstance(f["suggested_fix"], str):
                errs.append(f"{p}.suggested_fix must be a string or null")
            ev = f.get("evidence")
            if not isinstance(ev, list) or len(ev) < 1:
                errs.append(f"{p}.evidence must be a non-empty list")
        return errs

    errs.extend(
        f"{source_name}: missing required top-level key {req!r}"
        for req in ("reviewer", "findings", "residual_risks", "testing_gaps")
        if req not in data
    )
    if not isinstance(findings, list):
        errs.append(f"{source_name}: findings must be a list")
        return errs
    errs.extend(
        f"{source_name}: {k} must be a list"
        for k in ("residual_risks", "testing_gaps")
        if not isinstance(data.get(k), list)
    )
    req_fields = (
        "title", "severity", "file", "line", "why_it_matters", "autofix_class",
        "owner", "requires_verification", "confidence", "evidence", "pre_existing",
    )
    for i, f in enumerate(findings):
        p = f"{source_name}: findings[{i}]"
        if not isinstance(f, dict):
            errs.append(f"{p} must be an object")
            continue
        missing = [rf for rf in req_fields if rf not in f]
        if missing:
            errs.append(f"{p} missing fields: {missing}")
        if f.get("severity") not in ("P0", "P1", "P2", "P3"):
            errs.append(f"{p}.severity must be P0|P1|P2|P3, got {f.get('severity')!r}")
        if f.get("confidence") not in (0, 25, 50, 75, 100) or isinstance(f.get("confidence"), bool):
            errs.append(f"{p}.confidence must be one of 0,25,50,75,100, got {f.get('confidence')!r}")
        if f.get("autofix_class") not in ("gated_auto", "manual", "advisory"):
            errs.append(f"{p}.autofix_class must be gated_auto|manual|advisory, got {f.get('autofix_class')!r}")
        if f.get("owner") not in CODE_REVIEW_OWNERS:
            errs.append(f"{p}.owner must be {'|'.join(CODE_REVIEW_OWNERS)}, got {f.get('owner')!r}")
        line = f.get("line")
        if type(line) is not int or line < 1:
            errs.append(f"{p}.line must be integer >= 1, got {line!r}")
        ev = f.get("evidence")
        if not isinstance(ev, list) or len(ev) < 1:
            errs.append(f"{p}.evidence must be a non-empty list")
        fp = f.get("file")
        if not isinstance(fp, str) or not fp.strip() or fp.startswith("/"):
            errs.append(f"{p}.file must be a non-empty relative path, got {fp!r}")
    return errs


_LANE_ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("ce-maint-rev", "maintainability", "maintainability-review"),
    ("ce-adv-rev", "adversarial", "adversarial-review"),
    ("ce-sec-rev", "security", "security-review"),
    ("ce-perf-rev", "performance", "performance-review"),
    ("ce-rel-rev", "reliability", "reliability-review"),
    ("ce-api-rev", "api-contract", "api-contracts", "api-contract-review"),
    ("ce-mig-rev", "data-migration", "data-migrations", "data-migration-review"),
    ("ce-deploy-ver", "deployment-verification", "deployment"),
    ("ce-fe-race-rev", "julik-frontend-races", "frontend-races", "julik-frontend-races-review"),
    ("ce-test-rev", "testing", "testing-review"),
    ("ce-agent-rev", "agent-native", "agent-native-review"),
    ("ce-learnings", "learnings", "learnings-research"),
    ("ce-std-rev", "standards", "standards-review"),
    ("ce-corr-rev", "correctness", "correctness-review"),
    ("gap-analysis", "gap-analysis-review"),
    ("coherence", "plan-coherence", "ce-plan-coh", "ce-coher-rev", "coherence-review"),
    ("feasibility", "plan-feasibility", "ce-plan-feas", "ce-feas-rev", "feasibility-review"),
    ("scope", "plan-scope", "ce-plan-scope", "ce-scope-rev", "scope-review"),
)
_OPTIONAL_RESEARCH_LANES = {"ce-learnings", "learnings", "learnings-research"}
_DEFAULT_PLAN_LANES = ("coherence", "feasibility", "scope")


def _canonical_lane_id(raw: str) -> str:
    norm = re.sub(r"^(?:[a-z0-9_-]+[.:/])+", "", str(raw or "").strip().lower())
    norm = re.sub(r"-\d+$", "", norm)
    for group in _LANE_ALIAS_GROUPS:
        if norm in group:
            return group[0]
    return norm


def _load_lane_expectations(
    input_dir: Path,
    *,
    lanes_file: str = "",
    required_lanes_csv: str = "",
    mode: str = "code",
) -> tuple[list[str], set[str], list[str]]:
    """Return (required_canonical_lanes, explicitly_skipped_canonical_lanes, errors)."""
    required: list[str] = []
    skipped: set[str] = set()
    errors: list[str] = []

    if required_lanes_csv:
        for item in parse_csv_arg(required_lanes_csv):
            cid = _canonical_lane_id(item)
            if cid and cid not in required:
                required.append(cid)

    lpath = Path(lanes_file) if lanes_file else (input_dir / "lanes.json")
    if lanes_file and not lpath.is_file():
        errors.append(f"lanes file not found: {lpath}")
    elif lpath.is_file():
        try:
            ldata = json.loads(lpath.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"invalid lanes file {lpath}: {exc}")
        else:
            if not isinstance(ldata, dict):
                errors.append(f"lanes file {lpath} must be a JSON object")
            else:
                for field_name, target_kind in (("selected", "required"), ("skipped", "skipped")):
                    raw_entries = ldata.get(field_name, [])
                    if raw_entries is None:
                        continue
                    if not isinstance(raw_entries, list):
                        errors.append(f"lanes file {lpath}: '{field_name}' must be a JSON array")
                        continue
                    for idx, entry in enumerate(raw_entries):
                        if isinstance(entry, str):
                            name = entry
                        elif isinstance(entry, dict):
                            raw_name = entry.get("lane") if entry.get("lane") is not None else entry.get("name")
                            if not isinstance(raw_name, str):
                                errors.append(f"lanes file {lpath}: '{field_name}[{idx}]' lane/name must be a string")
                                continue
                            name = raw_name
                        else:
                            errors.append(f"lanes file {lpath}: '{field_name}[{idx}]' must be a string or object")
                            continue
                        cid = _canonical_lane_id(name)
                        if not cid:
                            continue
                        if target_kind == "required":
                            if cid not in _OPTIONAL_RESEARCH_LANES and cid not in required:
                                required.append(cid)
                        else:
                            skipped.add(cid)
                overlap = sorted(set(required) & skipped)
                if overlap:
                    errors.append(f"lanes appear in both required/selected and skipped: {', '.join(overlap)}")

    if not required and mode == "plan":
        required = [_canonical_lane_id(x) for x in _DEFAULT_PLAN_LANES]
    return required, skipped, errors


def cmd_findings_mechanics(args: argparse.Namespace) -> int:
    input_dir = Path(args.input_dir)
    if not input_dir.is_dir():
        emit_stderr_digest("findings-mechanics", [f"input dir not found: {input_dir}"])
        return EXIT_TEMPFAIL
    lane_files = [f for f in sorted(input_dir.glob("*.json")) if f.name not in REVIEW_NON_LANE_FILES]
    if not lane_files:
        emit_stderr_digest("findings-mechanics", [f"no lane JSON files found in {input_dir}"])
        return EXIT_FAIL
    mode = getattr(args, "mode", "auto")
    errors: list[str] = []
    parsed_lanes: list[tuple[Path, Any]] = []
    detected_modes: set[str] = set()
    for f in lane_files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"{f.name}: invalid JSON: {exc}")
            continue
        parsed_lanes.append((f, data))
        if isinstance(data, dict):
            detected_modes.add(_detect_lane_mode(data, mode))

    eff_mode = "plan" if (mode == "auto" and detected_modes == {"plan"}) else mode
    required_lanes, _skipped, lane_errs = _load_lane_expectations(
        input_dir,
        lanes_file=getattr(args, "lanes_file", ""),
        required_lanes_csv=getattr(args, "required_lanes", ""),
        mode=eff_mode,
    )
    errors = [*lane_errs, *errors]
    total_findings = 0
    observed: dict[str, list[str]] = {}
    for f, data in parsed_lanes:
        errors.extend(_validate_lane_payload(data, f.name, mode=mode))
        if isinstance(data, dict):
            reviewer = str(data.get("reviewer") or f.stem)
            cid = _canonical_lane_id(reviewer)
            observed.setdefault(cid, []).append(f.name)
            if isinstance(data.get("findings"), list):
                total_findings += len(data["findings"])
    for cid, files_for_lane in sorted(observed.items()):
        if len(files_for_lane) > 1:
            errors.append(f"duplicate lane outputs for reviewer '{cid}': {', '.join(files_for_lane)}")
    errors.extend(f"missing required lane output for '{req}'" for req in required_lanes if req not in observed)
    out = {
        "ok": not errors,
        "files_checked": len(lane_files),
        "total_findings": total_findings,
        "observed_lanes": sorted(observed),
        "required_lanes": required_lanes,
        "errors": errors,
    }
    if args.format == "json":
        print(json.dumps(out, indent=2, sort_keys=True))
    elif errors:
        emit_stderr_digest("findings-mechanics", errors)
    else:
        print(f"findings-mechanics: ok ({len(lane_files)} files, {total_findings} findings)")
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
    else:
        conf = int(raw_conf)
    if sev == "P0" and conf >= 50:
        return True
    return sev == "P1" and conf >= 75


def cmd_review_ledger(args: argparse.Namespace) -> int:
    input_dir = Path(args.input_dir)
    if not input_dir.is_dir():
        emit_stderr_digest("review-ledger", [f"input dir not found: {input_dir}"])
        return EXIT_TEMPFAIL

    ledger_path = Path(args.ledger) if args.ledger else None
    output_path = Path(args.output) if args.output else None
    read_path = ledger_path if ledger_path else output_path
    skip_paths = {p.resolve() for p in (ledger_path, output_path) if p}

    required_lanes, _skipped_lanes, lane_errs = _load_lane_expectations(
        input_dir,
        lanes_file=getattr(args, "lanes_file", ""),
        required_lanes_csv=getattr(args, "required_lanes", ""),
        mode=args.mode,
    )
    if lane_errs:
        emit_stderr_digest("review-ledger", lane_errs)
        return EXIT_FAIL

    prior_map: dict[str, dict[str, Any]] = {}
    if read_path and read_path.is_file():
        try:
            prev = json.loads(read_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            emit_stderr_digest("review-ledger", [f"corrupt prior ledger {read_path}: {exc}"])
            return EXIT_TEMPFAIL
        if not isinstance(prev, dict):
            emit_stderr_digest("review-ledger", [f"invalid prior ledger {read_path}: expected JSON object"])
            return EXIT_FAIL
        prev_findings = prev.get("findings", [])
        if not isinstance(prev_findings, list):
            emit_stderr_digest("review-ledger", [f"invalid prior ledger {read_path}: 'findings' must be a JSON array"])
            return EXIT_FAIL
        for idx, item in enumerate(prev_findings):
            if not isinstance(item, dict):
                emit_stderr_digest("review-ledger", [f"invalid prior ledger {read_path}: findings[{idx}] must be a JSON object"])
                return EXIT_FAIL
            if item.get("key"):
                prior_map[str(item["key"])] = item

    current_map: dict[str, dict[str, Any]] = {}
    observed_reviewers: set[str] = set()
    observed_files: dict[str, list[str]] = {}
    for f in sorted(input_dir.glob("*.json")):
        if f.name in REVIEW_NON_LANE_FILES or f.resolve() in skip_paths:
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            emit_stderr_digest("review-ledger", [f"invalid JSON {f.name}: {exc}"])
            return EXIT_TEMPFAIL
        if not isinstance(data, dict):
            emit_stderr_digest("review-ledger", [f"invalid lane JSON {f.name}: expected JSON object"])
            return EXIT_FAIL
        raw_findings = data.get("findings", [])
        if not isinstance(raw_findings, list):
            emit_stderr_digest("review-ledger", [f"invalid lane JSON {f.name}: 'findings' must be a JSON array"])
            return EXIT_FAIL
        reviewer = str(data.get("reviewer") or f.stem)
        cid = _canonical_lane_id(reviewer)
        observed_reviewers.add(cid)
        observed_files.setdefault(cid, []).append(f.name)
        for idx, item in enumerate(raw_findings):
            if not isinstance(item, dict):
                emit_stderr_digest("review-ledger", [f"invalid lane JSON {f.name}: findings[{idx}] must be a JSON object"])
                return EXIT_FAIL
            try:
                is_blocking = _is_blocking_finding(item)
            except ValueError as exc:
                emit_stderr_digest("review-ledger", [f"invalid lane JSON {f.name}: findings[{idx}] {exc}"])
                return EXIT_FAIL
            loc = str(item.get("file") or item.get("section") or "").strip()
            title = str(item.get("title", ""))
            key_src = f"{cid}|{loc}|{_normalize_finding_title(title)}"
            key = sha256_text(key_src)[:16]
            entry = dict(item)
            entry["key"] = key
            entry["reviewer"] = reviewer
            entry["reviewer_canonical"] = cid
            entry["blocking"] = is_blocking
            entry["status"] = "open"
            entry["first_seen_attempt"] = prior_map.get(key, {}).get("first_seen_attempt", args.attempt)
            entry["last_seen_attempt"] = args.attempt
            # Never downgrade a blocking finding if a duplicate key appears in the same lane.
            if key in current_map and current_map[key].get("blocking") and not entry["blocking"]:
                continue
            current_map[key] = entry

    duplicate_lanes = [cid for cid, files_for_lane in sorted(observed_files.items()) if len(files_for_lane) > 1]
    missing_lanes = [req for req in required_lanes if req not in observed_reviewers]

    merged: list[dict[str, Any]] = list(current_map.values())
    newly_resolved: list[dict[str, Any]] = []
    carried_forward: list[dict[str, Any]] = []
    resolved_count = 0
    for key, prev_item in prior_map.items():
        if key not in current_map:
            prev_status = prev_item.get("status", "open")
            prev_cid = _canonical_lane_id(str(prev_item.get("reviewer_canonical") or prev_item.get("reviewer") or ""))
            # NEVER auto-resolve an open finding if its reviewer did not run in this attempt
            # (even if the lane was skipped on a smaller delta, or if reviewer is missing).
            if prev_status == "open" and (not prev_cid or prev_cid not in observed_reviewers):
                carried = dict(prev_item)
                carried["carried_forward"] = True
                carried_forward.append(carried)
                merged.append(carried)
            else:
                resolved_entry = dict(prev_item)
                if prev_status == "open":
                    resolved_entry["status"] = "resolved"
                    resolved_entry["resolved_attempt"] = args.attempt
                    newly_resolved.append(resolved_entry)
                    resolved_count += 1
                merged.append(resolved_entry)

    active_open = [item for item in merged if item.get("status") == "open"]
    open_blocking = sum(1 for item in active_open if item.get("blocking"))
    open_advisory = sum(1 for item in active_open if not item.get("blocking"))

    coverage_errors: list[str] = []
    if not observed_reviewers:
        coverage_errors.append(f"no lane JSON outputs found in {input_dir}")
    if duplicate_lanes:
        coverage_errors.append(f"duplicate lane outputs: {', '.join(duplicate_lanes)}")
    if missing_lanes:
        coverage_errors.append(f"missing required lane outputs: {', '.join(missing_lanes)}")
    if getattr(args, "require_reviewed_sha", False) and not (args.reviewed_sha or "").strip():
        coverage_errors.append("missing --reviewed-sha")

    if open_blocking == 0 and not coverage_errors:
        verdict = "approve"
    elif args.attempt >= args.max_attempts:
        verdict = "escalate"
    else:
        verdict = "revise"

    def sort_key(x: dict[str, Any]) -> tuple[bool, bool, str]:
        return (x.get("status") != "open", not x.get("blocking", False), x.get("key", ""))
    base_out = {
        "schema": "gc.review_ledger.v1",
        "mode": args.mode,
        "attempt": args.attempt,
        "max_attempts": args.max_attempts,
        "reviewed_sha": args.reviewed_sha or "",
        "verdict": verdict,
        "open_blocking": open_blocking,
        "open_advisory": open_advisory,
        "resolved_count": resolved_count,
        "carried_forward_count": len(carried_forward),
        "observed_lanes": sorted(observed_reviewers),
        "required_lanes": required_lanes,
        "missing_lanes": missing_lanes,
        "coverage_errors": coverage_errors,
    }
    ledger_out = {**base_out, "findings": sorted(merged, key=sort_key)}
    summary_out = {**base_out, "findings": sorted(list(current_map.values()) + carried_forward + newly_resolved, key=sort_key)}

    if ledger_path:
        atomic_write_json(ledger_path, ledger_out)
    if output_path and (not ledger_path or output_path.resolve() != ledger_path.resolve()):
        atomic_write_json(output_path, ledger_out if not ledger_path else summary_out)

    print_out = summary_out if (ledger_path and output_path and output_path.resolve() != ledger_path.resolve()) else ledger_out
    if args.format == "text":
        print(f"verdict={verdict} open_blocking={open_blocking} open_advisory={open_advisory} resolved={resolved_count}")
    else:
        print(json.dumps(print_out, indent=2, sort_keys=True))
    if args.fail_on_blocking and (open_blocking > 0 or coverage_errors):
        return EXIT_FAIL
    return EXIT_OK


def cmd_doc_prescan(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        emit_stderr_digest("doc-prescan", [f"repo not found: {repo}"])
        return EXIT_TEMPFAIL
    paths = parse_csv_arg(args.paths)
    if not paths:
        cfg = load_hygiene_config(repo)
        all_files = _collect_full_repo_files(repo, cfg["ignore_paths"])
        paths = [
            p for p in all_files
            if p.lower().endswith(".md")
            and not p.startswith("plans/")
            and (args.include_archive or not p.startswith("docs/archive/") or p == "docs/archive/README.md")
            and p not in (CANONICAL_REQ_REL, LEGACY_REQ_REL)
        ]
    stale = run_stale_refs(repo, None, True, paths)
    errors = [f for f in stale if f["severity"] == "blocking"]
    warnings = [f for f in stale if f["severity"] != "blocking"]
    flagged = sorted({f["file"] for f in errors})
    out = {
        "schema": "gc.doc_prescan.v1",
        "files_scanned": len(paths),
        "error_count": len(errors),
        "unjustified_error_count": len(errors),
        "warning_count": len(warnings),
        "flagged_files": flagged,
        "errors": errors,
        "warnings": warnings,
    }
    if args.output:
        atomic_write_json(Path(args.output), out)
    if args.format == "text":
        print(f"doc-prescan: scanned={len(paths)} errors={len(errors)} warnings={len(warnings)}")
    else:
        print(json.dumps(out, indent=2, sort_keys=True))
    if args.fail_on_error and errors:
        return EXIT_FAIL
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
    text = raw.decode("utf-8", errors="replace")
    if args.request_path:
        rp = Path(args.request_path)
        if not rp.is_file():
            errors.append(f"user request file not found: {rp}")
        else:
            req_sha = sha256_file(rp)
            if args.expected_request_sha and req_sha != args.expected_request_sha:
                errors.append(f"request_sha256 mismatch: expected {args.expected_request_sha}, actual {req_sha}")
            elif args.require_sha_in_context and req_sha[:12] not in text:
                errors.append(f"context bundle does not reference request_sha256 {req_sha[:12]}")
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
    errors: list[str] = []
    data: dict[str, Any] = {}
    try:
        if path.suffix.lower() == ".json":
            parsed = json.loads(raw)
        else:
            parsed, _ = parse_frontmatter_strict(raw)
    except (ValueError, json.JSONDecodeError, YamlError) as exc:
        emit_stderr_digest("validate-verdict", [f"failed to parse verdict: {exc}"])
        return EXIT_FAIL
    if not isinstance(parsed, dict):
        emit_stderr_digest("validate-verdict", ["failed to parse verdict: verdict JSON must be an object"])
        return EXIT_FAIL
    data = parsed

    raw_verdict = str(data.get("verdict") or "").strip().lower()
    raw_status = str(data.get("status") or "").strip().lower()
    verdict = raw_verdict or raw_status
    allowed = (
        "approve",
        "approved",
        "pass",
        "done",
        "revise",
        "needs-fixes",
        "changes_required",
        "blocked",
        "gaps_found",
        "escalate",
        "reject",
    )
    approvals = ("approve", "approved", "pass", "done")
    if verdict not in allowed:
        errors.append(f"invalid verdict/status {verdict!r} (expected one of {allowed})")
    if raw_verdict and raw_status and (raw_verdict in approvals) != (raw_status in approvals):
        errors.append(f"conflicting verdict={raw_verdict!r} and status={raw_status!r}")
    sha_fields: dict[str, str] = {}
    for sha_key in ("reviewed_sha", "commit_sha", "dossier_sha256"):
        if sha_key in data and data[sha_key] is not None:
            raw_val = data[sha_key]
            if not isinstance(raw_val, str):
                errors.append(f"{sha_key} must be a string, got {raw_val!r}")
                continue
            cleaned = raw_val.strip()
            if cleaned:
                sha_fields[sha_key] = cleaned
    if args.expected_sha:
        if not sha_fields:
            errors.append(f"verdict SHA mismatch: expected {args.expected_sha}, got ''")
        else:
            for sha_key, sha_val in sha_fields.items():
                if sha_val != args.expected_sha:
                    errors.append(f"verdict {sha_key} mismatch: expected {args.expected_sha}, got {sha_val!r}")
    elif len(set(sha_fields.values())) > 1:
        detail = ", ".join(f"{k}={v!r}" for k, v in sha_fields.items())
        errors.append(f"conflicting SHA fields in verdict: {detail}")
    if args.require_approve and verdict not in approvals:
        errors.append(f"verdict must be one of {approvals}, got {verdict!r}")
    if "open_blocking" in data:
        ob = data["open_blocking"]
        if isinstance(ob, bool) or not isinstance(ob, int):
            errors.append(f"open_blocking must be an integer, got {ob!r}")
        elif ob < 0:
            errors.append(f"open_blocking must be non-negative, got {ob}")
        elif verdict in approvals and ob > 0:
            errors.append(f"cannot approve with open_blocking={ob}")
    if verdict in approvals and (data.get("coverage_errors") or data.get("missing_lanes")):
        errors.append("cannot approve with non-empty coverage_errors or missing_lanes")

    out = {"ok": not errors, "verdict": verdict, "mode": args.mode, "errors": errors}
    if args.format == "json":
        print(json.dumps(out, indent=2, sort_keys=True))
    elif errors:
        emit_stderr_digest("validate-verdict", errors)
    else:
        print(f"validate-verdict: ok (verdict={verdict})")
    return EXIT_FAIL if errors else EXIT_OK


def cmd_validate_doc_claims(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    files = parse_csv_arg(args.files)
    if not files:
        emit_stderr_digest("validate-doc-claims", ["--files is required"])
        return EXIT_USAGE
    findings = run_stale_refs(repo, None, True, files)
    return _emit_check_result("validate-doc-claims", findings, args.format, args.max_stderr)


_ANCHOR_REF_RE = re.compile(r"`([A-Za-z0-9_./-]+\.[A-Za-z0-9]+):(\d+)(?:-(\d+))?`")


def cmd_verify_anchors(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    targets: list[Path] = []
    if args.files:
        targets = [repo / f if not Path(f).is_absolute() else Path(f) for f in parse_csv_arg(args.files)]
    else:
        sol_dir = Path(args.dir) if args.dir else (repo / "docs" / "solutions")
        if sol_dir.is_dir():
            targets = sorted(sol_dir.rglob("*.md"))
    errors: list[dict[str, Any]] = []
    checked = 0
    for doc in targets:
        if not doc.is_file():
            continue
        rel_doc = doc.relative_to(repo).as_posix() if doc.is_relative_to(repo) else str(doc)
        for lineno, line in _read_lines_numbered(doc):
            for m in _ANCHOR_REF_RE.finditer(line):
                checked += 1
                ref_rel, start_s, end_s = m.group(1), m.group(2), m.group(3)
                ref_path = repo / ref_rel
                if not ref_path.is_file():
                    errors.append({"file": rel_doc, "line": lineno, "ref": m.group(0), "reason": "file not found"})
                    continue
                total_lines = len(ref_path.read_text(encoding="utf-8", errors="ignore").splitlines())
                end_line = int(end_s or start_s)
                if end_line > total_lines:
                    errors.append({"file": rel_doc, "line": lineno, "ref": m.group(0), "reason": f"line {end_line} > EOF ({total_lines})"})
    out = {"ok": not errors, "files": len(targets), "anchors_checked": checked, "errors": errors}
    if args.format == "json":
        print(json.dumps(out, indent=2, sort_keys=True))
    elif errors:
        emit_stderr_digest("verify-anchors", [f"{e['file']}:{e['line']} {e['ref']}: {e['reason']}" for e in errors])
    else:
        print(f"verify-anchors: ok ({checked} anchors across {len(targets)} files)")
    return EXIT_FAIL if errors else EXIT_OK


def _classify_tier_data(repo: Path, diff_range: str | None, request_text: str) -> dict[str, Any]:
    files = git_changed_files(repo, diff_range) if is_git_repo(repo) else []
    exec_lines = _count_executable_lines(repo, diff_range) if is_git_repo(repo) else 0
    joined = " ".join(files).lower() + " " + request_text.lower()
    sensitive = bool(re.search(r"(auth|crypto|secret|security|migrat|schema|breaking|architecture|refactor|multi-rig|rewrite)", joined))
    if sensitive or exec_lines >= 200 or len(files) >= 10:
        tier = "deep"
        reason = "sensitive scope or large multi-file change"
    elif exec_lines > 0 and exec_lines <= 30 and len(files) <= 2 and not sensitive:
        tier = "tiny"
        reason = "small bounded change (<=30 executable lines, <=2 files)"
    elif re.search(r"\b(typo|rename|bump|one-line|tiny|comment fix)\b", request_text, re.IGNORECASE) and not sensitive:
        tier = "tiny"
        reason = "request indicates tiny bounded edit"
    else:
        tier = "standard"
        reason = "default balanced workflow tier"
    return {"schema": "gc.classify_tier.v1", "tier": tier, "executable_lines": exec_lines, "files_count": len(files), "sensitive": sensitive, "reason": reason}


def cmd_classify_tier(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    req = args.request or ""
    if args.request_file and Path(args.request_file).is_file():
        req = Path(args.request_file).read_text(encoding="utf-8", errors="replace")
    data = _classify_tier_data(repo, args.diff, req)
    print(data["tier"] if args.format == "text" else json.dumps(data, indent=2, sort_keys=True))
    return EXIT_OK


def cmd_tier(args: argparse.Namespace) -> int:
    return cmd_classify_tier(args)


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
    files = _collect_full_repo_files(repo, [])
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


def cmd_receipt(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        emit_stderr_digest("receipt", [f"repo not found: {repo}"])
        return EXIT_TEMPFAIL
    head_sha = args.head_sha or (git_run(repo, "rev-parse", "HEAD").stdout.strip() if is_git_repo(repo) else "")
    base_sha = args.base_sha or ""
    rng = f"{base_sha}..{head_sha}" if (base_sha and head_sha) else None
    commits: list[str] = []
    files_changed: list[str] = []
    if is_git_repo(repo) and rng:
        p = git_run(repo, "log", "--oneline", rng)
        if p.returncode == 0:
            commits = [ln for ln in p.stdout.splitlines() if ln.strip()]
        files_changed = git_changed_files(repo, rng)
    review: dict[str, Any] = {}
    if args.ledger and Path(args.ledger).is_file():
        try:
            loaded_review = json.loads(Path(args.ledger).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            emit_stderr_digest("receipt", [f"invalid ledger JSON: {exc}"])
            return EXIT_TEMPFAIL
        if not isinstance(loaded_review, dict):
            emit_stderr_digest("receipt", ["invalid ledger JSON: expected JSON object"])
            return EXIT_FAIL
        review = loaded_review
    verification: dict[str, Any] = {}
    if args.verify_json and Path(args.verify_json).is_file():
        try:
            loaded_verification = json.loads(Path(args.verify_json).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            emit_stderr_digest("receipt", [f"invalid verify JSON: {exc}"])
            return EXIT_TEMPFAIL
        if not isinstance(loaded_verification, dict):
            emit_stderr_digest("receipt", ["invalid verify JSON: expected JSON object"])
            return EXIT_FAIL
        verification = loaded_verification
    req_state = resolve_requirements_state(repo)
    warnings: list[str] = []
    publish_outcome = getattr(args, "publish_outcome", "") or "unknown"
    v_status_from_json = str(verification.get("status") or "").strip() if isinstance(verification, dict) else ""
    verify_status = getattr(args, "verify_status", "") or v_status_from_json or "unknown"
    if not base_sha:
        warnings.append("missing base_sha")
    if not head_sha:
        warnings.append("missing head_sha")
    if not review:
        warnings.append("missing review ledger")
    else:
        rev_sha = str(review.get("reviewed_sha") or "").strip()
        if head_sha and rev_sha and rev_sha != head_sha:
            warnings.append(f"ledger reviewed_sha ({rev_sha}) != receipt head_sha ({head_sha})")
        elif head_sha and not rev_sha:
            warnings.append("ledger missing reviewed_sha")
        rev_verdict = str(review.get("verdict") or "").strip().lower()
        if rev_verdict not in ("approve", "approved", "pass", "done"):
            warnings.append(f"review ledger verdict is '{rev_verdict or 'missing'}'")
        ob_raw = review.get("open_blocking", 0)
        if isinstance(ob_raw, bool) or not isinstance(ob_raw, int):
            warnings.append(f"review ledger open_blocking is invalid ({ob_raw!r})")
        elif ob_raw != 0:
            warnings.append(f"review ledger has open_blocking={ob_raw}")
        cov_errs = review.get("coverage_errors")
        if cov_errs:
            cov_count = len(cov_errs) if isinstance(cov_errs, list) else 1
            warnings.append(f"review ledger has coverage_errors ({cov_count})")
    if not verification and verify_status == "unknown":
        warnings.append("missing verification evidence")
    elif isinstance(verification, dict) and verification:
        v_head = str(verification.get("head_sha") or "").strip()
        if head_sha and v_head and v_head != head_sha:
            warnings.append(f"verify JSON head_sha ({v_head}) != receipt head_sha ({head_sha})")
        elif head_sha and not v_head:
            warnings.append("verify JSON missing head_sha")
        if verify_status not in ("passed", "pass"):
            warnings.append(f"verification status is '{verify_status}'")

    rec = {
        "schema": "gc.receipt.v1",
        "workflow_id": args.workflow_id or "",
        "tier": args.tier or "",
        "publish_mode": args.publish_mode or "ff_local",
        "publish_outcome": publish_outcome,
        "verify_status": verify_status,
        "base_sha": base_sha,
        "head_sha": head_sha,
        "commits": commits,
        "files_changed": files_changed,
        "requirements": {"status": req_state["status"], "path": req_state["rel_path"], "sha256": req_state["sha256"]},
        "verification": verification,
        "review": {
            "verdict": review.get("verdict", ""),
            "reviewed_sha": review.get("reviewed_sha", ""),
            "open_blocking": review.get("open_blocking", 0),
            "open_advisory": review.get("open_advisory", 0),
            "resolved_count": review.get("resolved_count", 0),
        } if review else {},
        "warnings": warnings,
    }
    md_lines = [
        f"# Run Receipt: {rec['workflow_id'] or head_sha[:10] or repo.name}",
        "",
        f"- **Tier:** `{rec['tier'] or 'standard'}`",
        f"- **Publish Mode:** `{rec['publish_mode']}` (outcome: `{publish_outcome}`)",
        f"- **Verification:** `{verify_status}`",
        f"- **Range:** `{base_sha[:10] or '-'}..{head_sha[:10] or '-'}`",
        f"- **Requirements:** `{req_state['status']}` (`{req_state['rel_path'] or 'none'}`)",
        f"- **Commits:** {len(commits)}",
        f"- **Files Changed:** {len(files_changed)}",
    ]
    if rec["review"]:
        md_lines.append(f"- **Review:** `{rec['review']['verdict']}` (blocking={rec['review']['open_blocking']}, resolved={rec['review']['resolved_count']})")
    if warnings:
        md_lines.extend(["", "## Warnings", *[f"- {w}" for w in warnings]])
    if commits:
        md_lines.extend(["", "## Commits", *[f"- {c}" for c in commits]])
    md = "\n".join(md_lines) + "\n"

    if getattr(args, "strict", False) and warnings:
        emit_stderr_digest("receipt", warnings)
        return EXIT_FAIL

    art_root = Path(args.artifact_root) if args.artifact_root else None
    out_json = Path(args.output_json) if args.output_json else (art_root / "receipt.json" if art_root else None)
    out_md = Path(args.output_md) if args.output_md else (art_root / "receipt.md" if art_root else None)
    if out_json:
        atomic_write_json(out_json, rec)
    if out_md:
        atomic_write_text(out_md, md)
    if args.format == "md":
        sys.stdout.write(md)
    else:
        print(json.dumps(rec, indent=2, sort_keys=True))
    return EXIT_OK


def cmd_profile(args: argparse.Namespace) -> int:
    root = Path(args.artifact_root)
    if not root.is_dir():
        emit_stderr_digest("profile", [f"artifact root not found: {root}"])
        return EXIT_TEMPFAIL
    total_bytes = 0
    file_count = 0
    largest = ("", 0)
    oversized: list[dict[str, Any]] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        sz = p.stat().st_size
        total_bytes += sz
        file_count += 1
        rel = p.relative_to(root).as_posix()
        if sz > largest[1]:
            largest = (rel, sz)
        if sz > CONTEXT_MAX_BYTES:
            oversized.append({"path": rel, "bytes": sz, "limit": CONTEXT_MAX_BYTES})
    out = {
        "schema": "gc.profile.v1",
        "artifact_root": str(root),
        "file_count": file_count,
        "total_bytes": total_bytes,
        "largest_file": {"path": largest[0], "bytes": largest[1]},
        "oversized": oversized,
    }
    print(json.dumps(out, indent=2, sort_keys=True))
    return EXIT_OK


def cmd_repair(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        emit_stderr_digest("repair", [f"repo not found: {repo}"])
        return EXIT_TEMPFAIL
    actions: list[str] = []
    if (repo / "plans").exists() and is_git_repo(repo) and not git_is_ignored(repo, "plans/"):
        gi = repo / ".gitignore"
        if args.apply:
            existing = gi.read_text(encoding="utf-8") if gi.is_file() else ""
            sep = "" if (not existing or existing.endswith("\n")) else "\n"
            atomic_write_text(gi, existing + sep + "plans/\n")
            actions.append("added plans/ to .gitignore")
        else:
            actions.append("would add plans/ to .gitignore")
    out = {"ok": True, "applied": bool(args.apply), "actions": actions}
    print(json.dumps(out, indent=2, sort_keys=True))
    return EXIT_OK


def cmd_rollback(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not is_git_repo(repo):
        emit_stderr_digest("rollback", [f"not a git repository: {repo}"])
        return EXIT_TEMPFAIL
    prefix = "refs/gc-checkpoints/"
    if args.action == "list":
        proc = git_run(repo, "for-each-ref", "--format=%(refname) %(objectname)", prefix)
        refs = [{"ref": ln.split()[0], "sha": ln.split()[1]} for ln in proc.stdout.splitlines() if ln.strip()]
        print(json.dumps({"refs": refs}, indent=2, sort_keys=True))
        return EXIT_OK
    name = re.sub(r"[^A-Za-z0-9._/-]+", "-", (args.name or "").strip()).strip("/")
    if not name:
        emit_stderr_digest("rollback", ["--name is required for create|restore|delete"])
        return EXIT_USAGE
    ref = f"{prefix}{name}"
    if args.action == "create":
        target = args.ref or "HEAD"
        git_run(repo, "update-ref", ref, target, check=True)
        sha = git_run(repo, "rev-parse", ref, check=True).stdout.strip()
        print(json.dumps({"ok": True, "action": "create", "ref": ref, "sha": sha}, sort_keys=True))
        return EXIT_OK
    if args.action == "delete":
        git_run(repo, "update-ref", "-d", ref, check=True)
        print(json.dumps({"ok": True, "action": "delete", "ref": ref}, sort_keys=True))
        return EXIT_OK
    if args.action == "restore":
        sha = git_run(repo, "rev-parse", "--verify", ref).stdout.strip()
        if not sha:
            emit_stderr_digest("rollback", [f"checkpoint not found: {ref}"])
            return EXIT_FAIL
        if args.apply:
            git_run(repo, "reset", "--hard", sha, check=True)
        print(json.dumps({"ok": True, "action": "restore", "ref": ref, "sha": sha, "applied": bool(args.apply)}, sort_keys=True))
        return EXIT_OK
    return EXIT_USAGE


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


def _extract_md_h3_section(body: str, heading_id: str) -> str:
    start_pat = re.compile(rf"^###\s+{re.escape(heading_id)}\b[^\n]*$")
    fence_pat = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
    boundary_pat = re.compile(r"^#{1,3}\s")
    lines = body.splitlines()
    start_idx: int | None = None
    in_fence = False
    fence_char = ""
    fence_len = 0
    for idx, line in enumerate(lines):
        fm = fence_pat.match(line)
        if fm:
            marker = fm.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len and line[fm.end():].strip() == "":
                in_fence = False
            continue
        if in_fence:
            continue
        if start_idx is None:
            if start_pat.match(line):
                start_idx = idx + 1
        elif boundary_pat.match(line):
            return "\n".join(lines[start_idx:idx]).strip()
    if start_idx is None:
        return ""
    return "\n".join(lines[start_idx:]).strip()


def _parse_docs_sweep_units(fm: dict[str, Any], body: str) -> list[dict[str, Any]]:
    schema = fm.get("schema")
    if schema is not None and schema != "docs-sweep.plan.v1":
        raise ValueError(f"schema must be 'docs-sweep.plan.v1', got {schema!r}")
    units = fm.get("edit_units")
    if not isinstance(units, list):
        raise TypeError("docs-sweep plan frontmatter must contain edit_units list")
    parsed: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_files: dict[str, str] = {}
    for idx, u in enumerate(units):
        if not isinstance(u, dict):
            raise TypeError(f"edit_units[{idx}] must be a mapping")
        uid = str(u.get("id") or "").strip()
        if not re.fullmatch(r"EDIT-\d+", uid):
            raise ValueError(f"edit_units[{idx}].id must match 'EDIT-NN', got {uid!r}")
        if uid in seen_ids:
            raise ValueError(f"duplicate edit unit id {uid!r}")
        seen_ids.add(uid)
        title = str(u.get("title") or "").strip()
        if not title:
            raise ValueError(f"edit_units[{idx}] ({uid}): title must be non-empty")
        files = u.get("files")
        if not isinstance(files, list) or not (1 <= len(files) <= 2):
            raise ValueError(f"edit_units[{idx}] ({uid}): files must contain 1 to 2 paths")
        clean_files: list[str] = []
        for f in files:
            rel = str(f or "").strip()
            if not rel or rel.startswith("/") or ".." in Path(rel).parts or "\\" in rel:
                raise ValueError(f"edit_units[{idx}] ({uid}): invalid repo-relative path {rel!r}")
            if rel in (CANONICAL_REQ_REL, LEGACY_REQ_REL):
                raise ValueError(f"edit_units[{idx}] ({uid}): {rel!r} is protected and cannot be edited by docs-sweep")
            if rel in seen_files:
                raise ValueError(f"file {rel!r} appears in both {seen_files[rel]} and {uid}; units must be disjoint")
            seen_files[rel] = uid
            clean_files.append(rel)
        section_body = _extract_md_h3_section(body, uid)
        if not section_body:
            raise ValueError(f"markdown body is missing '### {uid}' section")
        parsed.append({"id": uid, "title": title, "files": clean_files, "description": section_body})
    return parsed


def _parse_build_units(fm: dict[str, Any], body: str) -> list[dict[str, Any]]:
    raw_items = fm.get("work_items")
    if raw_items is None:
        raw_items = fm.get("work_units")
    if raw_items is None:
        raw_items = fm.get("items")
    if raw_items is None:
        raise ValueError("build decomposition frontmatter must contain work_items, work_units, or items list")
    if not isinstance(raw_items, list):
        raise TypeError("build decomposition items must be a list")
    parsed: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise TypeError(f"item[{idx}] must be a mapping")
        uid = str(item.get("id") or item.get("key") or f"ITEM-{idx + 1:02d}").strip()
        if uid in seen_ids:
            raise ValueError(f"duplicate build work item id {uid!r}")
        seen_ids.add(uid)
        title = str(item.get("title") or uid).strip()
        desc = str(item.get("description") or "").strip() or _extract_md_h3_section(body, uid) or title
        deps_raw = item.get("depends_on")
        if deps_raw is None:
            deps_raw = item.get("deps")
        if deps_raw is None:
            deps_raw = item.get("needs")
        deps = [str(d).strip() for d in (deps_raw or []) if str(d).strip()] if isinstance(deps_raw, list) else []
        files_raw = item.get("files") if item.get("files") is not None else item.get("owned_files")
        files = [str(f).strip() for f in (files_raw or []) if str(f).strip()] if isinstance(files_raw, list) else []
        parsed.append({"id": uid, "title": title, "description": desc, "depends_on": deps, "files": files})
    return parsed


_AUTO_ITEMS_KEYS = ("items", "work_items", "work_units", "edit_units", "tasks")


def _normalize_namespace(raw: str) -> str:
    ns = re.sub(r"[^a-z0-9_]+", "_", raw.strip().lower().replace("-", "_")).strip("_")
    return ns or "generic"


def _infer_namespace(
    mode: str,
    explicit_ns: str,
    fm: dict[str, Any],
    policy: dict[str, Any],
) -> str:
    if explicit_ns:
        return _normalize_namespace(explicit_ns)
    if policy.get("namespace"):
        return _normalize_namespace(str(policy["namespace"]))
    low_mode = mode.strip().lower()
    if low_mode and low_mode not in ("auto", "generic"):
        return _normalize_namespace(low_mode)
    schema = str(fm.get("schema") or "").strip().lower()
    if schema == "docs-sweep.plan.v1" or schema.startswith("docs-sweep."):
        return "docs_sweep"
    if schema == "gc.build.decomposition.v1" or schema.startswith("gc.build."):
        return "build"
    if schema:
        parts = [p for p in re.split(r"[.\-]", schema) if p and not re.fullmatch(r"v\d+", p)]
        if len(parts) >= 2:
            return _normalize_namespace(parts[-1])
        if parts:
            return _normalize_namespace(parts[0])
    if "edit_units" in fm:
        return "docs_sweep"
    if "work_items" in fm or "work_units" in fm:
        return "build"
    return "generic"


def _parse_generic_units(
    fm: dict[str, Any],
    body: str,
    *,
    namespace: str,
    items_key: str,
    max_files_per_unit: int | None,
    require_disjoint_files: bool,
    protect_paths: set[str],
    require_h3_body: bool,
    require_edit_id: bool,
    include_source: bool = False,
) -> list[dict[str, Any]]:
    raw_items: Any = None
    chosen_key = ""
    if items_key:
        if items_key not in fm:
            raise ValueError(f"plan frontmatter missing requested items key {items_key!r}")
        raw_items = fm.get(items_key)
        chosen_key = items_key
    else:
        for k in _AUTO_ITEMS_KEYS:
            if k in fm:
                raw_items = fm.get(k)
                chosen_key = k
                break
    if raw_items is None:
        raise ValueError(
            f"plan frontmatter must contain one of {list(_AUTO_ITEMS_KEYS)} (or specify --items-key)"
        )
    if not isinstance(raw_items, list):
        raise TypeError(f"plan frontmatter field {chosen_key!r} must be a list")

    parsed: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_files: dict[str, str] = {}
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise TypeError(f"{chosen_key}[{idx}] must be a mapping")
        uid = str(item.get("id") or item.get("key") or f"ITEM-{idx + 1:02d}").strip()
        if require_edit_id and not re.fullmatch(r"EDIT-\d+", uid):
            raise ValueError(f"{chosen_key}[{idx}].id must match 'EDIT-NN', got {uid!r}")
        if uid in seen_ids:
            raise ValueError(f"duplicate item id {uid!r}")
        seen_ids.add(uid)

        title = str(item.get("title") or "").strip()
        if not title:
            if namespace == "docs_sweep":
                raise ValueError(f"{chosen_key}[{idx}] ({uid}): title must be non-empty")
            title = uid

        files_raw = item.get("files") if item.get("files") is not None else item.get("owned_files")
        clean_files: list[str] = []
        if files_raw is not None:
            if not isinstance(files_raw, list):
                raise ValueError(f"{chosen_key}[{idx}] ({uid}): files must be a list")
            for f in files_raw:
                rel = str(f or "").strip()
                if not rel or rel.startswith("/") or ".." in Path(rel).parts or "\\" in rel:
                    raise ValueError(f"{chosen_key}[{idx}] ({uid}): invalid repo-relative path {rel!r}")
                if rel in protect_paths:
                    raise ValueError(f"{chosen_key}[{idx}] ({uid}): {rel!r} is protected and cannot be edited")
                if require_disjoint_files:
                    if rel in seen_files:
                        raise ValueError(
                            f"file {rel!r} appears in both {seen_files[rel]} and {uid}; units must be disjoint"
                        )
                    seen_files[rel] = uid
                clean_files.append(rel)

        if max_files_per_unit is not None:
            if not clean_files and namespace == "docs_sweep":
                raise ValueError(f"{chosen_key}[{idx}] ({uid}): files must contain 1 to {max_files_per_unit} paths")
            if len(clean_files) > max_files_per_unit:
                raise ValueError(
                    f"{chosen_key}[{idx}] ({uid}): files count {len(clean_files)} exceeds max {max_files_per_unit}"
                )

        section_body = _extract_md_h3_section(body, uid)
        if require_h3_body and not section_body:
            raise ValueError(f"markdown body is missing '### {uid}' section")
        yaml_desc = str(item.get("description") or "").strip()
        desc = yaml_desc or section_body or title

        deps_raw = item.get("depends_on")
        if deps_raw is None:
            deps_raw = item.get("deps")
        if deps_raw is None:
            deps_raw = item.get("needs")
        deps = [str(d).strip() for d in (deps_raw or []) if str(d).strip()] if isinstance(deps_raw, list) else []

        extra_meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        unit: dict[str, Any] = {
            "id": uid,
            "title": title,
            "files": clean_files,
            "description": desc,
            "depends_on": deps,
            "metadata": {str(k): str(v) for k, v in extra_meta.items()},
        }
        if include_source:
            unit["_yaml_description"] = yaml_desc
            unit["_section_body"] = section_body
            raw_pu = extra_meta.get("plan_unit")
            if raw_pu is None or not str(raw_pu).strip():
                raw_pu = item.get("plan_unit")
            unit["_raw_plan_unit"] = "" if raw_pu is None else str(raw_pu).strip()
        parsed.append(unit)
    return parsed


_BUILD_PLACEHOLDER_VALUES = frozenset({"tbd", "todo", "none", "n/a", "na", "null", "unknown", "-", "pending"})
_PLAN_UNIT_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]*$")
_PLAN_UNIT_HEADING_RE = re.compile(r"^#{2,4}\s+(U\d+(?:\.\d+)?|UNIT[-_]\d+)\b")
_PLAN_UNIT_INLINE_RE = re.compile(
    r"(?im)^[ \t]*(?:[-*][ \t]+)?(?:\*\*)?plan[_\s]+unit(?:\*\*)?[ \t]*[:=][ \t]*\*{0,2}`?([A-Za-z0-9][A-Za-z0-9._-]*)`?"
)
_BUILD_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
_BUILD_FIELD_PATTERNS: dict[str, str] = {
    "objective": r"objective|goal|purpose",
    "outcomes": (
        r"observable\s+outcomes?|outcomes?|acceptance(?:\s+criteria|\s+examples?)?"
        r"|expected\s+(?:behavio(?:u)?r|outcomes?|result|output)"
        r"|behavio(?:u)?r(?:al)?(?:\s+changes?)?|deliverables?|test\s+scenarios?"
    ),
    "owned_paths": r"owned\s+paths?|files?",
    "exclusions": r"exclusions?|negative\s+scope|out[\s-]+of[\s-]+scope|non[\s-]+goals?|do\s+not\s+(?:touch|modify|change)",
    "verification": (
        r"(?:focused\s+)?(?:verification|verify|verif(?:y|ication)\s+(?:command|check|steps?|plan)"
        r"|checks?|focused\s+check|test\s+(?:command|plan|scenarios?|cases?|expectation)|tests?)"
    ),
    "non_behavioral": r"non[\s-]+behavio(?:u)?ral|no\s+behavio(?:u)?ral\s+change|docs[\s-]+only",
}
_BUILD_INLINE_NON_BEHAVIORAL_RE = re.compile(
    r"(?i)\b(?:non[\s-]+behavio(?:u)?ral|no\s+behavio(?:u)?ral\s+change|docs[\s-]+only)\b"
    r"[ \t]*(?:--|—|-|:|because|\()[ \t]*([^\n.;]+)"
)
_BUILD_REASONED_NONE_RE = re.compile(
    r"(?is)^none\b[ \t]*(?:--|—|-|:|\(|because\b)[ \t]*(.+)$"
)
_BUILD_ANY_FIELD_START_RE = re.compile(
    r"^[ \t]*(?:[-*][ \t]+)?(?:\*\*)?(?:"
    + "|".join(_BUILD_FIELD_PATTERNS.values())
    + r")(?:\*\*)?[ \t]*:",
    re.IGNORECASE,
)


def _normalize_build_text(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[`*_]+", "", text)).strip().lower()


def _extract_md_field_values(text: str, label_regex: str) -> list[str]:
    """Extract inline, multi-line, or subheading values for Markdown field labels."""
    inline_re = re.compile(
        rf"^(?:[ \t]*[-*][ \t]+|[ \t]*)(?:\*\*)?(?:{label_regex})(?:\*\*)?[ \t]*:(?:\*\*)?[ \t]*(.*)$",
        re.IGNORECASE,
    )
    heading_re = re.compile(
        rf"^[ \t]*#{{4,6}}[ \t]+(?:\*\*)?(?:{label_regex})(?:\*\*)?[ \t]*$",
        re.IGNORECASE,
    )
    # Also support prose sentences where multiple labeled fields appear on one line.
    inline_mid_re = re.compile(
        rf"(?:^|[.!?][ \t]+)(?:\*\*)?(?:{label_regex})(?:\*\*)?[ \t]*:(?:\*\*)?[ \t]*([^.!?\n]+)",
        re.IGNORECASE,
    )
    lines = text.splitlines()
    values: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    i = 0
    while i < len(lines):
        line = lines[i]
        fm = _BUILD_FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len and line[fm.end():].strip() == "":
                in_fence = False
            i += 1
            continue
        if in_fence:
            i += 1
            continue

        m_inline = inline_re.match(line)
        m_head = heading_re.match(line)
        if m_inline or m_head:
            val_lines: list[str] = []
            if m_inline:
                inline_val = m_inline.group(1).strip()
                if inline_val:
                    val_lines.append(inline_val)
            j = i + 1
            if not val_lines:
                sub_fence = False
                sub_char = ""
                sub_len = 0
                while j < len(lines):
                    nxt = lines[j]
                    sfm = _BUILD_FENCE_RE.match(nxt)
                    if sfm:
                        smarker = sfm.group(1)
                        if not sub_fence:
                            sub_fence = True
                            sub_char = smarker[0]
                            sub_len = len(smarker)
                        elif smarker[0] == sub_char and len(smarker) >= sub_len and nxt[sfm.end():].strip() == "":
                            sub_fence = False
                        val_lines.append(nxt)
                        j += 1
                        continue
                    if not sub_fence:
                        if not nxt.strip():
                            if val_lines:
                                break
                            j += 1
                            continue
                        if re.match(r"^[ \t]*#{1,6}\s", nxt) or _BUILD_ANY_FIELD_START_RE.match(nxt):
                            break
                    val_lines.append(nxt.strip())
                    j += 1
            values.append(" ".join(val_lines).strip())
            i = j
            continue
        m_mid = inline_mid_re.search(line)
        if m_mid:
            values.append(m_mid.group(1).strip())
        i += 1
    return values


def _value_is_substantive(val: str, *, allow_reasoned_none: bool = False) -> bool:
    cleaned = re.sub(r"[`*_]+", "", val).strip().strip(".,;:")
    if not cleaned:
        return False
    low = cleaned.lower()
    if low in _BUILD_PLACEHOLDER_VALUES:
        return False
    if low.startswith("none"):
        if not allow_reasoned_none:
            return False
        m = _BUILD_REASONED_NONE_RE.match(cleaned)
        if not m:
            return False
        reason = re.sub(r"[\s().,;:]+", " ", m.group(1)).strip()
        return len(reason.replace(" ", "")) >= 8 and len(reason.split()) >= 2
    return len(cleaned) >= 4


def _resolve_approved_plan_path(
    decomp_path: Path,
    root_meta: Mapping[str, Any],
) -> tuple[Path | None, bool]:
    raw = str(root_meta.get("gc.build.plan_path") or "").strip()
    if raw:
        cand = Path(raw)
        if cand.is_absolute():
            return (cand, True) if cand.is_file() else (None, True)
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
                return resolved, True
        return None, True
    return decomp_path, False


def _extract_plan_unit_ids(plan_path: Path, *, is_external_plan: bool) -> set[str]:
    text = plan_path.read_text(encoding="utf-8", errors="replace")
    body = text
    ids: set[str] = set()
    if text.startswith(("---\n", "---\r\n")):
        try:
            fm, body = parse_frontmatter_strict(text)
            if is_external_plan:
                for key in ("units", "work_units"):
                    raw = fm.get(key)
                    if isinstance(raw, list):
                        for entry in raw:
                            if isinstance(entry, dict) and entry.get("id"):
                                ids.add(str(entry["id"]).strip())
        except YamlError:
            body = text
    in_fence = False
    fence_char = ""
    fence_len = 0
    for line in body.splitlines():
        fm = _BUILD_FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len and line[fm.end():].strip() == "":
                in_fence = False
            continue
        if in_fence:
            continue
        m = _PLAN_UNIT_HEADING_RE.match(line)
        if m:
            ids.add(m.group(1))
    return ids


def _has_reasoned_non_behavioral(text: str) -> bool:
    for val in _extract_md_field_values(text, _BUILD_FIELD_PATTERNS["non_behavioral"]):
        if _value_is_substantive(val):
            return True
    for m in _BUILD_INLINE_NON_BEHAVIORAL_RE.finditer(text):
        reason = re.sub(r"[`*_]+", "", m.group(1)).strip()
        if len(reason.replace(" ", "")) >= 8 and len(reason.split()) >= 2:
            return True
    return False


def _validate_build_units(
    units: list[dict[str, Any]],
    *,
    decomp_path: Path,
    root_meta: Mapping[str, Any],
) -> list[str]:
    """Validate all build work items atomically before creating any convoy or child bead."""
    plan_file, is_external = _resolve_approved_plan_path(decomp_path, root_meta)
    defined_plan_units: set[str] = set()
    if plan_file is not None:
        defined_plan_units = _extract_plan_unit_ids(plan_file, is_external_plan=is_external)

    errors: list[str] = []
    for unit in units:
        uid = unit["id"]
        title = unit["title"]
        desc = unit["description"]
        yaml_desc = str(unit.get("_yaml_description") or "")
        section_body = str(unit.get("_section_body") or "")
        raw_plan_unit = str(unit.get("_raw_plan_unit") or "").strip()

        if not raw_plan_unit:
            m_pu = _PLAN_UNIT_INLINE_RE.search(desc)
            if m_pu:
                raw_plan_unit = m_pu.group(1).strip()

        if not raw_plan_unit:
            errors.append(f"{uid}: missing required metadata.plan_unit reference")
        else:
            pu_tokens = [tok.strip() for tok in raw_plan_unit.split(",") if tok.strip()]
            bad_tokens = [
                tok for tok in pu_tokens
                if tok.lower() in _BUILD_PLACEHOLDER_VALUES or not _PLAN_UNIT_ID_RE.match(tok)
            ]
            if not pu_tokens or bad_tokens:
                errors.append(f"{uid}: invalid metadata.plan_unit value {raw_plan_unit!r}")
            else:
                if defined_plan_units:
                    missing_pu = [tok for tok in pu_tokens if tok not in defined_plan_units]
                    if missing_pu:
                        expected = ", ".join(sorted(defined_plan_units))
                        plan_label = str(plan_file) if plan_file is not None else "plan"
                        errors.append(
                            f"{uid}: plan_unit {', '.join(repr(t) for t in missing_pu)} not found in approved plan "
                            f"{plan_label} (defined units: {expected})"
                        )
                if not unit["metadata"].get("plan_unit"):
                    unit["metadata"]["plan_unit"] = ", ".join(pu_tokens)

        norm_yaml = _normalize_build_text(yaml_desc)
        norm_sec = _normalize_build_text(section_body)
        if yaml_desc and section_body and norm_sec not in norm_yaml:
            missing_cats = [
                cat
                for cat in ("objective", "outcomes", "owned_paths", "exclusions", "verification")
                if _extract_md_field_values(section_body, _BUILD_FIELD_PATTERNS[cat])
                and not _extract_md_field_values(yaml_desc, _BUILD_FIELD_PATTERNS[cat])
            ]
            truncated = len(norm_sec) >= 60 and len(norm_yaml) < int(len(norm_sec) * 0.75)
            if truncated or missing_cats:
                detail = f" (missing: {', '.join(missing_cats)})" if missing_cats else ""
                errors.append(
                    f"{uid}: explicit YAML description ({len(yaml_desc)} chars) obscures detailed "
                    f"'### {uid}' Markdown section ({len(section_body)} chars){detail}; "
                    f"omit YAML description to use the Markdown section verbatim or include all details"
                )

        norm_desc = _normalize_build_text(desc)
        norm_title = _normalize_build_text(title)
        norm_uid = _normalize_build_text(uid)
        remainder = norm_desc.removeprefix(norm_title).strip() if norm_title and norm_desc.startswith(norm_title) else norm_desc
        is_title_only = (
            not norm_desc
            or norm_desc in (norm_title, norm_uid, f"{norm_uid} {norm_title}".strip())
            or (norm_title and norm_desc.startswith(norm_title) and len(remainder) < 25)
            or len(norm_desc) < 40
            or len(norm_desc.split()) < 8
        )
        if is_title_only:
            errors.append(
                f"{uid}: rendered description is title-only or too terse ({len(norm_desc)} chars); "
                f"include objective, observable outcomes, owned paths, exclusions, and focused verification"
            )
            continue

        has_outcomes = any(
            _value_is_substantive(val)
            for val in _extract_md_field_values(desc, _BUILD_FIELD_PATTERNS["outcomes"])
        ) or _has_reasoned_non_behavioral(desc)
        if not has_outcomes:
            errors.append(
                f"{uid}: rendered description lacks observable outcomes/behavior "
                f"(or a reasoned non-behavioral/docs-only statement)"
            )

        has_verification = any(
            _value_is_substantive(val, allow_reasoned_none=True)
            for val in _extract_md_field_values(desc, _BUILD_FIELD_PATTERNS["verification"])
        )
        if not has_verification:
            errors.append(
                f"{uid}: rendered description lacks substantive verification "
                f"(provide a focused check or 'Test expectation: none -- <reason>')"
            )

    return errors


def cmd_mint_convoy(args: argparse.Namespace) -> int:
    root_id = args.root.strip()
    plan_path = Path(args.plan)
    raw_mode = (args.mode or "auto").strip()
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

    policy = fm.get("convoy") if isinstance(fm.get("convoy"), dict) else {}
    ns = _infer_namespace(raw_mode, args.namespace, fm, policy)

    plan_sha256 = sha256_file(plan_path)
    root_meta = _fetch_root_metadata(root_id, dry_run=args.dry_run)
    var_convoy = str(root_meta.get("gc.var.convoy_id") or "").strip()
    input_convoy = str(root_meta.get("gc.input_convoy_id") or "").strip()
    pending_convoy = str(root_meta.get(f"gc.{ns}.pending_convoy_id") or "").strip()
    recorded_plan_sha = str(root_meta.get(f"gc.{ns}.plan_sha256") or "").strip()

    # Check idempotency across generic and preset keys.
    candidate_keys = [f"gc.{ns}.convoy_id"]
    if ns == "docs_sweep":
        candidate_keys.insert(0, "gc.docs_sweep.edit_convoy_id")
    elif ns == "build":
        candidate_keys.insert(0, "gc.build.implementation_convoy_id")
    existing = ""
    for ck in candidate_keys:
        val = str(root_meta.get(ck) or "").strip()
        if val and val != var_convoy:
            existing = val
            break
    if not existing and input_convoy and input_convoy != var_convoy:
        existing = input_convoy
    if pending_convoy and pending_convoy != existing:
        emit_stderr_digest(
            "mint-convoy",
            [
                (
                    f"ambiguous partial mint state on {root_id}: pending_convoy_id={pending_convoy} "
                    f"(recorded plan_sha256={recorded_plan_sha[:12] or 'unset'}); clean up or reconcile before retrying"
                ),
            ],
        )
        return EXIT_FAIL
    if existing:
        if recorded_plan_sha and recorded_plan_sha != plan_sha256:
            emit_stderr_digest(
                "mint-convoy",
                [
                    (
                        f"plan changed after convoy {existing} was minted "
                        f"(recorded {recorded_plan_sha[:12]} != current {plan_sha256[:12]})"
                    ),
                ],
            )
            return EXIT_FAIL
        count_val = (
            root_meta.get(f"gc.{ns}.item_count")
            or (root_meta.get("gc.docs_sweep.edit_count") if ns == "docs_sweep" else None)
            or (root_meta.get("gc.build.work_item_count") if ns == "build" else None)
            or 0
        )
        out = {
            "convoy_id": existing,
            "namespace": ns,
            "count": int(count_val),
            "plan_sha256": plan_sha256,
            "short_circuit": False,
            "idempotent_skip": True,
        }
        print(json.dumps(out, sort_keys=True) if args.format == "json" else f"idempotent convoy_id={existing}")
        return EXIT_OK

    # Merge policy defaults with preset defaults and explicit CLI flags.
    max_files = args.max_files_per_unit
    raw_mf = policy.get("max_files_per_unit")
    if max_files is None and isinstance(raw_mf, int) and not isinstance(raw_mf, bool):
        max_files = int(raw_mf)
    if max_files is None and ns == "docs_sweep":
        max_files = 2

    disjoint_files = bool(args.require_disjoint_files) or bool(policy.get("disjoint_files", False)) or (ns == "docs_sweep")
    protect_paths: set[str] = set()
    if isinstance(policy.get("protect_paths"), list):
        protect_paths.update(str(p).strip() for p in policy["protect_paths"] if str(p).strip())
    if ns == "docs_sweep":
        protect_paths.update({CANONICAL_REQ_REL, LEGACY_REQ_REL})

    short_circuit_empty = bool(policy.get("short_circuit_empty", True))
    item_label = str(policy.get("item_label") or ("edit_unit" if ns == "docs_sweep" else "work_item"))
    convoy_title = str(policy.get("title") or f"{ns}: {root_id}")

    low_mode = raw_mode.lower()
    is_build_mode = low_mode == "build" or (low_mode == "auto" and ns == "build")
    if ns == "docs_sweep" and fm.get("schema") is not None and fm.get("schema") != "docs-sweep.plan.v1":
        emit_stderr_digest("mint-convoy", [f"schema must be 'docs-sweep.plan.v1', got {fm.get('schema')!r}"])
        return EXIT_FAIL
    try:
        units = _parse_generic_units(
            fm,
            body,
            namespace=ns,
            items_key=args.items_key,
            max_files_per_unit=max_files,
            require_disjoint_files=disjoint_files,
            protect_paths=protect_paths,
            require_h3_body=(ns == "docs_sweep"),
            require_edit_id=(ns == "docs_sweep"),
            include_source=is_build_mode,
        )
    except (ValueError, TypeError) as exc:
        emit_stderr_digest("mint-convoy", [str(exc)])
        return EXIT_FAIL

    if not units:
        if not args.dry_run:
            empty_meta: dict[str, str] = {f"gc.{ns}.item_count": "0"}
            if ns == "docs_sweep":
                empty_meta["gc.docs_sweep.edit_count"] = "0"
            elif ns == "build":
                empty_meta["gc.build.work_item_count"] = "0"
            _gc_bd_run("update", root_id, "--metadata", json.dumps(empty_meta, sort_keys=True))
        out = {"convoy_id": "", "namespace": ns, "count": 0, "short_circuit": short_circuit_empty}
        print(json.dumps(out, sort_keys=True) if args.format == "json" else f"short_circuit={str(short_circuit_empty).lower()} count=0")
        return EXIT_OK

    if is_build_mode:
        build_errors = _validate_build_units(units, decomp_path=plan_path, root_meta=root_meta)
        if build_errors:
            emit_stderr_digest("mint-convoy", build_errors)
            return EXIT_FAIL

    if args.dry_run:
        out = {
            "convoy_id": "dry-run-convoy",
            "namespace": ns,
            "count": len(units),
            "short_circuit": False,
            "dry_run": True,
            "mode": raw_mode,
            "items": [u["id"] for u in units],
        }
        print(json.dumps(out, sort_keys=True) if args.format == "json" else f"dry-run: would mint {len(units)} {ns} beads")
        return EXIT_OK

    artifact_root = (
        args.artifact_root
        or str(root_meta.get(f"gc.{ns}.artifact_root") or "")
        or str(root_meta.get("gc.artifact_root") or "")
    )
    convoy_meta: dict[str, str] = {
        "gc.root_bead_id": root_id,
        "gc.mint.mode": raw_mode,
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
    # Record pending convoy and plan digest immediately so mid-mint interruption fails closed on retry.
    _gc_bd_run(
        "update",
        root_id,
        "--metadata",
        json.dumps(
            {
                f"gc.{ns}.pending_convoy_id": convoy_id,
                f"gc.{ns}.plan_sha256": plan_sha256,
            },
            sort_keys=True,
        ),
    )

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
        if args.binding_prefix:
            meta["gc.binding_prefix"] = args.binding_prefix
        b_out = _gc_bd_run(
            "create",
            "--json",
            f"{u['id']}: {u['title']}",
            "-t",
            "task",
            "--description",
            u["description"],
            "--metadata",
            json.dumps(meta, sort_keys=True),
        ).stdout
        bead_id = _extract_bead_id(b_out)
        _gc_bd_run("update", bead_id, "--parent", convoy_id)
        id_map[u["id"]] = bead_id

    for u in units:
        child_id = id_map[u["id"]]
        for dep in u.get("depends_on") or []:
            dep_bead = id_map.get(dep, dep)
            _gc_bd_run("dep", "add", child_id, dep_bead)

    root_update: dict[str, str] = {
        "gc.input_convoy_id": convoy_id,
        f"gc.{ns}.convoy_id": convoy_id,
        f"gc.{ns}.item_count": str(len(units)),
        f"gc.{ns}.plan_sha256": plan_sha256,
        f"gc.{ns}.pending_convoy_id": "",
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
# Unified, formula-agnostic execution context resolver (34. resolve-context)
# ---------------------------------------------------------------------------

_SCOPE_ITER_RE = re.compile(r"\.iteration\.(\d+)(?:\.|$)")
_NS_META_KEY_RE = re.compile(
    r"^gc\.([a-z][a-z0-9_-]*)\.(?:worktree|work_dir|integration_worktree|integration_work_dir|integration_sha|base_sha|head_sha|final_sha|artifact_root)$"
)
_RESERVED_NS = {"context", "transition", "guard", "verify", "review", "var", "worktree", "mint", "ralph", "scope", "implementation"}


def _meta_str(meta: Mapping[str, Any], key: str) -> str:
    val = meta.get(key)
    if val is None:
        return ""
    if isinstance(val, bool):
        return "true" if val else "false"
    return str(val).strip()


def _first_meta(meta: Mapping[str, Any], keys: Sequence[str]) -> str:
    for k in keys:
        if not k:
            continue
        v = _meta_str(meta, k)
        if v:
            return v
    return ""


def _check_work_dir_consistency(meta: Mapping[str, Any], label: str) -> str:
    wd = _meta_str(meta, "work_dir")
    gc_wd = _meta_str(meta, "gc.work_dir")
    if wd and gc_wd and wd != gc_wd:
        raise ValueError(f"{label} work_dir mismatch: work_dir='{wd}' != gc.work_dir='{gc_wd}'")
    return gc_wd or wd


def _infer_context_namespace(
    explicit_ns: str,
    step_meta: Mapping[str, Any],
    root_meta: Mapping[str, Any],
) -> str:
    for cand in (
        explicit_ns,
        _meta_str(step_meta, "gc.context.namespace"),
        _meta_str(step_meta, "gc.transition.namespace"),
        _meta_str(root_meta, "gc.context.namespace"),
    ):
        if cand:
            return cand
    found: list[str] = []
    for k in sorted(root_meta):
        m = _NS_META_KEY_RE.match(k)
        if m:
            ns = m.group(1)
            if ns not in _RESERVED_NS and ns not in found and _meta_str(root_meta, k):
                found.append(ns)
    if len(found) == 1:
        return found[0]
    for pref in ("docs_sweep", "bugfix", "build", "research"):
        if pref in found:
            return pref
    return found[0] if found else ""


def _extract_enclosing_attempt(step_meta: Mapping[str, Any]) -> str:
    scope_ref = _meta_str(step_meta, "gc.scope_ref")
    if scope_ref:
        matches = _SCOPE_ITER_RE.findall(scope_ref)
        if matches:
            return matches[0]
    env_iter = os.environ.get("GC_ITERATION", "").strip()
    if env_iter:
        return env_iter
    return _meta_str(step_meta, "gc.attempt") or "1"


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


def resolve_execution_context(
    *,
    bead_id: str = "",
    repo_override: str = "",
    base_sha_override: str = "",
    head_sha_override: str = "",
    artifact_root_override: str = "",
    namespace_override: str = "",
    scope: str = "auto",
    fallback_repo: str = "",
    work_dir_keys_csv: str = "",
    base_sha_keys_csv: str = "",
    head_sha_keys_csv: str = "",
    artifact_root_keys_csv: str = "",
    require_clean: bool = False,
    require_committed: bool = False,
    allow_empty_range: bool = False,
) -> dict[str, Any]:
    """Resolve and validate execution context (checkout, base, head, artifact_root, attempt)
    agnostically across any formula using canonical generic keys, custom namespaces, or
    explicit key overrides. Fails closed on inconsistencies or missing committed ranges.
    """
    step_meta: dict[str, Any] = {}
    root_meta: dict[str, Any] = {}
    anchor_meta: dict[str, Any] = {}
    root_id = ""
    anchor_id = ""

    if bead_id:
        _, step_meta = _fetch_bead_meta_with_retry(bead_id)
        root_id = _meta_str(step_meta, "gc.root_bead_id") or bead_id
        if root_id == bead_id:
            root_meta = step_meta
        else:
            _, root_meta = _fetch_bead_meta_with_retry(root_id)

        anchor_id = _meta_str(root_meta, "gc.source_anchor_id")
        if not anchor_id:
            input_convoy = _meta_str(root_meta, "gc.input_convoy_id")
            if input_convoy:
                _, convoy_meta = _fetch_bead_meta_with_retry(input_convoy)
                if _meta_str(convoy_meta, "gc.synthetic_kind") == "drain-unit-convoy":
                    anchor_id = _meta_str(convoy_meta, "gc.drain_member_id")
        if anchor_id and anchor_id not in (bead_id, root_id):
            _, anchor_meta = _fetch_bead_meta_with_retry(anchor_id)

    eff_scope = scope
    if eff_scope == "auto":
        if _meta_str(step_meta, "gc.guard.bundle") == "integration" or _meta_str(step_meta, "gc.verify.mode") == "integration":
            eff_scope = "integration"
        else:
            eff_scope = "step"

    eff_step_meta: Mapping[str, Any] = {} if eff_scope == "root" else step_meta
    explicit_ns_set = bool(
        namespace_override.strip()
        or _meta_str(eff_step_meta, "gc.context.namespace")
        or _meta_str(eff_step_meta, "gc.transition.namespace")
        or _meta_str(root_meta, "gc.context.namespace")
    )
    ns = _infer_context_namespace(namespace_override, eff_step_meta, root_meta)

    # Custom key lists from CLI or bead metadata (formula-agnostic extensibility).
    wd_keys = parse_csv_arg(work_dir_keys_csv or _meta_str(eff_step_meta, "gc.context.work_dir_keys") or _meta_str(root_meta, "gc.context.work_dir_keys"))
    base_keys = parse_csv_arg(base_sha_keys_csv or _meta_str(eff_step_meta, "gc.context.base_sha_keys") or _meta_str(root_meta, "gc.context.base_sha_keys"))
    head_keys = parse_csv_arg(head_sha_keys_csv or _meta_str(eff_step_meta, "gc.context.head_sha_keys") or _meta_str(root_meta, "gc.context.head_sha_keys"))
    art_keys = parse_csv_arg(artifact_root_keys_csv or _meta_str(eff_step_meta, "gc.context.artifact_root_keys") or _meta_str(root_meta, "gc.context.artifact_root_keys"))

    # 1. Checkout / worktree path (checking work_dir vs gc.work_dir consistency on relevant beads).
    step_wd = _check_work_dir_consistency(eff_step_meta, "step") if eff_step_meta else ""
    root_wd = _check_work_dir_consistency(root_meta, "root") if root_meta else ""
    anchor_wd = _check_work_dir_consistency(anchor_meta, "anchor") if (anchor_meta and eff_scope == "step") else ""

    preset_int_wd = () if explicit_ns_set else ("gc.build.integration_worktree", "gc.build.integration_work_dir", "gc.build.shared_worktree", "gc.docs_sweep.worktree")
    ns_int_keys = [f"gc.{ns}.integration_worktree", f"gc.{ns}.integration_work_dir", f"gc.{ns}.worktree", f"gc.{ns}.work_dir"] if ns else []

    repo_path = repo_override.strip()
    if not repo_path and wd_keys:
        if eff_scope == "root":
            repo_path = _first_meta(root_meta, wd_keys)
        else:
            repo_path = _first_meta(eff_step_meta, wd_keys) or _first_meta(root_meta, wd_keys) or (_first_meta(anchor_meta, wd_keys) if eff_scope == "step" else "")
    elif not repo_path:
        if eff_scope == "root":
            repo_path = _meta_str(root_meta, "gc.context.work_dir") or root_wd
        elif eff_scope == "integration":
            repo_path = (
                _meta_str(eff_step_meta, "gc.context.work_dir")
                or step_wd
                or _meta_str(root_meta, "gc.context.work_dir")
                or _first_meta(root_meta, ns_int_keys)
                or _first_meta(root_meta, preset_int_wd)
                or root_wd
            )
        else:
            # step scope: step -> anchor -> custom namespace -> preset worktrees -> root
            repo_path = (
                _meta_str(eff_step_meta, "gc.context.work_dir")
                or step_wd
                or anchor_wd
                or _meta_str(root_meta, "gc.context.work_dir")
                or _first_meta(root_meta, ns_int_keys)
                or _first_meta(root_meta, preset_int_wd)
                or root_wd
            )
    if not repo_path:
        repo_path = fallback_repo.strip()

    # 2. Base SHA
    preset_base = () if explicit_ns_set else ("gc.implementation.base_sha", "gc.build.base_sha", "gc.bugfix.base_sha", "gc.docs_sweep.base_sha")
    base_sha = base_sha_override.strip()
    if not base_sha and base_keys:
        base_sha = _first_meta(eff_step_meta, base_keys) or (_first_meta(anchor_meta, base_keys) if eff_scope == "step" else "") or _first_meta(root_meta, base_keys)
    elif not base_sha:
        ns_base = (f"gc.{ns}.base_sha",) if ns else ()
        anchor_base = _first_meta(anchor_meta, ("gc.implementation.base_sha", "gc.base_sha", "base_sha")) if eff_scope == "step" else ""
        base_sha = (
            _first_meta(eff_step_meta, ("gc.context.base_sha", "gc.base_sha", "base_sha"))
            or anchor_base
            or _first_meta(root_meta, ("gc.context.base_sha", "gc.base_sha", *ns_base, *preset_base, "base_sha"))
        )

    # 3. Claimed Head SHA
    preset_head = () if explicit_ns_set else ("gc.implementation.head_sha", "gc.build.integration_sha", "gc.bugfix.head_sha", "gc.docs_sweep.final_sha", "gc.docs_sweep.head_sha")
    claimed_head_sha = head_sha_override.strip()
    if not claimed_head_sha and head_keys:
        claimed_head_sha = _first_meta(eff_step_meta, head_keys) or (_first_meta(anchor_meta, head_keys) if eff_scope == "step" else "") or _first_meta(root_meta, head_keys)
    elif not claimed_head_sha:
        ns_head = (f"gc.{ns}.integration_sha", f"gc.{ns}.final_sha", f"gc.{ns}.head_sha") if ns else ()
        anchor_head = _first_meta(anchor_meta, ("gc.implementation.head_sha", "gc.head_sha", "commit_sha", "head_sha")) if eff_scope == "step" else ""
        claimed_head_sha = (
            _first_meta(eff_step_meta, ("gc.context.head_sha", "gc.head_sha", "commit_sha", "head_sha"))
            or anchor_head
            or _first_meta(root_meta, ("gc.context.head_sha", "gc.head_sha", *ns_head, *preset_head, "commit_sha", "head_sha"))
        )

    # 4. Artifact Root
    preset_art = () if explicit_ns_set else ("gc.build.artifact_root", "gc.bugfix.artifact_root", "gc.docs_sweep.artifact_root", "gc.research.artifact_root")
    artifact_root = artifact_root_override.strip()
    if not artifact_root and art_keys:
        artifact_root = _first_meta(eff_step_meta, art_keys) or _first_meta(root_meta, art_keys)
    elif not artifact_root:
        ns_art = (f"gc.{ns}.artifact_root",) if ns else ()
        artifact_root = (
            _first_meta(eff_step_meta, ("gc.context.artifact_root", "gc.artifact_root"))
            or _first_meta(root_meta, ("gc.context.artifact_root", "gc.artifact_root", *ns_art, *preset_art, "gc.var.artifact_root"))
        )

    attempt = _extract_enclosing_attempt(step_meta) if step_meta else (os.environ.get("GC_ITERATION", "").strip() or "1")
    logical_step = _meta_str(step_meta, "gc.logical_bead_id") or _meta_str(step_meta, "gc.step_id") or bead_id or "local"
    logical_key = f"{root_id or 'local'}:{logical_step}"

    # 5. Fail-closed Git validation
    live_head = ""
    resolved_base = ""
    if require_clean or require_committed:
        if not repo_path:
            raise ValueError("could not resolve checkout directory")
        rp = Path(repo_path)
        if not rp.is_dir():
            raise ValueError(f"worktree directory does not exist: {repo_path}")
        if not is_git_repo(rp):
            raise ValueError(f"not a git worktree: {repo_path}")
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
            if not base_sha:
                raise ValueError("committed check requires a non-empty base_sha (refusing implicit working-tree diff)")
            bp = git_run(rp, "rev-parse", "--verify", f"{base_sha}^{{commit}}")
            if bp.returncode != 0 or not bp.stdout.strip():
                raise ValueError(f"base_sha '{base_sha}' is not a valid commit in {repo_path}")
            resolved_base = bp.stdout.strip()
            if claimed_head_sha:
                cp = git_run(rp, "rev-parse", "--verify", f"{claimed_head_sha}^{{commit}}")
                if cp.returncode != 0 or not cp.stdout.strip():
                    raise ValueError(f"claimed head_sha '{claimed_head_sha}' is not a valid commit in {repo_path}")
                resolved_claimed = cp.stdout.strip()
                if resolved_claimed != live_head:
                    raise ValueError(f"claimed head_sha ({resolved_claimed}) does not match live HEAD ({live_head}) in {repo_path}")
            if not allow_empty_range and live_head == resolved_base:
                raise ValueError(f"no new commits: HEAD ({live_head}) == base_sha ({resolved_base})")
            anc = git_run(rp, "merge-base", "--is-ancestor", resolved_base, live_head)
            if anc.returncode != 0:
                raise ValueError(f"base_sha ({resolved_base}) is not an ancestor of HEAD ({live_head})")
    elif repo_path and Path(repo_path).is_dir() and is_git_repo(Path(repo_path)):
        hp = git_run(Path(repo_path), "rev-parse", "--verify", "HEAD^{commit}")
        if hp.returncode == 0:
            live_head = hp.stdout.strip()

    return {
        "ok": True,
        "bead_id": bead_id,
        "root_id": root_id,
        "anchor_id": anchor_id,
        "namespace": ns,
        "scope": eff_scope,
        "repo_path": repo_path,
        "base_sha": resolved_base or base_sha,
        "claimed_head_sha": claimed_head_sha,
        "live_head_sha": live_head,
        "head_sha": live_head or claimed_head_sha,
        "artifact_root": artifact_root,
        "attempt": attempt,
        "logical_step_key": logical_key,
    }


def cmd_resolve_context(args: argparse.Namespace) -> int:
    try:
        ctx = resolve_execution_context(
            bead_id=args.bead_id or os.environ.get("GC_BEAD_ID", "").strip(),
            repo_override=args.repo,
            base_sha_override=args.base_sha,
            head_sha_override=args.head_sha,
            artifact_root_override=args.artifact_root,
            namespace_override=args.namespace,
            scope=args.scope,
            fallback_repo=args.fallback_repo,
            work_dir_keys_csv=args.work_dir_keys,
            base_sha_keys_csv=args.base_sha_keys,
            head_sha_keys_csv=args.head_sha_keys,
            artifact_root_keys_csv=args.artifact_root_keys,
            require_clean=args.require_clean,
            require_committed=args.require_committed,
            allow_empty_range=args.allow_empty_range,
        )
    except ValueError as exc:
        emit_stderr_digest("resolve-context", [str(exc)])
        return EXIT_FAIL
    print(json.dumps(ctx, indent=2, sort_keys=True))
    return EXIT_OK


# ---------------------------------------------------------------------------
# Argument parser wiring (33 subcommands)
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gc_ops.py",
        description="Unified pure-stdlib CLI for x-pack workflows, requirements, hygiene, and gates.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add_repo_fmt(p: argparse.ArgumentParser, default_fmt: str = "text") -> None:
        p.add_argument("--repo", default=".", help="Target repository root")
        p.add_argument("--format", choices=("text", "json"), default=default_fmt)

    def add_diff_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument("--diff", default=None, help="Git diff range, e.g. BASE..HEAD")
        p.add_argument("--base-sha", default=None)
        p.add_argument("--head-sha", default=None)
        p.add_argument("--files", default="", help="Comma-separated file paths")
        p.add_argument("--full", action="store_true", help="Scan full repository instead of diff")
        p.add_argument("--max-stderr", type=int, default=DEFAULT_MAX_STDERR)

    # 1. resolve
    p = sub.add_parser("resolve", help="Resolve canonical docs/REQUIREMENTS.md status")
    add_repo_fmt(p, "json")
    p.add_argument("--strict", action="store_true")
    p.set_defaults(func=cmd_resolve)

    # 2. validate
    p = sub.add_parser("validate", help="Validate requirements.v1 YAML-in-Markdown contract")
    add_repo_fmt(p, "text")
    p.add_argument("--path", default="", help="Explicit requirements file path")
    p.add_argument("--strict", action="store_true")
    p.add_argument("--allow-untracked", action="store_true")
    p.set_defaults(func=cmd_validate)

    # 3. query
    p = sub.add_parser("query", help="Query active requirements by component, path, or ID")
    p.add_argument("--repo", default=".")
    p.add_argument("--component", default="")
    p.add_argument("--paths", default="")
    p.add_argument("--diff", default=None)
    p.add_argument("--ids", default="")
    p.add_argument("--compact", action="store_true")
    p.add_argument("--format", choices=("yaml", "json", "text"), default="yaml")
    p.set_defaults(func=cmd_query)

    # 4. diff-guard
    p = sub.add_parser("diff-guard", help="Reject unapproved REQUIREMENTS.md mutations")
    add_repo_fmt(p, "text")
    p.add_argument("--diff", default=None)
    p.add_argument("--base-sha", default=None)
    p.add_argument("--head-sha", default=None)
    p.add_argument("--expected-sha", default=None)
    p.add_argument("--approval", default=None)
    p.set_defaults(func=cmd_diff_guard)

    # 5. approve
    p = sub.add_parser("approve", help="Record owner approval SHA for REQUIREMENTS.md")
    add_repo_fmt(p, "text")
    p.add_argument("--slug", default="")
    p.add_argument("--by", default="owner")
    p.add_argument("--ref", default="")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_approve)

    # 5b. apply-proposal
    p = sub.add_parser("apply-proposal", help="Validate, apply, and approve a requirements YAML proposal")
    p.add_argument("proposal", help="Path to YAML proposal file (e.g. plans/requirements-proposals/<slug>.yaml)")
    add_repo_fmt(p, "text")
    p.add_argument("--by", default="", help="Approver identity (defaults to proposal field or 'owner')")
    p.add_argument("--ref", default="", help="Approval reference (defaults to proposal field or 'apply-proposal-cli')")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_apply_proposal)

    # 6. migrate
    p = sub.add_parser("migrate", help="Migrate root REQUIREMENTS.md to docs/REQUIREMENTS.md")
    add_repo_fmt(p, "text")
    p.add_argument("--apply", action="store_true")
    p.set_defaults(func=cmd_migrate)

    # 7. provenance
    p = sub.add_parser("provenance", help="Check diff/repo for leaked workflow/bead IDs or AI chatter")
    add_repo_fmt(p, "text")
    add_diff_flags(p)
    p.set_defaults(func=cmd_provenance)

    # 8. doc-bloat
    p = sub.add_parser("doc-bloat", help="Check for unsolicited doc dirs and doc-line inflation")
    add_repo_fmt(p, "text")
    add_diff_flags(p)
    p.set_defaults(func=cmd_doc_bloat)

    # 9. comments
    p = sub.add_parser("comments", help="Check comments for hack-justifying/hedging/AI chatter")
    add_repo_fmt(p, "text")
    add_diff_flags(p)
    p.set_defaults(func=cmd_comments)

    # 10. stale-refs
    p = sub.add_parser("stale-refs", help="Check Markdown links, anchors, and backticked paths")
    add_repo_fmt(p, "text")
    p.add_argument("--diff", default=None)
    p.add_argument("--files", default="")
    p.add_argument("--full", action="store_true")
    p.add_argument("--max-stderr", type=int, default=DEFAULT_MAX_STDERR)
    p.set_defaults(func=cmd_stale_refs)

    # 11. commits
    p = sub.add_parser("commits", help="Check commit messages for provenance leaks")
    add_repo_fmt(p, "text")
    p.add_argument("--diff", default=None)
    p.add_argument("--message", default=None)
    p.add_argument("--message-file", default=None)
    p.add_argument("--max-stderr", type=int, default=DEFAULT_MAX_STDERR)
    p.set_defaults(func=cmd_commits)

    # 12. gate
    p = sub.add_parser("gate", help="Run consolidated diff-guard + hygiene gate bundle")
    add_repo_fmt(p, "text")
    add_diff_flags(p)
    p.add_argument("--bundle", choices=("work", "integration", "docs", "all"), default="work")
    p.add_argument("--artifact-root", default="")
    p.add_argument("--approval", default="")
    p.add_argument("--expected-sha", default="")
    p.add_argument("--skip-diff-guard", action="store_true")
    p.add_argument("--strict", action="store_true")
    p.set_defaults(func=cmd_gate)

    # 13. audit
    p = sub.add_parser("audit", help="Read-only repository requirements & hygiene audit")
    add_repo_fmt(p, "json")
    p.add_argument("--summary", action="store_true")
    p.set_defaults(func=cmd_audit)

    # 14. discover-gates
    p = sub.add_parser("discover-gates", help="Discover language-agnostic quality gates")
    p.add_argument("--repo", default=".")
    p.add_argument("--components", default="")
    p.add_argument("--format", choices=("yaml", "json"), default="yaml")
    p.set_defaults(func=cmd_discover_gates)

    # 15. hook-pre
    p = sub.add_parser("hook-pre", help="PreToolUse hook guard (fail-open on infra error)")
    p.add_argument("--repo", default="")
    p.add_argument("--input", default="")
    p.set_defaults(func=cmd_hook_pre)

    # 16. hook-post
    p = sub.add_parser("hook-post", help="PostToolUse advisory hygiene hook")
    p.add_argument("--repo", default="")
    p.add_argument("--input", default="")
    p.set_defaults(func=cmd_hook_post)

    # 17. select-lanes
    p = sub.add_parser("select-lanes", help="Deterministic reviewer lane selection")
    add_repo_fmt(p, "json")
    p.add_argument("--diff", default=None)
    p.add_argument("--base-sha", default=None)
    p.add_argument("--head-sha", default=None)
    p.add_argument("--files", default="")
    p.add_argument("--tier", choices=("tiny", "standard", "deep"), default="standard")
    p.add_argument("--mode", choices=("lite", "tiny", "standard", "deep"), default=None)
    p.add_argument("--diff-lines", type=int, default=None)
    p.add_argument("--available-lanes", default="")
    p.add_argument("--output", default="")
    p.set_defaults(func=cmd_select_lanes)

    # 18. review-ledger
    p = sub.add_parser("review-ledger", help="Merge lane JSON findings and enforce blocking gate")
    p.add_argument("--input-dir", required=True)
    p.add_argument("--ledger", default="")
    p.add_argument("--output", default="")
    p.add_argument("--attempt", type=int, default=1)
    p.add_argument("--max-attempts", type=int, default=4)
    p.add_argument("--reviewed-sha", default="")
    p.add_argument("--require-reviewed-sha", action="store_true")
    p.add_argument("--lanes-file", default="")
    p.add_argument("--required-lanes", default="")
    p.add_argument("--mode", choices=("plan", "code"), default="code")
    p.add_argument("--fail-on-blocking", action="store_true")
    p.add_argument("--format", choices=("json", "text"), default="json")
    p.set_defaults(func=cmd_review_ledger)

    # 19. doc-prescan
    p = sub.add_parser("doc-prescan", help="Deterministic documentation pre-scanner")
    add_repo_fmt(p, "json")
    p.add_argument("--output", default="")
    p.add_argument("--include-archive", action="store_true")
    p.add_argument("--paths", default="")
    p.add_argument("--fail-on-error", action="store_true")
    p.set_defaults(func=cmd_doc_prescan)

    # 20. validate-context
    p = sub.add_parser("validate-context", help="Validate review context bundle size & SHA")
    p.add_argument("--path", required=True)
    p.add_argument("--max-bytes", type=int, default=CONTEXT_MAX_BYTES)
    p.add_argument("--request-path", default="")
    p.add_argument("--expected-request-sha", default="")
    p.add_argument("--require-sha-in-context", action="store_true")
    p.add_argument("--format", choices=("json", "text"), default="json")
    p.set_defaults(func=cmd_validate_context)

    # 21. validate-verdict
    p = sub.add_parser("validate-verdict", help="Validate JSON or MD-frontmatter verdict")
    p.add_argument("--path", required=True)
    p.add_argument("--mode", choices=("generic", "plan", "code", "research"), default="generic")
    p.add_argument("--expected-sha", default="")
    p.add_argument("--require-approve", action="store_true")
    p.add_argument("--format", choices=("json", "text"), default="json")
    p.set_defaults(func=cmd_validate_verdict)

    # 22. findings-mechanics
    p = sub.add_parser("findings-mechanics", help="Validate lane JSON files against findings schema")
    p.add_argument("--input-dir", required=True)
    p.add_argument("--mode", choices=("auto", "code", "plan", "generic"), default="auto")
    p.add_argument("--lanes-file", default="")
    p.add_argument("--required-lanes", default="")
    p.add_argument("--format", choices=("json", "text"), default="json")
    p.set_defaults(func=cmd_findings_mechanics)

    # 23. validate-doc-claims
    p = sub.add_parser("validate-doc-claims", help="Validate doc claims against repository")
    add_repo_fmt(p, "text")
    p.add_argument("--files", required=True)
    p.add_argument("--max-stderr", type=int, default=DEFAULT_MAX_STDERR)
    p.set_defaults(func=cmd_validate_doc_claims)

    # 24. verify-anchors
    p = sub.add_parser("verify-anchors", help="Verify file:line anchors in docs/solutions/")
    add_repo_fmt(p, "json")
    p.add_argument("--dir", default="")
    p.add_argument("--files", default="")
    p.set_defaults(func=cmd_verify_anchors)

    # 25. classify-tier
    p = sub.add_parser("classify-tier", help="Classify change/request into tiny|standard|deep")
    add_repo_fmt(p, "json")
    p.add_argument("--diff", default=None)
    p.add_argument("--request", default="")
    p.add_argument("--request-file", default="")
    p.set_defaults(func=cmd_classify_tier)

    # 26. tier
    p = sub.add_parser("tier", help="Alias for classify-tier")
    add_repo_fmt(p, "json")
    p.add_argument("--diff", default=None)
    p.add_argument("--request", default="")
    p.add_argument("--request-file", default="")
    p.set_defaults(func=cmd_tier)

    # 27. repo-map
    p = sub.add_parser("repo-map", help="Generate bounded <=40KB Markdown repo map")
    add_repo_fmt(p, "text")
    p.add_argument("--output", default="")
    p.add_argument("--max-bytes", type=int, default=REPO_MAP_MAX_BYTES)
    p.set_defaults(func=cmd_repo_map)

    # 28. receipt
    p = sub.add_parser("receipt", help="Generate local/branch receipt.json and receipt.md")
    p.add_argument("--repo", default=".")
    p.add_argument("--artifact-root", default="")
    p.add_argument("--base-sha", default="")
    p.add_argument("--head-sha", default="")
    p.add_argument("--ledger", default="")
    p.add_argument("--verify-json", default="")
    p.add_argument("--tier", default="")
    p.add_argument("--publish-mode", default="ff_local")
    p.add_argument("--publish-outcome", default="unknown")
    p.add_argument("--verify-status", default="")
    p.add_argument("--strict", action="store_true")
    p.add_argument("--workflow-id", default="")
    p.add_argument("--output-json", default="")
    p.add_argument("--output-md", default="")
    p.add_argument("--format", choices=("json", "md"), default="json")
    p.set_defaults(func=cmd_receipt)

    # 29. profile
    p = sub.add_parser("profile", help="Inspect artifact root sizes and ACP limits")
    p.add_argument("--artifact-root", required=True)
    p.set_defaults(func=cmd_profile)

    # 30. repair
    p = sub.add_parser("repair", help="Safe deterministic workspace repair (dry-run default)")
    p.add_argument("--repo", default=".")
    p.add_argument("--apply", action="store_true")
    p.set_defaults(func=cmd_repair)

    # 31. rollback
    p = sub.add_parser("rollback", help="Manage refs/gc-checkpoints/<name> git checkpoints")
    p.add_argument("--repo", default=".")
    p.add_argument("--action", choices=("create", "list", "restore", "delete"), default="list")
    p.add_argument("--name", default="")
    p.add_argument("--ref", default="HEAD")
    p.add_argument("--apply", action="store_true")
    p.set_defaults(func=cmd_rollback)

    # 32. mint-convoy
    p = sub.add_parser("mint-convoy", help="Formula-agnostic idempotent convoy & child bead minter")
    p.add_argument("--root", required=True, help="Workflow root bead ID")
    p.add_argument("--plan", required=True, help="Path to plan/decomposition markdown file")
    p.add_argument("--mode", default="auto", help="auto|generic|build|docs-sweep|<custom-namespace>")
    p.add_argument("--namespace", default="", help="Override metadata namespace (default inferred from mode/schema)")
    p.add_argument("--items-key", default="", help="Explicit frontmatter key containing item list")
    p.add_argument("--max-files-per-unit", type=int, default=None, help="Optional cap on files per minted item")
    p.add_argument("--require-disjoint-files", action="store_true", help="Enforce disjoint file ownership across items")
    p.add_argument("--artifact-root", default="")
    p.add_argument("--binding-prefix", default="")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--format", choices=("json", "text"), default="json")
    p.set_defaults(func=cmd_mint_convoy)

    # 33. resolve-context
    p = sub.add_parser("resolve-context", help="Formula-agnostic fail-closed execution context resolver")
    p.add_argument("--bead-id", default="")
    p.add_argument("--repo", default="")
    p.add_argument("--base-sha", default="")
    p.add_argument("--head-sha", default="")
    p.add_argument("--artifact-root", default="")
    p.add_argument("--namespace", default="")
    p.add_argument("--scope", choices=("auto", "step", "integration", "root"), default="auto")
    p.add_argument("--fallback-repo", default="")
    p.add_argument("--work-dir-keys", default="")
    p.add_argument("--base-sha-keys", default="")
    p.add_argument("--head-sha-keys", default="")
    p.add_argument("--artifact-root-keys", default="")
    p.add_argument("--require-clean", action="store_true")
    p.add_argument("--require-committed", action="store_true")
    p.add_argument("--allow-empty-range", action="store_true")
    p.set_defaults(func=cmd_resolve_context)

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
