"""Static contract checks for x-pack formulas, scripts, CLI flags, metadata, agents, and commands."""

from __future__ import annotations

import argparse
import json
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


def _gc_ops_subcommand_spec() -> dict[str, tuple[set[str], dict[str, set[str]]]]:
    parser = gc_ops.build_parser()
    subparsers = next(
        a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
    ).choices
    spec: dict[str, tuple[set[str], dict[str, set[str]]]] = {}
    for name, sub in subparsers.items():
        flags: set[str] = set()
        choices: dict[str, set[str]] = {}
        for action in sub._actions:
            for opt in action.option_strings:
                flags.add(opt)
                if action.choices:
                    choices[opt] = {str(c) for c in action.choices}
        spec[name] = (flags, choices)
    return spec


def _join_continued_lines(text: str) -> list[tuple[int, str]]:
    joined: list[tuple[int, str]] = []
    buf: list[str] = []
    start_no = 1
    for lineno, line in enumerate(text.splitlines(), 1):
        if not buf:
            start_no = lineno
        if line.rstrip().endswith("\\") and not line.lstrip().startswith("#"):
            buf.append(line.rstrip()[:-1])
        else:
            buf.append(line)
            joined.append((start_no, " ".join(part.strip() for part in buf)))
            buf = []
    if buf:
        joined.append((start_no, " ".join(part.strip() for part in buf)))
    return joined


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


def _validate_step_scope(
    steps: list[dict[str, Any]],
    label: str,
    errors: list[str],
    *,
    formula_dir: Path,
    formula_names: set[str],
    agent_names: set[str],
    meta_refs: dict[str, set[str]],
    scopes: Any = None,
    is_expansion: bool = False,
    is_top_level: bool = False,
) -> None:
    seen: set[str] = set()
    needs_map: dict[str, list[str]] = {}
    body_ids: set[str] = set()
    for step in steps:
        sid = step.get("id")
        if not isinstance(sid, str) or not sid.strip():
            errors.append(f"{label}: step missing non-empty id")
            continue
        if sid in seen:
            errors.append(f"{label}: duplicate step id {sid!r}")
        seen.add(sid)
        needs_map[sid] = list(step.get("needs") or [])
        meta = step.get("metadata") if isinstance(step.get("metadata"), dict) else {}
        if meta.get("gc.scope_role") == "body":
            body_ids.add(sid)

    scoped_bodies: set[str] = set()
    scoped_members: dict[str, tuple[str, str | None]] = {}
    scoped_teardowns: dict[str, str] = {}
    if is_top_level and scopes is not None:
        if not isinstance(scopes, list) or not all(isinstance(s, dict) for s in scopes):
            errors.append(f"{label}: [[scope]] must be a TOML list of tables")
        else:
            for idx, sc in enumerate(scopes):
                sname = sc.get("name")
                if not isinstance(sname, str) or not sname.strip():
                    errors.append(f"{label}: scope[{idx}] missing non-empty name")
                    sname = f"scope[{idx}]"
                body_ref = sc.get("body")
                if not isinstance(body_ref, str) or not body_ref.strip():
                    errors.append(f"{label}: scope {sname!r} missing non-empty body")
                    body_ref = ""
                elif body_ref not in seen:
                    errors.append(f"{label}: scope {sname!r} body {body_ref!r} has no matching step")
                else:
                    body_ids.add(body_ref)
                    scoped_bodies.add(body_ref)
                on_fail = sc.get("on_fail")
                if on_fail is not None and on_fail != "" and on_fail != "abort_scope":
                    errors.append(f"{label}: scope {sname!r} invalid on_fail={on_fail!r} (expected 'abort_scope')")
                    on_fail = None
                members = sc.get("members")
                if not isinstance(members, list) or not members or not all(isinstance(m, str) and m.strip() for m in members):
                    errors.append(f"{label}: scope {sname!r} must declare non-empty members list")
                else:
                    for mid in members:
                        if mid not in seen:
                            errors.append(f"{label}: scope {sname!r} member {mid!r} has no matching step")
                        elif mid == body_ref:
                            errors.append(f"{label}: scope {sname!r} member {mid!r} must not be the body step")
                        else:
                            scoped_members[mid] = (body_ref, on_fail or None)
                teardown = sc.get("teardown")
                if teardown is not None:
                    if not isinstance(teardown, list) or not all(isinstance(t, str) and t.strip() for t in teardown):
                        errors.append(f"{label}: scope {sname!r} teardown must be a list of step ids")
                    else:
                        for tid in teardown:
                            if tid not in seen:
                                errors.append(f"{label}: scope {sname!r} teardown {tid!r} has no matching step")
                            else:
                                scoped_teardowns[tid] = body_ref

    # Cycle detection (3-color DFS).
    color: dict[str, int] = {}

    def _has_cycle(node: str) -> bool:
        color[node] = 1
        for dep in needs_map.get(node, ()):
            if dep not in seen:
                continue
            if color.get(dep) == 1 or (color.get(dep, 0) == 0 and _has_cycle(dep)):
                return True
        color[node] = 2
        return False

    for sid in seen:
        if color.get(sid, 0) == 0 and _has_cycle(sid):
            errors.append(f"{label}: cycle detected in needs graph involving {sid!r}")
            break

    for step in steps:
        sid = step.get("id", "<unknown>")
        needs = step.get("needs") or []
        for dep in needs:
            if dep not in seen:
                errors.append(f"{label}: step {sid!r} needs unknown step {dep!r}")

        desc_file = step.get("description_file")
        if isinstance(desc_file, str) and desc_file.strip():
            if not (formula_dir / desc_file).is_file():
                errors.append(f"{label}:{sid}: description_file not found: {desc_file}")

        meta = step.get("metadata") if isinstance(step.get("metadata"), dict) else {}
        drain = step.get("drain")
        if isinstance(drain, dict):
            df = drain.get("formula")
            if not isinstance(df, str) or df not in formula_names:
                errors.append(f"{label}:{sid}: drain.formula unknown: {df!r}")
            else:
                meta_refs["drain_formulas"].add(df)
            if "gc.run_target" in meta:
                errors.append(f"{label}:{sid}: drain step must not set gc.run_target")

        target = meta.get("gc.run_target")
        if isinstance(target, str) and target.strip():
            stripped = re.sub(r"^\{\{?binding_prefix\}?\}", "", target.strip())
            if "{" not in stripped and "}" not in stripped and stripped not in agent_names:
                errors.append(f"{label}:{sid}: gc.run_target {target!r} has no agent {stripped!r}")

        effective_scope_ref = meta.get("gc.scope_ref")
        effective_role = meta.get("gc.scope_role")
        effective_on_fail = meta.get("gc.on_fail")
        if sid in scoped_bodies:
            effective_role = "body"
        elif sid in scoped_members:
            effective_scope_ref, scope_on_fail = scoped_members[sid]
            effective_role = "member"
            if scope_on_fail:
                effective_on_fail = scope_on_fail
        elif sid in scoped_teardowns:
            effective_scope_ref = scoped_teardowns[sid]
            effective_role = "teardown"

        if isinstance(effective_scope_ref, str) and effective_scope_ref.strip():
            if effective_scope_ref not in body_ids and not (is_expansion and effective_scope_ref == "body"):
                errors.append(f"{label}:{sid}: gc.scope_ref {effective_scope_ref!r} has no matching body step")
            if effective_role == "teardown" and effective_scope_ref not in needs:
                errors.append(f"{label}:{sid}: teardown step must list {effective_scope_ref!r} in needs")

        if is_top_level:
            has_body = "body" in body_ids or is_expansion
            if not is_expansion and len(steps) > 1 and "body" not in body_ids:
                errors.append(f"{label}: multi-step workflow formula must define a 'body' scope latch")
            if has_body and "expand" not in step and effective_role not in ("body", "teardown"):
                if (
                    effective_scope_ref != "body"
                    or effective_role != "member"
                    or effective_on_fail != "abort_scope"
                ):
                    errors.append(
                        f"{label}:{sid}: pre-body step must declare gc.scope_ref='body', "
                        f"gc.scope_role='member', gc.on_fail='abort_scope' (or via [[scope]]) to abort on failure"
                    )

        for chk in [c.strip() for c in str(meta.get("gc.transition.pre_checks") or "").split(",") if c.strip()]:
            if not (SCRIPTS_ROOT / "checks" / chk).is_file():
                errors.append(f"{label}:{sid}: gc.transition.pre_checks script not found: {chk}")

        for ref in [r.strip() for r in str(meta.get("gc.transition.skip_step_ref") or "").split(",") if r.strip()]:
            if ref not in seen:
                errors.append(f"{label}:{sid}: gc.transition.skip_step_ref references unknown step {ref!r}")

        for key, bucket in (
            ("gc.transition.action", "transition_actions"),
            ("gc.transition.mode", "transition_modes"),
            ("gc.review.kind", "review_kinds"),
        ):
            val = meta.get(key)
            if isinstance(val, str) and val.strip():
                meta_refs[bucket].add(val.strip())

        children = step.get("children")
        if isinstance(children, list) and children:
            _validate_step_scope(
                children,
                f"{label}:{sid}",
                errors,
                formula_dir=formula_dir,
                formula_names=formula_names,
                agent_names=agent_names,
                meta_refs=meta_refs,
            )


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
        formula_dir = PACK_ROOT / "formulas"
        formula_files = sorted(formula_dir.glob("*.toml"))
        self.assertTrue(formula_files, "expected formula TOML files in x-pack/formulas/")
        formula_names = {p.stem for p in formula_files}
        agent_names = {p.parent.name for p in (PACK_ROOT / "agents").glob("*/agent.toml")}
        meta_refs: dict[str, set[str]] = {
            "transition_actions": set(),
            "transition_modes": set(),
            "review_kinds": set(),
            "drain_formulas": set(),
        }
        errors: list[str] = []
        for path in formula_files:
            raw_text = path.read_text(encoding="utf-8")
            try:
                data = tomllib.loads(raw_text)
            except tomllib.TOMLDecodeError as exc:
                errors.append(f"{path.name}: invalid TOML: {exc}")
                continue

            declared_vars = set((data.get("vars") or {}).keys()) | {"binding_prefix", "convoy_id", "issue", "bead_id"}
            for var in sorted(set(re.findall(r"\{\{([a-zA-Z_][a-zA-Z0-9_]*)\}\}", raw_text))):
                if var not in declared_vars:
                    errors.append(f"{path.name}: undeclared template var {{{{{var}}}}}")

            for list_key in ("steps", "template"):
                entries = data.get(list_key)
                if isinstance(entries, list) and entries:
                    _validate_step_scope(
                        entries,
                        f"{path.name}:{list_key}",
                        errors,
                        formula_dir=formula_dir,
                        formula_names=formula_names,
                        agent_names=agent_names,
                        meta_refs=meta_refs,
                        scopes=data.get("scope") if "scope" in data else None,
                        is_expansion=(data.get("type") == "expansion"),
                        is_top_level=True,
                    )

            for raw_cmd in _collect_check_scripts(data):
                script_rel = shlex.split(raw_cmd)[0]
                script_path = OVERLAY_ROOT / script_rel
                if not script_path.is_file():
                    errors.append(f"{path.name}: check script not found: {script_rel}")
                elif not os.access(script_path, os.X_OK):
                    errors.append(f"{path.name}: check script not executable: {script_rel}")

        # Verify formula metadata values align with handlers and argparse choices.
        subcmd_spec = _gc_ops_subcommand_spec()
        transition_sh = (SCRIPTS_ROOT / "checks" / "transition.sh").read_text(encoding="utf-8")
        review_sh = (SCRIPTS_ROOT / "checks" / "review-approved.sh").read_text(encoding="utf-8")
        notify_sh = (PACK_ROOT / "assets" / "scripts" / "notify-mayor-on-workflow-close.sh").read_text(encoding="utf-8")

        for action in sorted(meta_refs["transition_actions"]):
            if not re.search(rf"\b{re.escape(action)}\)", transition_sh):
                errors.append(f"transition.sh missing case handler for gc.transition.action={action!r}")

        mint_modes = subcmd_spec["mint-convoy"][1].get("--mode", set())
        anchor_modes = subcmd_spec["complete-anchor"][1].get("--mode", set())
        for mode in sorted(meta_refs["transition_modes"]):
            if not re.search(rf"\b{re.escape(mode)}\b", transition_sh):
                errors.append(f"transition.sh missing handler for gc.transition.mode={mode!r}")
            if mode not in mint_modes or mode not in anchor_modes:
                errors.append(f"gc_ops.py mint-convoy/complete-anchor --mode missing {mode!r}")

        eval_kinds = subcmd_spec["evaluate-approval"][1].get("--kind", set())
        for kind in sorted(meta_refs["review_kinds"]):
            if not re.search(rf"\b{re.escape(kind)}\b", review_sh):
                errors.append(f"review-approved.sh missing handler for gc.review.kind={kind!r}")
            if kind not in eval_kinds:
                errors.append(f"gc_ops.py evaluate-approval --kind missing {kind!r}")

        for df in sorted(meta_refs["drain_formulas"]):
            if f'$fname != "{df}"' not in notify_sh:
                errors.append(f"notify-mayor-on-workflow-close.sh missing drain child exclusion for {df!r}")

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
        subcmd_spec = _gc_ops_subcommand_spec()
        # Match actual CLI invocations (python3 ... gc_ops.py <subcmd>, $GC_OPS <subcmd>, or `gc_ops.py <subcmd>`),
        # skipping shell comments and prose error messages like "gc_ops.py missing".
        invoke_re = re.compile(
            r"""(?:(?:python3\s+\S*gc_ops\.py|(?:\$|\$\{)GC_OPS\}?|(?<![A-Za-z0-9_./-])gc_ops\.py)["']?)\s+([a-z][a-z0-9-]*)([^\n`'|;&]*)"""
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
            for lineno, line in _join_continued_lines(path.read_text(encoding="utf-8", errors="ignore")):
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
                    if subcmd not in subcmd_spec:
                        errors.append(f"{rel}:{lineno}: unknown gc_ops subcommand {subcmd!r}")
                        continue
                    valid_flags, flag_choices = subcmd_spec[subcmd]
                    scan_rest = re.sub(r"\$\([^)]*\)", "", rest)
                    for flag_m in re.finditer(r"(?:^|\s)(--[a-z][a-z0-9-]*)(?:(?:=|\s+)([^\s\"'`|;&]+))?", scan_rest):
                        flag, val = flag_m.group(1), flag_m.group(2)
                        if flag not in valid_flags:
                            errors.append(f"{rel}:{lineno}: unknown flag {flag!r} for `gc_ops.py {subcmd}`")
                        elif (
                            val
                            and flag in flag_choices
                            and not val.startswith(("$", "<", "{", "-"))
                            and "|" not in val
                            and val not in flag_choices[flag]
                        ):
                            errors.append(
                                f"{rel}:{lineno}: invalid choice {val!r} for `gc_ops.py {subcmd} {flag}` "
                                f"(expected one of {sorted(flag_choices[flag])})"
                            )

        self.assertGreater(checked, 20, "expected to verify >20 gc_ops.py invocations")
        self.assertEqual(errors, [], "\n".join(errors))

    def test_check_script_invocations_and_flags(self) -> None:
        checks_dir = SCRIPTS_ROOT / "checks"
        script_flags: dict[str, set[str]] = {}
        for sh in sorted(checks_dir.glob("*.sh")):
            text = sh.read_text(encoding="utf-8", errors="ignore")
            flags = set(re.findall(r"^\s*(--[a-z][a-z0-9-]*)(?:=\*|\)|\s*\|)", text, re.MULTILINE))
            if flags:
                script_flags[sh.name] = flags
        self.assertIn("verify-project.sh", script_flags)
        self.assertIn("repo-guard-check.sh", script_flags)

        names_pat = "|".join(re.escape(n) for n in sorted(script_flags))
        invoke_re = re.compile(rf"""(?:/checks/|(?<![A-Za-z0-9_.-]))({names_pat})["']?([^\n`'|;&)]*)""")
        errors: list[str] = []
        checked = 0
        for rel, path in _iter_pack_text_files():
            if rel.startswith("overlay/.gc-scripts/checks/"):
                continue
            for lineno, line in _join_continued_lines(path.read_text(encoding="utf-8", errors="ignore")):
                if line.lstrip().startswith("#"):
                    continue
                for m in invoke_re.finditer(line):
                    script_name, rest = m.group(1), m.group(2)
                    scan_rest = re.sub(r"\$\([^)]*\)", "", rest)
                    # Stop before prose separators like " and " or " to "
                    scan_rest = re.split(r"\s+(?:and|or|to|with|on|in|for)\s+", scan_rest, maxsplit=1)[0]
                    found_flags = re.findall(r"(?:^|\s)(--[a-z][a-z0-9-]*)", scan_rest)
                    if not found_flags:
                        continue
                    checked += 1
                    valid = script_flags[script_name]
                    for flag in found_flags:
                        if flag not in valid:
                            errors.append(f"{rel}:{lineno}: unknown flag {flag!r} for `{script_name}`")
        self.assertGreater(checked, 0, "expected to verify check script invocations")
        self.assertEqual(errors, [], "\n".join(errors))

    def test_metadata_keys_consistency(self) -> None:
        files = _iter_pack_text_files()
        engine_ns = {"var", "transition", "review", "step", "guard", "context", "verify", "worktree"}
        key_re = re.compile(r"\bgc\.([a-z][a-z0-9_]+)\.([a-z0-9_]+)")
        read_re = re.compile(
            r"""(?:metadata_value\s+\S+\s+|first_meta\s+\S+\s+[^\n]*|workflow-meta["']?\s+get\s+)["']?(gc\.([a-z][a-z0-9_]+)\.[a-z0-9_]+)"""
        )

        occurrences: dict[str, set[str]] = {}
        shell_reads: dict[str, set[str]] = {}
        for rel, path in files:
            text = path.read_text(encoding="utf-8", errors="ignore")
            for m in key_re.finditer(text):
                if m.group(1) not in engine_ns:
                    occurrences.setdefault(m.group(0), set()).add(rel)
            if _is_shell_script(path):
                for m in read_re.finditer(text):
                    if m.group(2) not in engine_ns:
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

    def test_metadata_contract_registry(self) -> None:
        contract_path = Path(__file__).resolve().parent / "metadata_contract.json"
        self.assertTrue(contract_path.is_file(), f"missing metadata contract registry: {contract_path}")
        contract = json.loads(contract_path.read_text(encoding="utf-8"))
        managed_ns = set(contract["managed_namespaces"])
        canonical = set(contract["canonical"].keys())
        schema_ids = set(contract.get("schema_ids") or [])
        redirects = dict(contract.get("deprecated_redirects") or {})

        overlap = sorted(canonical & set(redirects.keys()))
        self.assertEqual(overlap, [], f"keys in both canonical and deprecated_redirects: {overlap}")

        key_re = re.compile(r"\bgc\.([a-z][a-z0-9_]+)\.([a-z0-9_]+)")
        brace_re = re.compile(r"\bgc\.([a-z][a-z0-9_]+)\.\{([^}]+)\}([a-z0-9_]*)")
        root_redirect_keys = [re.escape(k) for k in sorted(redirects) if k.count(".") == 1]
        root_redirect_re = re.compile(r"\b(" + "|".join(root_redirect_keys) + r")\b") if root_redirect_keys else None
        strict = os.environ.get("GC_STRICT_METADATA_CONTRACT", "").strip() in ("1", "true", "yes")

        errors: list[str] = []
        deprecated_hits: list[str] = []
        for rel, path in _iter_pack_text_files():
            if rel == "tests/metadata_contract.json":
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for lineno, line in enumerate(text.splitlines(), 1):
                found: list[str] = []
                for m in key_re.finditer(line):
                    if m.group(1) in managed_ns:
                        found.append(f"gc.{m.group(1)}.{m.group(2)}")
                for m in brace_re.finditer(line):
                    ns, suffix = m.group(1), m.group(3)
                    if ns in managed_ns:
                        for raw_item in m.group(2).split(","):
                            item = raw_item.strip()
                            if re.match(r"^[a-z0-9_]+$", item):
                                found.append(f"gc.{ns}.{item}{suffix}")
                if strict and root_redirect_re is not None:
                    for m in root_redirect_re.finditer(line):
                        found.append(m.group(1))
                for key in sorted(set(found)):
                    if key in canonical or key in schema_ids:
                        continue
                    if key in redirects:
                        if strict:
                            r = redirects[key]
                            deprecated_hits.append(f"{rel}:{lineno}: deprecated {key!r} ({r['action']} -> {r['target']})")
                        continue
                    errors.append(
                        f"{rel}:{lineno}: undeclared metadata key {key!r} in managed namespace "
                        f"(add to tests/metadata_contract.json or use a canonical key)"
                    )

        if strict and deprecated_hits:
            errors.append(f"GC_STRICT_METADATA_CONTRACT=1 found {len(deprecated_hits)} deprecated reference(s):")
            errors.extend(deprecated_hits[:50])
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

            if path.parent.name not in ("mayor", "rig-owner"):
                for forbidden in ("max_session_age", "max_session_age_jitter", "work_query"):
                    if forbidden in data:
                        errors.append(
                            f"{path.relative_to(PACK_ROOT)}: worker agent must not set {forbidden!r}"
                        )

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

    def test_v160_migration_contracts(self) -> None:
        pack_data = tomllib.loads((PACK_ROOT / "pack.toml").read_text(encoding="utf-8"))
        self.assertEqual((pack_data.get("pack") or {}).get("requires_gc"), ">=1.6.0")

        serena_path = PACK_ROOT / "mcp" / "serena.toml"
        self.assertTrue(serena_path.is_file(), "expected x-pack/mcp/serena.toml")
        serena_data = tomllib.loads(serena_path.read_text(encoding="utf-8"))
        self.assertEqual(serena_data.get("name"), "serena")

        removed_paths = (
            "overlay/.mcp.json",
            "commands/herdr-recover",
            "orders/herdr-enter-recovery.toml",
            "assets/scripts/herdr-enter-recovery.sh",
            "overlay/.gc-scripts/worker-work-query.sh",
            "overlay/.gc-scripts/worker-scale-check.sh",
        )
        still_present = [rel for rel in removed_paths if os.path.lexists(PACK_ROOT / rel)]
        self.assertEqual(still_present, [], f"removed v1.6.0 path(s) still exist: {still_present}")
