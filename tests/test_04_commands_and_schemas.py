"""Layer 4: every pack command, its flags, and its --json output against its schema."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tomllib
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

import helpers
from helpers import PACK_DIR, MockGCEnv, TempGitRepo, bead

COMMANDS_DIR = PACK_DIR / "commands"
COMMANDS = (
    "approve-review", "dolt-status", "herdr-recover", "rig-audit", "validate",
    "workflow-cleanup", "workflow-status",
)
LONG_AGO = "2020-01-01T00:00:00Z"


def schema(command: str) -> dict:
    return json.loads((COMMANDS_DIR / command / "schemas" / "result.schema.json").read_text())


def undeclared(value, node: dict, root: dict, where: str = "$"):
    """Fields a command emits that its schema never mentions."""
    if "$ref" in node:
        node = root["$defs"][node["$ref"].rsplit("/", 1)[-1]]
    for option in node.get("anyOf", []):
        if option.get("type") != "null":
            node = option
    if isinstance(value, dict):
        properties, extra = node.get("properties", {}), node.get("additionalProperties")
        for key, child in value.items():
            if key in properties:
                yield from undeclared(child, properties[key], root, f"{where}.{key}")
            elif isinstance(extra, dict):
                yield from undeclared(child, extra, root, f"{where}.{key}")
            elif properties:
                yield f"{where}.{key}"
    elif isinstance(value, list):
        for child in value:
            yield from undeclared(child, node.get("items", {}), root, f"{where}[]")


class CommandCase(unittest.TestCase):
    def setUp(self):
        self.mock = MockGCEnv()
        self.addCleanup(self.mock.cleanup)
        self.city = self.mock.city
        self.rig = self.mock.root / "rig"
        self.make_city()

    def tearDown(self):
        self.assertEqual(self.mock.unfired_failures(), [], "a failure was injected that nothing hit")

    def write(self, path: Path, text: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def make_city(self) -> None:
        self.write(self.city / "city.toml", (
            '[dolt]\nhost = "127.0.0.1"\nport = 1\n\n'  # unreachable on purpose
            '[[rigs]]\nname = "demo-rig"\nprefix = "dr"\ndefault_branch = "main"\n'
        ))
        self.write(self.city / ".gc" / "site.toml", (
            f'workspace_name = "scratch"\n\n[[rig]]\nname = "demo-rig"\npath = "{self.rig}"\n'
        ))
        routes = "".join(
            json.dumps({"prefix": prefix, "path": str(path)}) + "\n"
            for prefix, path in (("sc", self.city), ("dr", self.rig))
        )
        for root, database, origin in (
            (self.city, "hq", "city_canonical"), (self.rig, "dr", "inherited_city"),
        ):
            self.write(root / ".beads" / "metadata.json", json.dumps({
                "dolt_mode": "server", "dolt_server_host": "127.0.0.1",
                "dolt_server_port": 1, "dolt_database": database,
            }))
            self.write(root / ".beads" / "config.yaml",
                       f"gc.endpoint_origin: {origin}\ngc.endpoint_status: verified\n")
            self.write(root / ".beads" / "routes.jsonl", routes)
        self.mock.set_tables({"hq": {}, "dr": {}})

    def command(self, name: str, *args, city_flag: str = "split", **env):
        flags = {"split": ["--city", self.city], "joined": [f"--city={self.city}"], "none": []}[city_flag]
        return self.mock.run([COMMANDS_DIR / name / "run.sh", *flags, *args], cwd=self.mock.root, **env)

    def report(self, name: str, *args, code: int = 0, drift: bool = True, **kwargs) -> dict:
        """Run with --json; the output must satisfy the command's schema."""
        proc = self.command(name, *args, "--json", **kwargs)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assert_matches_schema(name, data, drift=drift)
        if kwargs.get("city_flag") != "none":
            self.assert_calls_name_the_city()
        return data

    def assert_calls_name_the_city(self) -> None:
        """--city must reach every gc call; GC_CITY is not set in these runs."""
        for argv in self.mock.calls("gc"):
            flags = [a.partition("=") for a in argv]
            named = [argv[i + 1] for i, (flag, eq, _) in enumerate(flags) if flag == "--city" and not eq]
            named += [value for flag, eq, value in flags if flag == "--city" and eq]
            # validate checks the configuration in its own scratch copy.
            self.assertTrue(
                named and all(n == str(self.city) or n.startswith("/tmp/gc-validate.") for n in named),
                f"gc {' '.join(argv)} does not target --city {self.city}",
            )

    def assert_matches_schema(self, name: str, data, *, drift: bool = True) -> None:
        definition = schema(name)
        errors = [e.message for e in Draft202012Validator(definition).iter_errors(data)]
        self.assertEqual(errors, [], name)
        extra = sorted(set(undeclared(data, definition, definition)))
        if drift and extra:
            self.fail(f"{name} emits fields its result schema does not declare: {', '.join(extra)}")


class CommandLine(unittest.TestCase):
    def setUp(self):
        self.mock = MockGCEnv()
        self.addCleanup(self.mock.cleanup)

    def run_command(self, name: str, *args):
        return self.mock.run([COMMANDS_DIR / name / "run.sh", *args])

    def test_every_command_is_covered(self):
        shipped = {p.parent.name for p in COMMANDS_DIR.glob("*/run.sh")}
        self.assertEqual(shipped, set(COMMANDS))

    def test_help_prints_usage(self):
        for name in COMMANDS:
            for flag in ("--help", "-h"):
                with self.subTest(command=name, flag=flag):
                    proc = self.run_command(name, flag)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertIn("Usage:", proc.stdout)

    def test_city_flag_is_accepted_in_both_spellings(self):
        for name in COMMANDS:
            for flags in (("--city", str(self.mock.city)), (f"--city={self.mock.city}",)):
                with self.subTest(command=name, flags=len(flags)):
                    proc = self.run_command(name, *flags, "--help")
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertNotIn("unknown option", proc.stderr)

    def test_unknown_flags_exit_2(self):
        for name in COMMANDS:
            with self.subTest(command=name):
                proc = self.run_command(name, "--no-such-flag")
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertIn("unknown option", proc.stderr)

    def test_result_schemas_are_valid_draft_2020_12(self):
        for name in COMMANDS:
            with self.subTest(command=name):
                definition = schema(name)
                self.assertEqual(definition["$schema"], "https://json-schema.org/draft/2020-12/schema")
                Draft202012Validator.check_schema(definition)


class PackManifests(unittest.TestCase):
    def test_hook_paths_are_quoted_against_spaces(self):
        for path in sorted([*(PACK_DIR / "orders").glob("*.toml"), *(PACK_DIR / "agents").glob("*/agent.toml")]):
            data = tomllib.loads(path.read_text())
            commands = data.get("pre_start", []) + [data.get("order", {}).get("exec", "")]
            for command in filter(None, commands):
                with self.subTest(path=str(path.relative_to(PACK_DIR))):
                    self.assertRegex(command, r'^"[^"]+"$')
                    script = command.strip('"').replace("$PACK_DIR", str(PACK_DIR))
                    script = script.replace("{{.ConfigDir}}", str(PACK_DIR))
                    self.assertTrue(os.access(script, os.X_OK), script)

    def test_every_agent_uses_a_stock_provider(self):
        for path in sorted((PACK_DIR / "agents").glob("*/agent.toml")):
            with self.subTest(agent=path.parent.name):
                provider = tomllib.loads(path.read_text()).get("provider")
                self.assertIn(provider, ("claude", "codex", "antigravity"))


class ApproveReview(CommandCase):
    def park(self, *, report_text="findings\n", requested=None, status="blocked"):
        report = self.write(self.mock.root / "report.md", report_text)
        self.sha = hashlib.sha256(report.read_bytes()).hexdigest()
        self.mock.set_beads(
            bead("dr-gate", status=status, labels=["hold:external"], metadata={
                "gc.step_ref": "loop.approve-review-fixes", "gc.root_bead_id": "dr-root",
                "gc.build.approval_requested_sha": requested or self.sha,
                "gc.build.blocked_claim": "s:0:0",
            }),
            bead("dr-root", metadata={
                "gc.var.review_mode": "interactive", "gc.build.code_review_report_path": str(report),
            }),
        )
        return report

    def test_decision_requeues_the_parked_step(self):
        for decision, city_flag in (("approved", "split"), ("declined", "joined")):
            with self.subTest(decision=decision):
                self.park()
                data = self.report(
                    "approve-review", "demo-rig", "dr-gate", self.sha, decision, city_flag=city_flag
                )
                self.assertEqual(data, {"step": "dr-gate", "decision": decision, "requeued": True})
                gate = self.mock.bead("dr-gate")
                self.assertEqual(gate["status"], "open")
                self.assertNotIn("hold:external", gate["labels"])
                self.assertNotIn("gc.build.blocked_claim", gate["metadata"])
                self.assertEqual(gate["metadata"]["gc.build.approval_decision"], decision)
                self.assertEqual(gate["metadata"]["gc.build.approval_decision_sha"], self.sha)

    def test_json_flag_may_appear_anywhere(self):
        for position in (0, 2, 4):
            with self.subTest(position=position):
                self.park()
                args = ["demo-rig", "dr-gate", self.sha, "approved"]
                args.insert(position, "--json")
                proc = self.command("approve-review", *args)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(json.loads(proc.stdout)["requeued"], True)

    def test_commands_go_to_the_requested_city_and_rig(self):
        self.park()
        self.command("approve-review", "demo-rig", "dr-gate", self.sha, "approved")
        for argv in self.mock.calls("gc"):
            self.assertEqual(argv[:4], ["--city", str(self.city), "--rig", "demo-rig"])

    def test_report_changed_after_the_request_is_refused(self):
        report = self.park()
        report.write_text("different findings\n")
        proc = self.command("approve-review", "demo-rig", "dr-gate", self.sha, "approved")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("report changed", proc.stderr)
        self.assertEqual(self.mock.bead("dr-gate")["status"], "blocked")

    def test_stale_digest_or_unparked_step_is_refused(self):
        self.park(requested="0" * 64)
        proc = self.command("approve-review", "demo-rig", "dr-gate", self.sha, "approved")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("not parked", proc.stderr)
        self.park(status="open")
        proc = self.command("approve-review", "demo-rig", "dr-gate", self.sha, "approved")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("no longer waiting", proc.stderr)

    def test_bad_arguments_exit_2(self):
        self.park()
        for args in (("demo-rig", "dr-gate", "abc", "approved"), ("demo-rig", "dr-gate", self.sha, "maybe"), ()):
            with self.subTest(args=args):
                self.assertEqual(self.command("approve-review", *args).returncode, 2)


def row(bead_id: str, *, status="open", issue_type="task", assignee="", updated_at=LONG_AGO,
        title=None, closed_at=None, **metadata) -> dict:
    return {
        "id": bead_id, "title": title or f"bead {bead_id}", "status": status,
        "issue_type": issue_type, "assignee": assignee, "updated_at": updated_at,
        "closed_at": closed_at, "metadata": metadata,
    }


def workflow(bead_id: str, **kwargs) -> dict:
    return row(bead_id, **{**kwargs, "gc.kind": "workflow"})


class WorkflowStatus(CommandCase):
    def tables(self, **tables):
        self.mock.set_tables({"hq": {}, "dr": tables})

    def healthy(self):
        self.mock.set_state(sessions=[{"id": "live-1", "template": "t", "state": "active", "closed": False}])
        self.mock.set_beads(bead("dr-next", metadata={"gc.root_bead_id": "dr-root"}))
        return [
            workflow("dr-root", **{"gc.input_convoy_id": "dr-convoy"}),
            row("dr-run", status="in_progress", assignee="live-1", **{"gc.root_bead_id": "dr-root"}),
            row("dr-next", **{"gc.root_bead_id": "dr-root", "gc.run_target": "demo.ce-work"}),
        ]

    def test_healthy_workflow(self):
        self.tables(issues=self.healthy())
        for city_flag in ("split", "joined"):
            data = self.report("workflow-status", city_flag=city_flag)
            self.assertTrue(data["ok"], data["alerts"])
        [flow] = data["workflows"]
        self.assertEqual(flow["convoys"], ["dr-convoy"])
        self.assertEqual([s["id"] for s in flow["active_steps"]], ["dr-run"])
        self.assertEqual([s["id"] for s in flow["ready_steps"]], ["dr-next"])

    def park(self):
        steps = self.healthy()
        steps.append(row("dr-gate", status="blocked", **{
            "gc.root_bead_id": "dr-root", "gc.build.approval_requested_sha": "a" * 64,
        }))
        self.tables(issues=steps)

    def test_parked_approval_output_is_fully_declared_in_the_schema(self):
        self.park()
        self.report("workflow-status", code=1)

    def test_parked_interactive_approval_is_a_human_gate(self):
        self.park()
        data = self.report("workflow-status", code=1, drift=False)
        [gate] = data["human_gates"]
        self.assertEqual((gate["id"], gate["type"], gate["assignee"]), ("dr-gate", "interactive-approval", "human"))
        self.assertTrue(any("parked interactive approval dr-gate" in a for a in data["alerts"]))

    def test_step_without_a_live_session_is_stalled(self):
        steps = self.healthy()
        self.mock.set_state(sessions=[])
        self.tables(wisps=steps)
        data = self.report("workflow-status", code=1)
        self.assertTrue(data["workflows"][0]["stalled"])

    def test_unknown_root_and_rig_exit_2(self):
        self.tables()
        self.assertEqual(self.command("workflow-status", "dr-nope").returncode, 2)
        self.assertEqual(self.command("workflow-status", "--rig", "nope").returncode, 2)

    def test_incomplete_session_census_is_an_error(self):
        self.tables()
        self.mock.set_state(fail={"gc session list": 1})
        self.assertEqual(self.command("workflow-status").returncode, 2)


class WorkflowCleanup(CommandCase):
    def setUp(self):
        super().setUp()
        self.repo = TempGitRepo(self.rig)
        self.repo.commit({".gitignore": "worktrees/\n.beads/\n"}, "ignore runtime files")
        self.pool = "demo-rig/demo.ce-work"
        live = str(self.mock.root / "elsewhere")
        self.mock.set_state(
            status={
                "schema_version": "1", "ok": True, "city_path": str(self.city), "running": True,
                "controller": {"running": True}, "health": {"usable": True, "degraded": False},
                "summary": {"active_sessions": 1},
            },
            sessions=[{
                "id": "live-1", "template": self.pool, "state": "active", "closed": False,
                "worker_dir": live,
            }],
            agents=[{"qualified_name": self.pool}, {"qualified_name": "demo.mayor"}],
            skills=[{
                "name": "demo.gascity-authoring",
                "path": str(PACK_DIR / "skills" / "gascity-authoring" / "SKILL.md"),
            }],
        )

    def scenario(self):
        closed = {"status": "closed", "closed_at": LONG_AGO}
        issues = [
            workflow("dr-wf", **closed, **{"gc.input_convoy_id": "dr-convoy", "gc.outcome": "pass", "gc.formula": "compound-build"}),
            row("dr-convoy", issue_type="convoy", **{"gc.synthetic": "true", "gc.drain_member_id": "dr-src"}),
            row("dr-src"),
            row("dr-routed", **closed, **{"gc.routed_to": self.pool}),
            row("dr-foreign", **closed, **{"gc.routed_to": "demo-rig/other.ce-work"}),
            row("ab-123", **closed),
            row("ab-500", **closed),
        ]
        wisps = [
            row("dr-stuck", status="in_progress", assignee="gone", **{"gc.routed_to": self.pool}),
            row("dr-busy", status="in_progress", assignee="live-1", **{"gc.routed_to": self.pool}),
        ]
        self.mock.set_tables({"hq": {}, "dr": {"issues": issues, "wisps": wisps}})
        self.mock.set_beads(*(bead(r["id"], status=r.get("status", "open")) for r in issues + wisps))
        for name in ("ab-123", "ab-123.9", "ab-500"):
            self.repo.add_worktree(self.rig / "worktrees" / name)
        (self.rig / "worktrees" / "ab-500" / "unsaved.txt").write_text("work in progress")

    def targets(self, data) -> set[tuple[str, str]]:
        return {(a["kind"], a["id"]) for a in data["actions"]}

    EXPECTED = {
        ("close_synthetic_convoy", "dr-convoy"), ("close_source_bead", "dr-src"),
        ("clear_stale_routed_to", "dr-routed"), ("remove_closed_worktree", "ab-123"),
        ("close_stuck_wisp", "dr-stuck"),
    }

    def test_dry_run_plans_every_action_and_changes_nothing(self):
        self.scenario()
        data = self.report("workflow-cleanup", code=1)
        self.assertEqual(self.targets(data), self.EXPECTED, data["refusals"])
        self.assertFalse(any(a["applied"] for a in data["actions"]))
        self.assertEqual(self.mock.bd_calls("close") + self.mock.bd_calls("update"), [])
        self.assertTrue(any("ab-500" in r and "dirty" in r for r in data["refusals"]))

    def test_closed_parent_id_never_claims_a_child_worktree(self):
        self.scenario()
        data = self.report("workflow-cleanup", code=1)
        removed = [Path(a["path"]).name for a in data["actions"] if a["kind"] == "remove_closed_worktree"]
        self.assertEqual(removed, ["ab-123"])

    def test_apply_executes_exactly_the_planned_actions(self):
        self.scenario()
        data = self.report("workflow-cleanup", "--apply", code=1, city_flag="joined")  # dirty tree refused
        self.assertEqual(self.targets(data), self.EXPECTED, data["refusals"])
        self.assertTrue(all(a["applied"] for a in data["actions"]), data)
        self.assertEqual(sorted(c[0] for c in self.mock.bd_calls("close")), ["dr-convoy", "dr-src", "dr-stuck"])
        self.assertEqual([c[0] for c in self.mock.bd_calls("update")], ["dr-routed"])
        self.assertFalse((self.rig / "worktrees" / "ab-123").exists())
        self.assertTrue((self.rig / "worktrees" / "ab-123.9").exists())
        self.assertTrue((self.rig / "worktrees" / "ab-500").exists())

    def test_stopped_controller_disables_worktree_and_wisp_cleanup(self):
        self.scenario()
        self.mock.set_state(status={"schema_version": "1", "ok": True, "city_path": str(self.city),
                                    "controller": {"running": False}})
        data = self.report("workflow-cleanup", code=1)
        kinds = {a["kind"] for a in data["actions"]}
        self.assertFalse(kinds & {"remove_closed_worktree", "close_stuck_wisp"}, data)
        self.assertTrue(any("session census unavailable" in r for r in data["refusals"]))

    def test_session_known_only_by_its_launcher_directory_protects_worktrees(self):
        self.scenario()
        self.mock.set_state(sessions=[{
            "id": "live-1", "template": self.pool, "state": "active", "closed": False,
            "work_dir": str(self.rig),
        }])
        data = self.report("workflow-cleanup", code=1)
        self.assertNotIn(("remove_closed_worktree", "ab-123"), self.targets(data))
        self.assertTrue(any("launcher directory" in r for r in data["refusals"]), data["refusals"])

    def test_closed_bead_that_open_work_references_keeps_its_worktree(self):
        self.scenario()
        tables = json.loads((self.mock.root / "dolt_tables.json").read_text())
        tables["dr"]["issues"].append(workflow("dr-open", **{"gc.source_bead_id": "ab-123"}))
        self.mock.set_tables(tables)
        data = self.report("workflow-cleanup", code=1)
        self.assertNotIn(("remove_closed_worktree", "ab-123"), self.targets(data))

    def test_ambiguous_binding_skips_route_cleanup(self):
        self.scenario()
        self.mock.set_state(skills=[])
        data = self.report("workflow-cleanup", code=1)
        self.assertNotIn("clear_stale_routed_to", {a["kind"] for a in data["actions"]})
        self.assertTrue(any("import binding" in r for r in data["refusals"]))

    def test_failed_workflow_keeps_its_source_bead(self):
        closed = {"status": "closed", "closed_at": LONG_AGO}
        self.mock.set_tables({"hq": {}, "dr": {"issues": [
            workflow("dr-wf", **closed, **{"gc.input_convoy_id": "dr-convoy", "gc.outcome": "fail"}),
            row("dr-convoy", issue_type="convoy", **{"gc.synthetic": "true", "gc.drain_member_id": "dr-src"}),
            row("dr-src"),
        ]}})
        data = self.report("workflow-cleanup", code=1)
        self.assertNotIn(("close_source_bead", "dr-src"), self.targets(data))

    def test_open_workflow_migrates_routed_to_before_clearing(self):
        self.mock.set_tables({"hq": {}, "dr": {"issues": [
            workflow("dr-open-wf", status="open", **{"gc.routed_to": self.pool}),
        ]}})
        self.mock.set_beads(bead("dr-open-wf", status="open", metadata={"gc.routed_to": self.pool}))
        data = self.report("workflow-cleanup", "--apply", code=0)
        self.assertEqual(self.targets(data), {("clear_stale_routed_to", "dr-open-wf")})
        wf = self.mock.bead("dr-open-wf")
        self.assertEqual(wf["metadata"].get("gc.execution_routed_to"), self.pool)
        self.assertEqual(wf["metadata"].get("gc.routed_to"), "")


class DoltStatus(CommandCase):
    def test_healthy_server(self):
        self.mock.set_tables({"hq": {"issues": [row("sc-1")]}, "dr": {"wisps": [row("dr-1")]}})
        data = self.report("dolt-status")
        self.assertEqual(data["databases"]["hq"], {"issues": {"open": 1}, "wisps": {}})
        self.assertTrue(data["endpoints"]["rig:demo-rig"]["ok"])

    def test_endpoint_drift_is_reported(self):
        self.write(self.rig / ".beads" / "config.yaml", "gc.endpoint_origin: explicit\n")
        data = self.report("dolt-status", code=1, city_flag="joined")
        self.assertFalse(data["endpoints"]["rig:demo-rig"]["ok"])

    def test_backup_output_matches_the_schema(self):
        data = self.report("dolt-status", "--backup", str(self.mock.root / "backups"))
        self.assertTrue(data["backup"]["ok"])

    def test_gc_refuses_while_the_supervisor_runs(self):
        self.mock.set_state(status={"running": True})
        data = self.report("dolt-status", "--gc", code=1)
        self.assertTrue(data["gc"]["skipped"])
        self.assertFalse(any("dolt_gc" in " ".join(c) for c in self.mock.calls("dolt")))
        self.assertEqual(self.command("dolt-status", "--force").returncode, 2)

    def test_placeholder_dir_without_dolt_marker_is_rejected(self):
        self.mock.set_tables({"hq": {"issues": [row("sc-1")]}, "dr": {"wisps": [row("dr-1")]}})
        fake_dir = self.mock.root / "placeholder-dolt"
        (fake_dir / "hq").mkdir(parents=True)  # empty dir without .dolt/
        data = self.report("dolt-status", GC_DOLT_DATA_DIR=str(fake_dir))
        self.assertIsNone(data["data_dir"])
        self.assertIsNone(data["disk_usage"])

    def test_unreachable_sql_exits_2(self):
        self.mock.set_state(fail={"dolt sql": 1})
        data = self.report("dolt-status", code=2)
        self.assertFalse(data["sql_ok"])


class RigAudit(CommandCase):
    def test_consistent_rig_is_clean(self):
        data = self.report("rig-audit")
        self.assertTrue(data["ok"], data)

    def test_missing_route_is_drift(self):
        self.write(self.rig / ".beads" / "routes.jsonl", "")
        data = self.report("rig-audit", code=1, city_flag="joined")
        self.assertTrue(any("missing route" in i for i in data["rigs"][0]["issues"]))


class HerdrRecover(CommandCase):
    def marker(self) -> Path:
        city_hash = hashlib.sha256(os.fsencode(self.city)).hexdigest()[:8]
        # GC_HOME equals the default home/.gc, so the runtime directory is XDG's.
        path = self.mock.root / "run" / "gc" / "herdr" / city_hash / "s1" / "GC_HERDR_STARTUP_DELIVERY_UNCONFIRMED"
        self.write(path, 'now pane=p1 idle_wait=1s: failed [x]: {"code": "agent_prompt_stalled"}\n')
        os.utime(path, (path.stat().st_atime - 60, path.stat().st_mtime - 60))
        self.mock.set_state(herdr_agents={"p1": "idle"})
        return path

    def test_dry_run_only_reports(self):
        path = self.marker()
        data = self.report("herdr-recover", code=1)
        self.assertEqual([(m["pane_id"], m["eligible"], m["recovered"]) for m in data["markers"]],
                         [("p1", True, False)])
        self.assertTrue(path.exists())

    def test_old_marker_for_a_vanished_agent_is_removed(self):
        path = self.marker()
        os.utime(path, (path.stat().st_atime - 7200, path.stat().st_mtime - 7200))
        self.mock.set_state(herdr_agents={})
        data = self.report("herdr-recover", "--apply")
        self.assertEqual(data["markers"][0]["agent_status"], "not_found")
        self.assertFalse(path.exists())
        self.assertFalse(any("send-keys" in c for c in self.mock.calls("herdr")))

    def test_apply_sends_enter_and_clears_the_marker(self):
        path = self.marker()
        data = self.report("herdr-recover", "--apply", city_flag="joined")
        self.assertTrue(data["markers"][0]["recovered"])
        self.assertFalse(path.exists())
        self.assertIn(["--session", "scratch", "pane", "send-keys", "p1", "Enter"], self.mock.calls("herdr"))


class ValidateFast(CommandCase):
    def test_json_report_against_the_scratch_city(self):
        city = helpers.shared_city()
        # Real gc, pointed only at the scratch city.
        env = {**city.env, "GC_PACK_DIR": str(PACK_DIR)}
        proc = subprocess.run(
            [str(COMMANDS_DIR / "validate" / "run.sh"), "--city", str(city.path), "--fast", "--json"],
            capture_output=True, text=True, env=env, cwd=city.root, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assert_matches_schema("validate", data)
        self.assertEqual(data["mode"], "fast")
        names = [c["check"] for c in data["checks"]]
        self.assertIn("check-formulas", names)
        self.assertNotIn("pack-tests", names)


class ValidatePackTestsWiring(CommandCase):
    """Full mode runs the pack's suite; a stub stands in so the suite never recurses."""

    def stub_pack(self, exit_code: int) -> Path:
        pack = self.mock.root / "pack"
        for rel in ("claude/.claude/settings.json", "antigravity/.agents/hooks.json"):
            self.write(pack / "overlay" / "per-provider" / rel, "{}")
        self.write(pack / "tests" / "run.py", (
            "import sys\n"
            f"print('- stub finding' if {exit_code} else 'OK ' + ' '.join(sys.argv[1:]), file=sys.stderr)\n"
            f"sys.exit({exit_code})\n"
        ))
        return pack

    def validate(self, pack: Path, *args, code: int) -> dict:
        stub_bin = self.mock.root / "linter-stubs"
        stub_bin.mkdir(exist_ok=True)
        for tool in ("shellcheck", "ruff"):
            p = stub_bin / tool
            if not p.exists():
                p.write_text("#!/usr/bin/env sh\nexit 0\n")
                p.chmod(0o755)
        path_val = f"{stub_bin}:{os.environ.get('PATH', '')}"
        return self.report("validate", *args, code=code, GC_PACK_DIR=str(pack), PATH=path_val)

    def checks(self, data) -> dict:
        return {c["check"]: c for c in data["checks"]}

    def test_passing_suite_is_recorded(self):
        data = self.validate(self.stub_pack(0), code=0)
        self.assertEqual(self.checks(data)["pack-tests"]["status"], "pass")
        self.assertIn("-q", self.checks(data)["pack-tests"]["detail"])

    def test_failing_suite_fails_validate_and_keeps_the_detail(self):
        data = self.validate(self.stub_pack(1), code=1)
        check = self.checks(data)["pack-tests"]
        self.assertEqual((check["status"], check["exit_code"]), ("fail", 1))
        self.assertIn("stub finding", check["detail"])
        self.assertFalse(data["ok"])

    def test_broken_overlay_script_fails_the_syntax_check(self):
        pack = self.stub_pack(0)
        self.write(pack / "overlay" / ".gc-scripts" / "broken.sh", "#!/bin/sh\nif true; then\n")
        data = self.validate(pack, code=1)
        self.assertEqual(self.checks(data)["script-syntax"]["status"], "fail")
        self.assertIn("broken.sh", self.checks(data)["script-syntax"]["detail"])

    def test_broken_embedded_python_fails(self):
        pack = self.stub_pack(0)
        self.write(pack / "commands" / "x" / "run.sh",
                   "#!/bin/bash\nuv run python - <<'PY'\ndef (:\nPY\n")
        data = self.validate(pack, code=1)
        self.assertEqual(self.checks(data)["python-syntax"]["status"], "fail")

    def test_fast_mode_skips_the_suite(self):
        pack = self.stub_pack(1)
        proc = self.command("validate", "--fast", "--json", GC_PACK_DIR=str(pack))
        self.assertNotIn("pack-tests", [c["check"] for c in json.loads(proc.stdout)["checks"]])


if __name__ == "__main__":
    unittest.main()
