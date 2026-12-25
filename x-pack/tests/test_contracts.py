"""Static contract checks for x-pack formulas, scripts, CLI flags, metadata, agents, and commands."""

from __future__ import annotations

import argparse
import os
import py_compile
import re
import shlex
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from typing import Any

PACK_ROOT = Path(__file__).resolve().parent.parent
OVERLAY_ROOT = PACK_ROOT / "overlay"
SCRIPTS_ROOT = OVERLAY_ROOT / ".gc-scripts"

if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

import gc_ops  # noqa: E402


def _iter_pack_text_files() -> list[tuple[str, Path]]:
    files: list[tuple[str, Path]] = []
    for path in sorted(PACK_ROOT.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or path.suffix in (".pyc", ".png"):
            continue
        rel = path.relative_to(PACK_ROOT).as_posix()
        if rel.startswith("tests/") or rel in ("README.md", "IMPLEMENT.md"):
            continue
        files.append((rel, path))
    return files


def _gc_ops_subcommand_flags() -> dict[str, set[str]]:
    parser = gc_ops.build_parser()
    subparsers = next(
        a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
    ).choices
    return {
        name: {opt for action in sub._actions for opt in action.option_strings}
        for name, sub in subparsers.items()
    }


def _collect_check_scripts(node: Any) -> list[str]:
    found: list[str] = []
    if isinstance(node, dict):
        check = node.get("check")
        if isinstance(check, dict):
            for key in ("path", "command"):
                val = check.get(key)
                if isinstance(val, str) and val.strip():
                    found.append(val.strip())
        for value in node.values():
            found.extend(_collect_check_scripts(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_collect_check_scripts(item))
    return found


def _validate_step_scope(steps: list[dict[str, Any]], label: str, errors: list[str]) -> None:
    seen: set[str] = set()
    for step in steps:
        sid = step.get("id")
        if not isinstance(sid, str) or not sid.strip():
            errors.append(f"{label}: step missing non-empty id")
            continue
        if sid in seen:
            errors.append(f"{label}: duplicate step id {sid!r}")
        seen.add(sid)

    for step in steps:
        sid = step.get("id", "<unknown>")
        for dep in step.get("needs") or []:
            if dep not in seen:
                errors.append(f"{label}: step {sid!r} needs unknown step {dep!r}")
        children = step.get("children")
        if isinstance(children, list) and children:
            _validate_step_scope(children, f"{label}:{sid}", errors)


def _is_shell_script(path: Path) -> bool:
    if path.suffix == ".sh":
        return True
    if path.suffix or not path.is_file():
        return False
    try:
        first_line = path.open("r", encoding="utf-8", errors="ignore").readline()
    except OSError:
        return False
    return first_line.startswith("#!") and any(tok in first_line for tok in ("bash", "/sh", " sh"))


def _edit_distance_is_one(a: str, b: str) -> bool:
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(c1 != c2 for c1, c2 in zip(a, b, strict=True)) == 1
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    i = j = diffs = 0
    while i < len(short) and j < len(long_):
        if short[i] == long_[j]:
            i += 1
            j += 1
        else:
            diffs += 1
            if diffs > 1:
                return False
            j += 1
    return True


class TestPackContracts(unittest.TestCase):
    def test_formulas_dag_and_checks(self) -> None:
        formula_files = sorted((PACK_ROOT / "formulas").glob("*.toml"))
        self.assertTrue(formula_files, "expected formula TOML files in x-pack/formulas/")
        errors: list[str] = []
        for path in formula_files:
            try:
                data = tomllib.loads(path.read_text(encoding="utf-8"))
            except tomllib.TOMLDecodeError as exc:
                errors.append(f"{path.name}: invalid TOML: {exc}")
                continue

            for list_key in ("steps", "template"):
                entries = data.get(list_key)
                if isinstance(entries, list) and entries:
                    _validate_step_scope(entries, f"{path.name}:{list_key}", errors)

            for raw_cmd in _collect_check_scripts(data):
                script_rel = shlex.split(raw_cmd)[0]
                script_path = OVERLAY_ROOT / script_rel
                if not script_path.is_file():
                    errors.append(f"{path.name}: check script not found: {script_rel}")
                elif not os.access(script_path, os.X_OK):
                    errors.append(f"{path.name}: check script not executable: {script_rel}")

        self.assertEqual(errors, [], "\n".join(errors))

    def test_shell_scripts_syntax(self) -> None:
        scripts = [
            path
            for path in sorted(PACK_ROOT.rglob("*"))
            if "tests" not in path.relative_to(PACK_ROOT).parts and _is_shell_script(path)
        ]
        self.assertGreater(len(scripts), 10, "expected shell scripts under x-pack/")
        errors: list[str] = []
        for script in scripts:
            proc = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
            if proc.returncode != 0:
                rel = script.relative_to(PACK_ROOT).as_posix()
                errors.append(f"{rel}: {proc.stderr.strip()}")
        self.assertEqual(errors, [], "\n".join(errors))

    def test_python_scripts_compile(self) -> None:
        py_files = sorted(SCRIPTS_ROOT.rglob("*.py"))
        self.assertTrue(py_files, "expected Python scripts in x-pack/overlay/.gc-scripts/")
        with tempfile.TemporaryDirectory() as tmp:
            for idx, py_file in enumerate(py_files):
                py_compile.compile(str(py_file), cfile=str(Path(tmp) / f"{idx}.pyc"), doraise=True)

    def test_gc_ops_invocations_and_flags(self) -> None:
        subcmd_flags = _gc_ops_subcommand_flags()
        # Match actual CLI invocations (python3 ... gc_ops.py <subcmd>, $GC_OPS <subcmd>, or `gc_ops.py <subcmd>`),
        # skipping shell comments and prose error messages like "gc_ops.py missing".
        invoke_re = re.compile(
            r"""(?:(?:python3\s+\S*gc_ops\.py|(?:\$|\$\{)GC_OPS\}?|(?<![A-Za-z0-9_./-])gc_ops\.py)["']?)\s+([a-z][a-z0-9-]*)([^\n`"'|;&]*)"""
        )
        prose_words = {
            "missing", "not", "if", "and", "or", "is", "was", "are", "for", "to", "in",
            "on", "of", "from", "with", "without", "command", "hygiene", "invocations", "subcommand",
        }
        errors: list[str] = []
        checked = 0

        for rel, path in _iter_pack_text_files():
            if rel == "overlay/.gc-scripts/gc_ops.py":
                continue
            for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                stripped = line.lstrip()
                if stripped.startswith("#"):
                    continue
                for m in invoke_re.finditer(line):
                    subcmd, rest = m.group(1), m.group(2)
                    prefix = line[: m.start()]
                    # Ignore error-message prose like `fail_infra "$GC_OPS missing"` or `echo "gc_ops.py not found"`
                    if subcmd in prose_words and (
                        ("python3" not in m.group(0) and "GC_OPS" not in m.group(0))
                        or re.search(r"""(?:fail\w*|die|echo|printf)\s+["'][^"']*$""", prefix)
                    ):
                        continue
                    checked += 1
                    if subcmd not in subcmd_flags:
                        errors.append(f"{rel}:{lineno}: unknown gc_ops subcommand {subcmd!r}")
                        continue
                    valid_flags = subcmd_flags[subcmd]
                    for flag_m in re.finditer(r"(?:^|\s)(--[a-z][a-z0-9-]*)", rest):
                        flag = flag_m.group(1)
                        if flag not in valid_flags:
                            errors.append(f"{rel}:{lineno}: unknown flag {flag!r} for `gc_ops.py {subcmd}`")

        self.assertGreater(checked, 20, "expected to verify >20 gc_ops.py invocations")
        self.assertEqual(errors, [], "\n".join(errors))

    def test_metadata_keys_consistency(self) -> None:
        files = _iter_pack_text_files()
        key_re = re.compile(r"\bgc\.(docs_sweep|simplify_sweep|build|research)\.[a-z0-9_]+")
        read_re = re.compile(
            r"""(?:metadata_value\s+\S+\s+|first_meta\s+\S+\s+[^\n]*|workflow-meta["']?\s+get\s+)["']?(gc\.(?:docs_sweep|simplify_sweep|build|research)\.[a-z0-9_]+)"""
        )

        occurrences: dict[str, set[str]] = {}
        shell_reads: dict[str, set[str]] = {}
        for rel, path in files:
            text = path.read_text(encoding="utf-8", errors="ignore")
            for m in key_re.finditer(text):
                occurrences.setdefault(m.group(0), set()).add(rel)
            if _is_shell_script(path):
                for m in read_re.finditer(text):
                    shell_reads.setdefault(m.group(1), set()).add(rel)

        errors: list[str] = []
        # Every metadata key read by a shell script must appear in at least one other file (producer/formula/prompt).
        for key, readers in sorted(shell_reads.items()):
            if occurrences.get(key, set()) <= readers:
                errors.append(f"orphaned metadata consumer: {key!r} only read in {sorted(readers)}")

        # Flag 1-char typo pairs within the same namespace.
        by_ns: dict[str, list[str]] = {}
        for key in sorted(occurrences):
            ns = key.split(".")[1]
            by_ns.setdefault(ns, []).append(key)
        for ns, keys in by_ns.items():
            for i, k1 in enumerate(keys):
                for k2 in keys[i + 1 :]:
                    if _edit_distance_is_one(k1, k2):
                        errors.append(f"suspected metadata key typo in gc.{ns}.*: {k1!r} vs {k2!r}")

        self.assertEqual(errors, [], "\n".join(errors))

    def test_agents_and_commands_toml(self) -> None:
        errors: list[str] = []

        agent_tomls = sorted((PACK_ROOT / "agents").glob("*/agent.toml"))
        self.assertTrue(agent_tomls, "expected agent.toml files under x-pack/agents/")
        for path in agent_tomls:
            try:
                data = tomllib.loads(path.read_text(encoding="utf-8"))
            except tomllib.TOMLDecodeError as exc:
                errors.append(f"{path.relative_to(PACK_ROOT)}: invalid TOML: {exc}")
                continue
            if not (path.parent / "prompt.template.md").is_file():
                errors.append(f"{path.parent.relative_to(PACK_ROOT)}: missing prompt.template.md")

            cmd_strings: list[str] = []
            for key in ("work_query", "scale_check"):
                if isinstance(data.get(key), str):
                    cmd_strings.append(data[key])
            for item in data.get("pre_start") or []:
                if isinstance(item, str):
                    cmd_strings.append(item)

            for raw in cmd_strings:
                expanded = raw.replace("{{.ConfigDir}}", str(PACK_ROOT)).replace("{{.RigRoot}}", str(OVERLAY_ROOT))
                exe = Path(shlex.split(expanded)[0])
                if not exe.is_file():
                    errors.append(f"{path.relative_to(PACK_ROOT)}: referenced script not found: {raw}")
                elif not os.access(exe, os.X_OK):
                    errors.append(f"{path.relative_to(PACK_ROOT)}: referenced script not executable: {raw}")

        command_tomls = sorted((PACK_ROOT / "commands").glob("*/command.toml"))
        self.assertTrue(command_tomls, "expected command.toml files under x-pack/commands/")
        for path in command_tomls:
            try:
                data = tomllib.loads(path.read_text(encoding="utf-8"))
            except tomllib.TOMLDecodeError as exc:
                errors.append(f"{path.relative_to(PACK_ROOT)}: invalid TOML: {exc}")
                continue
            run_rel = data.get("run")
            if not isinstance(run_rel, str) or not run_rel.strip():
                errors.append(f"{path.relative_to(PACK_ROOT)}: missing 'run' field")
            else:
                run_path = path.parent / run_rel
                if not run_path.is_file():
                    errors.append(f"{path.relative_to(PACK_ROOT)}: run script not found: {run_rel}")
                elif not os.access(run_path, os.X_OK):
                    errors.append(f"{path.relative_to(PACK_ROOT)}: run script not executable: {run_rel}")
            if not (path.parent / "help.md").is_file():
                errors.append(f"{path.parent.relative_to(PACK_ROOT)}: missing help.md")

        self.assertEqual(errors, [], "\n".join(errors))

    def test_no_nested_ralph_with_needs_inside_loop(self) -> None:
        """gc v1.5.1 wires iteration>=2 blocks edges onto the inner ralph control bead,
        not its .iteration.1 task bead, causing child steps with `needs` to race ahead."""
        errors: list[str] = []
        for path in sorted((PACK_ROOT / "formulas").glob("*.toml")):
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            for key in ("steps", "template"):
                for step in data.get(key) or []:
                    if not isinstance(step, dict) or ("check" not in step and "retry" not in step):
                        continue
                    for child in step.get("children") or []:
                        if not isinstance(child, dict):
                            continue
                        if (child.get("needs") or []) and ("check" in child or "retry" in child):
                            errors.append(
                                f"{path.name}: {step.get('id')} -> {child.get('id')} nests check/retry "
                                f"with needs={child.get('needs')}"
                            )
        self.assertEqual(errors, [], "\n".join(errors))
