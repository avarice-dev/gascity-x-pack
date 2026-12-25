"""Layer 2: the metadata contract in contracts.toml, checked against the pack's text.

Every checker is a function of (Contract, units) that returns a list of findings,
so the self-tests at the bottom can feed it a deliberately broken copy.
"""

from __future__ import annotations

import fnmatch
import re
import shutil
import tomllib
import unittest
from functools import cached_property
from pathlib import Path

import helpers
from helpers import PACK_DIR, TESTS_DIR

CONTRACT_PATH = TESTS_DIR / "contracts.toml"
SEGMENT = r"[a-z0-9_]+(?:-[a-z0-9_]+)*"
KEY_RE = re.compile(
    rf"(?<![A-Za-z0-9_./-])(?:gc|code_review|design_review|research_review|ce)\.{SEGMENT}(?:\.{SEGMENT})*"
)
# `gc.var.<name>`, `gc.build.*`, `code_review.*_verdict` describe families, not keys.
FAMILY_SUFFIX = re.compile(r"^(?:[._]?[<*{])")
SCHEMA_ID_RE = re.compile(r"^(gc\.build\.[a-z-]+)\.v\d+$")
ASSIGNMENT = rf"((?:gc|code_review|design_review|research_review|ce)\.{SEGMENT}(?:\.{SEGMENT})*)"
BARE_NAME = r"([a-z][a-z0-9_]*)"  # un-namespaced metadata such as work_dir
WRITE_COMMANDS = re.compile(r"(?:--set-metadata|--meta)[ =]+[\"']?")
PATH_KEY_CONSUMER = "gc-scripts/checks/build-artifact-valid.sh"
# A script is run through an anchored path, $S or $SCRIPT_DIR. A backticked
# `.gc-scripts/...` name in prose is only a reference.
INVOCATION = re.compile(r"(?:\}/\.gc-scripts|\$S|\$SCRIPT_DIR)\\?\"?/(?:\.\./)?([\w./-]+)")


def joined(text: str) -> str:
    """Fold shell line continuations so one command is one line."""
    return re.sub(r"\\\n\s*", " ", text)


def keys_in(text: str) -> set[str]:
    found = set()
    for match in KEY_RE.finditer(text):
        if not FAMILY_SUFFIX.match(text[match.end():match.end() + 2]):
            found.add(match.group())
    return found


def has_word(text: str, word: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", text, re.I) is not None


def command_writes(text: str, name: str = ASSIGNMENT) -> set[str]:
    """Names assigned by --set-metadata, --meta, or `workflow-meta set`."""
    text = joined(text)
    found = set(re.findall(WRITE_COMMANDS.pattern + name + "=", text))
    for line in text.split("\n"):
        setter = re.search(r"workflow-meta\"?\s+(?:--step\s+)?set\s+(.*)", line)
        if setter:
            found.update(re.findall(r"[\"'\s]" + name + "=", " " + setter[1]))
    return found


class Contract:
    def __init__(self, data: dict):
        self.data = data
        self.groups = data["groups"]
        self.keys = data["keys"]
        self.bare = data["bare_keys"]
        self.non_keys = data["non_keys"]
        self.dynamic = tuple(data["dynamic_prefixes"]["allowed"])
        self.all = {**self.keys, **self.bare}
        self._units: dict[tuple[str, str], set[str]] = {}

    @classmethod
    def load(cls) -> Contract:
        return cls(tomllib.loads(CONTRACT_PATH.read_text()))

    def expand(self, names) -> set[str]:
        out: set[str] = set()
        for name in names:
            out.update(self.groups[name[1:]] if name.startswith("@") else [name])
        return out

    def units(self, key: str, field: str) -> set[str]:
        """A fresh copy of one unit list, with groups expanded."""
        if (key, field) not in self._units:
            self._units[key, field] = self.expand(self.all.get(key, {}).get(field, []))
        return set(self._units[key, field])

    def builtin(self, key: str) -> bool:
        return bool(self.all.get(key, {}).get("builtin"))


def formulas() -> dict[str, dict]:
    return {
        f"formulas/{p.name}": tomllib.loads(p.read_text()) for p in (PACK_DIR / "formulas").glob("*.toml")
    }


def walk_steps(formula: dict):
    queue = [*formula.get("steps", []), *formula.get("template", [])]
    while queue:
        step = queue.pop()
        queue.extend(step.get("children", []))
        yield step


def declared_vars() -> dict[str, dict]:
    found: dict[str, dict] = {}
    for formula in formulas().values():
        for name, spec in formula.get("vars", {}).items():
            found.setdefault(name, {}).update(spec if isinstance(spec, dict) else {})
    return found


def path_keys() -> set[str]:
    """Keys the build-artifact check reads by name from step metadata."""
    found = set()
    for formula in formulas().values():
        for step in walk_steps(formula):
            found.update(k for k in step.get("metadata", {}).get("gc.build.artifact_path_keys", "").split(",") if k)
        default = formula.get("vars", {}).get("artifact_path_keys", {}).get("default", "")
        found.update(k for k in default.split(",") if k)
    return found


def observed(units: dict[str, str]) -> dict[str, set[str]]:
    seen: dict[str, set[str]] = {}
    for unit, text in units.items():
        for key in keys_in(text):
            seen.setdefault(key, set()).add(unit)
    return seen


# --- registry checks ---------------------------------------------------------


def unknown_keys(contract, units):
    schema_files = (helpers.OVERLAY_SCRIPTS / "schemas").rglob("*.yaml")
    schemas = re.findall(r"(?m)^schema_id:\s*(\S+)", "\n".join(p.read_text() for p in schema_files))
    bases = {m[1] for s in schemas if (m := SCHEMA_ID_RE.match(s))}
    for key, where in sorted(observed(units).items()):
        if key in contract.keys or key in contract.non_keys or key.startswith(contract.dynamic):
            continue
        schema = SCHEMA_ID_RE.match(key)
        if schema and schema[1] in bases:
            continue
        yield f"unregistered key {key} in {', '.join(sorted(where)[:4])}"


def undeclared_variables(contract, units):
    names = set(declared_vars())
    for key, where in sorted(observed(units).items()):
        runtime = contract.data["dynamic_prefixes"]["runtime_vars"]
        if key.startswith("gc.var.") and key.removeprefix("gc.var.") not in [*names, *runtime]:
            yield f"{key} is not a [vars] entry of any formula; used by {', '.join(sorted(where))}"


def stale_entries(contract, units):
    seen = observed(units)
    for key in [*contract.keys, *contract.non_keys]:
        if key not in seen and not contract.builtin(key):
            yield f"{key} is registered but no file mentions it"


def reference_drift(contract, units):
    seen = observed(units)
    for key, entry in sorted(contract.keys.items()):
        if entry.get("builtin") or key.startswith(contract.dynamic):
            declared = contract.units(key, "consumers")
            for unit in sorted(declared - seen.get(key, set())):
                yield f"{key}: declared consumer {unit} no longer mentions it"
            continue
        declared = set().union(*(contract.units(key, f) for f in ("producers", "consumers", "mentions")))
        actual = seen.get(key, set())
        for unit in sorted(actual - declared):
            yield f"{key}: {unit} references it but is not declared"
        for unit in sorted(declared - actual):
            yield f"{key}: {unit} is declared but does not reference it"


def bare_key_drift(contract, units):
    for key in sorted(contract.bare):
        for unit in sorted(contract.units(key, "producers") | contract.units(key, "consumers")):
            if not has_word(units.get(unit, ""), key):
                yield f"{key}: declared unit {unit} does not mention it"
    for unit, text in sorted(units.items()):
        if unit.startswith("skills/"):
            continue
        written = set(re.findall(WRITE_COMMANDS.pattern + BARE_NAME + "=", joined(text)))
        for name in sorted(written - {"k", "key"}):  # `--meta k=v` in usage text
            if name not in contract.bare:
                yield f"{unit} writes unregistered bare metadata key {name}"
            elif unit not in contract.units(name, "producers"):
                yield f"{unit} writes {name} but is not a declared producer"


def undeclared_writes(contract, units):
    for unit, text in sorted(units.items()):
        if unit.startswith(("skills/", "formulas/")):
            continue
        for key in sorted(command_writes(text)):
            if contract.builtin(key):
                continue
            if unit not in contract.units(key, "producers"):
                yield f"{unit} writes {key} but is not a declared producer"


def orphan_reads(contract, units):
    by_readers: dict[str, list[str]] = {}
    for key, entry in sorted(contract.all.items()):
        if entry.get("builtin") or entry.get("optional_input") or key.startswith(contract.dynamic):
            continue
        consumers = contract.units(key, "consumers")
        if consumers and not contract.units(key, "producers"):
            by_readers.setdefault(", ".join(sorted(consumers)), []).append(key)
    for readers, keys in by_readers.items():
        yield f"{readers} reads {', '.join(keys)}, which nothing writes"


def dead_writes(contract, units):
    by_name = path_keys()
    for key, entry in sorted(contract.all.items()):
        if entry.get("builtin") or entry.get("terminal"):
            continue
        consumers = contract.units(key, "consumers")
        if key in by_name:
            consumers.add(PATH_KEY_CONSUMER)
        if contract.units(key, "producers") and not consumers:
            yield f"{key} is written by {', '.join(sorted(contract.units(key, 'producers')))} and never read"


def builtin_claims(contract, units):
    binary = Path(shutil.which("gc")).read_bytes()
    for key in sorted(contract.keys):
        if contract.builtin(key) and key.encode() not in binary:
            yield f"{key} is marked builtin but the gc binary never names it"


# --- enums -------------------------------------------------------------------


def enum_literals(contract, units):
    """Every literal `key=value` must be in the key's domain."""
    for key, entry in sorted(contract.keys.items()):
        allowed = entry.get("enum")
        if not allowed:
            continue
        literal = re.compile(rf"(?<![\w.]){re.escape(key)}=([a-z_-]+(?:\|[a-z_-]+)*)(?![\w<$-])")
        for unit, text in sorted(units.items()):
            for match in literal.finditer(text):
                for value in match[1].split("|"):
                    if value in allowed:
                        continue
                    if value in entry.get("never", []) and re.search(r"\bnot\b[^.\n]{0,30}$", text[:match.start()]):
                        continue
                    yield f"{unit}: {key}={value} is outside {allowed}"


def enum_coverage(contract, units):
    for key, entry in sorted(contract.keys.items()):
        allowed = entry.get("enum")
        if not allowed:
            continue
        partial = entry.get("partial", {})
        for unit in sorted(set(partial) - contract.units(key, "consumers")):
            yield f"{key}: partial names {unit}, which is not a consumer"
        for unit in sorted(contract.units(key, "consumers")):
            missing = [v for v in partial.get(unit, allowed) if not has_word(units.get(unit, ""), v)]
            if missing:
                yield f"{key}: consumer {unit} does not handle {', '.join(missing)}"


def formula_enum_drift(contract, units):
    specs = declared_vars()
    for key, entry in sorted(contract.keys.items()):
        if not key.startswith("gc.var."):
            continue
        spec = specs.get(key.removeprefix("gc.var."), {})
        if "enum" in entry and entry["enum"] != spec.get("enum"):
            yield f"{key}: contract enum {entry['enum']} differs from the formula's {spec.get('enum')}"


# --- step parameters and contracts -------------------------------------------


# Prose that tells a stage to change history without spelling out the command.
GIT_MUTATION_PROSE = re.compile(r"(?i)\b(?:cherry-pick|commit the)\b")
GIT_MUTATION = re.compile(
    r"\bgit(?:\s+-C\s+\S+)?\s+(?:commit|add|push|cherry-pick|rebase|merge|reset|revert|am|apply)(?![-\w])"
)


def step_contract_violations(contract, units):
    for unit, spec in sorted(contract.data["step_contracts"].items()):
        text = units.get(unit)
        if text is None:
            yield f"step contract names missing unit {unit}"
            continue
        for field, role in (("reads", "consumers"), ("writes", "producers")):
            registry = {
                key for key in contract.all
                if not contract.builtin(key) and unit in contract.units(key, role)
            }
            listed = set(spec[field])
            for key in sorted(listed - registry):
                yield f"{unit}: contract {field} {key}, but [keys] does not list it in {role}"
            for key in sorted(registry - listed):
                yield f"{unit}: [keys] lists it in {role} of {key}, but its contract {field} does not"
            for key in sorted(listed):
                if key not in text:
                    yield f"{unit}: contract {field} {key}, which the text no longer names"
        mutates = GIT_MUTATION.search(joined(text))
        if spec["mutates_git"] and not (mutates or GIT_MUTATION_PROSE.search(text)):
            yield f"{unit}: declared mutates_git but contains no git mutation"
        if not spec["mutates_git"] and mutates:
            yield f"{unit}: must not change history but instructs `{mutates.group()}`"


SCRIPT_READS = [re.compile(p) for p in (
    r'metadata_value\s+"\$\w+"\s+"([^"$]+)"',
    r'\.metadata\[\\?"([^"$\\]+)\\?"\]',
    r'\.metadata\.\\?"?([A-Za-z_][\w.]*)',
    r'\.\[\\?"([a-z][\w.]*)\\?"\]',
    r'\b(?:meta|md|metadata|[a-z]+meta)\.get\(\s*["\']([^"\']+)["\']',
    r'workflow-meta\\?"?\s+(?:--step\s+)?get\s+([\w.]+)',
)]


def unregistered_bare_reads(contract, units):
    """A misspelled un-namespaced key in a script would otherwise read as empty."""
    allowed = contract.data["bare_reads"]
    known = {*contract.bare, *allowed["runtime"], *allowed["file_fields"]}
    for unit, text in sorted(units.items()):
        if unit.startswith("skills/"):
            continue
        names = {n.rstrip(".") for pattern in SCRIPT_READS for n in pattern.findall(text)}
        for name in sorted(n for n in names if "." not in n):
            if name not in known:
                yield f"{unit} reads unregistered metadata key {name}"
            elif name in contract.bare and unit not in contract.units(name, "consumers"):
                yield f"{unit} reads {name} but is not a declared consumer"


WRITE_VERB = re.compile(r"(?i)\b(?:record|write|set|update|persist|store|publish|rename|close with)\w*")
NEGATION = re.compile(r"(?i)\b(?:do not|don't|never)\s+(?:set|write|record|update)\b[^.]*\.?")


CODE_UNITS = ("gc-scripts/", "commands/", "assets/")


def shows_write(text: str, key: str, *, prose: bool) -> bool:
    name = re.escape(key)
    if key in command_writes(text) or key in command_writes(text, BARE_NAME):
        return True
    if re.search(rf"(?<![\w.]){name}=", text) or re.search(rf'\b[A-Z_]+="{name}"', text):
        return True
    if not prose:  # code must contain the write itself
        return False
    paragraphs = re.split(r"\n\s*\n", text)
    for index, paragraph in enumerate(paragraphs):
        if re.search(rf"(?<![\w.]){name}(?!\w)", paragraph):
            # A list of keys often follows the sentence that says to record them.
            around = " ".join(paragraphs[max(0, index - 1):index + 1])
            if WRITE_VERB.search(NEGATION.sub("", around)):
                return True
    return False


def silent_producers(contract, units):
    """A declared producer must still contain something that writes the key."""
    for key, entry in sorted(contract.all.items()):
        if entry.get("builtin"):
            continue
        for unit in sorted(contract.units(key, "producers")):
            prose = not unit.startswith(CODE_UNITS)
            if not unit.startswith("formulas/") and not shows_write(units.get(unit, ""), key, prose=prose):
                yield f"{key}: {unit} is declared to write it but shows no write"


# --- producer -> consumer order over compiled graphs -------------------------


class Graph:
    """One compiled formula, with the pack units that act at each step."""

    def __init__(self, name: str, variables: dict, raw: dict, units: dict[str, str]):
        self.name = name
        self.vars = helpers.graph_vars(raw)
        self.steps = {s["id"]: s for s in raw["steps"] if s.get("type") != "spec"}
        self.needs = {i: set() for i in self.steps}
        for dep in raw["deps"]:
            if dep["step_id"] in self.needs and dep["depends_on_id"] in self.needs:
                self.needs[dep["step_id"]].add(dep["depends_on_id"])
        self.texts = units

    @cached_property
    def acting(self) -> dict[str, set[str]]:
        """Step id -> its prompt, check script, and every gc-script those invoke."""
        out = {}
        for step_id, step in self.steps.items():
            metadata = step.get("metadata") or {}
            units = set()
            prompt = helpers.prompt_unit(step.get("description", ""))
            if prompt and metadata.get("gc.kind") not in ("scope-check", "workflow-finalize", "workflow"):
                units.add(prompt)
            check = metadata.get("gc.check_path")
            if check:
                units.add("gc-scripts/" + check.removeprefix(".gc-scripts/"))
            queue = list(units)
            while queue:
                current = queue.pop()
                for script in INVOCATION.findall(self.texts.get(current, "")):
                    unit = "gc-scripts/" + script.rstrip(".")
                    if unit in self.texts and unit not in units:
                        units.add(unit)
                        queue.append(unit)
            out[step_id] = units
        return out

    @cached_property
    def ancestors(self) -> dict[str, set[str]]:
        memo: dict[str, set[str]] = {}

        def walk(step_id):
            if step_id not in memo:
                memo[step_id] = set()
                for parent in self.needs[step_id]:
                    memo[step_id] |= {parent} | walk(parent)
            return memo[step_id]

        for step_id in self.steps:
            walk(step_id)
        return memo

    def writes(self, contract: Contract) -> dict[str, set[str]]:
        out = {}
        for step_id, units in self.acting.items():
            written = set(self.steps[step_id].get("metadata") or {})
            written.update(k for k in contract.all if contract.units(k, "producers") & units)
            out[step_id] = written
        return out

    def guard_holds(self, guard: str, step_id: str) -> bool:
        name, _, values = guard.partition("=")
        metadata = self.steps[step_id].get("metadata") or {}
        actual = metadata.get(name, self.vars.get(name))
        return actual in values.split("|")


def entry_graphs(units) -> list[Graph]:
    return [
        Graph(name, variables, raw, units)
        for name, variables, raw in helpers.compiled_matrix() if name in helpers.ENTRY_FORMULAS
    ]


def order_violations(contract, units, graphs):
    """A read must be preceded, in the same graph, by a write."""
    external = {
        key for key in contract.all
        if any(u.startswith("commands/") for u in contract.units(key, "producers"))
    }
    step_parameters = {
        key for key in contract.all
        if contract.units(key, "producers")
        and all(u.startswith("formulas/") for u in contract.units(key, "producers"))
    }
    found: dict[str, str] = {}
    for graph in graphs:
        writes = graph.writes(contract)
        for step_id, acting in graph.acting.items():
            available = set().union(writes[step_id], *(writes[a] for a in graph.ancestors[step_id]))
            for key, entry in contract.all.items():
                readers = contract.units(key, "consumers") & acting
                if not readers or entry.get("builtin") or key.startswith(contract.dynamic):
                    continue
                if key in external or key in step_parameters or not contract.units(key, "producers"):
                    continue  # orphan reads are reported by orphan_reads
                for unit in readers:
                    if unit in contract.units(key, "inherited") | contract.units(key, "optional"):
                        continue
                    guard = entry.get("guards", {}).get(unit)
                    if guard and not graph.guard_holds(guard, step_id):
                        continue
                    if key not in available:
                        found.setdefault(f"{graph.name}: {unit} reads {key} before any upstream write", step_id)
    return [f"{problem} (step {step})" for problem, step in sorted(found.items())]


def cross_workflow_gaps(contract, units, graphs):
    written = set()
    for graph in graphs:
        written.update(*graph.writes(contract).values())
    for key in sorted(contract.all):
        if contract.units(key, "inherited") and key not in written:
            yield f"{key} is inherited from another workflow, but no compiled graph writes it"


def artifact_path_violations(contract, units, graphs):
    """The check reads whichever of these keys is set, so one must be set upstream."""
    found = set()
    for graph in graphs:
        writes = graph.writes(contract)
        for step_id, step in graph.steps.items():
            metadata = step.get("metadata") or {}
            before = set().union(writes[step_id], *(writes[a] for a in graph.ancestors[step_id]))
            listed = [k for k in metadata.get("gc.build.artifact_path_keys", "").split(",") if k]
            if listed and not any(k in before for k in listed):
                found.add(f"{graph.name}: {step_id} checks {listed}, none written by it or upstream")
            named = metadata.get("gc.docs_sweep.artifact_path_key")
            if named and named not in writes[step_id]:
                found.add(f"{graph.name}: {step_id} checks {named}, which the step does not write")
            artifact = metadata.get("gc.research.artifact_file")
            prompt = helpers.prompt_unit(step.get("description", ""))
            if artifact and artifact not in units.get(prompt, ""):
                found.add(f"{graph.name}: {step_id} checks {artifact}, which {prompt} never names")
    return sorted(found)


def artifact_declarations(contract, units, graphs):
    """What a gate expects (schema, lane, stage) is what the prompt tells the agent to write."""
    build_schemas = {
        s for p in (helpers.OVERLAY_SCRIPTS / "schemas" / "build").glob("*.yaml")
        for s in re.findall(r"(?m)^schema_id:\s*(\S+)", p.read_text())
    }
    found = set()
    for graph in graphs:
        for step_id, step in graph.steps.items():
            metadata = step.get("metadata") or {}
            prompt = helpers.prompt_unit(step.get("description", ""))
            if prompt and prompt.endswith("/expansion-target"):
                continue
            text = units.get(prompt, "")
            schema = metadata.get("gc.build.artifact_schema")
            if schema and schema not in build_schemas:
                found.add(f"{graph.name}: {step_id} names unknown schema {schema}")
            elif schema and prompt and schema not in text:
                found.add(f"{prompt} is gated on {schema} but never names it")
            for key, template in (
                ("gc.research.schema", "{}"), ("gc.research.lane", "lane: {}"),
                ("gc.research.review_stage", "stage: {}"), ("gc.docs_sweep.schema", "{}"),
                ("gc.docs_sweep.review_stage", "stage: {}"),
            ):
                value = metadata.get(key)
                if value and prompt and not has_word(text, template.format(value)):
                    found.add(f"{prompt} is gated on {key}={value} but never says `{template.format(value)}`")
    return sorted(found)


def missing_step_parameters(contract, units, graphs):
    found = set()
    required = contract.data["check_contracts"]
    for graph in graphs:
        for step_id, step in graph.steps.items():
            metadata = step.get("metadata") or {}
            for unit in graph.acting[step_id]:
                for key in required.get(unit, []):
                    if not metadata.get(key):
                        found.add(f"{graph.name}: {step_id} runs {unit} without step metadata {key}")
            for rule in contract.data["conditional_parameters"]:
                if graph.guard_holds(rule["when"], step_id):
                    for key in rule["require"]:
                        if not metadata.get(key):
                            found.add(f"{graph.name}: {step_id} has {rule['when']} but no {key}")
    return sorted(found)


# --- prose invariants --------------------------------------------------------


def served_prompts() -> set[str]:
    return {
        helpers.prompt_unit(step.get("description", ""))
        for _, _, graph in helpers.compiled_matrix()
        for step in graph["steps"] if step.get("type") != "spec"
    } - {None}


def matching(units, patterns):
    """(unit, text) for files matching pack-relative globs, live prompts only."""
    live = served_prompts()
    chosen = set()
    for path in helpers.pack_files():
        rel = path.relative_to(PACK_DIR).as_posix()
        if any(fnmatch.fnmatch(rel, p.replace("**/", "*")) for p in patterns):
            unit = helpers.unit_name(path)
            if not rel.startswith("assets/workflows/") or unit in live:
                chosen.add(unit)
    return [(unit, units[unit]) for unit in sorted(chosen) if unit in units]


def headless_without_autonomous(text):
    return has_word(text, "headless") and not has_word(text, "autonomous")


def finish_work_without_outcome(text):
    for line in joined(text).split("\n"):
        if re.search(r"finish-work\\?\"?[ \t]+(?:--|\\?[\"'<$])", line) and "--outcome" not in line:
            yield line.strip()


def bd_close_without_reason(text):
    for line in joined(text).split("\n"):
        if re.search(r"\bbd close\s+\\?[\"'<$]", line) and "--reason" not in line:
            yield line.strip()


def block_work_without_exit(text):
    """In a shell block, block-work exits 0, so execution must stop explicitly."""
    for block in re.findall(r"(?ms)^\s*```(?:bash|sh)\n(.*?)^\s*```", text):
        lines = [ln.strip() for ln in joined(block).split("\n") if ln.strip()]
        for index, line in enumerate(lines):
            if re.search(r"block-work\"", line) and not any("exit 0" in ln for ln in lines[index:index + 2]):
                yield line


def prose_violations(contract, units):
    rules = contract.data["prose_invariants"]
    for unit, text in matching(units, rules["require_autonomous_with_headless"]):
        if headless_without_autonomous(text):
            yield f"{unit}: forbids questions in `headless` mode but says nothing about `autonomous`"
    for unit, text in matching(units, rules["forbid_git_commit_instructions"]):
        mutation = GIT_MUTATION.search(joined(text))
        if mutation:
            yield f"{unit}: read-only stage instructs `{mutation.group()}`"
    for rule, finder, message in (
        ("require_outcome_flag_on_finish_work", finish_work_without_outcome, "finish-work without --outcome"),
        ("require_reason_on_bd_close", bd_close_without_reason, "bd close without --reason"),
        ("require_exit_after_block_work", block_work_without_exit, "block-work without a following exit"),
    ):
        for unit, text in matching(units, rules[rule]):
            for line in finder(text):
                yield f"{unit}: {message}: {line[:140]}"


class MetadataContracts(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.contract = Contract.load()
        cls.units = helpers.pack_units()
        cls.graphs = entry_graphs(cls.units)

    def report(self, findings) -> None:
        for finding in findings:
            with self.subTest(finding=finding):
                self.fail(finding)

    def test_every_referenced_key_is_registered(self):
        self.report(unknown_keys(self.contract, self.units))

    def test_launch_variable_keys_are_declared_formula_vars(self):
        self.report(undeclared_variables(self.contract, self.units))

    def test_registry_has_no_stale_entries(self):
        self.report(stale_entries(self.contract, self.units))

    def test_declared_references_match_the_files(self):
        self.report(reference_drift(self.contract, self.units))

    def test_bare_metadata_keys_are_registered(self):
        self.report(bare_key_drift(self.contract, self.units))

    def test_metadata_writes_are_declared(self):
        self.report(undeclared_writes(self.contract, self.units))

    def test_script_reads_of_bare_metadata_are_registered(self):
        self.report(unregistered_bare_reads(self.contract, self.units))

    def test_declared_producers_still_write(self):
        self.report(silent_producers(self.contract, self.units))

    def test_gates_and_prompts_agree_on_artifacts(self):
        self.report(artifact_declarations(self.contract, self.units, self.graphs))

    def test_order_check_sees_every_gate_script(self):
        """Guards against the ordering test passing because it attributes nothing."""
        attributed = set().union(*(units for g in self.graphs for units in g.acting.values()))
        shipped = {f"gc-scripts/checks/{p.name}" for p in (helpers.OVERLAY_SCRIPTS / "checks").glob("*.sh")}
        shipped.discard("gc-scripts/checks/lib-check-helpers.sh")
        expected = shipped | {
            "gc-scripts/finish-work", "gc-scripts/workflow-meta", "gc-scripts/block-work",
            "gc-scripts/resolve-base",
        }
        self.assertEqual(sorted(expected - attributed), [])

    def test_every_read_key_has_a_writer(self):
        self.report(orphan_reads(self.contract, self.units))

    def test_every_written_key_has_a_reader(self):
        self.report(dead_writes(self.contract, self.units))

    def test_builtin_claims_are_real(self):
        self.report(builtin_claims(self.contract, self.units))

    def test_literal_values_are_inside_their_enum(self):
        self.report(enum_literals(self.contract, self.units))

    def test_consumers_handle_every_enum_value(self):
        self.report(enum_coverage(self.contract, self.units))

    def test_contract_enums_match_formula_vars(self):
        self.report(formula_enum_drift(self.contract, self.units))

    def test_stateful_step_contracts(self):
        self.report(step_contract_violations(self.contract, self.units))

    def test_reads_follow_writes_in_every_graph(self):
        self.report(order_violations(self.contract, self.units, self.graphs))

    def test_inherited_keys_are_written_by_some_workflow(self):
        self.report(cross_workflow_gaps(self.contract, self.units, self.graphs))

    def test_checked_artifacts_are_recorded_by_the_producer(self):
        self.report(artifact_path_violations(self.contract, self.units, self.graphs))

    def test_checked_steps_carry_their_parameters(self):
        self.report(missing_step_parameters(self.contract, self.units, self.graphs))

    def test_prose_invariants(self):
        self.report(prose_violations(self.contract, self.units))

    def test_check_paths_reference_existing_scripts(self):
        for fname, data in sorted(formulas().items()):
            for step in walk_steps(data):
                check = step.get("check") or {}
                inner = check.get("check") if isinstance(check, dict) else None
                if isinstance(inner, dict) and inner.get("path"):
                    rel = inner["path"]
                    with self.subTest(formula=fname, step=step.get("id"), path=rel):
                        self.assertTrue(rel.startswith(".gc-scripts/checks/"), rel)
                        script = PACK_DIR / "overlay" / rel
                        self.assertTrue(script.is_file(), f"missing check script: {script}")

    def test_check_scripts_read_only_declared_or_engine_keys(self):
        """Dynamically scan every checks/*.sh for gc.*/ce.* reads and verify a writer or contract."""
        engine_builtins = {
            "gc.root_bead_id", "gc.step_ref", "gc.step_id", "gc.kind", "gc.attempt",
            "gc.outcome", "gc.failure_class", "gc.scope_ref", "gc.scope_role",
            "gc.input_convoy_id", "gc.drain_member_id", "gc.synthetic_kind",
            "gc.work_dir", "gc.check_path", "gc.run_target", "gc.source_anchor_id",
            "gc.convoy_id", "gc.output_convoy_id", "gc.artifact_root", "gc.ralph_step_id",
            "gc.build.integration_work_dir",  # legacy fallback alias
        }
        read_pat = re.compile(
            r'(?:metadata_value\s+"[^"]+"\s+"([^"$]+)"'
            r'|\.metadata\[\\?"([^"$\\]+)\\?"\]'
            r'|\.metadata\.\\?"?([A-Za-z_][\w.]*))'
        )
        reads: dict[str, set[str]] = {}
        for sh in sorted((helpers.OVERLAY_SCRIPTS / "checks").glob("*.sh")):
            text = sh.read_text(encoding="utf-8")
            for match in read_pat.finditer(text):
                key = (match.group(1) or match.group(2) or match.group(3)).rstrip(".")
                if not key.startswith(("gc.", "ce.")):
                    continue
                if key in engine_builtins or key.startswith("gc.var.") or "${" in key:
                    continue
                reads.setdefault(key, set()).add(sh.name)

        orphans = []
        for key, readers in sorted(reads.items()):
            entry = self.contract.keys.get(key)
            if entry is None:
                orphans.append(f"{key} (read by {sorted(readers)}): not registered in contracts.toml")
                continue
            if entry.get("builtin") or entry.get("optional_input"):
                continue
            if not self.contract.units(key, "producers"):
                orphans.append(f"{key} (read by {sorted(readers)}): zero declared producers")
        self.assertEqual(orphans, [], "\n".join(orphans))

    def test_all_shipped_formulas_satisfy_v151_rules(self):
        """Dynamically validate every formulas/*.toml on disk without a hardcoded allowlist."""
        shipped_agents = {p.name for p in (PACK_DIR / "agents").iterdir() if p.is_dir()}
        for fname, data in sorted(formulas().items()):
            for step in walk_steps(data):
                sid = step.get("id", "<unknown>")
                cond = step.get("condition")
                if isinstance(cond, str):
                    with self.subTest(formula=fname, step=sid, check="condition"):
                        self.assertNotIn("&&", cond, f"{fname}:{sid}: gc v1.5.1 does not evaluate '&&' in condition")
                meta = step.get("metadata") or {}
                raw_target = meta.get("gc.run_target")
                if isinstance(raw_target, str):
                    cleaned = (
                        raw_target.replace("{{binding_prefix}}", "")
                        .replace("{binding_prefix}", "")
                    )
                    if "{" not in cleaned and "}" not in cleaned:
                        with self.subTest(formula=fname, step=sid, check="run_target"):
                            self.assertIn(cleaned, shipped_agents, f"{fname}:{sid}: unknown agent {raw_target!r}")
                check = step.get("check") or {}
                inner = check.get("check") if isinstance(check, dict) else None
                if isinstance(inner, dict) and inner.get("path"):
                    script = PACK_DIR / "overlay" / inner["path"]
                    with self.subTest(formula=fname, step=sid, check="check_path"):
                        self.assertTrue(script.is_file(), f"{fname}:{sid}: missing {script}")
                        self.assertTrue(script.stat().st_mode & 0o111, f"{fname}:{sid}: not executable {script}")

    def test_prompts_with_placeholders_fit_4096_bytes(self):
        for md in sorted((PACK_DIR / "assets" / "workflows").rglob("*.md")):
            text = md.read_text(encoding="utf-8")
            if "{{" in text:
                with self.subTest(prompt=str(md.relative_to(PACK_DIR))):
                    self.assertLessEqual(len(text.encode("utf-8")), 4096, f"{md} exceeds 4096B with '{{{{'")

    def test_agents_are_provider_and_model_agnostic(self):
        forbidden = {"provider", "model", "max_active_sessions", "install_agent_hooks", "sleep_after_idle"}
        for path in sorted((PACK_DIR / "agents").glob("*/agent.toml")):
            data = tomllib.loads(path.read_text())
            bad = sorted(forbidden & set(data))
            with self.subTest(agent=path.parent.name):
                self.assertEqual(bad, [], f"{path.relative_to(PACK_DIR)} hardcodes {bad}")

    def test_skill_markdown_links_resolve(self):
        link_re = re.compile(r"\[[^\]]+\]\(([^)#\s]+)(?:#[^)]*)?\)")
        roots = [*sorted((PACK_DIR / "skills").glob("ce-*")), PACK_DIR / "skills" / "repo-docs"]
        broken = []
        for root in roots:
            for md in sorted(root.rglob("*.md")):
                text = md.read_text(encoding="utf-8")
                text = re.sub(r"```.*?```", "", text, flags=re.S)
                text = re.sub(r"`[^`\n]+`", "", text)
                for match in link_re.finditer(text):
                    target = match.group(1)
                    if target.startswith(("http://", "https://", "mailto:", "/", "<", "{")):
                        continue
                    if md.relative_to(PACK_DIR).as_posix() == "skills/repo-docs/SKILL.md" and target == "module/README.md":
                        continue
                    if not (md.parent / target).resolve().exists():
                        broken.append(f"{md.relative_to(PACK_DIR)}: {target}")
        self.assertEqual(broken, [], "\n".join(broken))


class CheckersCatchRegressions(unittest.TestCase):
    """Reintroduce past audit findings into a copy of the pack; each must be seen."""

    @classmethod
    def setUpClass(cls):
        cls.contract = Contract.load()
        cls.units = helpers.pack_units()

    def assert_new_finding(self, checker, unit, old, new, expected):
        self.assertIn(old, self.units[unit], f"fixture text moved in {unit}")
        broken = {**self.units, unit: self.units[unit].replace(old, new)}
        added = set(checker(self.contract, broken)) - set(checker(self.contract, self.units))
        self.assertTrue(any(expected in finding for finding in added), f"not detected: {sorted(added)}")

    def test_misspelled_key(self):
        self.assert_new_finding(
            unknown_keys, "commands/workflow-status", "gc.build.approval_requested_sha",
            "gc.build.approval_request_sha", "gc.build.approval_request_sha",
        )

    def test_status_command_forgets_parked_approvals(self):
        self.assert_new_finding(
            reference_drift, "commands/workflow-status", "gc.build.approval_requested_sha",
            "gc.build.approval", "commands/workflow-status is declared",
        )

    def test_resolution_starts_committing(self):
        unit = "compound-resolution/review-resolution"
        for checker, expected in ((step_contract_violations, "must not change history"),
                                  (prose_violations, "read-only stage")):
            self.assert_new_finding(
                checker, unit, "Do not invoke provider-native subagents.",
                'Then run `git commit -am "fix"`.', expected,
            )

    def test_plan_drops_autonomous_mode(self):
        self.assert_new_finding(
            prose_violations, "compound-build/plan", "autonomous", "batch",
            "compound-build/plan: forbids questions",
        )

    def test_finish_work_hint_without_outcome(self):
        self.assert_new_finding(
            prose_violations, "compound-build/prepare",
            'finish-work" --outcome pass', 'finish-work"',
            "without --outcome",
        )

    def test_misspelled_bare_read(self):
        self.assert_new_finding(
            unregistered_bare_reads, "gc-scripts/checks/docs-sweep-check.sh", '"owned_files"',
            '"owned_file"', "unregistered metadata key owned_file",
        )

    def test_read_moved_ahead_of_its_write(self):
        key = "gc.build.integration_sha"
        data = {**self.contract.data, "keys": {
            **self.contract.keys, key: {**self.contract.keys[key], "producers": ["compound-build/publish"]},
        }}
        found = order_violations(Contract(data), self.units, entry_graphs(self.units))
        self.assertTrue(any(f"reads {key} before any upstream write" in f for f in found), found)

    def test_out_of_domain_value(self):
        self.assert_new_finding(
            enum_literals, "compound-code-review/expansion-target", "code_review.verdict=done",
            "code_review.verdict=succeeded", "succeeded is outside",
        )


class AuditRegressions(unittest.TestCase):
    """Wording that fixed an earlier finding and must not quietly disappear."""

    REQUIRED: dict[str, str] = {  # noqa: RUF012
        "compound-resolution/review-resolution": "strictly read-only",
        "compound-build/publish": "gc.build.code_review_sha == INT_SHA",
        "compound-work-item/implement-item": "Leave the source anchor open",
        "research/finalize": "publish-research.sh",
        "gc-scripts/publish-research.sh": "block_and_exit()",
    }

    def test_fix_wording_is_still_present(self):
        units = helpers.pack_units()
        for unit, wording in self.REQUIRED.items():
            with self.subTest(unit=unit):
                self.assertTrue(wording in units[unit], f"{unit} lost: {wording}")

    def test_standalone_code_review_has_an_artifact_root(self):
        default = tomllib.loads((PACK_DIR / "formulas" / "compound-code-review.toml").read_text())
        self.assertTrue(default["vars"]["artifact_root"]["default"])


if __name__ == "__main__":
    unittest.main()
