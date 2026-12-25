"""Shared fixtures for the x-pack suite.

ScratchCity  - a throwaway city importing this pack as [imports.demo] with one rig;
               formulas are compiled by the real `gc` against it.
MockGCEnv    - per-test PATH shims for gc, bd, dolt, herdr, systemctl and sleep,
               backed by JSON fixtures. Nothing reaches a live city or Dolt.
TempGitRepo  - a disposable repository, optionally with a bare origin.

Only the standard library is imported here: the shims load this module too.
"""

from __future__ import annotations

import atexit
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from functools import cache
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
PACK_DIR = TESTS_DIR.parent
OVERLAY_SCRIPTS = PACK_DIR / "overlay" / ".gc-scripts"
UPSTREAM_REFERENCES = PACK_DIR / "skills" / "gascity-authoring" / "references" / "upstream"

SCRUBBED_PREFIXES = ("GC_", "BEADS_", "BD_", "DOLT_", "GIT_")
SCRUBBED_NAMES = ("CLAUDE_CONFIG_DIR", "VIRTUAL_ENV")


def tmpdir(label: str) -> Path:
    return Path(tempfile.mkdtemp(prefix=f"xpack-{label}-", dir="/tmp")).resolve()


@cache
def uv_cache_dir() -> str:
    """The real uv cache, so a fixture HOME never forces a re-download."""
    explicit = os.environ.get("UV_CACHE_DIR")
    if explicit:
        return explicit
    return subprocess.run(
        ["uv", "cache", "dir"], capture_output=True, text=True, check=True
    ).stdout.strip()


def clean_env(**extra: str) -> dict[str, str]:
    """The caller's environment without anything that points at a live city."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(SCRUBBED_PREFIXES) and key not in SCRUBBED_NAMES
    }
    env.update(
        PYTHONDONTWRITEBYTECODE="1",
        UV_CACHE_DIR=uv_cache_dir(),
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_CONFIG_NOSYSTEM="1",
        # The user's ~/.config/git/ignore applies even without a global config.
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="core.excludesFile",
        GIT_CONFIG_VALUE_0="/dev/null",
    )
    env.update(extra)
    return env


def pack_files():
    """Every file the pack ships, skipping tests, caches, symlinks and vendored upstream."""
    for path in sorted(PACK_DIR.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        if path.is_relative_to(TESTS_DIR) or path.is_relative_to(UPSTREAM_REFERENCES):
            continue
        if "__pycache__" in path.parts:
            continue
        yield path


# --- pack units and the launch matrix ----------------------------------------

WORKFLOWS = PACK_DIR / "assets" / "workflows"


def unit_name(path: Path) -> str:
    """The short name contracts.toml uses for a pack file."""
    rel = path.relative_to(PACK_DIR).as_posix()
    if rel.startswith("assets/workflows/"):
        name = rel[len("assets/workflows/"):].removesuffix(".md")
        return name.replace("{target}.", "").replace("{target}", "expansion-target")
    if rel.startswith("overlay/.gc-scripts/"):
        return "gc-scripts/" + rel[len("overlay/.gc-scripts/"):]
    command = re.match(r"commands/([^/]+)/run\.sh$", rel)
    return f"commands/{command[1]}" if command else rel


@cache
def pack_units() -> dict[str, str]:
    units = {}
    for path in pack_files():
        try:
            units[unit_name(path)] = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
    return units


PROMPT_FILE_RE = re.compile(r"Resolved prompt file: `([^`]+)`")


@cache
def _prompt_patterns() -> list[tuple[re.Pattern, str]]:
    patterns = []
    for path in sorted(WORKFLOWS.rglob("*.md")):
        parts = re.split(r"\{\{\w+\}\}|\{\w+\}", path.read_text(encoding="utf-8").strip())
        patterns.append((re.compile(".*?".join(map(re.escape, parts)), re.S), unit_name(path)))
    return patterns


@cache
def prompt_unit(description: str) -> str | None:
    """Which workflow prompt a compiled step description came from."""
    external = PROMPT_FILE_RE.search(description)
    if external:
        return unit_name(Path(external[1]).resolve())
    found = [unit for pattern, unit in _prompt_patterns() if pattern.fullmatch(description.strip())]
    if len(found) > 1:
        raise AssertionError(f"ambiguous step description, matches {found}")
    return found[0] if found else None


def _matrix() -> list[tuple[str, dict]]:
    specs: list[tuple[str, dict]] = []
    for interaction, review, drain in itertools.product(
        ("autonomous", "headless"), ("report", "agent"),
        ("separate", "same-session"),
    ):
        specs.append(("compound-build", {
            "artifact_root": "plans/x", "interaction_mode": interaction,
            "review_mode": review, "drain_policy": drain,
        }))
    for tier, publish_mode in itertools.product(("tiny", "standard", "deep"), ("branch", "ff_local", "push")):
        specs.append(("compound-build", {
            "artifact_root": "plans/x", "tier": tier, "publish_mode": publish_mode,
        }))
    for depth, mode, publish_mode in itertools.product(
        ("light", "deep"), ("report", "grill-me"), ("branch", "ff_local", "push")
    ):
        spikes = ("auto", "never", "always") if depth == "deep" else ("auto", "never")
        specs.extend(
            ("research", {
                "topic": "fixture topic", "depth": depth, "output_mode": mode,
                "run_spike": spike, "publish_mode": publish_mode,
            })
            for spike in spikes
        )
    specs += [("docs-sweep", {}), ("docs-sweep", {"include_archive": "true", "publish_mode": "branch"})]
    for name in ("compound-work", "compound-work-item", "docs-sweep-edit"):
        specs += [(name, {}), (name, {"artifact_root": "plans/custom"})] if name != "docs-sweep-edit" else [(name, {})]
    specs.append(("compound-plan-review", {}))
    for name in ("compound-code-review", "compound-resolution"):
        specs += [(name, {"review_mode": mode}) for mode in ("report", "agent")]
    specs += [("research-deep-review", {}), ("research-deep-review", {"depth": "deep"})]
    specs += [("compound-bugfix", {"bug_report": "fixture bug", "repro_cmd": "true"})]
    return specs


LAUNCH_MATRIX = _matrix()
# Formulas a user or a drain launches. The others only run expanded inside these.
ENTRY_FORMULAS = (
    "compound-build", "compound-bugfix", "research", "docs-sweep",
    "compound-work", "compound-work-item", "docs-sweep-edit",
)


@cache
def shared_city() -> ScratchCity:
    """One read-only city per run, removed at exit."""
    city = ScratchCity()
    atexit.register(city.cleanup)
    return city


_MATRIX_LOCK = threading.Lock()


def compiled_matrix() -> tuple[tuple[str, dict, dict], ...]:
    with _MATRIX_LOCK:
        return _compiled_matrix()


@cache
def _compiled_matrix() -> tuple[tuple[str, dict, dict], ...]:
    graphs = shared_city().compile_matrix(LAUNCH_MATRIX)
    return tuple((name, variables, graph) for (name, variables), graph in zip(LAUNCH_MATRIX, graphs, strict=True))


def graph_vars(graph: dict) -> dict[str, str]:
    values = {v["name"]: str(v.get("default", "")) for v in graph.get("vars") or []}
    values.update(graph.get("provided_vars") or {})
    return values


def render(text: str, values: dict[str, str]) -> str:
    """Substitute {{name}} the way gc does when it cooks a formula."""
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values.get(m[1], m[0]), text)


# --- git ---------------------------------------------------------------------


class TempGitRepo:
    """A disposable repository on branch main with one commit."""

    def __init__(self, path: Path | None = None, *, origin: bool = False):
        self._own = None if path else tmpdir("git")
        self.path = path or self._own / "repo"
        self.path.mkdir(parents=True, exist_ok=True)
        self.env = clean_env(
            GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
            GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
        )
        self.git("init", "-q", "-b", "main")
        self.commit({"README.md": "# fixture\n"}, "init")
        self.origin = None
        if origin:
            self.origin = self.path.parent / f"{self.path.name}-origin.git"
            subprocess.run(
                ["git", "init", "-q", "--bare", "-b", "main", str(self.origin)],
                check=True, env=self.env,
            )
            self.git("remote", "add", "origin", str(self.origin))
            self.git("push", "-q", "-u", "origin", "main")

    def git(self, *args: str, cwd: Path | None = None) -> str:
        proc = subprocess.run(
            ["git", "-C", str(cwd or self.path), *args], check=False, capture_output=True, text=True, env=self.env
        )
        if proc.returncode:
            raise RuntimeError(f"git {' '.join(args)}: {proc.stderr.strip()}")
        return proc.stdout.strip()

    def write(self, rel: str, text: str, *, cwd: Path | None = None) -> Path:
        path = (cwd or self.path) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def commit(self, files: dict[str, str], message: str, *, cwd: Path | None = None) -> str:
        for rel, text in files.items():
            self.write(rel, text, cwd=cwd)
        self.git("add", "-A", "--", *files, cwd=cwd)
        self.git("commit", "-q", "-m", message, cwd=cwd)
        return self.git("rev-parse", "HEAD", cwd=cwd)

    def head(self, cwd: Path | None = None) -> str:
        return self.git("rev-parse", "HEAD", cwd=cwd)

    def add_worktree(self, path: Path, ref: str = "HEAD") -> Path:
        self.git("worktree", "add", "-q", "--detach", str(path), ref)
        return path

    def cleanup(self) -> None:
        if self._own:
            shutil.rmtree(self._own, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.cleanup()


# --- scratch city ------------------------------------------------------------

SCRATCH_CITY_TOML = """\
[workspace]
provider = "claude"
session_template = "{{if .Dir}}{{.Agent}}{{else}}city-{{.Agent}}{{end}}"

[providers.claude]
base = "builtin:claude"

[[rigs]]
name = "demo-rig"
prefix = "dr"
default_branch = "main"
"""


class ScratchCity:
    """A city under /tmp that imports this pack as `demo`. Read-only once built."""

    BINDING_PREFIX = "demo."
    RIG = "demo-rig"

    def __init__(self):
        self.root = tmpdir("city")
        self.path = self.root / "city"
        (self.path / ".gc").mkdir(parents=True)
        self.rig = TempGitRepo(self.root / "rig").path
        (self.path / "city.toml").write_text(SCRATCH_CITY_TOML)
        (self.path / ".gc" / "site.toml").write_text(
            f'workspace_name = "scratch"\n\n[[rig]]\nname = "{self.RIG}"\npath = "{self.rig}"\n'
        )
        (self.path / "pack.toml").write_text(
            '[pack]\nname = "scratch"\nschema = 2\n\n'
            f'[imports.demo]\nsource = "{PACK_DIR}"\n'
        )
        # A private GC_HOME keeps gc away from the live supervisor's state.
        self.env = clean_env(GC_HOME=str(self.root / "gc-home"), GC_DISABLE_USAGE_METRICS="1")
        self._cache: dict[tuple, dict] = {}
        self._lock = threading.Lock()

    def gc(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["gc", "--city", str(self.path), *args],
            check=False, capture_output=True, text=True, env=self.env, cwd=self.path, timeout=30,
        )

    def formula_show(self, name: str, **variables: str) -> dict:
        variables.setdefault("binding_prefix", self.BINDING_PREFIX)
        key = (name, tuple(sorted(variables.items())))
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        args = ["formula", "show", name, "--json"]
        for var, value in key[1]:
            args += ["--var", f"{var}={value}"]
        proc = self.gc(*args)
        if proc.returncode:
            raise RuntimeError(f"formula show {name} {variables}: {proc.stderr.strip()}")
        result = json.loads(proc.stdout)
        with self._lock:
            return self._cache.setdefault(key, result)

    def compile_matrix(self, specs: list[tuple[str, dict]]) -> list[dict]:
        from concurrent.futures import ThreadPoolExecutor  # kept out of shim start-up

        with ThreadPoolExecutor(max_workers=6) as pool:
            return list(pool.map(lambda spec: self.formula_show(spec[0], **dict(spec[1])), specs))

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.cleanup()


# --- mock environment --------------------------------------------------------

SHIMMED = ("gc", "bd", "dolt", "herdr", "systemctl")


class MockGCEnv:
    """PATH shims plus JSON fixtures. Build one per test; they share nothing."""

    def __init__(self):
        self.root = tmpdir("mock")
        self.bin = self.root / "bin"
        self.home = self.root / "home"
        self.city = self.root / "city"
        for path in (self.bin, self.home, self.city / ".gc"):
            path.mkdir(parents=True)
        for name in SHIMMED:
            shim = self.bin / name
            shim.write_text(
                f"#!{sys.executable}\n"
                "import sys\n"
                "sys.dont_write_bytecode = True\n"
                f"sys.path.insert(0, {str(TESTS_DIR)!r})\n"
                "from helpers import shim_main\n"
                f"sys.exit(shim_main({name!r}, sys.argv[1:]))\n"
            )
            shim.chmod(0o755)
        # A test double for retry back-off; the retry count is what matters.
        sleep = self.bin / "sleep"
        sleep.write_text("#!/bin/sh\nexit 0\n")
        sleep.chmod(0o755)
        self._write("beads.json", [])
        self._write("dolt_tables.json", {})
        self._write("state.json", {})
        (self.root / "calls.jsonl").write_text("")
        self.session_id = f"test-{self.root.name}"
        self.env = clean_env(
            PATH=f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}",
            HOME=str(self.home),
            GC_HOME=str(self.home / ".gc"),
            XDG_RUNTIME_DIR=str(self.root / "run"),
            XDG_DATA_HOME=str(self.root / "data"),
            GC_BIN=str(self.bin / "gc"),
            MOCK_GC_DIR=str(self.root),
        )

    # fixtures
    def _write(self, name: str, data) -> None:
        (self.root / name).write_text(json.dumps(data, indent=1))

    def _read(self, name: str):
        return json.loads((self.root / name).read_text())

    def set_beads(self, *beads: dict) -> None:
        self._write("beads.json", list(beads))

    def bead(self, bead_id: str) -> dict:
        return next(b for b in self._read("beads.json") if b["id"] == bead_id)

    def set_state(self, **values) -> None:
        state = self._read("state.json")
        state.update(values)
        self._write("state.json", state)

    def set_tables(self, tables: dict) -> None:
        """{database: {table: [rows]}} served by the dolt shim."""
        self._write("dolt_tables.json", tables)

    def unfired_failures(self) -> list[str]:
        """Injected failures no command ever asked for."""
        state = self._read("state.json")
        return sorted(set(state.get("fail", {})) - set(state.get("fired", [])))

    def calls(self, tool: str | None = None) -> list[list[str]]:
        rows = [json.loads(line) for line in (self.root / "calls.jsonl").read_text().splitlines()]
        return [r["argv"] for r in rows if tool is None or r["tool"] == tool]

    def bd_calls(self, verb: str) -> list[list[str]]:
        """Arguments after `<verb>` for every bd call, via `bd` or `gc bd`."""
        found = []
        for tool in ("gc", "bd"):
            for argv in self.calls(tool):
                words = strip_scope(argv)[0]
                if tool == "gc":
                    if words[:1] != ["bd"]:
                        continue
                    words = words[1:]
                if words[:1] == [verb]:
                    found.append(words[1:])
        return found

    def run(self, argv, *, cwd: Path | None = None, stdin: str = "", timeout: int = 60, **env: str):
        return subprocess.run(
            [str(a) for a in argv], check=False, cwd=cwd or self.root, input=stdin, timeout=timeout,
            capture_output=True, text=True, env={**self.env, **env},
        )

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.cleanup()


def bead(bead_id: str, **fields) -> dict:
    record = {
        "id": bead_id, "title": f"bead {bead_id}", "status": "open", "issue_type": "task",
        "assignee": "", "labels": [], "metadata": {}, "updated_at": "2026-01-01T00:00:00Z",
    }
    record.update(fields)
    return record


# --- shim implementations (run inside the shim processes) ----------------------


class ShimError(Exception):
    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


def strip_scope(argv: list[str]) -> tuple[list[str], str]:
    """Drop --city/--rig wherever they appear; return (rest, rig)."""
    rest, rig, i = [], "", 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("--city", "--rig") and i + 1 < len(argv):
            rig = argv[i + 1] if arg == "--rig" else rig
            i += 2
            continue
        if arg.startswith(("--city=", "--rig=")):
            rig = arg.split("=", 1)[1] if arg.startswith("--rig=") else rig
        else:
            rest.append(arg)
        i += 1
    return rest, rig


def parse_flags(args: list[str], valued: set[str], boolean: set[str]) -> tuple[list[str], dict]:
    """Strict parser: an unsupported flag is an error, so scripts cannot drift unnoticed."""
    positional, flags, i = [], {}, 0
    while i < len(args):
        arg = args[i]
        if arg.startswith("-"):
            name, eq, value = arg.partition("=")
            if name in valued:
                if not eq:
                    i += 1
                    if i >= len(args):
                        raise ShimError(f"flag needs an argument: {name}", 2)
                    value = args[i]
                flags.setdefault(name, []).append(value)
            elif name in boolean:
                flags[name] = [True]
            else:
                raise ShimError(f"mock: unknown flag {arg}", 2)
        else:
            positional.append(arg)
        i += 1
    return positional, flags


# (flags taking a value, boolean flags) accepted by each mocked command. Only
# flags the real tools have belong here: test_03 checks them against --help.
BD_FLAGS = {
    "show": (set(), {"--json"}),
    "list": (
        {"--status", "--assignee", "--metadata-field", "--has-metadata-key", "--exclude-type", "--limit", "--parent"},
        {"--json", "--include-ephemeral", "--all"},
    ),
    "ready": (
        {"--assignee", "--metadata-field", "--has-metadata-key", "--exclude-type", "--limit"},
        {"--json", "--include-ephemeral", "--unassigned"},
    ),
    "update": (
        {"--set-metadata", "--unset-metadata", "--add-label", "--remove-label", "--status",
         "--assignee", "--if-status", "--if-assignee", "--append-notes", "--parent"},
        {"--json"},
    ),
    "close": ({"--reason"}, {"--json", "--force"}),
    "comments add": (set(), set()),
}
# `gc ready` federates stores: it has --status, and always spans the wisp tier.
GC_READY_FLAGS = (
    {"--status", "--assignee", "--metadata-field", "--exclude-type", "--limit"},
    {"--json", "--include-ephemeral", "--unassigned"},
)


class Shim:
    def __init__(self, root: Path):
        self.root = root

    def load(self, name: str):
        return json.loads((self.root / name).read_text())

    def save(self, name: str, data) -> None:
        tmp = self.root / f".{name}.{os.getpid()}"
        tmp.write_text(json.dumps(data, indent=1))
        os.replace(tmp, self.root / name)

    def injected_failure(self, operation: str) -> None:
        """state.json {"fail": {"bd show": 2}} fails the next two `bd show` calls."""
        state = self.load("state.json")
        remaining = state.get("fail", {}).get(operation, 0)
        if remaining:
            state["fail"][operation] = remaining - 1
            state["fired"] = [*state.get("fired", []), operation]
            self.save("state.json", state)
            raise ShimError(f"mock: injected failure for {operation}")

    @staticmethod
    def matches(record: dict, flags: dict) -> bool:
        metadata = record.get("metadata") or {}
        if "--parent" in flags and record.get("parent") not in flags["--parent"]:
            return False
        for pair in flags.get("--metadata-field", []):
            key, has_value, value = pair.partition("=")
            if (metadata.get(key) != value) if has_value else not metadata.get(key):
                return False
        if any(key not in metadata for key in flags.get("--has-metadata-key", [])):
            return False
        if "--status" in flags and record.get("status") not in flags["--status"]:
            return False
        if "--assignee" in flags and record.get("assignee") not in flags["--assignee"]:
            return False
        if "--parent" in flags and record.get("parent") not in flags["--parent"]:
            return False
        if "--unassigned" in flags and record.get("assignee"):
            return False
        if record.get("issue_type") in flags.get("--exclude-type", []):
            return False
        return "--include-ephemeral" in flags or not record.get("ephemeral")

    def bd(self, args: list[str]) -> str:
        if not args:
            raise ShimError("mock bd: missing subcommand", 2)
        verb, rest = args[0], args[1:]
        self.injected_failure(f"bd {verb.removeprefix('gc ')}")  # `gc ready` counts as `bd ready`
        if rest:  # {"fail": {"bd close dr-1": 3}} targets one bead
            self.injected_failure(f"bd {verb} {rest[0]}")
        beads = self.load("beads.json")
        by_id = {b["id"]: b for b in beads}

        def find(bead_id: str) -> dict:
            if bead_id not in by_id:
                raise ShimError(f"mock bd: no issue found matching {bead_id!r}")
            return by_id[bead_id]

        if verb == "show":
            ids, _ = parse_flags(rest, *BD_FLAGS["show"])
            return json.dumps([find(ids[0])])
        if verb in ("list", "ready", "gc ready"):
            _, flags = parse_flags(rest, *(GC_READY_FLAGS if verb == "gc ready" else BD_FLAGS[verb]))
            if verb == "gc ready":
                verb, flags["--include-ephemeral"] = "ready", [True]
            rows = [b for b in beads if self.matches(b, flags)]
            if verb == "ready" and "--status" not in flags:
                rows = [
                    b for b in rows
                    if b.get("status") == "open"
                    and all(by_id.get(dep, {}).get("status") == "closed" for dep in b.get("blocked_by", []))
                ]
            if verb == "list" and "--status" not in flags and "--all" not in flags:
                rows = [b for b in rows if b.get("status") != "closed"]
            limit = int(flags.get("--limit", ["0"])[0])
            return json.dumps(rows[:limit] if limit else rows)
        if verb == "update":
            ids, flags = parse_flags(rest, *BD_FLAGS["update"])
            record = find(ids[0])
            for flag, field in (("--if-status", "status"), ("--if-assignee", "assignee")):
                if flag in flags and record.get(field, "") != flags[flag][0]:
                    raise ShimError(f"mock bd: precondition failed: {field} changed")
            metadata = record.setdefault("metadata", {})
            for pair in flags.get("--set-metadata", []):
                key, eq, value = pair.partition("=")
                if not eq:
                    raise ShimError(f"mock bd: bad metadata {pair!r}", 2)
                metadata[key] = value
            for key in flags.get("--unset-metadata", []):
                metadata.pop(key, None)
            labels = record.setdefault("labels", [])
            labels += [x for x in flags.get("--add-label", []) if x not in labels]
            record["labels"] = [x for x in labels if x not in flags.get("--remove-label", [])]
            for flag, field in (("--status", "status"), ("--assignee", "assignee")):
                if flag in flags:
                    record[field] = flags[flag][0]
            if "--append-notes" in flags:
                record["notes"] = record.get("notes", "") + flags["--append-notes"][0]
            self.save("beads.json", beads)
            return f"Updated {ids[0]}"
        if verb == "close":
            ids, flags = parse_flags(rest, *BD_FLAGS["close"])
            record = find(ids[0])
            record["status"] = "closed"
            record["close_reason"] = flags.get("--reason", [""])[0]
            self.save("beads.json", beads)
            return f"Closed {ids[0]}"
        if verb == "comments" and rest[:1] == ["add"]:
            record = find(rest[1])
            record.setdefault("comments", []).append(rest[2])
            self.save("beads.json", beads)
            return "Comment added"
        raise ShimError(f"mock bd: unsupported subcommand {verb}", 2)

    def gc(self, argv: list[str]) -> str:
        args, _ = strip_scope(argv)
        if args[:1] == ["bd"]:
            return self.bd(args[1:])
        if args[:1] == ["ready"]:
            return self.bd(["gc ready", *args[1:]])
        state = self.load("state.json")
        words = " ".join(a for a in args if a != "--json")
        self.injected_failure(f"gc {words}")
        if words == "session list" or words == "session list --state all":
            sessions = state.get("sessions", [])
            counts = {
                "total": len(sessions),
                "closed": sum(s.get("closed", False) for s in sessions),
                "active": sum(not s.get("closed") and s.get("state") == "active" for s in sessions),
                "suspended": sum(not s.get("closed") and s.get("state") == "suspended" for s in sessions),
            }
            return json.dumps({
                "schema_version": "1", "ok": True, "filters": {},
                "sessions": sessions, "summary": counts,
            })
        if words == "status":
            return json.dumps(state.get("status", {"running": False}))
        if words == "rig list":
            return json.dumps({"rigs": state.get("rigs", [])})
        if words == "agent list":
            return json.dumps({"agents": state.get("agents", [])})
        if words.startswith("skill list"):
            return json.dumps({"entries": state.get("skills", [])})
        if words == "config show --validate":
            return "Config valid."
        if words == "doctor":
            if "--json" in argv:
                return json.dumps(state.get("doctor_json", {
                    "ok": True, "passed": 1, "warned": 0, "failed": 0, "blocking_failed": 0, "fixed": 0,
                    "results": [{"name": "city-structure", "status": "ok", "severity": "blocking", "message": "ok"}],
                }))
            return state.get("doctor", "All checks passed")
        raise ShimError(f"mock gc: unsupported command: {words}", 2)

    def dolt(self, argv: list[str]) -> str:
        positional, flags = parse_flags(
            argv,
            {"--host", "--port", "--user", "--password", "--use-db", "-r", "-q"},
            {"--no-tls"},
        )
        if positional != ["sql"]:
            raise ShimError(f"mock dolt: unsupported command {positional}", 2)
        self.injected_failure("dolt sql")
        query = flags["-q"][0]
        tables = self.load("dolt_tables.json")
        if query == "SHOW DATABASES":
            names = [*sorted(tables), "information_schema", "mysql"]
            return json.dumps({"rows": [{"Database": n} for n in names]})
        if query.startswith("CALL "):
            return "{}"
        columns = {
            "issues": "id title status issue_type assignee updated_at created_at closed_at metadata",
            "wisps": "id title status issue_type assignee updated_at created_at closed_at metadata",
            "dependencies": "issue_id depends_on_issue_id depends_on_wisp_id depends_on_external",
            "wisp_dependencies": "issue_id depends_on_issue_id depends_on_wisp_id depends_on_external",
        }
        db = flags.get("--use-db", [""])[0]
        if db and db not in tables:
            raise ShimError(f"mock dolt: unknown database {db}")
        import sqlite3

        # Run the real WHERE clauses in sqlite instead of returning canned rows.
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.create_function("JSON_UNQUOTE", 1, lambda value: value)
        for table, spec in columns.items():
            names = spec.split()
            connection.execute(f"CREATE TABLE {table} ({', '.join(names)})")
            for row in tables.get(db, {}).get(table, []):
                values = [
                    json.dumps(row[n]) if isinstance(row.get(n), dict) else row.get(n) for n in names
                ]
                if "metadata" in names and values[names.index("metadata")] is None:
                    values[names.index("metadata")] = "{}"
                connection.execute(f"INSERT INTO {table} VALUES ({', '.join('?' * len(names))})", values)  # noqa: S608
        query = re.sub(r"CONVERT\((X'[0-9a-f]*') USING utf8mb4\)", r"CAST(\1 AS TEXT)", query)
        rows = [
            {k: row[k] for k in row.keys() if row[k] is not None}  # noqa: SIM118
            for row in connection.execute(query)
        ]
        return json.dumps({"rows": rows} if rows else {})

    def herdr(self, argv: list[str]) -> str:
        args = argv[2:] if argv[:1] == ["--session"] else argv
        state = self.load("state.json")
        if args == ["pane", "list"]:
            return json.dumps({"result": {"panes": state.get("panes", [])}})
        if args[:2] == ["agent", "get"]:
            agent = state.get("herdr_agents", {}).get(args[2])
            if agent is None:
                return json.dumps({"error": {"code": "agent_not_found"}})
            return json.dumps({"result": {"agent": {"pane_id": args[2], "agent_status": agent}}})
        if args[:2] == ["pane", "send-keys"]:
            return ""
        raise ShimError(f"mock herdr: unsupported {args}", 2)


def shim_main(tool: str, argv: list[str]) -> int:
    shim = Shim(Path(os.environ["MOCK_GC_DIR"]))
    with (shim.root / "calls.jsonl").open("a") as log:
        log.write(json.dumps({"tool": tool, "argv": argv}) + "\n")
    try:
        if tool == "systemctl":
            out = shim.load("state.json").get("systemctl", "active")
        else:
            out = getattr(shim, tool)(argv)
    except ShimError as error:
        print(error, file=sys.stderr)
        return error.code
    if out:
        print(out)
    return 0
