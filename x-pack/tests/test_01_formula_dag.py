"""Layer 1: compile the whole launch matrix with the real gc and walk every graph."""

from __future__ import annotations

import graphlib
import json
import os
import re
import tomllib
import unittest
from pathlib import Path

import helpers
from helpers import PACK_DIR

AGENTS = {p.name for p in (PACK_DIR / "agents").iterdir() if p.is_dir()}
# gc fills these when it launches the workflow, not when it compiles a preview.
RUNTIME_VARS = {"convoy_id"}
ANCHORS = ('${GC_RIG_ROOT:-${GC_DIR:-.}}/', '${GC_RIG_ROOT:-${GC_DIR:-.}}"/')
# A backticked directory or check file with nothing after it names it; it runs nothing.
BARE_REFERENCE = re.compile(r"`\.gc-scripts/(?:checks/[\w.-]+\.(?:sh|py))?`")
# `x` is the live city's binding; inside the pack it must come from binding_prefix.
HARDCODED_BINDING = re.compile(
    r"(?<![\w.-])(?:gc x |x\.(?:" + "|".join(sorted(map(re.escape, AGENTS))) + r")(?![\w-]))"
)


def formula_var_names() -> set[str]:
    names = {"target", "binding_prefix"}
    for path in (PACK_DIR / "formulas").glob("*.toml"):
        names.update(tomllib.loads(path.read_text()).get("vars", {}))
    return names


def unanchored_scripts(text: str) -> list[str]:
    bad = []
    references = [m.span() for m in BARE_REFERENCE.finditer(text)]
    for match in re.finditer(r"\.gc-scripts/", text):
        start = match.start()
        if text[:start].endswith(ANCHORS) or any(a <= start < b for a, b in references):
            continue
        bad.append(text[max(0, start - 30):start + 40].replace("\n", " "))
    return bad


def steps_of(graph):
    """Every step but the `spec` beads, which hold a serialized step definition."""
    return [s for s in graph["steps"] if s.get("type") != "spec"]


class FormulaGraphs(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.matrix = helpers.compiled_matrix()

    def problems(self, check) -> None:
        """Run `check` over every graph and report each distinct problem once."""
        found: dict[str, str] = {}
        for name, variables, graph in self.matrix:
            for problem in check(name, variables, graph):
                found.setdefault(problem, f"{name} {variables}")
        for problem, example in sorted(found.items()):
            with self.subTest(problem=problem):
                self.fail(f"{problem}\n  first seen in: {example}")

    def test_every_formula_is_in_the_matrix(self):
        shipped = {p.stem for p in (PACK_DIR / "formulas").glob("*.toml")}
        self.assertEqual(shipped, {name for name, _, _ in self.matrix})

    def test_graphs_compile(self):
        self.problems(lambda name, variables, graph: (
            [] if graph.get("ok") is True and len(graph.get("steps") or []) > 1
            else [f"{name}: ok={graph.get('ok')} steps={len(graph.get('steps') or [])}"]
        ))

    def test_dependencies_are_acyclic_complete_and_rooted(self):
        def check(name, variables, graph):
            ids = [s["id"] for s in graph["steps"]]
            if len(ids) != len(set(ids)):
                yield f"{name}: duplicate step ids"
            needs: dict[str, set] = {i: set() for i in ids}
            for dep in graph["deps"]:
                for end in (dep["step_id"], dep["depends_on_id"]):
                    if end not in needs:
                        yield f"{name}: dependency names missing step {end}"
                needs.setdefault(dep["step_id"], set()).add(dep["depends_on_id"])
            try:
                list(graphlib.TopologicalSorter(needs).static_order())
            except graphlib.CycleError as error:
                yield f"{name}: dependency cycle {error.args[1]}"
            roots = [s["id"] for s in graph["steps"] if s.get("is_root")]
            if len(roots) != 1:
                yield f"{name}: expected one root, found {roots}"
                return
            seen, queue = set(), list(roots)
            while queue:
                current = queue.pop()
                if current not in seen:
                    seen.add(current)
                    queue.extend(needs.get(current, ()))
            # Post-settlement teardown steps (gc.scope_role="teardown") depend on
            # finalize/publish outside workflow-finalize's direct tracking edge.
            teardown_ids = [
                s["id"] for s in steps_of(graph)
                if (s.get("metadata") or {}).get("gc.scope_role") == "teardown"
            ]
            teardown_seen, tqueue = set(), list(teardown_ids)
            while tqueue:
                current = tqueue.pop()
                if current not in teardown_seen:
                    teardown_seen.add(current)
                    tqueue.extend(needs.get(current, ()))
            for step in steps_of(graph):
                if step["id"] not in seen and step["id"] not in teardown_seen:
                    yield f"{name}: step {step['id']} is unreachable from the root"

        self.problems(check)

    def test_every_run_target_is_a_shipped_agent_under_the_binding(self):
        def check(name, variables, graph):
            values = helpers.graph_vars(graph)
            for step in graph["steps"]:
                metadata = step.get("metadata") or {}
                raw = metadata.get("gc.run_target")
                if raw is None:
                    executable = not step.get("is_root") and step.get("type") != "spec"
                    if executable and not metadata.get("gc.kind"):
                        yield f"{step['id']}: executable step has no gc.run_target"
                    continue
                target = helpers.render(raw, values)
                if not target.startswith("demo.") or target.removeprefix("demo.") not in AGENTS:
                    yield f"{step['id']}: gc.run_target {raw!r} resolves to {target!r}"

        self.problems(check)

    def test_run_targets_exist_in_the_compiled_agent_inventory(self):
        proc = helpers.shared_city().gc("agent", "list", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        qualified = {a["qualified_name"] for a in json.loads(proc.stdout)["agents"]}
        for agent in sorted(AGENTS):
            with self.subTest(agent=agent):
                self.assertTrue(
                    {f"demo.{agent}", f"demo-rig/demo.{agent}"} & qualified,
                    f"{agent} is not mounted under the demo binding",
                )

    def test_check_paths_are_executable_overlay_scripts(self):
        def check(name, variables, graph):
            for step in graph["steps"]:
                path = (step.get("metadata") or {}).get("gc.check_path")
                if path is None:
                    continue
                script = PACK_DIR / "overlay" / path
                if not path.startswith(".gc-scripts/checks/") or not script.is_file():
                    yield f"{step['id']}: check path {path!r} is not a shipped check script"
                elif not os.access(script, os.X_OK):
                    yield f"{step['id']}: check script {path} is not executable"

        self.problems(check)

    def test_every_step_prompt_resolves_to_a_shipped_file(self):
        def check(name, variables, graph):
            for step in steps_of(graph):
                metadata = step.get("metadata") or {}
                if step.get("is_root") or metadata.get("gc.kind") in ("scope-check", "workflow-finalize", "ralph", "retry", "scope"):
                    continue
                if helpers.prompt_unit(step.get("description", "")) is None:
                    yield f"{step['id']}: description matches no file under assets/workflows/"

        self.problems(check)

    def test_no_unrendered_placeholders(self):
        names = formula_var_names()
        double = re.compile(r"\{\{(\w+)\}\}")
        declared_double = re.compile(r"\{\{(" + "|".join(sorted(names)) + r")\}\}")

        def check(name, variables, graph):
            values = helpers.graph_vars(graph)
            for step in steps_of(graph):
                description = step.get("description", "")
                unit = helpers.prompt_unit(description) or step["id"]
                external = helpers.PROMPT_FILE_RE.search(description)
                if external:
                    body = Path(external[1]).read_text()
                    for var in sorted(set(double.findall(body)) - RUNTIME_VARS):
                        if var in names and not re.search(rf"(?m)^{var}=", description):
                            yield f"{unit}: {{{{{var}}}}} has no value in the Formula Variables block"
                else:
                    for var in sorted(set(declared_double.findall(description)) - RUNTIME_VARS):
                        yield f"{unit}: rendered description still contains {{{{{var}}}}}"
                for key, value in (step.get("metadata") or {}).items():
                    rendered = helpers.render(str(value), values)
                    if declared_double.search(rendered):
                        yield f"{step['id']}: metadata {key}={value!r} does not render"

        self.problems(check)

    def test_scripts_are_invoked_through_an_anchored_path(self):
        def check(name, variables, graph):
            for step in steps_of(graph):
                description = step.get("description", "")
                unit = helpers.prompt_unit(description) or step["id"]
                external = helpers.PROMPT_FILE_RE.search(description)
                body = Path(external[1]).read_text() if external else description
                for snippet in unanchored_scripts(body):
                    yield f"{unit}: unanchored .gc-scripts/ path: ...{snippet}..."

        self.problems(check)

    def test_anchor_rule_catches_a_relative_invocation(self):
        self.assertTrue(unanchored_scripts('run `.gc-scripts/finish-work --outcome pass "x"`'))
        self.assertTrue(unanchored_scripts("```bash\n.gc-scripts/current-bead --id\n```"))
        self.assertFalse(unanchored_scripts('"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/current-bead"'))
        self.assertFalse(unanchored_scripts("gated by `.gc-scripts/checks/research-check.sh`"))
        self.assertFalse(unanchored_scripts("materialized into `.gc-scripts/` at your rig root"))

    def test_no_step_hardcodes_a_binding(self):
        def check(name, variables, graph):
            for step in steps_of(graph):
                description = step.get("description", "")
                external = helpers.PROMPT_FILE_RE.search(description)
                body = Path(external[1]).read_text() if external else description
                if HARDCODED_BINDING.search(body):
                    yield f"{helpers.prompt_unit(description) or step['id']}: hardcodes the `x` binding"

        self.problems(check)

    def test_source_anchors_close_only_after_validated_work(self):
        closers = re.compile(r'bd close "?<source-anchor-id>"?')

        def check(name, variables, graph):
            needs: dict[str, set] = {}
            for dep in graph["deps"]:
                needs.setdefault(dep["step_id"], set()).add(dep["depends_on_id"])
            for step in steps_of(graph):
                unit = helpers.prompt_unit(step.get("description", ""))
                if not unit or not closers.search(helpers.pack_units()[unit]):
                    continue
                if unit.endswith("close-edit-anchor") or unit.endswith("close-source-anchor"):
                    seen, queue = set(), [step["id"]]
                    while queue:
                        for parent in needs.get(queue.pop(), ()):
                            if parent not in seen:
                                seen.add(parent)
                                queue.append(parent)
                    gated = [s for s in graph["steps"] if s["id"] in seen
                             and (s.get("metadata") or {}).get("gc.check_path")]
                    if not gated:
                        yield f"{name}: {unit} can close the anchor without a passed check"
                else:
                    yield f"{name}: {unit} closes a source anchor outside a close-anchor step"

        self.problems(check)

    def test_no_review_gate_steps_in_code_review(self):
        formula = tomllib.loads((PACK_DIR / "formulas" / "compound-code-review.toml").read_text())
        all_ids = [s["id"] for s in formula.get("steps", []) + formula.get("template", [])]
        for s in list(formula.get("steps", [])) + list(formula.get("template", [])):
            all_ids.extend(c["id"] for c in s.get("children", []))
        gates = [i for i in all_ids if i.endswith("-review-gate")]
        self.assertEqual(gates, [], f"compound-code-review must not contain *-review-gate steps: {gates}")

    def test_no_executable_pwd_in_formulas_and_workflows(self):
        pwd_re = re.compile(r"\$\(pwd(?:\s+-P)?\)")
        offenders = []
        for folder in (PACK_DIR / "formulas", PACK_DIR / "assets" / "workflows"):
            for path in sorted(folder.rglob("*")):
                if not path.is_file():
                    continue
                for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    stripped = line.strip()
                    if stripped.startswith("#") or "never" in line.lower():
                        continue
                    if pwd_re.search(line):
                        offenders.append(f"{path.relative_to(PACK_DIR)}:{lineno}: {stripped}")
        self.assertEqual(offenders, [], "\n".join(offenders))

    def test_no_open_pr_or_human_gate_vars(self):
        for path in sorted((PACK_DIR / "formulas").glob("*.toml")):
            data = tomllib.loads(path.read_text())
            vars_map = data.get("vars", {})
            self.assertNotIn("open_pr", vars_map, path.name)
            for vname in ("interaction_mode", "review_mode"):
                if vname in vars_map:
                    enum = vars_map[vname].get("enum", [])
                    self.assertNotIn("interactive", enum, f"{path.name}: {vname} must not allow 'interactive'")

    def test_teardown_steps_have_scope_role(self):
        for name in ("compound-build", "docs-sweep", "research"):
            data = tomllib.loads((PACK_DIR / "formulas" / f"{name}.toml").read_text())
            teardowns = [
                s for s in data.get("steps", [])
                if s.get("id") == "teardown" or (s.get("metadata") or {}).get("gc.scope_role") == "teardown"
            ]
            self.assertTrue(teardowns, f"{name}.toml missing teardown step")
            for step in teardowns:
                meta = step.get("metadata") or {}
                self.assertEqual(meta.get("gc.scope_role"), "teardown", f"{name}.toml:{step['id']}")
                self.assertEqual(meta.get("gc.kind"), "cleanup", f"{name}.toml:{step['id']}")

    def test_deleted_orders_absent(self):
        for name in ("hygiene-audit.toml", "notify-mayor-on-human-mail.toml", "cleanup-stale-source-beads.toml"):
            self.assertFalse((PACK_DIR / "orders" / name).exists(), f"deleted order still present: {name}")

    def test_docs_sweep_bounded_review_loop_retries(self):
        data = tomllib.loads((PACK_DIR / "formulas" / "docs-sweep.toml").read_text())
        loops = [s for s in data.get("steps", []) if s.get("id") == "review-loop"]
        self.assertEqual(len(loops), 1, "docs-sweep.toml must have review-loop step")
        check = loops[0].get("check") or {}
        max_attempts = check.get("max_attempts")
        self.assertIsInstance(max_attempts, int, f"docs-sweep review-loop missing check.max_attempts: {loops[0]}")
        self.assertGreaterEqual(max_attempts, 1)
        self.assertLessEqual(max_attempts, 3)

    def test_compound_bugfix_is_valid_formula(self):
        path = PACK_DIR / "formulas" / "compound-bugfix.toml"
        self.assertTrue(path.is_file(), "compound-bugfix.toml must exist")
        data = tomllib.loads(path.read_text())
        ids = {s["id"] for s in data.get("steps", [])}
        for required in ("reproduce", "fix", "review-and-receipt"):
            self.assertIn(required, ids)

    def test_compound_build_tier_tiny_dag_and_final_attempt_guard(self):
        data = tomllib.loads((PACK_DIR / "formulas" / "compound-build.toml").read_text())
        by_id = {s["id"]: s for s in data.get("steps", [])}
        self.assertIn("implement-tiny", by_id)
        self.assertEqual(by_id["implement-tiny"].get("condition"), "{{tier}} == tiny")
        self.assertIn("implement-tiny", by_id["summarize-implementation"].get("needs", []))
        prep_meta = by_id["prepare"].get("metadata") or {}
        self.assertEqual(prep_meta.get("gc.transition.action"), "skip-on-verdict")
        self.assertEqual(prep_meta.get("gc.transition.verdict_key"), "gc.var.tier")
        self.assertEqual(prep_meta.get("gc.transition.skip_values"), "tiny")
        apply_md = (
            PACK_DIR / "assets" / "workflows" / "compound-code-review" / "{target}.apply-review-findings.md"
        ).read_text(encoding="utf-8")
        self.assertIn("gc.failure_class=hard", apply_md)


class PrimedPrompts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        city = helpers.shared_city()
        listing = json.loads(city.gc("agent", "list", "--json").stdout)["agents"]
        cls.roles = sorted(
            a["qualified_name"] for a in listing if a["qualified_name"].rpartition("/")[2].startswith("demo.")
        )
        cls.primed = {role: city.gc("prime", "--strict", role) for role in cls.roles}

    def test_every_shipped_agent_is_primed(self):
        self.assertEqual({r.rpartition(".")[2] for r in self.roles}, AGENTS)

    def test_gc_prime_strict_renders_every_agent(self):
        for role, proc in self.primed.items():
            with self.subTest(role=role):
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertGreater(len(proc.stdout), 500)
                self.assertNotIn("{{", proc.stdout)

    def test_primed_prompts_use_anchored_scripts_and_no_fixed_binding(self):
        for role, proc in self.primed.items():
            with self.subTest(role=role):
                self.assertEqual(unanchored_scripts(proc.stdout), [])
                self.assertIsNone(HARDCODED_BINDING.search(proc.stdout))

    def test_strict_prime_rejects_an_unknown_agent(self):
        proc = helpers.shared_city().gc("prime", "--strict", "demo-rig/demo.no-such-agent")
        self.assertNotEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
