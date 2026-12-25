"""Layer 3: run the real check scripts, wrappers and hooks against mocks in /tmp."""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

import helpers
import yaml
from helpers import OVERLAY_SCRIPTS, PACK_DIR, MockGCEnv, TempGitRepo, bead

CHECKS = OVERLAY_SCRIPTS / "checks"
TRUST = PACK_DIR / "assets" / "scripts" / "pre-start-trust.sh"
SHA_A = "a" * 40
SHA_B = "b" * 40


def write_json(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def write_approval(art: Path, kind: str, workflow_id: str, *, attempt: int = 1, verdict: str = "approved", **fields) -> Path:
    """Write one approval record and the latest pointer the way evaluate-approval does."""
    rel = f"evidence/review/{kind}/attempt-{attempt}/approval.json"
    write_json(art / "evidence" / "review" / kind / "latest-approval.json", {
        "schema": "gc.evidence.approval_pointer.v1", "workflow_id": workflow_id, "kind": kind,
        "attempt": attempt, "verdict": verdict, "approval_path": rel,
    })
    return write_json(art / rel, {
        "schema": "gc.evidence.approval.v1", "workflow_id": workflow_id, "kind": kind,
        "attempt": attempt, "verdict": verdict, "open_blocking": 0, **fields,
    })


class MockCase(unittest.TestCase):
    def setUp(self):
        self.mock = MockGCEnv()
        self.addCleanup(self.mock.cleanup)

    def tearDown(self):
        self.assertEqual(self.mock.unfired_failures(), [], "a failure was injected that nothing hit")

    def repo(self, path: Path | None = None) -> TempGitRepo:
        repo = TempGitRepo(path or Path(tempfile.mkdtemp(prefix="repo-", dir=self.mock.root)))
        self.addCleanup(repo.cleanup)
        return repo

    def check(self, name: str, bead_id: str = "dr-check", *args: str, **env):
        return self.mock.run([CHECKS / name, *args], GC_BEAD_ID=bead_id, **env)

    def script(self, name: str, *args, **kwargs):
        kwargs.setdefault("GC_SESSION_ID", self.mock.session_id)
        return self.mock.run([OVERLAY_SCRIPTS / name, *args], **kwargs)

    def write(self, path: Path, text: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def assertExit(self, proc, code: int, *fragments: str):
        output = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, code, output)
        for fragment in fragments:
            self.assertIn(fragment, output)


# --- build artifacts ---------------------------------------------------------

SCHEMAS = {
    raw["schema_id"]: raw
    for raw in (yaml.safe_load(p.read_text()) for p in (OVERLAY_SCRIPTS / "schemas" / "build").glob("*.yaml"))
}


def artifact_stage(schema_id: str) -> str:
    return "plan" if schema_id == "gc.build.plan.v1" else "fixture"


def build_artifact(
    schema_id: str, *, status="approved", sections=None, table_status="covered",
    workflow_id="dr-root", stage=None, attempt=1, reviewed_sha=SHA_A,
) -> str:
    sections = SCHEMAS[schema_id]["required_sections"] if sections is None else sections
    front = {
        "schema": schema_id,
        "workflow": {"id": workflow_id, "formula": "compound-build"},
        "methodology": {"pack": "x-pack", "name": "compound-build"},
        "producer": {"formula": "compound-build", "stage": stage or artifact_stage(schema_id), "attempt": attempt},
        "status": status,
        **({"reviewed_sha": reviewed_sha} if schema_id == "gc.build.review.v2" and reviewed_sha else {}),
        "trace": {
            "upstream": [{"path": "upstream.md", "hash": "sha256:0", "ids": ["REQ-001"]}],
            "coverage": [{"id": "REQ-001", "status": "covered"}],
        },
    }
    body = f"| ID | Status |\n| --- | --- |\n| REQ-001 | {table_status} |\n\n"
    body += "".join(f"## {name}\n\nFixture content.\n\n" for name in sections)
    return f"---\n{yaml.safe_dump(front, sort_keys=False)}---\n{body}"


class BuildArtifactCheck(MockCase):
    def arrange(self, schema_id: str, text: str | None, recorded="artifacts/a.md", *, step=None, root=None):
        rig = self.mock.root / "rig"
        if text is not None:
            self.write(rig / "artifacts" / "a.md", text)
        self.mock.set_beads(
            bead("dr-check", metadata={
                "gc.root_bead_id": "dr-root", "gc.build.artifact_schema": schema_id,
                "gc.build.artifact_path_keys": "gc.build.first_path,gc.build.second_path",
                "gc.step_id": artifact_stage(schema_id), "gc.attempt": "1", **(step or {}),
            }),
            bead("dr-root", metadata={
                **({"gc.build.second_path": recorded} if recorded else {}),
                "gc.build.integration_sha": SHA_A, **(root or {}),
            }),
        )
        return rig

    def validate(self, rig):
        return self.check("build-artifact-valid.sh", GC_RIG_ROOT=str(rig))

    def test_every_schema_accepts_a_complete_artifact(self):
        self.assertEqual(len(SCHEMAS), 7)
        for schema_id in sorted(SCHEMAS):
            with self.subTest(schema=schema_id):
                rig = self.arrange(schema_id, build_artifact(schema_id))
                self.assertExit(self.validate(rig), 0, "build artifact valid")

    def test_every_schema_rejects_a_missing_section(self):
        for schema_id, schema in sorted(SCHEMAS.items()):
            with self.subTest(schema=schema_id):
                rig = self.arrange(schema_id, build_artifact(schema_id, sections=schema["required_sections"][:-1]))
                self.assertExit(self.validate(rig), 1, "missing required body section")

    def test_every_schema_rejects_a_mismatched_coverage_table(self):
        for schema_id in sorted(SCHEMAS):
            with self.subTest(schema=schema_id):
                rig = self.arrange(schema_id, build_artifact(schema_id, table_status="deferred"))
                self.assertExit(self.validate(rig), 1, "coverage matrix must match")

    def test_every_schema_rejects_an_unknown_status(self):
        for schema_id in sorted(SCHEMAS):
            with self.subTest(schema=schema_id):
                rig = self.arrange(schema_id, build_artifact(schema_id, status="reviewed"))
                self.assertExit(self.validate(rig), 1, "status must be one of")

    def test_broken_front_matter_is_rejected(self):
        complete = build_artifact("gc.build.plan.v1")
        for label, text, message in (
            ("none", "## Summary\n", "must start with YAML front matter"),
            ("no trace", complete.replace("trace:", "traces:"), "missing required fields"),
            ("other schema", build_artifact("gc.build.review.v2"), "schema must be"),
        ):
            with self.subTest(label):
                rig = self.arrange("gc.build.plan.v1", text)
                self.assertExit(self.validate(rig), 1, message)

    def test_artifact_must_match_the_live_workflow_context(self):
        """A9: a valid-looking artifact from another run, stage, attempt, or commit is not evidence."""
        review = "gc.build.review.v2"
        for label, text, message in (
            ("workflow", build_artifact(review, workflow_id="dr-other"), "workflow.id"),
            ("stage", build_artifact(review, stage="plan"), "producer.stage"),
            ("attempt", build_artifact(review, attempt=2), "producer.attempt"),
            ("commit", build_artifact(review, reviewed_sha=SHA_B), "reviewed_sha"),
            ("missing sha", build_artifact(review, reviewed_sha=""), "missing required fields"),
            ("short sha", build_artifact(review, reviewed_sha="abc123"), "must match"),
            ("draft", build_artifact(review, status="draft"), "status must be one of"),
            ("changes_required", build_artifact(review, status="changes_required"), "is not passing"),
            ("blocked", build_artifact(review, status="blocked"), "is not passing"),
        ):
            with self.subTest(label):
                self.assertExit(self.validate(self.arrange(review, text)), 1, message)
        rig = self.arrange(review, build_artifact(review, attempt=3), step={"gc.attempt": "3"})
        self.assertExit(self.validate(rig), 0)
        rig = self.arrange(review, build_artifact(review), root={"gc.build.integration_sha": ""})
        self.assertExit(self.validate(rig), 1, "requires a recorded head SHA")

    def test_a_step_without_a_resolvable_stage_fails_closed(self):
        schema = "gc.build.requirements.v1"
        rig = self.arrange(schema, build_artifact(schema), step={"gc.step_id": ""})
        self.assertExit(self.validate(rig), 1, "cannot resolve the producer stage")

    def test_non_passing_review_needs_an_explicit_flag_or_report_mode(self):
        review = "gc.build.review.v2"
        text = build_artifact(review, status="changes_required")
        rig = self.arrange(review, text)
        self.assertExit(self.check("build-artifact-valid.sh", "dr-check", "--allow-non-passing", GC_RIG_ROOT=str(rig)), 0)
        rig = self.arrange(review, text, root={"gc.var.review_mode": "report"})
        self.assertExit(self.validate(rig), 0)
        # Report mode relaxes the verdict only, never the commit binding.
        rig = self.arrange(review, build_artifact(review, status="changes_required", reviewed_sha=SHA_B),
                           root={"gc.var.review_mode": "report"})
        self.assertExit(self.validate(rig), 1, "reviewed_sha")

    def test_plan_review_revalidates_the_plan_stage_artifact(self):
        rig = self.arrange("gc.build.plan.v1", build_artifact("gc.build.plan.v1", attempt=2),
                           step={"gc.step_id": "plan-review"})
        self.assertExit(self.validate(rig), 0)
        rig = self.arrange("gc.build.plan.v1", build_artifact("gc.build.plan.v1", stage="requirements"),
                           step={"gc.step_id": "plan-review"})
        self.assertExit(self.validate(rig), 1, "producer.stage")

    def test_unrecorded_or_absent_artifact_fails(self):
        rig = self.arrange("gc.build.plan.v1", None, recorded="")
        self.assertExit(self.validate(rig), 1, "no artifact path recorded")
        rig = self.arrange("gc.build.plan.v1", None)
        self.assertExit(self.validate(rig), 1, "does not exist")

    def test_two_transient_read_failures_are_retried(self):
        rig = self.arrange("gc.build.plan.v1", build_artifact("gc.build.plan.v1"))
        self.mock.set_state(fail={"bd show": 2})
        self.assertExit(self.validate(rig), 0, "build artifact valid")

    def test_persistent_read_failure_is_an_infrastructure_exit(self):
        rig = self.arrange("gc.build.plan.v1", build_artifact("gc.build.plan.v1"))
        self.mock.set_state(fail={"bd show": 3})
        self.assertExit(self.validate(rig), 75, "[infra]", "after 3 attempts")


# --- review loop gates -------------------------------------------------------


# --- review loops: manifests, ledger, and the single approval authority -------


def code_finding(file="app.py", title="Wrong result", severity="P1", confidence=100) -> dict:
    return {
        "title": title, "severity": severity, "file": file, "line": 1, "why_it_matters": "breaks callers",
        "autofix_class": "manual", "owner": "downstream-resolver", "requires_verification": True,
        "confidence": confidence, "evidence": ["x = 1"], "pre_existing": False,
    }


def write_lane(directory: Path, lane: str, manifest: dict, findings=(), **overrides) -> Path:
    return write_json(directory / f"{lane}.json", {
        "reviewer": lane, "workflow_id": manifest["workflow_id"], "attempt": manifest["attempt"],
        "reviewed_sha": manifest["candidate_sha"], "findings": list(findings),
        "residual_risks": [], "testing_gaps": [], "deferred_questions": [], **overrides,
    })


def lane_cli_args(
    directory: Path, required: list[str], *, kind="implementation", mode="code", attempt=1, skipped=()
) -> list[str]:
    """Write a lanes manifest into directory and return the flags both lane tools bind to."""
    write_json(directory / "lanes-manifest.json", {
        "schema": "gc.evidence.lanes_manifest.v1", "workflow_id": "wf", "kind": kind, "attempt": attempt,
        "candidate_sha": SHA_A, "required_lanes": required, "optional_lanes": [], "skipped_lanes": list(skipped),
    })
    return ["--input-dir", str(directory), "--manifest", str(directory / "lanes-manifest.json"), "--workflow-id", "wf",
            "--attempt", str(attempt), "--reviewed-sha", SHA_A, "--mode", mode]


BOUND = {"workflow_id": "wf", "attempt": 1, "reviewed_sha": SHA_A}


class ReviewCase(MockCase):
    ROOT = "dr-root"
    CODE_LOOP = ("review.compound-code-review-loop", "review.")
    PLAN_LOOP = ("plan-review.compound-plan-review-loop", "plan-review.")
    DOCS_LOOP = ("review-loop", "")
    DEEP_LOOP = ("deep-review.review-loop", "deep-review.")

    def ops(self, *args, **env):
        return self.mock.run(["python3", OVERLAY_SCRIPTS / "gc_ops.py", *args], **env)

    def select(self, art: Path, repo, sha: str, *extra, kind="implementation", attempt=1) -> dict:
        proc = self.ops("select-lanes", "--kind", kind, "--repo", repo.path, "--workflow-id", self.ROOT,
                        "--attempt", str(attempt), "--artifact-root", art, "--head-sha", sha, *extra)
        self.assertExit(proc, 0)
        return json.loads((art / f"evidence/review/{kind}/attempt-{attempt}/lanes-manifest.json").read_text())

    def bind(self, art: Path, manifest: dict, *extra) -> list:
        directory = art / f"evidence/review/{manifest['kind']}/attempt-{manifest['attempt']}"
        mode = "plan" if manifest["kind"] == "design" else "code"
        return ["--input-dir", directory, "--manifest", directory / "lanes-manifest.json", "--workflow-id", self.ROOT,
                "--attempt", str(manifest["attempt"]), "--reviewed-sha", manifest["candidate_sha"], "--mode", mode, *extra]

    def ledger(self, art: Path, manifest: dict, *extra):
        directory = art / f"evidence/review/{manifest['kind']}/attempt-{manifest['attempt']}"
        if manifest["attempt"] > 1:
            prior = directory.parent / f"attempt-{manifest['attempt'] - 1}" / "ledger.json"
            extra = ("--prior-ledger", prior, *extra)
        return self.ops("review-ledger", *self.bind(art, manifest), "--max-attempts", "4",
                        "--output", directory / "ledger.json", *extra)

    def review_round(self, art: Path, repo, sha: str, *, kind="implementation", attempt=1, findings=()) -> dict:
        """One clean-or-blocking review through the real CLI: manifest, lane files, ledger."""
        manifest = self.select(art, repo, sha, kind=kind, attempt=attempt)
        directory = art / f"evidence/review/{kind}/attempt-{attempt}"
        for index, lane in enumerate(manifest["required_lanes"]):
            write_lane(directory, lane, manifest, findings if index == 0 and kind != "design" else ())
        self.assertExit(self.ledger(art, manifest), 0)
        return manifest

    def loop_beads(self, loop: tuple, leaf: str, verdict: dict, *, attempt=1, wrapped=False, outcome="pass") -> list:
        """The loop's check bead and the owner step, with the step refs gc v1.5.1 actually writes."""
        name, namespace = loop
        check = bead("dr-check", metadata={
            "gc.root_bead_id": self.ROOT, "gc.step_ref": f"compound-build.{name}", "gc.step_id": name,
        })
        # Iteration 1 bodies are stamped at compile time without the formula prefix; later ones carry it.
        ref = f"{'' if attempt == 1 else 'compound-build.'}{name}.iteration.{attempt}.{namespace}{leaf}"
        owner = {"gc.root_bead_id": self.ROOT, "gc.step_ref": ref, "gc.step_id": namespace + leaf,
                 "gc.attempt": str(attempt)}
        done = {"gc.outcome": outcome, **verdict}
        if not wrapped:
            return [check, bead("dr-owner", status="closed", metadata={**owner, **done})]
        return [
            check,
            bead("dr-owner", status="closed", metadata={**owner, "gc.kind": "ralph", "gc.outcome": "pass"}),
            bead("dr-owner-it", status="closed", metadata={
                **owner, "gc.step_ref": f"{ref}.iteration.1", "gc.attempt": "1", **done,
            }),
        ]

    def gate(self, kind: str, attempt=1):
        return self.check("review-approved.sh", "dr-check", "--kind", kind, GC_ITERATION=str(attempt))

    def approval(self, art: Path, kind: str, attempt=1) -> dict:
        pointer = json.loads((art / f"evidence/review/{kind}/latest-approval.json").read_text())
        record = json.loads((art / pointer["approval_path"]).read_text())
        self.assertEqual((pointer["attempt"], record["attempt"], record["workflow_id"], record["kind"]),
                         (attempt, attempt, self.ROOT, kind))
        self.assertEqual(pointer["verdict"], record["verdict"])
        return record


class ImplementationReviewGate(ReviewCase):
    def arrange(self, verdict="done", *, mode="agent", attempt=1, verify=True, findings=(), root=None,
                wrapped=True, report=None):
        repo = self.repo(Path(tempfile.mkdtemp(prefix="impl-", dir=self.mock.root)))
        base = repo.head()
        head = repo.commit({"app.py": "x = 1\n"}, "feat")
        art = Path(tempfile.mkdtemp(prefix="art-", dir=self.mock.root))
        self.repo_, self.art, self.head = repo, art, head
        self.mock.set_beads()
        if verify:
            self.assertExit(self.ops(
                "run-gates", "--mode", "integration", "--repo", repo.path, "--artifact-root", art,
                "--workflow-id", self.ROOT, "--step-id", "dr-integrate", "--attempt", "1",
                "--base-sha", base, "--candidate-sha", head,
            ), 0)
        kind = "report" if mode == "report" else "implementation"
        for n in range(1, attempt + 1):
            self.review_round(art, repo, head, kind=kind, attempt=n, findings=findings)
        meta = {
            "gc.var.review_mode": mode, "gc.build.artifact_root": str(art), "gc.build.base_sha": base,
            "gc.build.code_review_sha": head, "gc.build.integration_sha": head,
            "gc.build.integration_verified": "true", "gc.build.integration_verified_sha": head,
            "gc.build.integration_worktree": str(repo.path),
        }
        if mode == "report":
            path = self.write(art / "review-report.md", front_matter(
                {"status": "changes_required", "reviewed_sha": head, "open_blocking": 0, **(report or {})}, "# Report\n"))
            meta["gc.build.code_review_report_path"] = str(path)
            rows = self.loop_beads(self.CODE_LOOP, "synthesize-code-review", {}, attempt=attempt)
        else:
            rows = self.loop_beads(self.CODE_LOOP, "apply-review-findings",
                                   {"code_review.verdict": verdict} if verdict else {}, attempt=attempt, wrapped=wrapped)
        self.rows = [*rows, bead(self.ROOT, metadata={**meta, **(root or {})})]
        self.mock.set_beads(*self.rows)

    def rewrite(self, bead_id: str, **metadata):
        for row in self.rows:
            if row["id"] == bead_id:
                row["metadata"].update(metadata)
        self.mock.set_beads(*self.rows)

    def test_approval_of_the_integration_head_passes(self):
        for wrapped in (True, False):
            with self.subTest(wrapped=wrapped):
                self.arrange(wrapped=wrapped)
                self.assertExit(self.gate("implementation"), 0, "approval recorded")
                record = self.approval(self.art, "implementation")
                self.assertEqual(
                    (record["verdict"], record["candidate_sha"], record["approved_sha"], record["verified_sha"],
                     record["open_blocking"], record["owner_step_id"]),
                    ("approved", self.head, self.head, self.head, 0, "dr-owner-it" if wrapped else "dr-owner"))
                self.assertEqual(sorted(record["required_reviews"]), sorted(record["completed_reviews"]))

    def test_a_later_attempt_binds_the_prefixed_step_refs(self):
        self.arrange(attempt=2)
        self.assertExit(self.gate("implementation", 2), 0)
        self.assertEqual(self.approval(self.art, "implementation", 2)["verdict"], "approved")

    def test_survives_one_transient_read_failure(self):
        self.arrange()
        self.mock.set_state(fail={"bd show": 1})
        self.assertExit(self.gate("implementation"), 0)

    def test_failed_member_query_is_not_an_approval(self):
        self.arrange()
        self.mock.set_state(fail={"bd ready": 1})
        self.assertExit(self.gate("implementation"), 75, "gc ready")

    def test_a2_a_root_verdict_never_stands_in_for_the_owner_step(self):
        self.arrange(verdict="", root={"code_review.verdict": "done", "gc.build.code_review_status": "approved"})
        self.assertExit(self.gate("implementation"), 1, "code_review.verdict=<missing>")
        self.assertEqual(self.approval(self.art, "implementation")["verdict"], "changes_required")

    def test_a6_only_the_exact_owner_step_of_this_attempt_counts(self):
        loop = self.CODE_LOOP[0]
        for label, changes in (
            ("another step", {"gc.step_ref": f"{loop}.iteration.1.review.synthesize-code-review"}),
            ("fuzzy suffix", {"gc.step_ref": f"{loop}.iteration.1.review.pre-apply-review-findings"}),
            ("another loop", {"gc.step_ref": "other-loop.iteration.1.review.apply-review-findings"}),
            ("another attempt", {"gc.step_ref": f"{loop}.iteration.2.review.apply-review-findings"}),
            ("another attempt number", {"gc.attempt": "2"}),
        ):
            with self.subTest(label):
                self.arrange(wrapped=False)
                self.rewrite("dr-owner", **changes)
                self.assertExit(self.gate("implementation"), 1, "expected one 'apply-review-findings' owner step")
                self.assertFalse((self.art / "evidence/review/implementation/latest-approval.json").exists())

    def test_an_owner_that_failed_or_is_still_open_does_not_approve(self):
        self.arrange(wrapped=False)
        self.rewrite("dr-owner", **{"gc.outcome": "fail"})
        self.assertExit(self.gate("implementation"), 1, "gc.outcome=fail")
        self.arrange()
        self.rows[1]["status"] = "open"
        self.mock.set_beads(*self.rows)
        self.assertExit(self.gate("implementation"), 1, "is not closed")

    def test_iterate_loops_again(self):
        self.arrange(verdict="iterate")
        self.assertExit(self.gate("implementation"), 1, "code_review.verdict=iterate", "another iteration")

    def test_approval_of_another_sha_does_not_count(self):
        self.arrange(root={"gc.build.integration_sha": SHA_B, "gc.build.integration_verified_sha": SHA_B})
        self.assertExit(self.gate("implementation"), 1, "does not match integration_sha")

    def test_verification_flags_and_evidence_are_both_required(self):
        self.arrange(root={"gc.build.integration_verified": "false"})
        self.assertExit(self.gate("implementation"), 1, "integration_verified is 'false'")
        self.arrange(verify=False)
        self.assertExit(self.gate("implementation"), 1, "no integration verification evidence")
        self.arrange()
        path = next((self.art / "evidence/checks").glob("verify-integration-*.json"))
        write_json(path, {**json.loads(path.read_text()), "status": "fail"})
        self.assertExit(self.gate("implementation"), 1, "status 'fail' is not passing")

    def test_a3_a_missing_or_dirty_or_moved_worktree_fails_closed(self):
        self.arrange(root={"gc.build.integration_worktree": str(self.mock.root / "nope")})
        self.assertExit(self.gate("implementation"), 1, "integration worktree does not exist")
        self.arrange(root={"gc.build.integration_worktree": ""})
        self.assertExit(self.gate("implementation"), 1, "integration worktree is not recorded")
        self.arrange()
        self.write(self.repo_.path / "stray.txt", "x\n")
        self.assertExit(self.gate("implementation"), 1, "worktree is dirty")
        self.arrange()
        self.repo_.commit({"app.py": "x = 2\n"}, "later")
        self.assertExit(self.gate("implementation"), 1, "live HEAD")

    def test_a_blocking_finding_or_missing_ledger_blocks_approval(self):
        self.arrange(findings=[code_finding()])
        self.assertExit(self.gate("implementation"), 1, "open_blocking=1")
        self.arrange()
        (self.art / "evidence/review/implementation/attempt-1/ledger.json").unlink()
        self.assertExit(self.gate("implementation"), 1, "missing evidence file", "ledger.json")

    def test_a10_report_mode_records_the_reports_verdict_and_stops_looping(self):
        for status, extra, findings in (
            ("changes_required", {"open_blocking": 1}, [code_finding()]),
            ("blocked", {}, []),
            ("approved", {}, []),
        ):
            with self.subTest(status=status):
                self.arrange(mode="report", report={"status": status, **extra}, findings=findings)
                self.assertExit(self.gate("implementation"), 0, "approval recorded")
                record = self.approval(self.art, "report")
                self.assertEqual((record["verdict"], record["open_blocking"]), (status, extra.get("open_blocking", 0)))

    def test_a10_report_mode_rejects_a_missing_ledger_or_a_mismatch(self):
        for label, report, message in (
            ("blocking count", {"open_blocking": 2}, "open_blocking 2 does not match ledger 0"),
            ("sha", {"reviewed_sha": SHA_B}, "reviewed_sha"),
            ("status", {"status": "approve"}, "is not one of"),
        ):
            with self.subTest(label):
                self.arrange(mode="report", report=report)
                self.assertExit(self.gate("implementation"), 1, message)
        self.arrange(mode="report", report={"status": "approved", "open_blocking": 1}, findings=[code_finding()])
        self.assertExit(self.gate("implementation"), 1, "says approved but")
        self.arrange(mode="report")
        (self.art / "evidence/review/report/attempt-1/ledger.json").unlink()
        self.assertExit(self.gate("implementation"), 1, "ledger.json")
        self.arrange(mode="report", root={"gc.build.code_review_sha": SHA_B})
        self.assertExit(self.gate("implementation"), 1, "SHA mismatch")


class DesignReviewGate(ReviewCase):
    def arrange(self, verdict="done", *, root=None, attempt=1, ledger=True):
        repo = self.repo(Path(tempfile.mkdtemp(prefix="plan-", dir=self.mock.root)))
        art = Path(tempfile.mkdtemp(prefix="art-", dir=self.mock.root))
        self.art = art
        plan = self.write(art / "plan.md", "# Plan\n\n### U1: Unit\n")
        self.mock.set_beads()
        for n in range(1, attempt + 1):
            self.review_round(art, repo, repo.head(), kind="design", attempt=n)
        if not ledger:
            (art / f"evidence/review/design/attempt-{attempt}/ledger.json").unlink()
        self.mock.set_beads(
            *self.loop_beads(self.PLAN_LOOP, "apply-plan-findings",
                             {"design_review.verdict": verdict} if verdict else {}, attempt=attempt),
            bead(self.ROOT, metadata={
                "gc.build.plan_review_status": "approved", "gc.build.artifact_root": str(art),
                "gc.build.plan_path": str(plan), **(root or {}),
            }),
        )

    def test_design_approval_records_the_plan_digest(self):
        """A8: the approval names the exact plan bytes that were reviewed."""
        self.arrange()
        self.assertExit(self.gate("design"), 0)
        record = self.approval(self.art, "design")
        pointer = json.loads((self.art / "evidence/review/design/latest-approval.json").read_text())
        self.assertEqual(record["plan_digest"], hashlib.sha256((self.art / "plan.md").read_bytes()).hexdigest())
        self.assertEqual(pointer["plan_digest"], record["plan_digest"])
        self.assertEqual(sorted(record["completed_reviews"]), ["coherence", "feasibility", "scope"])

    def test_design_review_verdicts(self):
        for verdict, code in (("done", 0), ("approved", 0), ("iterate", 1), ("", 1), ("maybe", 1)):
            with self.subTest(verdict=verdict):
                self.arrange(verdict)
                self.assertExit(self.gate("design"), code)

    def test_status_ledger_and_attempt_are_all_required(self):
        self.arrange(root={"gc.build.plan_review_status": "draft"})
        self.assertExit(self.gate("design"), 1, "plan_review_status")
        self.arrange(ledger=False)
        self.assertExit(self.gate("design"), 1, "ledger.json")
        self.arrange(attempt=2)
        self.assertExit(self.gate("design", 1), 1, "owner step")
        self.assertExit(self.gate("design", 2), 0)


class DocsSweepApproval(ReviewCase):
    STAGES = (("fact-check", "gc.docs_sweep.fact_check_path"), ("loss-and-style-check", "gc.docs_sweep.loss_style_path"),
              ("synthesize-review", "gc.docs_sweep.review_synthesis_path"))

    def arrange(self, verdict="pass", *, attempt=1, root=None, front=None):
        repo = self.repo(Path(tempfile.mkdtemp(prefix="sweep-", dir=self.mock.root)))
        head = repo.commit({"docs/a.md": "better\n"}, "edit")
        art = Path(tempfile.mkdtemp(prefix="art-", dir=self.mock.root))
        self.repo_, self.art, self.head = repo, art, head
        meta = {"gc.docs_sweep.artifact_root": str(art), "gc.docs_sweep.worktree": str(repo.path),
                "gc.docs_sweep.review_verdict": verdict}
        for stage, key in self.STAGES:
            data = {
                "schema": "docs-sweep.review.v1", "stage": stage, "verdict": "pass", "workflow_id": self.ROOT,
                "attempt": attempt, "reviewed_sha": head, "blocking_count": 0, "non_blocking_count": 0, "findings": [],
                **(front or {}).get(stage, {}),
            }
            meta[key] = str(self.write(art / f"{stage}.md", front_matter(data, "Checked.\n")))
        self.mock.set_beads(
            *self.loop_beads(self.DOCS_LOOP, "synthesize-review", {"gc.docs_sweep.review_verdict": verdict},
                             attempt=attempt, wrapped=True),
            bead(self.ROOT, metadata={**meta, **(root or {})}),
        )

    def test_a_pass_bound_to_the_sweep_head_approves(self):
        for attempt in (1, 3):
            with self.subTest(attempt=attempt):
                self.arrange(attempt=attempt)
                self.assertExit(self.gate("docs-sweep", attempt), 0)
                record = self.approval(self.art, "docs-sweep", attempt)
                self.assertEqual((record["verdict"], record["approved_sha"]), ("approved", self.head))

    def test_a5_reviews_of_another_attempt_commit_or_workflow_do_not_count(self):
        for label, front, message in (
            ("sha", {"fact-check": {"reviewed_sha": SHA_B}}, "fact-check: reviewed_sha"),
            ("attempt", {"loss-and-style-check": {"attempt": 2}}, "loss-and-style-check: attempt 2"),
            ("workflow", {"synthesize-review": {"workflow_id": "dr-other"}}, "synthesize-review: workflow_id"),
        ):
            with self.subTest(label):
                self.arrange(front=front)
                self.assertExit(self.gate("docs-sweep"), 1, message)
                self.assertEqual(self.approval(self.art, "docs-sweep")["verdict"], "changes_required")

    def test_a3_build_metadata_never_stands_in_for_the_sweep(self):
        self.arrange(root={"gc.docs_sweep.worktree": "", "gc.build.integration_worktree": "/tmp",
                           "gc.work_dir": "/tmp"})
        self.assertExit(self.gate("docs-sweep"), 1, "docs-sweep worktree is not recorded")
        self.arrange(root={"gc.build.integration_sha": SHA_B, "gc.build.code_review_sha": SHA_B})
        self.assertExit(self.gate("docs-sweep"), 0)

    def test_a_needs_fixes_verdict_loops_again(self):
        self.arrange("needs-fixes")
        self.assertExit(self.gate("docs-sweep"), 1, "review_verdict=needs-fixes")


class ResearchApproval(ReviewCase):
    def arrange(self, verdict="approved", *, gap="skipped", approved_sha=None, review=None):
        art = Path(tempfile.mkdtemp(prefix="research-", dir=self.mock.root))
        self.art = art
        path = self.write(art / "dossier.md", dossier("deep"))
        self.digest = hashlib.sha256(path.read_bytes()).hexdigest()
        for stage, name in (("fact-check", "review-fact-check.md"), ("adversarial-critique", "review-adversarial.md")):
            self.write(art / name, research_review(stage, self.digest, **(review or {})))
        self.write(art / "gap-fill.md", front_matter({
            "schema": "research.gap_fill.v1", "workflow_id": self.ROOT, "attempt": 1, "status": gap,
            "gaps_addressed": ["a gap"] if gap == "ran" else [], "claims": [], "remaining_unknowns": [],
        }, "Gap fill notes for the fixture."))
        self.mock.set_beads(
            *self.loop_beads(self.DEEP_LOOP, "revise-dossier", {"research_review.verdict": verdict}, wrapped=True),
            bead(self.ROOT, metadata={
                "gc.research.artifact_root": str(art), "gc.research.depth": "deep", "gc.research.slug": "fixture",
                "gc.research.approved_dossier_sha256": self.digest if approved_sha is None else approved_sha,
            }),
        )

    def test_a_skipped_gap_fill_with_two_approved_reviews_approves(self):
        self.arrange()
        self.assertExit(self.gate("research"), 0)
        record = self.approval(self.art, "research")
        self.assertEqual((record["verdict"], record["approved_blob_sha256"]), ("approved", self.digest))

    def test_a_revised_dossier_cannot_approve_itself(self):
        self.arrange(gap="ran")
        self.assertExit(self.gate("research"), 1, "needs an independent review")
        self.arrange("iterate", gap="ran", approved_sha="")
        self.assertExit(self.gate("research"), 1, "research_review.verdict=iterate")
        self.arrange("blocked", gap="ran", approved_sha="")
        self.assertExit(self.gate("research"), 1)
        self.assertEqual(self.approval(self.art, "research")["verdict"], "blocked")

    def test_the_digest_and_both_reviews_must_match(self):
        self.arrange(approved_sha="0" * 64)
        self.assertExit(self.gate("research"), 1, "dossier digest mismatch")
        self.arrange(review={"attempt": 2})
        self.assertExit(self.gate("research"), 1, "attempt 2 does not match")


class BugfixApproval(ReviewCase):
    def test_owner_outcome_and_fix_green_evidence_are_required(self):
        repo = self.repo()
        base = repo.head()
        head = repo.commit({"app.py": "x = 1\n"}, "fix")
        art = self.mock.root / "bugfix"
        self.mock.set_beads(
            bead("dr-check", metadata={
                "gc.root_bead_id": self.ROOT, "gc.step_ref": "compound-bugfix.review-and-receipt",
                "gc.step_id": "review-and-receipt",
            }),
            bead("dr-owner-it", status="closed", metadata={
                "gc.root_bead_id": self.ROOT, "gc.step_ref": "compound-bugfix.review-and-receipt.iteration.1",
                "gc.step_id": "review-and-receipt", "gc.outcome": "pass",
            }),
            bead(self.ROOT, metadata={
                "gc.work_dir": str(repo.path), "gc.bugfix.artifact_root": str(art),
                "gc.bugfix.base_sha": base, "gc.bugfix.head_sha": head,
            }),
        )
        self.assertExit(self.gate("bugfix"), 1, "no fix-green verification evidence")
        record = {
            "schema": "gc.evidence.verify.v1", "workflow_id": self.ROOT, "mode": "fix-green", "status": "pass",
            "base_sha": base, "candidate_sha": head, "commands": [], "repro": {"file": "t.py"},
        }
        write_json(art / "evidence/checks/verify-fix-green-dr-fix-attempt-1.json", record)
        self.assertExit(self.gate("bugfix"), 0)
        self.assertEqual(self.approval(art, "bugfix")["verified_sha"], head)


class ReviewLaneTools(ReviewCase):
    def setUp(self):
        super().setUp()
        self.repo_ = self.repo()
        self.art = self.mock.root / "art"
        self.base = self.repo_.head()

    def test_v10_path_rules_apply_to_compact_diffs(self):
        head = self.repo_.commit({"guard.py": "a = 1\n", "api.py": "b = 1\n", "retry.py": "c = 1\n"}, "small")
        manifest = self.select(self.art, self.repo_, head, "--base-sha", self.base)
        self.assertLess(manifest["executable_lines"], 50)
        for lane in ("correctness", "gap-analysis", "security", "api-contract", "reliability"):
            self.assertIn(lane, manifest["required_lanes"])
        for lane in ("maintainability", "adversarial", "performance", "data-migration"):
            self.assertIn(lane, manifest["skipped_lanes"])

    def test_v11_mechanics_rejects_unbound_and_unselected_lanes(self):
        head = self.repo_.commit({"app.py": "a = 1\n"}, "small")
        manifest = self.select(self.art, self.repo_, head, "--base-sha", self.base)
        directory = self.art / "evidence/review/implementation/attempt-1"
        for lane in manifest["required_lanes"]:
            write_lane(directory, lane, manifest)
        mechanics = lambda: self.ops("findings-mechanics", *self.bind(self.art, manifest))
        self.assertExit(mechanics(), 0)
        for label, lane, changes, message in (
            ("skipped", "performance", {}, "lane 'performance' was skipped"),
            ("unknown", "astrology", {}, "is not in the lanes manifest"),
            ("workflow", "correctness", {"workflow_id": "other"}, "workflow_id 'other'"),
            ("attempt", "correctness", {"attempt": 2}, "attempt 2 does not match"),
            ("commit", "correctness", {"reviewed_sha": SHA_B}, "reviewed_sha"),
        ):
            with self.subTest(label):
                path = write_lane(directory, lane, manifest, **changes)
                self.assertExit(mechanics(), 1, message)
                path.unlink()
                if lane in manifest["required_lanes"]:
                    write_lane(directory, lane, manifest)
        args = self.bind(self.art, manifest)
        del args[2:4]
        self.assertExit(self.ops("findings-mechanics", *args), 1, "--manifest is required")

    def test_r1_skipped_lanes_carry_their_open_findings(self):
        head = self.repo_.commit({"retry.py": "a = 1\n"}, "one")
        first = self.select(self.art, self.repo_, head, "--base-sha", self.base)
        directory = self.art / "evidence/review/implementation"
        for lane in first["required_lanes"]:
            write_lane(directory / "attempt-1", lane, first,
                       [code_finding("retry.py")] if lane == "reliability" else [])
        self.assertExit(self.ledger(self.art, first), 0)

        later = self.repo_.commit({"app.py": "b = 2\n"}, "two")
        second = self.select(self.art, self.repo_, later, "--base-sha", head, attempt=2)
        # A lane with an unresolved blocking finding from attempt 1 must stay required so it can clear it.
        self.assertIn("reliability", second["required_lanes"])
        # If a manifest nonetheless skips that lane, review-ledger still carries the blocker forward.
        forced_manifest = dict(second)
        forced_manifest["required_lanes"] = [l for l in second["required_lanes"] if l != "reliability"]
        forced_manifest["skipped_lanes"] = [*second["skipped_lanes"], "reliability"]
        write_json(directory / "attempt-2/lanes-manifest.json", forced_manifest)
        for lane in forced_manifest["required_lanes"]:
            write_lane(directory / "attempt-2", lane, forced_manifest)
        # A stale file of the skipped lane neither resolves nor re-raises anything.
        write_lane(directory / "attempt-2", "reliability", forced_manifest)
        self.assertExit(self.ledger(self.art, forced_manifest), 0)
        ledger = json.loads((directory / "attempt-2/ledger.json").read_text())
        self.assertEqual((ledger["open_blocking"], ledger["verdict"]), (1, "changes_required"))
        carried = ledger["findings"][0]
        self.assertEqual((carried["status"], carried["carried_forward"], carried["carried_forward_reason"]),
                         ("open", True, "unresolved_from_skipped_lane"))
        output = directory / "attempt-2/ledger.json"
        self.assertExit(self.ops("review-ledger", *self.bind(self.art, forced_manifest), "--max-attempts", "4",
                                 "--output", output), 1, "requires --prior-ledger")

    def test_r3_an_attempt_directory_never_mixes_attempts_or_commits(self):
        head = self.repo_.commit({"app.py": "a = 1\n"}, "one")
        first = self.select(self.art, self.repo_, head)
        write_lane(self.art / "evidence/review/implementation/attempt-1", "correctness", first)
        self.select(self.art, self.repo_, head)  # a rerun of the same attempt and commit is fine
        later = self.repo_.commit({"app.py": "a = 2\n"}, "two")
        again = ["select-lanes", "--repo", self.repo_.path, "--workflow-id", self.ROOT, "--attempt", "1",
                 "--artifact-root", self.art, "--head-sha", later]
        self.assertExit(self.ops(*again), 1, "records candidate_sha")
        stale = self.art / "evidence/review/implementation/attempt-2"
        write_json(stale / "correctness.json", {"attempt": 1})
        again[again.index("--attempt") + 1] = "2"
        self.assertExit(self.ops(*again), 1, "belongs to attempt 1")

    def test_r3_a_failing_delta_diff_is_never_swallowed(self):
        head = self.repo_.commit({"app.py": "a = 1\n"}, "one")
        proc = self.ops("select-lanes", "--repo", self.repo_.path, "--workflow-id", self.ROOT, "--attempt", "1",
                        "--artifact-root", self.art, "--base-sha", SHA_B, "--head-sha", head)
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("git diff", proc.stderr)
        self.assertFalse((self.art / "evidence/review/implementation/attempt-1/lanes-manifest.json").exists())


def research_review(stage: str, digest: str, **changes) -> str:
    return front_matter({
        "schema": "research.review.v1", "workflow_id": "dr-root", "attempt": 1, "stage": stage, "status": "approved",
        "dossier_sha256": digest, "blocking_gaps": [], "unverified_claims": [], **changes,
    }, "Spot-checked every citation.")


# --- research and docs-sweep artifact checks ---------------------------------


def front_matter(data: dict, body: str) -> str:
    return f"---\n{yaml.safe_dump(data, sort_keys=False)}---\n{body}"


DOSSIER_SECTIONS = (
    "Executive Summary", "Verified Findings & Evidence", "Analysis & Synthesis",
    "Caveats, Limitations & Related Context", "Open Unknowns & Assumptions", "Sources & Citations",
)


GRILL_SECTIONS = (
    "Executive Summary", "Verified Findings & Evidence", "Decision Matrix",
    "Risks, Constraints & Non-Goals", "Open Unknowns & Assumptions", "Sources & Citations",
)


def dossier(depth: str, mode: str = "report", sections=None, **front) -> str:
    sections = sections or (GRILL_SECTIONS if mode == "grill-me" else DOSSIER_SECTIONS)
    body = "".join(f"## {s}\n\nEnough fixture content to count.\n\n" for s in sections)
    data = {
        "schema": "research.dossier.v1", "topic": "fixture", "depth": depth,
        "output_mode": mode, "slug": "fixture", "sources_count": 1,
    }
    if mode == "grill-me":
        data["decision_points"] = [
            {"id": "DP-1", "title": "Pick", "options": ["A", "B"], "recommendation": "A"}
        ]
    return front_matter({**data, **front}, body)


PROSE = "Fixture prose that is comfortably longer than the minimum body length. " * 2


def research_documents() -> dict[str, tuple[str, dict, str]]:
    """schema -> (file name, a valid front matter, one change that must be refused)."""
    claim = {"claim": "it works", "confidence": "high", "source": "src/app.py:3"}
    return {
        "research.scope.v1": ("scope.md", {
            "topic": "fixture", "depth": "light", "output_mode": "report", "slug": "fixture",
            "questions": ["how?"], "spike_needed": False,
        }, {"spike_needed": True}),
        "research.evidence.v1": ("evidence.md", {
            "lane": "light-hybrid", "depth": "light", "claims": [claim], "unknowns": [],
        }, {"claims": [{**claim, "source": "trust me"}]}),
        "research.spike.v1": ("spike.md", {
            "status": "skipped", "hypothesis": "", "verdict": "skipped",
        }, {"verdict": "confirmed"}),
        "research.gap_fill.v1": ("gap-fill.md", {
            "workflow_id": "dr-root", "attempt": 1, "status": "ran", "gaps_addressed": ["a gap"], "claims": [], "remaining_unknowns": [],
        }, {"status": "skipped"}),
    }


class ResearchCheck(MockCase):
    def arrange(self, depth: str, schema: str, artifact: str, **step):
        self.artifacts = self.mock.root / "research"
        self.mock.set_beads(
            bead("dr-check", metadata={
                "gc.root_bead_id": "dr-root", "gc.research.schema": schema,
                "gc.research.artifact_file": artifact, **step,
            }),
            bead("dr-root", metadata={
                "gc.research.artifact_root": str(self.artifacts), "gc.research.depth": depth,
                "gc.research.output_mode": "report", "gc.research.slug": "fixture",
                "gc.research.run_spike": "auto",
            }),
        )

    def test_every_intermediate_schema(self):
        for schema, (name, valid, breakage) in research_documents().items():
            with self.subTest(schema=schema, expect="pass"):
                self.arrange("light", schema, name)
                self.write(self.artifacts / name, front_matter({"schema": schema, **valid}, PROSE))
                self.assertExit(self.check("research-check.sh"), 0)
            with self.subTest(schema=schema, expect="fail"):
                self.write(self.artifacts / name, front_matter({"schema": schema, **valid, **breakage}, PROSE))
                self.assertExit(self.check("research-check.sh"), 1, "VALIDATION FAILED")
            (self.artifacts / name).unlink()  # a later schema would read scope.md

    def test_grill_me_dossier_needs_a_decision_matrix(self):
        self.arrange("light", "research.dossier.v1", "dossier.md")
        self.mock.set_beads(self.mock.bead("dr-check"), bead("dr-root", metadata={
            **self.mock.bead("dr-root")["metadata"], "gc.research.output_mode": "grill-me",
        }))
        self.write(self.artifacts / "dossier.md", dossier("light", "grill-me"))
        self.assertExit(self.check("research-check.sh"), 0)
        self.write(self.artifacts / "dossier.md", dossier("light", "grill-me", sections=DOSSIER_SECTIONS))
        self.assertExit(self.check("research-check.sh"), 1, "Decision Matrix")

    def arrange_light_verify(self, **step):
        """light-verify is the one research review whose check also records the approval."""
        self.arrange("light", "research.review.v1", "review-light.md", **{
            "gc.research.review_stage": "light-verify", "gc.step_ref": "research.light-verify",
            "gc.step_id": "light-verify", **step,
        })
        root = self.mock.bead("dr-root")
        path = self.artifacts / "dossier.md"
        if path.is_file():
            root["metadata"]["gc.research.approved_dossier_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.mock.set_beads(self.mock.bead("dr-check"), root, bead("dr-verify", status="closed", metadata={
            "gc.root_bead_id": "dr-root", "gc.step_ref": "research.light-verify.iteration.1",
            "gc.step_id": "light-verify", "gc.outcome": "pass",
        }))

    def test_light_verify_also_validates_the_dossier(self):
        path = self.write(self.mock.root / "research" / "dossier.md", dossier("light", sources_count=0))
        self.arrange_light_verify(**{"gc.research.also_validate_dossier": "true"})
        self.write(self.artifacts / "review-light.md",
                   research_review("light-verify", hashlib.sha256(path.read_bytes()).hexdigest()))
        self.assertExit(self.check("research-check.sh"), 1, "sources_count")

    def test_light_verify_records_the_single_pass_approval(self):
        path = self.write(self.mock.root / "research" / "dossier.md", dossier("light"))
        self.arrange_light_verify()
        self.write(self.artifacts / "review-light.md",
                   research_review("light-verify", hashlib.sha256(path.read_bytes()).hexdigest()))
        self.assertExit(self.check("research-check.sh"), 0)
        record = json.loads((self.artifacts / "evidence/review/research/attempt-1/approval.json").read_text())
        self.assertEqual((record["verdict"], record["owner_step_id"], record["approved_blob_sha256"]),
                         ("approved", "dr-verify", hashlib.sha256(path.read_bytes()).hexdigest()))

    def test_gap_fill_may_be_skipped_only_after_two_current_approvals(self):
        path = self.write(self.mock.root / "research" / "dossier.md", dossier("deep"))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self.arrange("deep", "research.gap_fill.v1", "gap-fill.md")
        self.write(self.artifacts / "gap-fill.md", front_matter({
            "schema": "research.gap_fill.v1", "workflow_id": "dr-root", "attempt": 1, "status": "skipped",
            "gaps_addressed": [], "claims": [], "remaining_unknowns": [],
        }, PROSE))
        reviews = {"fact-check": "review-fact-check.md", "adversarial-critique": "review-adversarial.md"}

        def write_reviews(**changes):
            for stage, name in reviews.items():
                self.write(self.artifacts / name, research_review(stage, digest, **(changes if stage == "fact-check" else {})))

        write_reviews()
        self.assertExit(self.check("research-check.sh"), 0)
        for label, changes, message in (
            ("gaps", {"status": "gaps_found", "blocking_gaps": ["g"]}, "requires status 'approved'"),
            ("claims", {"unverified_claims": ["c"]}, "unverified_claims is non-empty"),
            ("attempt", {"attempt": 2}, "attempt 2 does not match"),
            ("workflow", {"workflow_id": "other"}, "workflow_id 'other'"),
            ("digest", {"dossier_sha256": "0" * 64}, "dossier_sha256 mismatch"),
        ):
            with self.subTest(label):
                write_reviews(**changes)
                self.assertExit(self.check("research-check.sh"), 1, "skipped gap-fill needs an approved", message)
        write_reviews()
        (self.artifacts / "review-adversarial.md").unlink()
        self.assertExit(self.check("research-check.sh"), 1, "does not exist")

    def test_revise_dossier_may_not_approve_its_own_revision(self):
        self.arrange("deep", "research.dossier.v1", "dossier.md", **{
            "gc.step_ref": "deep-review.revise-dossier", "gc.step_id": "deep-review.revise-dossier",
        })
        self.write(self.artifacts / "dossier.md", dossier("deep"))
        self.write(self.artifacts / "gap-fill.md", "---\nstatus: ran\n---\nRan.\n")
        check, root = self.mock.bead("dr-check"), self.mock.bead("dr-root")

        def arrange(verdict, **root_meta):
            self.mock.set_beads(check, {**root, "metadata": {**root["metadata"], **root_meta}},
                                bead("dr-revise", status="closed", metadata={
                                    "gc.root_bead_id": "dr-root", "gc.step_ref": "deep-review.revise-dossier.iteration.1",
                                    "research_review.verdict": verdict,
                                }))

        arrange("iterate")
        self.assertExit(self.check("research-check.sh"), 0)
        arrange("approved")
        self.assertExit(self.check("research-check.sh"), 1, "may not approve its own revision")
        arrange("iterate", **{"gc.research.approved_dossier_sha256": "0" * 64})
        self.assertExit(self.check("research-check.sh"), 1, "must not write")

    def test_survives_one_transient_read_failure(self):
        self.arrange("light", "research.dossier.v1", "dossier.md")
        self.write(self.artifacts / "dossier.md", dossier("light"))
        self.mock.set_state(fail={"bd show": 1})
        proc = self.check("research-check.sh")
        self.assertEqual(proc.returncode, 0, "research-check.sh: one failed bead read fails the gate "
                         f"and spends an attempt\n{proc.stderr}")

    def test_light_and_deep_dossiers_pass(self):
        for depth in ("light", "deep"):
            with self.subTest(depth=depth):
                self.arrange(depth, "research.dossier.v1", "dossier.md")
                self.write(self.artifacts / "dossier.md", dossier(depth))
                self.assertExit(self.check("research-check.sh"), 0)

    def test_depth_mismatch_fails(self):
        self.arrange("deep", "research.dossier.v1", "dossier.md")
        self.write(self.artifacts / "dossier.md", dossier("light"))
        self.assertExit(self.check("research-check.sh"), 1, "depth mismatch")

    def test_review_is_bound_to_the_dossier_digest(self):
        path = self.write(self.mock.root / "research" / "dossier.md", dossier("light"))
        self.arrange_light_verify(**{"gc.research.require_approved": "true"})
        self.write(self.artifacts / "review-light.md",
                   research_review("light-verify", hashlib.sha256(path.read_bytes()).hexdigest()))
        self.assertExit(self.check("research-check.sh"), 0)
        path.write_text(path.read_text() + "\nEdited after review.\n")
        self.assertExit(self.check("research-check.sh"), 1, "dossier_sha256 mismatch")


class DocsSweepCheck(MockCase):
    def edit_fixture(self, commits: list[dict[str, str]] | None = None, rename: tuple[str, str] | None = None):
        repo = self.repo()
        repo.commit({"docs/a.md": "a\n", "docs/b.md": "b\n", "src.py": "x = 1\n"}, "base files")
        base = repo.head()
        for index, files in enumerate(commits or []):
            repo.commit(files, f"edit {index}")
        if rename:
            repo.git("mv", *rename)
            repo.git("commit", "-q", "-m", "rename")
        head = repo.head()
        summary = self.write(self.mock.root / "summary.md", front_matter({
            "schema": "docs-sweep.edit.v1", "commit_sha": head, "owned_files": ["docs/a.md"],
            "checks": {"loss_check": "pass", "fact_check": "pass", "links_and_fences": "pass"},
        }, "Summary.\n"))
        self.edit_repo = repo
        self.mock.set_beads(
            bead("dr-check", metadata={"gc.root_bead_id": "dr-root", "gc.docs_sweep.schema": "docs-sweep.edit.v1"}),
            bead("dr-root", metadata={"gc.input_convoy_id": "dr-unit"}),
            bead("dr-unit", issue_type="convoy", metadata={
                "gc.synthetic_kind": "drain-unit-convoy", "gc.drain_member_id": "dr-anchor",
            }),
            bead("dr-anchor", metadata={
                "work_dir": str(repo.path), "owned_files": "docs/a.md", "commit_sha": head,
                "summary_path": str(summary), "base_sha": base,
            }),
        )

    def gate(self):
        return self.check("docs-sweep-check.sh", GC_RIG_ROOT=str(self.edit_repo.path))

    def test_owned_edit_passes(self):
        self.edit_fixture(commits=[{"docs/a.md": "better\n"}])
        self.assertExit(self.gate(), 0)

    def test_unowned_file_in_an_intermediate_commit_fails(self):
        # The second commit reverts it, so the net diff alone would look clean.
        self.edit_fixture(commits=[{"docs/a.md": "better\n", "src.py": "x = 2\n"}, {"src.py": "x = 1\n"}])
        self.assertExit(self.gate(), 1, "modified unowned files", "src.py")

    def test_rename_out_of_the_owned_paths_fails(self):
        self.edit_fixture(rename=("docs/a.md", "docs/moved.md"))
        self.assertExit(self.gate(), 1, "docs/moved.md")

    def plan_fixture(self, *batches: list[str]):
        repo = self.repo()
        repo.commit({"docs/a.md": "a\n", "docs/b.md": "b\n", "docs/c.md": "c\n",
                     "docs/archive/old.md": "o\n", "plans/p.md": "p\n"}, "docs")
        units = [
            {"id": f"EDIT-{n:02d}", "title": "Tighten", "files": files}
            for n, files in enumerate(batches, 1)
        ]
        plan = front_matter(
            {"schema": "docs-sweep.plan.v1", "mode": "full", "edit_units": units},
            "".join(f"### {u['id']}: Tighten\n" for u in units),
        )
        self.write(repo.path / "plans" / "sweep-plan.md", plan)
        self.mock.set_beads(
            bead("dr-check", metadata={"gc.root_bead_id": "dr-root", "gc.docs_sweep.schema": "docs-sweep.plan.v1"}),
            bead("dr-root", metadata={"gc.docs_sweep.plan_path": "plans/sweep-plan.md"}),
        )
        return self.check("docs-sweep-check.sh", GC_RIG_ROOT=str(repo.path))

    def test_plan_batches_are_capped_at_two_files(self):
        self.assertExit(self.plan_fixture(["docs/a.md", "docs/b.md"]), 0)

    def test_oversized_plan_batch_fails(self):
        self.assertExit(self.plan_fixture(["docs/a.md", "docs/b.md", "docs/c.md"]), 1, "1 to 2 file")

    def test_plan_boundaries(self):
        for label, batches, message in (
            ("shared file", (["docs/a.md"], ["docs/a.md"]), "multiple edit units"),
            ("archive", (["docs/archive/old.md"],), "immutable"),
            ("plans", (["plans/p.md"],), "excluded"),
            ("not markdown", (["docs/nope.py"],), "only Markdown"),
            ("escape", (["../x.md"],), "repo-relative"),
        ):
            with self.subTest(label):
                self.assertExit(self.plan_fixture(*batches), 1, message)

    def synthesis_fixture(self, root_verdict: str, inputs: dict | None = None, launcher_sha=False, **front):
        sweep = self.repo(Path(tempfile.mkdtemp(prefix="sweep-", dir=self.mock.root)))
        head = sweep.commit({"docs/a.md": "better\n"}, "edit")
        launcher = self.repo(Path(tempfile.mkdtemp(prefix="launch-", dir=self.mock.root)))
        binding = {"workflow_id": "dr-root", "attempt": 1, "reviewed_sha": head}
        paths = {}
        for stage in ("fact-check", "loss-and-style-check", "synthesize-review"):
            data = {
                "schema": "docs-sweep.review.v1", "stage": stage, "verdict": "pass", **binding,
                "blocking_count": 0, "non_blocking_count": 0, "findings": [],
            }
            data.update(front if stage == "synthesize-review" else (inputs or {}).get(stage, {}))
            if launcher_sha and stage == "synthesize-review":
                data["reviewed_sha"] = launcher.head()
            paths[stage] = self.write(self.mock.root / f"{stage}.md", front_matter(data, "Notes.\n"))
        self.mock.set_beads(
            bead("dr-check", metadata={
                "gc.root_bead_id": "dr-root", "gc.docs_sweep.schema": "docs-sweep.review.v1",
                "gc.docs_sweep.artifact_path_key": "gc.docs_sweep.review_synthesis_path",
                "gc.docs_sweep.review_stage": "synthesize-review",
                "gc.scope_ref": "review-loop.iteration.1",
            }),
            bead("dr-root", metadata={
                "gc.docs_sweep.review_synthesis_path": str(paths["synthesize-review"]),
                "gc.docs_sweep.fact_check_path": str(paths["fact-check"]),
                "gc.docs_sweep.loss_style_path": str(paths["loss-and-style-check"]),
                "gc.docs_sweep.worktree": str(sweep.path),
                "gc.docs_sweep.review_verdict": root_verdict,
            }),
        )
        return self.check("docs-sweep-check.sh", GC_RIG_ROOT=str(launcher.path))

    def test_synthesis_verdict_must_match_the_root(self):
        for root_verdict, code in (("pass", 0), ("needs-fixes", 1), ("", 1)):
            with self.subTest(root_verdict=root_verdict):
                self.assertExit(self.synthesis_fixture(root_verdict), code)

    def test_a5_synthesis_is_bound_to_the_attempt_and_the_sweep_head(self):
        for label, kwargs, message in (
            ("launcher head", {"launcher_sha": True}, "does not match the sweep worktree HEAD"),
            ("attempt", {"attempt": 2}, "attempt 2 does not match"),
            ("workflow", {"workflow_id": "other"}, "workflow_id 'other'"),
            ("stale input", {"inputs": {"fact-check": {"attempt": 2}}}, "synthesis input"),
            ("input sha", {"inputs": {"loss-and-style-check": {"reviewed_sha": SHA_B}}}, "synthesis input"),
        ):
            with self.subTest(label):
                self.assertExit(self.synthesis_fixture("pass", **kwargs), 1, message)


# --- worker wrappers and hooks -----------------------------------------------

SUMMARY = "implemented the fixture change and verified it"


class WorkerCase(MockCase):
    def claim(self, **metadata):
        self.mock.set_beads(
            bead("dr-step", status="in_progress", assignee=self.mock.session_id,
                 metadata={"gc.root_bead_id": "dr-root", **metadata}),
            bead("dr-root", metadata={"gc.kind": "workflow"}),
        )
        counters = f"/tmp/gc-stop-nudge-{self.mock.session_id}-*"
        self.addCleanup(lambda: [os.unlink(p) for p in glob.glob(counters)])

    def hook(self, name: str, payload: dict, **env):
        return self.script(name, stdin=json.dumps(payload), **env)


class FinishWork(WorkerCase):
    WORKER: dict[str, str] = {"GC_TEMPLATE": "demo-rig/demo.ce-work"}  # noqa: RUF012

    def finish(self, *args, cwd=None, **env):
        return self.script("finish-work", *args, cwd=cwd, **{**self.WORKER, **env})

    def test_outcome_is_required(self):
        self.claim()
        self.assertExit(self.finish(SUMMARY), 2, "--outcome")
        self.assertEqual(self.mock.bead("dr-step")["status"], "in_progress")

    def test_short_summary_is_refused(self):
        self.claim()
        self.assertExit(self.finish("--outcome", "pass", "done"), 2, ">= 15 chars")

    def test_bead_id_argument_is_refused(self):
        self.claim()
        self.assertExit(self.finish("--outcome", "pass", "dr-step"), 2, "does not take a bead ID")

    def test_commit_owning_role_needs_a_git_worktree(self):
        self.claim(**{"gc.step.required_checks": "clean_git"})
        self.assertExit(self.finish("--outcome", "pass", SUMMARY, GC_WORK_DIR=str(self.mock.root)), 1, "git worktree")
        self.assertEqual(self.mock.bead("dr-step")["status"], "in_progress")

    def test_dirty_tree_blocks_unless_allowed(self):
        self.claim(**{"gc.step.required_checks": "clean_git"})
        repo = self.repo()
        repo.write("untracked.txt", "x")
        self.assertExit(self.finish("--outcome", "pass", SUMMARY, cwd=repo.path, GC_WORK_DIR=str(repo.path)), 1, "uncommitted changes")
        self.assertExit(self.finish("--allow-dirty", "--outcome", "pass", SUMMARY, cwd=repo.path, GC_WORK_DIR=str(repo.path)), 0)

    def test_clean_tree_records_metadata_and_closes(self):
        self.claim()
        repo = self.repo()
        proc = self.finish(
            "--outcome", "pass", "--meta", "code_review.verdict=done", SUMMARY,
            cwd=repo.path, GC_WORK_DIR=str(repo.path),
        )
        self.assertExit(proc, 0, "Closed dr-step")
        step = self.mock.bead("dr-step")
        self.assertEqual(step["status"], "closed")
        self.assertEqual(step["close_reason"], SUMMARY)
        self.assertEqual(step["metadata"]["gc.outcome"], "pass")
        self.assertEqual(step["metadata"]["code_review.verdict"], "done")

    def test_non_committing_role_needs_no_repository(self):
        self.claim()
        proc = self.finish("--outcome", "skip", SUMMARY, GC_TEMPLATE="demo-rig/demo.run-operator")
        self.assertExit(proc, 0)
        self.assertEqual(self.mock.bead("dr-step")["metadata"]["gc.outcome"], "skipped")

    def test_conflicting_outcome_metadata_is_refused(self):
        self.claim()
        self.assertExit(self.finish("--outcome", "pass", "--meta", "gc.outcome=fail", SUMMARY), 2, "conflicting")

    def test_two_claimed_steps_are_ambiguous(self):
        self.mock.set_beads(
            bead("dr-one", status="in_progress", assignee=self.mock.session_id),
            bead("dr-two", status="in_progress", assignee=self.mock.session_id),
        )
        proc = self.finish("--allow-dirty", "--outcome", "pass", SUMMARY)
        self.assertExit(proc, 1, "ambiguous")

    def test_unreadable_git_status_is_not_treated_as_clean(self):
        self.claim(**{"gc.step.required_checks": "clean_git"})
        repo = self.repo()
        (repo.path / ".git" / "index").write_bytes(b"not an index")
        self.assertExit(
            self.finish("--outcome", "pass", SUMMARY, cwd=repo.path, GC_WORK_DIR=str(repo.path)),
            1, "git status failed",
        )
        self.assertEqual(self.mock.bead("dr-step")["status"], "in_progress")

    def test_current_bead_ignores_control_and_container_beads(self):
        mine = {"status": "in_progress", "assignee": self.mock.session_id}
        self.mock.set_beads(
            bead("dr-root", issue_type="molecule", **mine),
            bead("dr-ctl", metadata={"gc.kind": "scope-check"}, **mine),
            bead("dr-step", **mine),
        )
        proc = self.script("current-bead", "--id")
        self.assertExit(proc, 0)
        self.assertEqual(proc.stdout.strip(), "dr-step")

    def test_a_failed_query_changes_nothing(self):
        self.claim()
        self.mock.set_state(fail={"bd list": 1})
        self.assertExit(self.finish("--allow-dirty", "--outcome", "pass", SUMMARY), 1, "could not query")
        self.assertEqual(self.mock.bead("dr-step")["status"], "in_progress")

    def test_finish_and_block_guard_with_status_and_assignee(self):
        self.claim()
        self.assertExit(self.script("block-work", "waiting on review"), 0)
        block_updates = self.mock.bd_calls("update")
        self.assertTrue(
            any("--if-status=in_progress" in call and any(a.startswith("--if-assignee=") for a in call) for call in block_updates),
            block_updates,
        )
        self.assertExit(self.finish("--allow-dirty", "--outcome", "pass", SUMMARY), 0)
        finish_updates = self.mock.bd_calls("update")
        self.assertGreaterEqual(len(finish_updates), 2)
        self.assertIn("--if-status=in_progress", finish_updates[-1])
        self.assertTrue(any(a.startswith("--if-assignee=") for a in finish_updates[-1]), finish_updates[-1])


# --- mandatory anchor completion (B1-B6) --------------------------------------


class AnchorCompletion(MockCase):
    """close-anchor runs its fixed pre-checks and closes only a verified, unambiguous anchor."""

    PRE = "docs-sweep-check.sh,repo-guard-check.sh"

    def arrange(self, *, step=None, root=None, anchor=None, extra=()):
        self.git_repo = self.repo()
        base = self.git_repo.commit({"docs/a.md": "a\n"}, "base files")
        self.head = self.git_repo.commit({"docs/a.md": "better\n"}, "edit")
        self.art = self.mock.root / "art"
        summary = self.write(self.mock.root / "summary.md", front_matter({
            "schema": "docs-sweep.edit.v1", "commit_sha": self.head, "owned_files": ["docs/a.md"],
            "checks": {"loss_check": "pass", "fact_check": "pass", "links_and_fences": "pass"},
        }, "Summary.\n"))
        anchor = dict(anchor or {})
        fields = {key: anchor.pop(key) for key in ("status", "labels") if key in anchor}
        self.mock.set_beads(
            bead("ca-step", metadata={
                "gc.root_bead_id": "ca-root", "gc.transition.action": "close-anchor",
                "gc.transition.mode": "docs-sweep", "gc.docs_sweep.schema": "docs-sweep.edit.v1", **(step or {}),
            }),
            bead("ca-root", metadata={"gc.input_convoy_id": "ca-unit", **(root or {})}),
            bead("ca-unit", issue_type="convoy", metadata={
                "gc.synthetic_kind": "drain-unit-convoy", "gc.drain_member_id": "ca-anchor",
            }),
            bead("ca-anchor", metadata={
                "work_dir": str(self.git_repo.path), "owned_files": "docs/a.md", "commit_sha": self.head,
                "summary_path": str(summary), "base_sha": base, "gc.docs_sweep.artifact_root": str(self.art), **anchor,
            }, **fields),
            *extra,
        )

    def close(self):
        return self.check("transition.sh", "ca-step", GC_RIG_ROOT=str(self.git_repo.path))

    def anchor(self):
        record = self.mock.bead("ca-anchor")
        return record["status"], record["metadata"].get("gc.outcome")

    def evidence_path(self) -> Path:
        return self.art / "evidence" / "checks" / "anchor-ca-step-attempt-1.json"

    def test_verified_anchor_closes_before_the_pass_stamp(self):
        self.arrange()
        self.assertExit(self.close(), 0, "running pre-check docs-sweep-check.sh", "running pre-check repo-guard-check.sh")
        self.assertEqual(self.anchor(), ("closed", "pass"))
        record = json.loads(self.evidence_path().read_text())
        self.assertEqual(
            (record["schema"], record["anchor_id"], record["candidate_sha"]),
            ("gc.evidence.anchor_checks.v1", "ca-anchor", self.head),
        )
        self.assertEqual(self.mock.bead("ca-anchor")["metadata"]["gc.anchor.completion_evidence"], str(self.evidence_path()))
        writes = [a for a in self.mock.calls("gc") if a[:1] == ["bd"] and a[1] != "show" and a[2] == "ca-anchor"]
        self.assertEqual([a[1] for a in writes], ["update", "close", "update"])
        self.assertIn("--if-status=open", writes[0])
        self.assertIn("gc.outcome=pass", writes[2])

    def test_step_metadata_cannot_drop_or_reorder_the_mandatory_checks(self):
        for value, expected in (
            ("", "pre_checks is empty"),
            (" , ", "pre_checks is empty"),
            (True, "pre_checks is non-string"),
            (7, "pre_checks is non-string"),
            (["docs-sweep-check.sh"], "pre_checks is non-string"),
            (self.PRE + "\n", "pre_checks is multi-line"),
            ("docs-sweep-check.sh,\rrepo-guard-check.sh", "pre_checks is multi-line"),
            ("repo-guard-check.sh", "omit mandatory docs-sweep-check.sh"),
            ("docs-sweep-check.sh", "omit mandatory repo-guard-check.sh"),
            ("repo-guard-check.sh,docs-sweep-check.sh", "alter the mandatory order"),
        ):
            with self.subTest(value=value):
                self.arrange(step={"gc.transition.pre_checks": value})
                proc = self.close()
                self.assertExit(proc, 1, expected)
                self.assertNotIn("running pre-check", proc.stdout)
                self.assertEqual(self.anchor(), ("open", None))

    def test_the_full_list_with_extra_checks_is_accepted(self):
        self.arrange(step={"gc.transition.pre_checks": "docs-sweep-check.sh, docs-sweep-check.sh, repo-guard-check.sh"})
        self.assertExit(self.close(), 0)
        self.assertEqual(self.anchor(), ("closed", "pass"))

    def test_a_missing_or_unknown_mode_is_refused(self):
        for mode in ("", "generic", "docs_sweep"):
            with self.subTest(mode=mode):
                self.arrange(step={"gc.transition.mode": mode})
                self.assertExit(self.close(), 1, "requires gc.transition.mode=build|docs-sweep")
                self.assertEqual(self.anchor(), ("open", None))

    def test_a_failing_mandatory_check_leaves_the_anchor_open(self):
        self.arrange(anchor={"owned_files": "docs/other.md"})
        self.assertExit(self.close(), 1, "pre-check docs-sweep-check.sh failed")
        self.assertEqual(self.anchor(), ("open", None))

    def test_conflicting_or_absent_anchor_sources_are_refused(self):
        self.arrange(root={"gc.source_anchor_id": "ca-other"}, extra=(bead("ca-other"),))
        self.assertExit(self.close(), 1, "conflicting source anchors")
        self.assertEqual(self.anchor(), ("open", None))
        self.assertEqual(self.mock.bead("ca-other")["status"], "open")

    def test_failed_held_or_unverified_closed_anchors_are_refused(self):
        for anchor, expected in (
            ({"status": "failed"}, "cannot be completed"),
            ({"labels": ["hold:mayor"]}, "holds=hold:mayor"),
            ({"status": "in_progress"}, "expected open"),
            ({"status": "closed"}, "closed without verified completion"),
            ({"status": "closed", "gc.outcome": "fail"}, "closed without verified completion"),
            ({"status": "closed", "gc.anchor.completion_evidence": "/elsewhere.json"}, "closed without verified completion"),
        ):
            with self.subTest(anchor=anchor):
                self.arrange(anchor=anchor)
                before = self.mock.bead("ca-anchor")
                self.assertExit(self.close(), 1, expected)
                self.assertEqual(self.mock.bead("ca-anchor"), before)

    def test_a_completed_anchor_passes_again(self):
        self.arrange()
        self.assertExit(self.close(), 0)
        self.assertExit(self.close(), 0, "already completed")

    def test_an_interrupted_completion_is_stamped_on_retry(self):
        """B5: closed but unstamped means the run died between the close and the pass stamp."""
        self.arrange()
        self.assertExit(self.close(), 0)
        self.mock.run(["gc", "bd", "update", "ca-anchor", "--unset-metadata", "gc.outcome"])
        self.assertExit(self.close(), 0, "stamped after interrupted completion")
        self.assertEqual(self.anchor(), ("closed", "pass"))

    def test_a_failed_close_leaves_no_pass_stamp(self):
        self.arrange()
        self.mock.set_state(fail={"bd close ca-anchor": 1})
        self.assertExit(self.close(), 75, "complete-anchor infra error")
        self.assertEqual(self.anchor(), ("open", None))

    def test_complete_anchor_rejects_evidence_for_another_anchor_or_commit(self):
        self.arrange()
        record = {
            "schema": "gc.evidence.anchor_checks.v1", "workflow_id": "ca-root", "anchor_id": "ca-anchor",
            "candidate_sha": self.head,
        }
        path = self.mock.root / "evidence.json"

        def complete(anchor_id="ca-anchor"):
            return self.mock.run([
                "python3", OVERLAY_SCRIPTS / "gc_ops.py", "complete-anchor", "--anchor-id", anchor_id,
                "--root-id", "ca-root", "--step-id", "ca-step", "--mode", "docs-sweep",
                "--candidate-sha", self.head, "--evidence", str(path),
            ])

        for field, value in (("anchor_id", "ca-other"), ("candidate_sha", SHA_A), ("workflow_id", "other")):
            with self.subTest(field=field):
                write_json(path, {**record, field: value})
                self.assertExit(complete(), 1, f"evidence {field}")
                self.assertEqual(self.anchor(), ("open", None))
        path.unlink()
        self.assertExit(complete(), 1, "missing evidence file")
        write_json(path, record)
        self.assertExit(complete("ca-other"), 1, "does not match the workflow's source anchor")
        self.assertExit(complete(), 0)


class RequiredStepChecks(WorkerCase):
    """finish-work runs the checks the step declares, not ones guessed from the role name."""

    def finish(self, repo, **metadata):
        self.claim(**metadata)
        return self.script(
            "finish-work", "--outcome", "pass", SUMMARY,
            cwd=repo.path, GC_WORK_DIR=str(repo.path), GC_TEMPLATE="demo-rig/demo.ce-work",
        )

    def test_only_declared_checks_run(self):
        repo = self.repo()
        repo.write("untracked.txt", "x")
        self.assertExit(self.finish(repo), 0, "Closed dr-step")
        self.assertExit(self.finish(repo, **{"gc.step.required_checks": "clean_git"}), 1, "uncommitted changes")
        self.assertEqual(self.mock.bead("dr-step")["status"], "in_progress")

    def test_an_unknown_token_fails_closed(self):
        repo = self.repo()
        self.assertExit(self.finish(repo, **{"gc.step.required_checks": "clean_git,lint"}), 1, "unknown gc.step.required_checks token 'lint'")
        self.assertEqual(self.mock.bead("dr-step")["status"], "in_progress")

    def test_formula_steps_that_commit_declare_a_clean_tree(self):
        declared = set()
        for path in sorted((PACK_DIR / "formulas").glob("*.toml")):
            data = tomllib.loads(path.read_text())
            pending = [*data.get("steps", []), *data.get("template", [])]
            while pending:
                step = pending.pop()
                pending.extend(step.get("children", []))
                if step.get("metadata", {}).get("gc.step.required_checks") == "clean_git":
                    declared.add(step["id"].removeprefix("{target}."))
        self.assertEqual(declared, {
            "implement", "implement-item", "implement-tiny", "integrate-implementation", "fix", "edit-docs",
            "fix-findings", "apply-review-findings",
        })


# --- gate engine (V1-V9) ------------------------------------------------------


GOFMT_GATE = 'command -v gofmt >/dev/null 2>&1 && out="$(gofmt -l .)" && test -z "$out"'


class GateEngine(MockCase):
    def setUp(self):
        super().setUp()
        self.git_repo = self.repo()
        self.art = self.mock.root / "art"
        self.mock.set_beads(bead("ge-root"), bead("ge-step", metadata={"gc.root_bead_id": "ge-root"}))

    def ops(self, *args):
        return self.mock.run(["python3", OVERLAY_SCRIPTS / "gc_ops.py", *args])

    def config(self, **gates: list[str]) -> str:
        body = "".join(f"{cat} = {json.dumps(cmds)}\n" for cat, cmds in gates.items())
        return self.git_repo.commit({".gc-verify.toml": f"[gates]\n{body}"}, "configure gates")

    def run_gates(self, mode="item", *extra, step="ge-step", attempt=1):
        return self.ops(
            "run-gates", "--mode", mode, "--repo", str(self.git_repo.path), "--artifact-root", str(self.art),
            "--workflow-id", "ge-root", "--step-id", step, "--attempt", str(attempt),
            "--base-sha", self.git_repo.head(), "--candidate-sha", self.git_repo.head(), *extra,
        )

    def result(self, mode="item", attempt=1) -> dict:
        return json.loads((self.art / f"evidence/checks/verify-{mode}-ge-step-attempt-{attempt}.json").read_text())

    def discover(self):
        return self.ops("discover-gates", "--repo", str(self.git_repo.path), "--format", "json")

    def test_commands_are_passed_through_unserialized(self):
        """V1: tabs and newlines inside a command survive."""
        command = "printf 'a\tb\n' >/dev/null\ntrue"
        self.config(test=[command])
        self.assertExit(self.run_gates(), 0)
        self.assertEqual([c["cmd"] for c in self.result()["commands"]], [command])

    def test_the_gofmt_gate_needs_a_working_gofmt(self):
        """V2: a missing or failing gofmt is not formatted code."""
        self.git_repo.commit({"go.mod": "module example.invalid/m\n"}, "go")
        self.assertEqual(json.loads(self.discover().stdout)["gates"]["format"]["commands"], [GOFMT_GATE])
        empty = self.mock.root / "nobin"
        empty.mkdir()
        sh = shutil.which("sh")
        self.assertNotEqual(self.mock.run([sh, "-c", GOFMT_GATE], cwd=self.git_repo.path, PATH=str(empty)).returncode, 0)
        fake = self.write(empty / "gofmt", "#!/bin/sh\nexit 1\n")
        fake.chmod(0o755)
        self.assertNotEqual(self.mock.run([sh, "-c", GOFMT_GATE], cwd=self.git_repo.path, PATH=str(empty)).returncode, 0)
        fake.write_text("#!/bin/sh\nexit 0\n")
        self.assertExit(self.mock.run([sh, "-c", GOFMT_GATE], cwd=self.git_repo.path, PATH=str(empty)), 0)

    def test_malformed_gate_config_is_a_hard_failure_not_an_infra_retry(self):
        """V3: exit 1, never 75."""
        for text in (
            "[gates\n", 'gate = ["true"]\n', '[gates]\nbuild = ["true"]\n', 'gates = ["true"]\n',
            '[gates]\ntest = "true"\n', "[gates]\ntest = [1]\n", '[gates]\ntest = [""]\n',
        ):
            with self.subTest(text=text):
                self.write(self.git_repo.path / ".gc-verify.toml", text)
                self.assertExit(self.discover(), 1, "malformed .gc-verify.toml")

    def test_untrustworthy_requirements_verify_blocks_fail(self):
        """V3"""
        req = self.git_repo.path / "docs" / "REQUIREMENTS.md"
        front = "---\nschema: requirements.v1\n---\n## Canonical Contract\n\n"
        for block, expected in (
            ("components:\n  a:\n    verify: 7", "commands must be non-empty strings"),
            ("components:\n  a:\n    verify:\n      build: make", "unknown categories build"),
            ("components: [1", "unreadable or malformed"),
        ):
            with self.subTest(block=block):
                self.write(req, f"{front}```yaml\n{block}\n```\n")
                self.assertExit(self.discover(), 1, expected)
        self.write(req, f"{front}```yaml\ncomponents: {{}}\n```\n")
        self.write(self.git_repo.path / "REQUIREMENTS.md", "different\n")
        self.assertExit(self.discover(), 1, "REQUIREMENTS.md is conflict")
        (self.git_repo.path / "REQUIREMENTS.md").unlink()
        self.write(req, "# Plain prose requirements\n")
        self.assertExit(self.discover(), 0)

    def test_the_gates_of_the_candidate_checkout_are_the_ones_that_run(self):
        """A task may change the gate configuration; nothing recorded earlier constrains the run."""
        self.config(test=["true"], lint=["true"])
        self.assertExit(self.run_gates(), 0)
        self.config(test=["true # renamed"])
        self.assertExit(self.run_gates(), 0)
        self.assertEqual([c["cmd"] for c in self.result()["commands"]], ["true # renamed"])

    def test_run_gates_requires_a_base_commit(self):
        self.config(test=["true"])
        self.assertExit(self.run_gates("item", "--base-sha", ""), 1, "base_sha is required")

    def test_only_read_only_format_targets_are_discovered(self):
        """V5"""
        self.git_repo.commit({"Makefile": "fmt:\n\t@true\n", "package.json": json.dumps({
            "scripts": {"lint": "eslint --fix .", "test": "jest"},
        })}, "mutating targets")
        found = json.loads(self.discover().stdout)
        self.assertEqual(found["gates"]["format"]["commands"], [])
        self.assertEqual(found["gates"]["lint"]["commands"], [])
        self.assertEqual(found["gates"]["test"]["commands"], ["npm run test"])
        self.git_repo.commit({"Makefile": "fmt:\n\t@true\ncheck-format:\n\t@true\n"}, "add a checker")
        self.assertEqual(json.loads(self.discover().stdout)["gates"]["format"]["commands"], ["make check-format"])

    def test_declared_mutating_commands_are_refused(self):
        """V5"""
        for command in (
            "gofmt -l -w .", "make fmt", "just fmt", "ruff format .", "uv run ruff format src", "cargo fmt",
            "prettier --write .", "black .", "eslint --fix src", "true && make fmt",
        ):
            with self.subTest(command=command):
                self.write(self.git_repo.path / ".gc-verify.toml", f"[gates]\nformat = [{json.dumps(command)}]\n")
                self.assertExit(self.discover(), 1, "mutating format gate refused")
        for command in ("ruff format --check .", "cargo fmt --check", "black --check .", "prettier --check .", "make fmt-check"):
            with self.subTest(command=command):
                self.write(self.git_repo.path / ".gc-verify.toml", f"[gates]\nformat = [{json.dumps(command)}]\n")
                self.assertExit(self.discover(), 0)

    def test_no_gates_configured_counts_only_when_the_candidate_has_none(self):
        """V6"""
        self.assertExit(self.run_gates(), 0, "no-gates-configured")
        self.assertExit(self.ops(
            "validate-verify-evidence", "--artifact-root", str(self.art), "--workflow-id", "ge-root",
            "--step-id", "ge-step", "--attempt", "1", "--mode", "item",
            "--repo", str(self.git_repo.path), "--candidate-sha", self.git_repo.head(),
        ), 0)
        self.write(self.git_repo.path / "docs" / "REQUIREMENTS.md", (
            "---\nschema: requirements.v1\n---\n## Canonical Contract\n\n"
            "```yaml\ncomponents:\n  a:\n    verify:\n      test: 'true'\n```\n"
        ))
        self.assertExit(self.run_gates("item", "--components", "other"), 1, "select no gates")

    def streaks(self) -> dict[str, int]:
        data = json.loads((self.art / "evidence/checks/streaks.json").read_text())
        return {key: entry["count"] for key, entry in data["entries"].items()}

    def test_failure_streaks_are_kept_per_command(self):
        """V7"""
        flag = self.mock.root / "flag"
        self.config(lint=["true"], test=[f"cat {flag} >/dev/null 2>&1 && echo same && exit 1; true", "echo other; false"])
        flag.write_text("")
        first, second = "ge-root|ge-step|test|test:0", "ge-root|ge-step|test|test:1"
        for count in (1, 2):
            self.assertExit(self.run_gates(), 1, "verify-test failed")
            self.assertEqual(self.streaks(), {first: count})
        flag.unlink()
        self.assertExit(self.run_gates(), 1, "other")
        self.assertEqual(self.streaks(), {second: 1}, "a passing command clears only its own streak")
        self.assertExit(self.run_gates(), 1)
        self.assertNotIn("gc.failure_class", self.mock.bead("ge-step")["metadata"])
        self.assertExit(self.run_gates(), 1, "[hard]", "3x consecutively")
        self.assertEqual(self.mock.bead("ge-step")["metadata"]["gc.failure_class"], "hard")

    def test_a_changed_failure_restarts_the_streak(self):
        counter = self.mock.root / "n"
        self.config(test=[f"echo x >> {counter}; wc -l < {counter}; false"])
        for _ in range(3):
            self.assertExit(self.run_gates(), 1, "verify-test failed")
        self.assertEqual(list(self.streaks().values()), [1])

    def test_any_tree_mutation_is_rejected(self):
        """V8: tracked, untracked, and HEAD changes."""
        for command in (
            "echo x > new.txt", "echo x >> README.md", "git -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m x",
            "echo x >> loose.txt", "git add loose.txt",
        ):
            with self.subTest(command=command):
                self.config(test=[command])
                shutil.rmtree(self.art, ignore_errors=True)
                (self.git_repo.path / "loose.txt").write_text("loose\n")
                self.assertExit(self.run_gates(), 1, "verification_mutated_tree")
                self.assertFalse((self.art / "evidence/checks/verify-item-ge-step-attempt-1.json").exists())
                self.git_repo.git("reset", "-q", "--hard")
                self.git_repo.git("clean", "-qfd")

    def test_untracked_run_artifacts_inside_the_repo_are_not_mutations(self):
        self.art = self.git_repo.path / "plans" / "run"
        self.art.mkdir(parents=True)
        self.config(test=[f"echo log > {self.art}/gate.log"])
        self.assertExit(self.run_gates(), 0)
        self.git_repo.git("clean", "-qfd")
        self.art.mkdir(parents=True, exist_ok=True)
        self.config(test=[f"echo log > {self.git_repo.path}/plans/outside.log"])
        self.assertExit(self.run_gates(), 1, "verification_mutated_tree")

    def repro(self, command: str, **root):
        if not (self.git_repo.path / "repro.sh").exists():
            self.git_repo.commit({"repro.sh": "#!/bin/sh\nexit 1\n"}, "reproducer")
        self.mock.set_beads(
            bead("ge-root", metadata={"gc.bugfix.repro_file": "repro.sh", "gc.bugfix.repro_cmd": command, **root}),
            bead("ge-step", metadata={"gc.root_bead_id": "ge-root"}),
        )

    def test_repro_red_rejects_anything_but_a_reproduced_defect(self):
        """V9"""
        for code in (0, 2, 3, 4, 5, 124, 125, 126, 127, 128, 130, 139):
            with self.subTest(code=code):
                self.repro(f"exit {code}")
                self.assertExit(self.run_gates("repro-red"), 1, "passed (exit 0)" if code == 0 else f"(exit {code})")
                self.assertNotIn("gc.bugfix.repro_red_verified", self.mock.bead("ge-root")["metadata"])
        self.repro("exit 1")
        base = self.git_repo.head()
        self.assertExit(self.run_gates("repro-red"), 0)
        self.assertEqual(self.mock.bead("ge-root")["metadata"]["gc.bugfix.repro_base_sha"], base)
        self.assertEqual(self.result("repro-red")["repro"]["base_sha"], base)

    def test_a_reproducer_may_not_mutate_the_tree(self):
        self.repro("echo x > dropped.txt; false")
        self.assertExit(self.run_gates("repro-red"), 1, "verification_mutated_tree")
        self.assertNotIn("gc.bugfix.repro_red_verified", self.mock.bead("ge-root")["metadata"])

    def test_a_hung_reproducer_is_killed(self):
        sys.path.insert(0, str(OVERLAY_SCRIPTS))
        self.addCleanup(sys.path.remove, str(OVERLAY_SCRIPTS))
        import gc_ops

        rc, _, _ = gc_ops._run_gate_command(self.git_repo.path, "sleep 30 & wait", timeout=1)
        self.assertEqual((rc, gc_ops._REPRO_RED_TIMEOUT), (124, 300))

    def test_fix_green_discards_the_earlier_result_before_running(self):
        """V9"""
        flag = self.mock.root / "fixed"
        command = f"test -f {flag}"
        self.repro(command)
        self.assertExit(self.run_gates("repro-red"), 0)
        flag.write_text("")
        self.assertExit(self.run_gates("fix-green"), 0)
        self.assertEqual(self.result("fix-green")["status"], "pass")
        self.mock.run(["gc", "bd", "update", "ge-root", "--unset-metadata", "gc.bugfix.repro_base_sha"])
        self.assertExit(self.run_gates("fix-green"), 1, "gc.bugfix.repro_base_sha")
        self.assertFalse((self.art / "evidence/checks/verify-fix-green-ge-step-attempt-1.json").exists())


class StopGuard(WorkerCase):
    def stop(self, payload=None, **env):
        return self.hook("guard-unclosed-bead.sh", payload or {}, **env)

    def test_unclosed_step_blocks_once_with_a_usable_hint(self):
        self.claim()
        first = self.stop()
        decision = json.loads(first.stdout)
        self.assertEqual(decision["decision"], "block")
        self.assertIn('finish-work" --outcome', decision["reason"])
        self.assertEqual(self.stop().stdout, "")  # bounded: the second stop is allowed

    def test_tool_use_restores_the_stop_budget(self):
        self.claim()
        self.stop()
        self.assertExit(self.hook("reset-stop-counter.sh", {}), 0)
        self.assertEqual(json.loads(self.stop().stdout)["decision"], "block")

    def test_reported_blocker_allows_one_clean_stop(self):
        self.claim()
        self.assertExit(self.script("block-work", "waiting on a human decision"), 0, "Recorded blocker")
        step = self.mock.bead("dr-step")
        self.assertEqual(step["status"], "in_progress")
        self.assertIn("BLOCKED", step["comments"][0])
        self.assertEqual(self.stop().stdout, "")
        self.assertNotIn("gc.build.blocked_claim", self.mock.bead("dr-step")["metadata"])
        self.assertEqual(json.loads(self.stop().stdout)["decision"], "block")

    def claim_two(self):
        self.claim()
        self.mock.set_beads(
            bead("dr-one", status="in_progress", assignee=self.mock.session_id),
            bead("dr-two", status="in_progress", assignee=self.mock.session_id),
        )
        counters = f"/tmp/gc-stop-nudge-{self.mock.session_id}-*"
        self.addCleanup(lambda: [os.unlink(p) for p in glob.glob(counters)])

    def test_two_open_steps_do_not_disable_the_guard(self):
        self.claim_two()
        proc = self.stop()
        self.assertIn('"block"', proc.stdout, "guard-unclosed-bead.sh: a session holding two in_progress "
                      "steps may stop without any nudge (the ambiguous lookup is read as no step)")

    def test_block_work_names_the_ambiguity(self):
        self.claim_two()
        proc = self.script("block-work", "waiting on a human decision")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("ambiguous", proc.stderr, "block-work: with two claimed steps it reports that no step "
                      "is assigned")

    def test_ambiguity_detected_past_twenty_control_beads(self):
        self.claim()
        controls = [
            bead(f"dr-ctl-{i}", status="in_progress", assignee=self.mock.session_id, metadata={"gc.kind": "scope"})
            for i in range(20)
        ]
        self.mock.set_beads(
            *controls,
            bead("dr-step-a", status="in_progress", assignee=self.mock.session_id),
            bead("dr-step-b", status="in_progress", assignee=self.mock.session_id),
        )
        proc = self.script("block-work", "waiting on a human decision")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("ambiguous", proc.stderr)

    def test_session_without_a_step_stops_freely(self):
        self.mock.set_beads()
        self.assertEqual(self.stop().stdout, "")


class CloseGuard(WorkerCase):
    def arrange(self):
        self.mock.set_beads(
            bead("dr-mine", assignee=self.mock.session_id),
            bead("dr-theirs", assignee="someone-else"),
            bead("dr-anchor"),
            bead("dr-epic", issue_type="epic"),
            bead("dr-root", metadata={"gc.kind": "workflow"}),
        )

    def attempt(self, command: str):
        return self.hook("guard-bd-close.sh", {"tool_input": {"command": command}})

    def test_denied_commands(self):
        self.arrange()
        denied = {
            "no reason": ("bd close dr-mine", "--outcome"),
            "GC_BIN spelling": ('"${GC_BIN:-gc}" bd close dr-mine', "requires --reason"),
            "second line": ('echo ok\ngc bd close dr-mine', "requires --reason"),
            "continuation": ('gc --rig demo-rig \\\n  bd close dr-mine', "requires --reason"),
            "another session": ('bd close dr-theirs --reason "done"', "not this session"),
            "epic": ('bd close dr-epic --reason "done"', "container"),
            "workflow root": ('cd /x && gc bd close dr-root --reason "done"', "container"),
            "shell variable": ('bd close "$ID" --reason "done"', "could not inspect"),
            "unknown bead": ('bd close dr-nope --reason "done"', "could not inspect"),
        }
        for label, (command, message) in denied.items():
            with self.subTest(label):
                self.assertExit(self.attempt(command), 2, "BLOCKED", message)

    def test_allowed_commands(self):
        self.arrange()
        for command in (
            'bd close dr-mine --reason "verified"',
            '"${GC_BIN:-gc}" bd close dr-anchor --reason "verified commit"',
            "bd show dr-theirs",
            'echo "bd close dr-theirs"',
            "cat <<'EOF'\nbd close dr-theirs\nEOF",
        ):
            with self.subTest(command=command):
                self.assertExit(self.attempt(command), 0)

    def test_formula_step_requires_outcome_and_wrappers_blocked(self):
        self.mock.set_beads(
            bead("dr-step-no-out", assignee=self.mock.session_id, metadata={
                "gc.root_bead_id": "dr-root", "gc.step_ref": "loop.implement",
            }),
            bead("dr-step-with-out", assignee=self.mock.session_id, metadata={
                "gc.root_bead_id": "dr-root", "gc.step_ref": "loop.implement", "gc.outcome": "pass",
            }),
            bead("dr-standalone", assignee=self.mock.session_id, metadata={}),
            bead("dr-root", metadata={"gc.kind": "workflow"}),
        )
        self.assertExit(self.attempt('bd close dr-step-no-out --reason "done"'), 2, "finish-work")
        self.assertExit(self.attempt('bd close dr-step-with-out --reason "done"'), 0)
        self.assertExit(self.attempt('bd close dr-standalone --reason "done"'), 0)
        self.assertExit(self.attempt('bd close dr-standalone -fr "done"'), 0)
        for wrapped in (
            'sh -c "bd close dr-step-no-out --reason done"',
            'eval "bd close dr-step-no-out --reason done"',
            'echo dr-step-no-out | xargs bd close --reason done',
            '$GC bd close dr-step-no-out --reason done',
        ):
            with self.subTest(wrapped=wrapped):
                self.assertExit(self.attempt(wrapped), 2, "BLOCKED")


class StalledBeadOrder(MockCase):
    """A scheduled order must fail loudly, not report a quiet city, when gc cannot answer."""

    SCRIPT = PACK_DIR / "assets" / "scripts" / "notify-mayor-on-stalled-bead.sh"

    def run_order(self):
        return self.mock.run([self.SCRIPT], GC_CITY=str(self.mock.city), GC_CITY_PATH=str(self.mock.city))

    def test_nothing_to_do_is_a_clean_exit(self):
        self.mock.set_state(rigs=[])
        self.assertExit(self.run_order(), 0)

    def test_failed_listings_are_errors(self):
        for operation, message in (("gc session list", "list sessions"), ("gc rig list", "list rigs")):
            with self.subTest(operation):
                self.mock.set_state(fail={operation: 1})
                self.assertExit(self.run_order(), 1, message)

    def _make_stalled_fake_gc(self, *, sessions: list[dict], log_fails: bool = False) -> tuple[Path, Path]:
        sent_log = self.mock.root / "stalled-mail.jsonl"
        data_file = self.mock.root / "stalled-gc-data.json"
        data_file.write_text(json.dumps({
            "sessions": sessions,
            "rigs": [{"name": "demo", "hq": False, "suspended": False}],
            "beads": [{
                "id": "demo-step-1",
                "assignee": "worker-dup",
                "updated_at": "2020-01-01T00:00:00Z",
                "metadata": {"gc.root_bead_id": "demo-wf-1"},
            }],
            "log_fails": log_fails,
        }))
        fake_gc = self.mock.root / "fake-gc-stalled"
        fake_gc.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            f"data = json.load(open({str(data_file)!r}))\n"
            f"sent_log = {str(sent_log)!r}\n"
            "args = sys.argv[1:]\n"
            "if len(args) >= 2 and args[0] == '--city':\n"
            "    args = args[2:]\n"
            "if args[:2] == ['session', 'list']:\n"
            "    print(json.dumps({'sessions': data['sessions']})); sys.exit(0)\n"
            "if args[:2] == ['rig', 'list']:\n"
            "    print(json.dumps({'rigs': data['rigs']})); sys.exit(0)\n"
            "if args[:2] == ['bd', 'list']:\n"
            "    print(json.dumps(data['beads'])); sys.exit(0)\n"
            "if args[:2] == ['session', 'logs']:\n"
            "    if data['log_fails']:\n"
            "        sys.stderr.write('log read failed\\n'); sys.exit(1)\n"
            "    print('line1'); sys.exit(0)\n"
            "if args[:2] == ['session', 'nudge']:\n"
            "    with open(sent_log, 'a') as fh:\n"
            "        fh.write(json.dumps({'args': args[2:]}) + '\\n')\n"
            "    sys.exit(0)\n"
            "sys.exit(2)\n"
        )
        fake_gc.chmod(0o755)
        return fake_gc, sent_log

    def test_log_read_failure_falls_back_to_bead_timestamp_and_nudges(self):
        state_dir = self.mock.root / "stalled-state-logfail"
        state_dir.mkdir()
        fake_gc, sent_log = self._make_stalled_fake_gc(
            sessions=[{"id": "s-1", "alias": "worker-dup", "state": "active"}],
            log_fails=True,
        )
        proc = self.mock.run(
            [self.SCRIPT],
            GC_BIN=str(fake_gc),
            GC_CITY_PATH=str(self.mock.city),
            GC_PACK_STATE_DIR=str(state_dir),
            GC_STALLED_BEAD_RECIPIENT="x.mayor",
        )
        self.assertExit(proc, 0)
        self.assertTrue(sent_log.exists())

    def test_ambiguous_alias_skips_tick_without_paging(self):
        state_dir = self.mock.root / "stalled-state-ambig"
        state_dir.mkdir()
        fake_gc, sent_log = self._make_stalled_fake_gc(
            sessions=[
                {"id": "s-1", "alias": "worker-dup", "state": "active"},
                {"id": "s-2", "alias": "worker-dup", "state": "active"},
            ],
            log_fails=False,
        )
        proc = self.mock.run(
            [self.SCRIPT],
            GC_BIN=str(fake_gc),
            GC_CITY_PATH=str(self.mock.city),
            GC_PACK_STATE_DIR=str(state_dir),
            GC_STALLED_BEAD_RECIPIENT="x.mayor",
        )
        self.assertExit(proc, 0)
        self.assertIn("ambiguous session match (2 sessions)", proc.stderr)
        self.assertFalse(sent_log.exists())

    def test_rig_owner_lookup_skips_suspended_rigs(self):
        prov_path = str((PACK_DIR / "skills" / "gascity-authoring" / "SKILL.md").resolve())
        fake_gc = self.mock.root / "fake-gc-triage"
        fake_gc.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            f"prov = {prov_path!r}\n"
            "args = sys.argv[1:]\n"
            "if args[:2] == ['rig', 'list']:\n"
            "    print(json.dumps({'rigs': [{'name': 'live-rig', 'suspended': False}, {'name': 'paused-rig', 'suspended': True}]}))\n"
            "elif args[:2] == ['agent', 'list']:\n"
            "    print(json.dumps({'agents': [\n"
            "        {'qualified_name': 'x.mayor'},\n"
            "        {'qualified_name': 'live-rig/x.rig-owner'},\n"
            "        {'qualified_name': 'paused-rig/x.rig-owner'},\n"
            "    ]}))\n"
            "elif args[:2] == ['skill', 'list']:\n"
            "    print(json.dumps({'entries': [{'name': 'x.gascity-authoring', 'path': prov}]}))\n"
            "elif args[:2] == ['session', 'list']:\n"
            "    print(json.dumps({'sessions': [\n"
            "        {'id': 'sess-live', 'template': 'live-rig/x.rig-owner', 'state': 'asleep', 'closed': False},\n"
            "        {'id': 'sess-paused', 'template': 'paused-rig/x.rig-owner', 'state': 'asleep', 'closed': False},\n"
            "    ]}))\n"
            "else:\n"
            "    sys.exit(2)\n"
        )
        fake_gc.chmod(0o755)
        proc = self.mock.run(
            ["uv", "run", "--no-project", "python", str(PACK_DIR / "assets" / "pack_binding.py"),
             "rig-owners", str(self.mock.city), str(PACK_DIR)],
            GC_BIN=str(fake_gc),
        )
        self.assertExit(proc, 0)
        self.assertEqual(proc.stdout.strip().splitlines(), ["sess-live"])


class NotificationOrders(MockCase):
    """Direct tests for notify-mayor-on-workflow-close.sh (gc session nudge)."""

    WF_SCRIPT = PACK_DIR / "assets" / "scripts" / "notify-mayor-on-workflow-close.sh"

    def make_fake_gc(
        self,
        *,
        head_seq: int,
        events: list[dict],
        beads: dict[str, dict | None] | None = None,
        fail_nudge: bool = False,
    ) -> tuple[Path, Path]:
        sent_log = self.mock.root / "sent-nudges.jsonl"
        data_file = self.mock.root / "fake-gc-data.json"
        data_file.write_text(json.dumps({
            "head_seq": head_seq,
            "events": events,
            "beads": beads or {},
            "fail_nudge": fail_nudge,
        }))
        fake_gc = self.mock.root / "fake-gc"
        fake_gc.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            f"data = json.load(open({str(data_file)!r}))\n"
            f"sent_log = {str(sent_log)!r}\n"
            "args = sys.argv[1:]\n"
            "if len(args) >= 2 and args[0] == '--city':\n"
            "    args = args[2:]\n"
            "if args[:2] == ['events', '--seq']:\n"
            "    print(data['head_seq'])\n"
            "    sys.exit(0)\n"
            "if args[:1] == ['events']:\n"
            "    after = 0\n"
            "    etype = None\n"
            "    for i, a in enumerate(args):\n"
            "        if a == '--after' and i + 1 < len(args):\n"
            "            after = int(args[i + 1])\n"
            "        elif a == '--type' and i + 1 < len(args):\n"
            "            etype = args[i + 1]\n"
            "    for ev in data['events']:\n"
            "        if ev.get('seq', 0) > after and (etype is None or ev.get('type') == etype):\n"
            "            print(json.dumps(ev))\n"
            "    sys.exit(0)\n"
            "if args[:2] == ['rig', 'list']:\n"
            "    print(json.dumps({'rigs': []}))\n"
            "    sys.exit(0)\n"
            "if args[:2] == ['bd', 'show']:\n"
            "    bid = args[2]\n"
            "    row = data['beads'].get(bid)\n"
            "    print(json.dumps([] if row is None else [row]))\n"
            "    sys.exit(0)\n"
            "if args[:2] == ['session', 'nudge']:\n"
            "    if data['fail_nudge']:\n"
            "        sys.stderr.write('simulated nudge failure\\n')\n"
            "        sys.exit(1)\n"
            "    with open(sent_log, 'a') as fh:\n"
            "        fh.write(json.dumps({'args': args[2:]}) + '\\n')\n"
            "    sys.exit(0)\n"
            "sys.stderr.write(f'unexpected fake-gc args: {args}\\n')\n"
            "sys.exit(2)\n"
        )
        fake_gc.chmod(0o755)
        return fake_gc, sent_log

    def test_workflow_close_rebases_on_head_regression_and_notifies(self):
        state_dir = self.mock.root / "pack-state"
        state_dir.mkdir()
        (state_dir / "notify-mayor-on-workflow-close-state.json").write_text(
            json.dumps({"last_seq": 99999, "sent": {}, "pending": [], "retries": {}})
        )
        ev = {
            "seq": 12,
            "type": "bead.closed",
            "payload": {"bead": {
                "id": "ci-wf-1",
                "title": "compound-build",
                "labels": [],
                "metadata": {"gc.kind": "workflow", "gc.outcome": "pass", "gc.formula_name": "compound-build"},
            }},
        }
        fake_gc, sent_log = self.make_fake_gc(
            head_seq=12,
            events=[ev],
            beads={"ci-wf-1": ev["payload"]["bead"]},
        )
        proc = self.mock.run(
            [self.WF_SCRIPT],
            GC_BIN=str(fake_gc),
            GC_CITY_PATH=str(self.mock.city),
            GC_PACK_STATE_DIR=str(state_dir),
            GC_NOTIFY_WF_RECIPIENT="x.mayor",
        )
        self.assertExit(proc, 0, "nudged x.mayor for 1 bead")
        self.assertIn("rebasing to lookback", proc.stderr)
        sent = [json.loads(line) for line in sent_log.read_text().splitlines()]
        self.assertEqual(len(sent), 1)
        self.assertIn("WORKFLOW CLOSED [pass]: ci-wf-1 (compound-build)", sent[0]["args"][1])
        state = json.loads((state_dir / "notify-mayor-on-workflow-close-state.json").read_text())
        self.assertEqual(state["last_seq"], 12)
        self.assertIn("ci-wf-1", state["sent"])

    def test_workflow_close_retries_empty_bead_read_then_drops(self):
        state_dir = self.mock.root / "pack-state-empty"
        state_dir.mkdir()
        ev = {
            "seq": 5,
            "type": "bead.closed",
            "payload": {"bead": {
                "id": "ci-wf-missing",
                "title": "compound-build",
                "labels": [],
                "metadata": {"gc.kind": "workflow", "gc.outcome": "fail", "gc.formula_name": "compound-build"},
            }},
        }
        fake_gc, _ = self.make_fake_gc(head_seq=5, events=[ev], beads={})
        env = {
            "GC_BIN": str(fake_gc),
            "GC_CITY_PATH": str(self.mock.city),
            "GC_PACK_STATE_DIR": str(state_dir),
            "GC_NOTIFY_WF_RECIPIENT": "x.mayor",
            "GC_NOTIFY_WF_MAX_EMPTY_RETRIES": "2",
        }
        p1 = self.mock.run([self.WF_SCRIPT], **env)
        self.assertExit(p1, 1, "queuing retry")
        s1 = json.loads((state_dir / "notify-mayor-on-workflow-close-state.json").read_text())
        self.assertEqual(s1["pending"], ["ci-wf-missing"])
        self.assertEqual(s1["retries"], {"ci-wf-missing": 1})
        p2 = self.mock.run([self.WF_SCRIPT], **env)
        self.assertExit(p2, 0)
        self.assertIn("dropping ci-wf-missing", p2.stderr)
        s2 = json.loads((state_dir / "notify-mayor-on-workflow-close-state.json").read_text())
        self.assertEqual(s2["pending"], [])


class MockFidelity(MockCase):
    """A shim that accepts a flag the real tool rejects would hide a broken script."""

    def advertised(self, *command: str) -> set[str]:
        proc = subprocess.run(
            [*command, "--help"], check=False, capture_output=True, text=True, cwd=self.mock.root, timeout=30,
            env=helpers.clean_env(HOME=str(self.mock.home), GC_HOME=str(self.mock.home / ".gc")),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return set(re.findall(r"(?m)^\s+(?:-\w, )?(--[a-z][a-z-]*)", proc.stdout))

    def test_mocked_bd_flags_exist(self):
        for verb, (valued, boolean) in helpers.BD_FLAGS.items():
            with self.subTest(verb=verb):
                self.assertEqual(sorted((valued | boolean) - self.advertised("bd", *verb.split())), [])

    def test_mocked_gc_ready_flags_exist(self):
        valued, boolean = helpers.GC_READY_FLAGS
        self.assertEqual(sorted((valued | boolean) - self.advertised("gc", "ready")), [])


class WorkerQueries(MockCase):
    POOL = "demo-rig/demo.ce-work"

    def arrange(self, *extra):
        routed = {"gc.routed_to": self.POOL}
        rows = [bead(f"dr-{t}", issue_type=t, metadata=routed) for t in ("epic", "molecule", "message", "convoy")]
        rows += [
            bead(f"dr-{k}", metadata={**routed, "gc.kind": k})
            for k in ("workflow", "scope", "check", "fanout", "scope-check",
                      "workflow-finalize", "drain", "loop", "gate")
        ]
        rows += [bead(f"dr-{h}", labels=[f"hold:{h}"], metadata=routed) for h in ("mayor", "external")]
        self.mock.set_beads(*rows, *extra)

    def query(self, name: str):
        return self.script(name, self.POOL)

    def test_containers_controls_and_holds_are_never_offered(self):
        self.arrange()
        self.assertEqual(self.query("worker-scale-check.sh").stdout.strip(), "0")
        self.assertEqual(json.loads(self.query("worker-work-query.sh").stdout), [])

    def test_ephemeral_steps_are_counted_and_offered(self):
        self.arrange(bead("dr-wisp", ephemeral=True, metadata={"gc.routed_to": self.POOL}))
        self.assertEqual(self.query("worker-scale-check.sh").stdout.strip(), "1")
        offered = json.loads(self.query("worker-work-query.sh").stdout)
        self.assertEqual([b["id"] for b in offered], ["dr-wisp"])

    def test_crashed_session_recovers_its_own_step_first(self):
        self.arrange(
            bead("dr-queued", metadata={"gc.routed_to": self.POOL}),
            bead("dr-held", status="in_progress", assignee=self.mock.session_id),
        )
        offered = json.loads(self.query("worker-work-query.sh").stdout)
        self.assertEqual([b["id"] for b in offered], ["dr-held"])

    def test_query_errors_are_not_reported_as_no_work(self):
        self.arrange()
        for name, operation in (("worker-scale-check.sh", "bd ready"), ("worker-work-query.sh", "bd list")):
            with self.subTest(script=name):
                self.mock.set_state(fail={operation: 1})
                proc = self.query(name)
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(proc.stdout.strip(), "")


class ResolveBase(MockCase):
    def resolve(self, repo, *args):
        return self.mock.run([OVERLAY_SCRIPTS / "resolve-base", *args], cwd=repo.path)

    def test_origin_default_branch_wins_over_local_head(self):
        repo = TempGitRepo(self.mock.root / "r", origin=True)
        published = repo.head()
        repo.commit({"local.txt": "x"}, "unpublished")
        self.assertEqual(self.resolve(repo).stdout.strip(), f"main {published}")

    def test_without_origin_the_local_default_is_used(self):
        repo = self.repo()
        self.assertEqual(self.resolve(repo).stdout.strip(), f"main {repo.head()}")

    def test_head_is_never_accepted(self):
        self.assertExit(self.resolve(self.repo(), "HEAD"), 1, "must name a branch")


class TrustProvisioning(MockCase):
    def setUp(self):
        super().setUp()
        self.work = self.mock.root / "work"
        self.work.mkdir()
        self.claude = self.mock.root / "claude-config"
        self.claude.mkdir(parents=True)

    def provision(self, provider: str, **env):
        proc = self.mock.run(
            [TRUST], GC_DIR=str(self.work), GC_PROVIDER=provider,
            CLAUDE_CONFIG_DIR=str(self.claude), **env,
        )
        self.assertExit(proc, 0)

    def configs(self) -> set[str]:
        found = set()
        for root in (self.mock.home, self.claude):
            found.update(
                str(p.relative_to(self.mock.root)) for p in root.rglob("*")
                if p.is_file() and not p.name.startswith(".gc-pre-start")
            )
        return found

    def test_opt_out_writes_nothing(self):
        uncreated = self.mock.root / "never-created-dir"
        proc = self.mock.run(
            [TRUST], GC_DIR=str(uncreated), GC_PROVIDER="claude",
            GC_AUTO_TRUST_PROVIDERS="0", CLAUDE_CONFIG_DIR=str(self.claude),
        )
        self.assertExit(proc, 0)
        self.assertEqual(self.configs(), set())
        self.assertFalse(uncreated.exists())

    def test_unknown_provider_is_a_no_op(self):
        self.provision("unknown-provider")
        self.assertEqual(self.configs(), set())

    def test_claude_writes_claude_config_only(self):
        self.provision("claude")
        self.assertEqual(self.configs(), {"claude-config/.claude.json"})
        config = json.loads((self.claude / ".claude.json").read_text())
        self.assertTrue(config["projects"][str(self.work)]["hasTrustDialogAccepted"])


class CheckDockerHost(unittest.TestCase):
    """Step checks get neither DOCKER_HOST nor XDG_RUNTIME_DIR from gc."""

    def setUp(self):
        self.runtime = helpers.tmpdir("docker")
        self.addCleanup(shutil.rmtree, self.runtime)

    def docker_host(self, **env) -> str:
        proc = subprocess.run(
            ["bash", "-euo", "pipefail", "-c",
             'source "$1"; sh -c \'printf %s "${DOCKER_HOST-unset}"\'',
             "bash", str(CHECKS / "lib-check-helpers.sh")],
            check=False, env={"PATH": os.environ["PATH"], **env}, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def listen(self) -> str:
        sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(sock.close)
        sock.bind(str(self.runtime / "docker.sock"))
        return f"unix://{self.runtime}/docker.sock"

    def test_defaults_to_the_rootless_socket(self):
        expected = self.listen()
        self.assertEqual(self.docker_host(XDG_RUNTIME_DIR=str(self.runtime)), expected)

    def test_explicit_docker_host_wins(self):
        self.listen()
        explicit = "tcp://docker.example:2376"
        self.assertEqual(
            self.docker_host(XDG_RUNTIME_DIR=str(self.runtime), DOCKER_HOST=explicit), explicit
        )

    def test_unset_without_a_rootless_socket(self):
        self.assertEqual(self.docker_host(XDG_RUNTIME_DIR=str(self.runtime)), "unset")

    def test_scrubbed_environment_uses_the_uid_runtime_dir(self):
        sock = Path("/run/user") / str(os.getuid()) / "docker.sock"
        expected = f"unix://{sock}" if sock.is_socket() else "unset"
        self.assertEqual(self.docker_host(), expected)


class HookOverlays(unittest.TestCase):
    def test_every_hooked_script_ships_and_is_executable(self):
        overlays = helpers.PACK_DIR / "overlay" / "per-provider"
        expected = [overlays / "claude" / ".claude" / "settings.json"]
        for config in expected:
            self.assertTrue(config.is_file(), f"missing required overlay: {config}")
        configs = sorted(overlays.rglob("*.json"))
        self.assertEqual(configs, expected)
        for config in configs:
            data = json.loads(config.read_text())
            self.assertEqual(data.get("env", {}).get("CLAUDE_CODE_DISABLE_AUTO_MEMORY"), "1")
            raw = config.read_text()
            self.assertNotIn("mail check --inject", raw)
            names = re.findall(r"\.gc-scripts/([\w.-]+)", raw)
            self.assertTrue(names, config)
            for name in names:
                with self.subTest(config=config.name, script=name):
                    self.assertTrue(os.access(OVERLAY_SCRIPTS / name, os.X_OK))


class StaticPolicyGuards(unittest.TestCase):
    """Portability, python3-vs-uv split, bd flag, and zero-mail/PR policy guards."""

    def test_xpack_portability(self):
        # Build regexes dynamically so this test file itself stays grep-clean.
        home_re = re.compile(r"/" + r"(?:home|Users)/[A-Za-z0-9._-]+/")
        uid_re = re.compile(r"/" + r"run/user/[0-9]+/")
        banned_names = (
            "cell" + "hack2",
            "repo-" + "hygiene",
            "scratch-" + "city",
            "scratch-" + "rigs",
        )
        names_re = re.compile("|".join(re.escape(n) for n in banned_names))
        offenders = []
        for path in sorted(PACK_DIR.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts or ".git" in path.parts:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                if home_re.search(line) or uid_re.search(line) or names_re.search(line):
                    offenders.append(f"{path.relative_to(PACK_DIR)}:{lineno}: {line.strip()[:120]}")
        self.assertEqual(offenders, [], "\n".join(offenders[:30]))

    def test_no_bare_bd_commands(self):
        bare_re = re.compile(r"(?:^|[;&|]\s*|\$\()bd\s+(?:list|ready|show|update|close|create|comments)\b")
        offenders = []
        for folder in (PACK_DIR / "overlay" / ".gc-scripts", PACK_DIR / "assets" / "scripts", PACK_DIR / "commands"):
            for path in sorted(folder.rglob("*.sh")):
                for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    s = line.strip()
                    if s.startswith("#") or "gc bd " in line or "gc_bd " in line or '"$GC_BIN"' in line:
                        continue
                    if bare_re.search(line):
                        offenders.append(f"{path.relative_to(PACK_DIR)}:{lineno}: {s[:120]}")
        self.assertEqual(offenders, [], "\n".join(offenders))

    def test_shipped_bd_flags_exist(self):
        space_flag = re.compile(r"--if-(?:status|assignee)\s+")
        offenders = []
        for folder in (PACK_DIR / "overlay" / ".gc-scripts", PACK_DIR / "commands"):
            for path in sorted(folder.rglob("*")):
                if not path.is_file() or path.suffix in (".pyc", ".json", ".yaml"):
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    continue
                for lineno, line in enumerate(text.splitlines(), 1):
                    if line.strip().startswith("#"):
                        continue
                    if space_flag.search(line):
                        offenders.append(f"{path.relative_to(PACK_DIR)}:{lineno}: {line.strip()[:120]}")
        self.assertEqual(offenders, [], "\n".join(offenders))

    def test_no_uv_in_gc_ops(self):
        offenders = []
        candidates = (
            list((PACK_DIR / "overlay" / ".gc-scripts").glob("*.sh"))
            + list((PACK_DIR / "overlay" / ".gc-scripts" / "checks").glob("*.sh"))
            + list((PACK_DIR / "assets" / "scripts").glob("*.sh"))
            + [p for p in (PACK_DIR / "doctor").glob("*/run.sh") if p.parent.name != "check-uv-env"]
            + [p for p in (PACK_DIR / "commands").glob("*/run.sh") if p.parent.name != "validate"]
        )
        for path in sorted(candidates):
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if line.strip().startswith("#"):
                    continue
                if "uv run" in line:
                    offenders.append(f"{path.relative_to(PACK_DIR)}:{lineno}: {line.strip()[:120]}")
        self.assertEqual(offenders, [], "\n".join(offenders))

    def test_zero_mail_or_pr_refs(self):
        terms = [
            "mail check --" + "inject",
            "gc mail " + "send",
            "open" + "_pr",
            "ce-pr-" + "resolver",
            "ce-prev-" + "rev",
            "ce-swift-" + "rev",
            "ce-arch-" + "rev",
            "approve-" + "review",
        ]
        pat = re.compile("|".join(re.escape(t) for t in terms))
        offenders = []
        for name in ("formulas", "orders", "overlay", "commands", "agents", "assets"):
            for path in sorted((PACK_DIR / name).rglob("*")):
                if not path.is_file() or "__pycache__" in path.parts:
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    continue
                for lineno, line in enumerate(text.splitlines(), 1):
                    if pat.search(line):
                        offenders.append(f"{path.relative_to(PACK_DIR)}:{lineno}: {line.strip()[:120]}")
        self.assertEqual(offenders, [], "\n".join(offenders))


class GcOpsUnitTests(unittest.TestCase):
    """Run gc_ops.py with pure stdlib python3 under minimal conditionPATH()."""

    GC_OPS = OVERLAY_SCRIPTS / "gc_ops.py"

    def run_ops(self, *args: str, stdin: str = "", timeout: int = 30) -> subprocess.CompletedProcess:
        env = {"HOME": "/tmp", "PATH": "/usr/local/bin:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run(
            ["python3", str(self.GC_OPS), *args],
            check=False, input=stdin, capture_output=True, text=True, env=env, timeout=timeout,
        )

    def test_help_and_import_under_minimal_path(self):
        proc = self.run_ops("--help")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for sub in ("resolve", "validate", "query", "diff-guard", "discover-gates", "receipt", "mint-convoy"):
            self.assertIn(sub, proc.stdout)

    def test_requirements_resolve_validate_query_and_diff_guard(self):
        with TempGitRepo() as repo:
            r = self.run_ops("resolve", "--repo", str(repo.path))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout)["status"], "missing")

            req = (
                "---\n"
                "schema: requirements.v1\n"
                "version: 1\n"
                "status: active\n"
                "---\n"
                "# Requirements\n\n"
                "```yaml\n"
                "schema: requirements.v1\n"
                "version: 1\n"
                "status: active\n"
                "components:\n"
                "  core:\n"
                "    paths:\n"
                "      - src/\n"
                "requirements:\n"
                "  - id: CORE-001\n"
                "    component: core\n"
                "    text: Keep builds deterministic\n"
                "    verify: make test\n"
                "```\n"
            )
            repo.commit({"docs/REQUIREMENTS.md": req}, "add requirements")
            val = self.run_ops("validate", "--repo", str(repo.path))
            self.assertEqual(val.returncode, 0, val.stdout + val.stderr)

            q = self.run_ops("query", "--repo", str(repo.path), "--component", "core")
            self.assertEqual(q.returncode, 0, q.stderr)
            self.assertIn("CORE-001", q.stdout)

            base = repo.head()
            repo.commit({"docs/REQUIREMENTS.md": req + "\nUnauthorized edit\n"}, "mutate req")
            dg = self.run_ops("diff-guard", "--repo", str(repo.path), "--diff", f"{base}..HEAD")
            self.assertNotEqual(dg.returncode, 0)

    def test_hygiene_subcommands_run_cleanly(self):
        with TempGitRepo() as repo:
            base = repo.head()
            repo.commit({"src/app.py": "# clean module\ndef run():\n    return 1\n", "docs/guide.md": "# Guide\n\nSee `src/app.py`.\n"}, "add code and doc")
            for sub in ("provenance", "doc-bloat", "comments", "stale-refs", "commits", "gate"):
                proc = self.run_ops(sub, "--repo", str(repo.path), "--diff", f"{base}..HEAD")
                self.assertEqual(proc.returncode, 0, f"{sub}: {proc.stdout}\n{proc.stderr}")
            aud = self.run_ops("audit", "--repo", str(repo.path), "--summary")
            self.assertEqual(aud.returncode, 0, aud.stderr)

    def test_discover_gates_language_agnostic_and_uncovered(self):
        with TempGitRepo() as c_repo:
            c_repo.commit({"Makefile": "test:\n\t@true\n", "main.c": "int main(){return 0;}\n"}, "c repo")
            p = self.run_ops("discover-gates", "--repo", str(c_repo.path), "--format", "json")
            self.assertEqual(p.returncode, 0, p.stderr)
            data = json.loads(p.stdout)
            self.assertIn("UNCOVERED", json.dumps(data))

        with TempGitRepo() as rs_repo:
            rs_repo.commit({"Cargo.toml": '[package]\nname = "demo"\nversion = "0.1.0"\n', "src/lib.rs": ""}, "rust repo")
            p = self.run_ops("discover-gates", "--repo", str(rs_repo.path), "--format", "json")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("cargo", p.stdout)

        with TempGitRepo() as py_repo:
            py_repo.commit({
                "pyproject.toml": (
                    '[project]\nname = "demo"\nversion = "0.1.0"\n'
                    '[tool.uv]\n[tool.ruff]\n[tool.pytest.ini_options]\n'
                ),
                "tests/test_app.py": "def test_ok():\n    assert True\n",
            }, "py repo")
            p = self.run_ops("discover-gates", "--repo", str(py_repo.path), "--format", "json")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("uv run", p.stdout)

    def test_select_lanes_review_ledger_prescan_mechanics_claims_verdict_receipt(self):
        with TempGitRepo() as repo:
            art = repo.path / "plans" / "x"
            art.mkdir(parents=True)
            base = repo.head()
            repo.commit({"app.py": "def f():\n    return 1\n", "docs/note.md": "# Note\n\nUses `app.py`.\n"}, "feat")
            head = repo.head()

            sl = self.run_ops("select-lanes", "--repo", str(repo.path), "--diff", f"{base}..HEAD")
            self.assertEqual(sl.returncode, 0, sl.stderr)
            self.assertIn("correctness", sl.stdout)

            lanes = lane_cli_args(art, ["correctness", "gap-analysis"])
            for lane in ("correctness", "gap-analysis"):
                (art / f"{lane}.json").write_text(json.dumps({
                    "reviewer": "ce-corr-rev", "review_key": lane, **BOUND,
                    "findings": [], "residual_risks": [], "testing_gaps": [],
                }))
            fm = self.run_ops("findings-mechanics", *lanes)
            self.assertEqual(fm.returncode, 0, fm.stdout + fm.stderr)

            rl = self.run_ops("review-ledger", *lanes, "--max-attempts", "4", "--output", str(art / "ledger.json"))
            self.assertEqual(rl.returncode, 0, rl.stdout + rl.stderr)

            dp = self.run_ops("doc-prescan", "--repo", str(repo.path))
            self.assertEqual(dp.returncode, 0, dp.stderr)

            vdc = self.run_ops("validate-doc-claims", "--repo", str(repo.path), "--files", "docs/note.md")
            self.assertEqual(vdc.returncode, 0, vdc.stdout + vdc.stderr)

            vfile = art / "generic-verdict.json"
            vfile.write_text(json.dumps({"verdict": "pass", "status": "approved"}))
            vv = self.run_ops("validate-verdict", "--path", str(vfile), "--mode", "generic")
            self.assertEqual(vv.returncode, 0, vv.stdout + vv.stderr)

            rc = self.run_ops(
                "receipt", "--repo", str(repo.path), "--artifact-root", str(art),
                "--base-sha", base, "--head-sha", head, "--tier", "standard",
                "--publish-mode", "ff_local", "--workflow-id", "wf-1",
            )
            self.assertEqual(rc.returncode, 0, rc.stderr)
            receipt_md = (art / "receipt.md").read_text()
            self.assertNotIn("gh pr create", receipt_md)

    def test_mint_convoy_docs_zero_edit_and_protected_req(self):
        with TempGitRepo() as repo:
            art = repo.path / "plans" / "m"
            art.mkdir(parents=True)
            # 1. docs-sweep 0-edit short-circuit
            zero_plan = art / "zero-docs.md"
            zero_plan.write_text("---\nschema: docs-sweep.plan.v1\nmode: full\nedit_units: []\n---\n# Empty\n")
            p_zero = self.run_ops(
                "mint-convoy", "--mode", "docs-sweep", "--plan", str(zero_plan),
                "--root", "dr-root", "--dry-run",
            )
            self.assertEqual(p_zero.returncode, 0, p_zero.stdout + p_zero.stderr)

            # 2. Protected REQUIREMENTS.md rejection
            bad_plan = art / "bad-docs.md"
            bad_plan.write_text(
                "---\nschema: docs-sweep.plan.v1\nmode: full\n"
                "edit_units:\n  - id: EDIT-01\n    title: Touch req\n    files:\n      - docs/REQUIREMENTS.md\n---\n"
            )
            p_bad = self.run_ops(
                "mint-convoy", "--mode", "docs-sweep", "--plan", str(bad_plan),
                "--root", "dr-root", "--dry-run",
            )
            self.assertEqual(p_bad.returncode, 1, p_bad.stdout + p_bad.stderr)
            self.assertIn("protected", p_bad.stderr)

    def test_findings_mechanics_ignores_metadata_and_validates_modes_and_owner(self):
        with TempGitRepo() as repo:
            code_dir = repo.path / "code-iter"
            code_dir.mkdir()
            code = lane_cli_args(code_dir, ["correctness"])
            (code_dir / "ledger.json").write_text(json.dumps({"findings": []}))
            (code_dir / "correctness.json").write_text(json.dumps({
                "reviewer": "ce-corr-rev", **BOUND,
                "findings": [{
                    "title": "Owner uses rig-owner enum",
                    "severity": "P2",
                    "file": "app.py",
                    "line": 10,
                    "why_it_matters": "Needs owner action",
                    "autofix_class": "manual",
                    "owner": "rig-owner",
                    "requires_verification": True,
                    "confidence": 75,
                    "evidence": ["def f(): pass"],
                    "pre_existing": False,
                }, {
                    "title": "Owner uses human enum",
                    "severity": "P2",
                    "file": "app.py",
                    "line": 20,
                    "why_it_matters": "Needs human action",
                    "autofix_class": "manual",
                    "owner": "human",
                    "requires_verification": True,
                    "confidence": 75,
                    "evidence": ["def g(): pass"],
                    "pre_existing": False,
                }],
                "residual_risks": [],
                "testing_gaps": [],
            }))
            fm_code = self.run_ops("findings-mechanics", *code)
            self.assertEqual(fm_code.returncode, 0, fm_code.stdout + fm_code.stderr)
            payload = json.loads(fm_code.stdout)
            self.assertEqual(payload["files_checked"], 1)
            self.assertEqual(payload["total_findings"], 2)

            # Strict code mode rejects plan-review findings lacking file/line/owner/etc.
            plan_dir = repo.path / "plan-iter"
            plan_dir.mkdir()
            plan = lane_cli_args(plan_dir, ["coherence", "feasibility"], kind="design", mode="plan")
            (plan_dir / "coherence.json").write_text(json.dumps({
                "reviewer": "ce-coher-rev-1", **BOUND,
                "findings": [{
                    "title": "Missing edge case",
                    "severity": "P1",
                    "section": "U9 palette, Approach",
                    "finding_type": "omission",
                    "autofix_class": "gated_auto",
                    "suggested_fix": "Document the rule.",
                    "confidence": 100,
                    "why_it_matters": "Implementers must guess.",
                    "evidence": ["Quoted sentence."],
                }],
                "residual_risks": [],
                "deferred_questions": [],
            }))
            (plan_dir / "feasibility.json").write_text(json.dumps({
                "reviewer": "ce-feas-rev-1", **BOUND,
                "findings": [],
                "residual_risks": [],
                "deferred_questions": [],
            }))
            fm_plan = self.run_ops("findings-mechanics", *plan)
            self.assertEqual(fm_plan.returncode, 0, fm_plan.stdout + fm_plan.stderr)
            self.assertEqual(json.loads(fm_plan.stdout)["files_checked"], 2)

            as_code = self.run_ops("findings-mechanics", *plan[:-1], "code")
            self.assertEqual(as_code.returncode, 1, as_code.stdout + as_code.stderr)
            self.assertIn("missing fields", as_code.stderr)

    def test_review_ledger_persists_across_iterations_and_ignores_line_shifts(self):
        with TempGitRepo() as repo:
            root = repo.path / "review"

            def review(attempt: int, *findings: dict) -> dict:
                directory = root / f"attempt-{attempt}"
                directory.mkdir(parents=True)
                args = lane_cli_args(directory, ["correctness"], attempt=attempt)
                write_lane(directory, "correctness", {"workflow_id": "wf", "attempt": attempt, "candidate_sha": SHA_A},
                           findings)
                if attempt > 1:
                    args += ["--prior-ledger", str(root / f"attempt-{attempt - 1}" / "ledger.json")]
                proc = self.run_ops("review-ledger", *args, "--max-attempts", "4",
                                    "--output", str(directory / "ledger.json"))
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                return json.loads((directory / "ledger.json").read_text())

            shifted = {**code_finding("b.py", "Shifted  bug", "P2", 75), "line": 20}
            s1 = review(1, code_finding("a.py", "Fixed bug"), shifted)
            self.assertEqual((s1["open_blocking"], s1["open_advisory"], s1["resolved_count"]), (1, 1, 0))
            self.assertEqual(s1["verdict"], "changes_required")

            # "Fixed bug" is gone; "Shifted bug" moves from line 20 to 21 with normalized spacing.
            s2 = review(2, {**shifted, "title": "shifted bug", "line": 21})
            self.assertEqual((s2["open_blocking"], s2["open_advisory"], s2["resolved_count"]), (0, 1, 1))
            self.assertEqual(s2["verdict"], "approved")
            open_finding = next(f for f in s2["findings"] if f["status"] == "open")
            self.assertEqual((open_finding["first_seen_attempt"], open_finding["last_seen_attempt"]), (1, 2))
            self.assertEqual(len(s2["findings"]), 2)

            # An already-resolved finding is kept but not counted as resolved again.
            s3 = review(3, {**shifted, "title": "shifted bug", "line": 22})
            self.assertEqual((s3["resolved_count"], len(s3["findings"])), (0, 2))


class GuardHookTests(unittest.TestCase):
    HOOK = OVERLAY_SCRIPTS / "guard-hook.sh"

    def test_fast_path_allows_unrelated_tool_call_quickly(self):
        import time
        payload = json.dumps({"tool_name": "Read", "tool_input": {"file_path": "src/main.py"}})
        t0 = time.monotonic()
        proc = subprocess.run(
            [str(self.HOOK), "pre"], check=False, input=payload, capture_output=True, text=True,
            env={"HOME": "/tmp", "PATH": "/usr/local/bin:/usr/bin:/bin"}, timeout=5,
        )
        elapsed_ms = (time.monotonic() - t0) * 1000
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLess(elapsed_ms, 50, f"guard-hook fast path took {elapsed_ms:.1f}ms")

    def test_pre_tool_use_blocks_direct_requirements_edit(self):
        with TempGitRepo() as repo:
            repo.commit({"docs/REQUIREMENTS.md": "# Requirements\n"}, "init req")
            payload = json.dumps({
                "tool_name": "Edit",
                "tool_input": {"file_path": str(repo.path / "docs" / "REQUIREMENTS.md")},
            })
            proc = subprocess.run(
                [str(self.HOOK), "pre"], check=False, input=payload, capture_output=True, text=True,
                env={
                    "HOME": "/tmp", "PATH": "/usr/local/bin:/usr/bin:/bin",
                    "GC_WORK_DIR": str(repo.path),
                },
                timeout=5,
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)


class TransitionSkipAndSetupReviewTests(MockCase):
    LOOP = "review.compound-code-review-loop"

    def review_lane_beads(self, attempt: int) -> tuple[list[dict], str]:
        """The loop body as gc v1.5.1 mints it: iteration 1 refs are unprefixed, later ones prefixed."""
        scope = f"{'' if attempt == 1 else 'compound-build.'}{self.LOOP}.iteration.{attempt}"
        formula = tomllib.loads((PACK_DIR / "formulas" / "compound-code-review.toml").read_text())
        rows = []
        for tmpl in formula.get("template", []):
            for child in tmpl.get("children", []):
                if "ce.review_key" not in (child.get("metadata") or {}):
                    continue
                step_id = child["id"].replace("{target}", "review")
                key = child["metadata"]["ce.review_key"]
                meta = {
                    "gc.root_bead_id": "dr-root", "gc.step_id": step_id, "gc.step_ref": f"{scope}.{step_id}",
                    "gc.scope_ref": scope, "gc.attempt": str(attempt), "ce.review_key": key,
                }
                rows.append(bead(f"dr-{key}", metadata=meta))
                if "retry" in child:
                    rows.append(bead(f"dr-{key}-try", metadata={**meta, "gc.step_ref": f"{scope}.{step_id}.attempt.1"}))
        return rows, scope

    def arrange_setup(self, attempt=1, *decoys, root=None):
        repo = self.repo(Path(tempfile.mkdtemp(prefix="setup-", dir=self.mock.root)))
        base = repo.head()
        head = repo.commit({"main.go": "package main\nfunc main() {}\n", "README.md": "# docs\n"}, "small go and md")
        self.art = Path(tempfile.mkdtemp(prefix="art-", dir=self.mock.root))
        self.head = head
        lanes, scope = self.review_lane_beads(attempt)
        self.mock.set_beads(
            bead("dr-check", metadata={
                "gc.root_bead_id": "dr-root", "gc.transition.action": "setup-review",
                "gc.step_id": "review.setup-compound-code-review",
                "gc.step_ref": f"{scope}.review.setup-compound-code-review",
                "gc.scope_ref": scope, "gc.attempt": str(attempt),
            }),
            bead("dr-root", metadata={
                "gc.work_dir": str(repo.path), "gc.build.artifact_root": str(self.art),
                "gc.build.base_sha": base, "gc.build.integration_sha": head, "gc.var.tier": "standard",
                **(root or {}),
            }),
            *lanes,
            *[bead(name, metadata={**lanes[0]["metadata"], "gc.step_ref": f"{scope}.review.security-review",
                                   **changes}) for name, changes in decoys],
        )
        return [b["id"] for b in lanes]

    def closed(self, ids) -> set[str]:
        return {i for i in ids if self.mock.bead(i)["status"] == "closed"}

    def test_real_compound_code_review_toml_skips_exactly_the_unselected_lanes(self):
        for attempt in (1, 2):
            with self.subTest(attempt=attempt):
                lanes = self.arrange_setup(attempt)
                proc = self.check("transition.sh", "dr-check")
                self.assertExit(proc, 0, "transition (setup-review)")
                manifest = json.loads(
                    (self.art / f"evidence/review/implementation/attempt-{attempt}/lanes-manifest.json").read_text())
                self.assertEqual((manifest["workflow_id"], manifest["attempt"], manifest["candidate_sha"]),
                                 ("dr-root", attempt, self.head))
                expected = {f"dr-{key}" for key in manifest["skipped_lanes"]}
                self.assertIn("learnings", manifest["skipped_lanes"])
                expected.add("dr-learnings-try")
                self.assertEqual(self.closed(lanes), expected)
                self.assertEqual(self.mock.bead("dr-security")["metadata"]["code_review.gate_decision"], "skipped")
                self.assertTrue((self.art / f"evidence/review/implementation/attempt-{attempt}/delta.diff").stat().st_size)

    def test_v12_siblings_of_another_attempt_scope_or_ref_are_left_alone(self):
        loop = "compound-build." + self.LOOP
        decoys = (
            ("dr-no-attempt", {"gc.attempt": ""}),
            ("dr-old-attempt", {"gc.attempt": "1"}),
            ("dr-old-scope", {"gc.scope_ref": f"{loop}.iteration.1"}),
            ("dr-fuzzy", {"gc.step_ref": f"{loop}.iteration.2.review.pre-security-review"}),
            ("dr-nested", {"gc.step_ref": f"{loop}.iteration.2.review.security-review.spec"}),
            ("dr-other-root", {"gc.root_bead_id": "dr-elsewhere"}),
        )
        self.arrange_setup(2, *decoys)
        self.assertExit(self.check("transition.sh", "dr-check"), 0)
        self.assertEqual(self.closed(["dr-security"]), {"dr-security"})
        self.assertEqual(self.closed([name for name, _ in decoys]), set())

    def test_report_mode_scopes_its_evidence_apart(self):
        self.arrange_setup(1, root={"gc.var.review_mode": "report"})
        self.assertExit(self.check("transition.sh", "dr-check"), 0)
        self.assertTrue((self.art / "evidence/review/report/attempt-1/lanes-manifest.json").is_file())
        self.assertFalse((self.art / "evidence/review/implementation").exists())

    def test_r3_setup_review_refuses_a_directory_of_another_commit(self):
        lanes = self.arrange_setup(1)
        write_json(self.art / "evidence/review/implementation/attempt-1/correctness.json",
                   {"attempt": 1, "reviewed_sha": SHA_B})
        self.assertExit(self.check("transition.sh", "dr-check"), 1, "records reviewed_sha")
        self.assertEqual(self.closed(lanes), set())

    def test_skip_on_verdict_in_a_loop_closes_the_exact_step_and_its_first_iteration(self):
        scope = "compound-x.review-loop.iteration.3"

        def step(bead_id, ref, *, status="open", **meta):
            return bead(bead_id, status=status, metadata={
                "gc.root_bead_id": "dr-root", "gc.step_ref": f"{scope}.{ref}", "gc.scope_ref": scope,
                "gc.attempt": "3", **meta,
            })

        self.mock.set_beads(
            step("dr-check", "synthesize-review", **{
                "gc.step_id": "synthesize-review", "gc.transition.action": "skip-on-verdict",
                "gc.transition.verdict_key": "gc.docs_sweep.review_verdict",
                "gc.transition.skip_values": "pass", "gc.transition.skip_step_ref": "fix-findings",
            }),
            bead("dr-root", metadata={"gc.docs_sweep.review_verdict": "pass"}),
            step("dr-fix", "fix-findings"),
            step("dr-fix-it", "fix-findings.iteration.1", **{"gc.attempt": "1", "gc.scope_ref": ""}),
            step("dr-fix-scope", "fix-findings-scope-check"),
            step("dr-fix-old", "fix-findings", **{"gc.attempt": "2"}),
            bead("dr-fix-unbound", metadata={"gc.root_bead_id": "dr-root", "gc.step_id": "fix-findings"}),
        )
        self.assertExit(self.check("transition.sh", "dr-check", GC_RIG_ROOT=str(self.mock.root)), 0, "matched")
        self.assertEqual(self.closed(["dr-fix", "dr-fix-it", "dr-fix-scope", "dr-fix-old", "dr-fix-unbound"]),
                         {"dr-fix", "dr-fix-it"})

    def test_skip_on_verdict_at_top_level_and_noop_on_mismatch(self):
        def arrange(tier: str):
            def step(bead_id, ref, **fields):
                return bead(bead_id, metadata={"gc.root_bead_id": "dr-root", "gc.step_ref": ref}, **fields)

            self.mock.set_beads(
                bead("dr-check", metadata={
                    "gc.root_bead_id": "dr-root", "gc.step_id": "prepare", "gc.step_ref": "compound-build.prepare",
                    "gc.transition.action": "skip-on-verdict", "gc.transition.verdict_key": "gc.var.tier",
                    "gc.transition.skip_values": "tiny", "gc.transition.skip_step_ref": "plan-review,implement",
                }),
                bead("dr-root", metadata={"gc.var.tier": tier}),
                step("dr-plan", "compound-build.plan-review"),
                step("dr-plan-it", "plan-review.iteration.1"),
                step("dr-impl", "compound-build.implement"),
                step("dr-claimed", "compound-build.implement", status="in_progress"),
                step("dr-tiny", "compound-build.implement-tiny"),
                step("dr-shared", "compound-build.implement-same-session"),
            )

        ids = ["dr-plan", "dr-plan-it", "dr-impl", "dr-claimed", "dr-tiny", "dr-shared"]
        arrange("standard")
        # A retried check of a top-level step still binds the top-level steps.
        self.assertExit(self.check("transition.sh", "dr-check", GC_ITERATION="2", GC_RIG_ROOT=str(self.mock.root)), 0, "did not match")
        self.assertEqual(self.closed(ids), set())
        arrange("tiny")
        self.assertExit(self.check("transition.sh", "dr-check", GC_ITERATION="2", GC_RIG_ROOT=str(self.mock.root)), 0, "matched")
        self.assertEqual(self.closed(ids), {"dr-plan", "dr-plan-it", "dr-impl"})

    def test_a_respawned_nested_iteration_takes_its_attempt_from_the_step_ref(self):
        """gc v1.5.1 gives it no scope_ref and gc.attempt=1, whatever the outer iteration is."""
        self.mock.set_beads(bead("dr-step", metadata={
            "gc.step_ref": "compound-x.review-loop.iteration.3.fact-check.iteration.1", "gc.attempt": "1",
        }))
        proc = self.mock.run(["python3", OVERLAY_SCRIPTS / "gc_ops.py", "resolve-context", "--bead-id", "dr-step"])
        self.assertExit(proc, 0)
        self.assertEqual(json.loads(proc.stdout)["attempt"], "3")


class GcOpsHookAndProposalTests(unittest.TestCase):
    GC_OPS = OVERLAY_SCRIPTS / "gc_ops.py"

    def run_scrubbed(self, *args: str, stdin: str = "", cwd: Path | None = None) -> subprocess.CompletedProcess:
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run(
            ["python3", str(self.GC_OPS), *args],
            check=False, input=stdin, capture_output=True, text=True, env=env, cwd=cwd, timeout=30,
        )

    def hook_pre(self, cmd: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}})
        return self.run_scrubbed("hook-pre", stdin=payload, cwd=cwd)

    def test_hook_pre_git_commit_and_requirements_guards(self):
        with TempGitRepo() as repo:
            repo.commit({"docs/REQUIREMENTS.md": "# Req\n"}, "init")
            msg_file = repo.path / "bad_msg.txt"
            msg_file.write_text("per user request\n")

            blocked = (
                f'git -C "{repo.path}" commit -m "per user request"',
                'git commit -am "per user request"',
                'git commit -m="per user request"',
                f'git commit -F "{msg_file}"',
                "cp /tmp/b.md docs/REQUIREMENTS.md",
                "git checkout -- docs/REQUIREMENTS.md",
                "python3 -c \"open('docs/REQUIREMENTS.md','w').write('x')\"",
            )
            for cmd in blocked:
                with self.subTest(blocked=cmd):
                    p = self.hook_pre(cmd, cwd=repo.path)
                    self.assertEqual(p.returncode, 2, f"{cmd}: {p.stdout} {p.stderr}")

            allowed = (
                "grep foo src/a.py > out.txt && cat docs/REQUIREMENTS.md",
                "cp docs/REQUIREMENTS.md /tmp/b.md",
                "python3 .gc-scripts/gc_ops.py apply-proposal plans/requirements-proposals/p.yaml",
            )
            for cmd in allowed:
                with self.subTest(allowed=cmd):
                    p = self.hook_pre(cmd, cwd=repo.path)
                    self.assertEqual(p.returncode, 0, f"{cmd}: {p.stdout} {p.stderr}")

    def test_apply_proposal_bootstrap_crud_dry_run_and_guards(self):
        with TempGitRepo() as repo:
            prop = repo.path / "plans" / "requirements-proposals" / "init.yaml"
            prop.parent.mkdir(parents=True, exist_ok=True)
            prop.write_text(
                "schema: requirements.proposal.v1\n"
                "id: PROP-001\n"
                "status: proposed\n"
                "components:\n"
                "  core:\n"
                "    paths:\n"
                "      - src/\n"
                "add:\n"
                "  - id: CORE-001\n"
                "    component: core\n"
                "    text: Keep builds deterministic\n"
                "    verify: make test\n"
                "  - id: CORE-002\n"
                "    component: core\n"
                "    text: Validate inputs\n"
                "    verify: make check\n"
            )
            dry = self.run_scrubbed("apply-proposal", str(prop), "--repo", str(repo.path), "--dry-run")
            self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
            self.assertFalse((repo.path / "docs" / "REQUIREMENTS.md").exists())

            base = repo.head()
            ap1 = self.run_scrubbed("apply-proposal", str(prop), "--repo", str(repo.path), "--by", "tester", "--ref", "REF-1")
            self.assertEqual(ap1.returncode, 0, ap1.stdout + ap1.stderr)
            self.assertTrue((repo.path / "docs" / "REQUIREMENTS.md").is_file())

            prop2 = repo.path / "plans" / "requirements-proposals" / "edit.yaml"
            prop2.write_text(
                "schema: requirements.proposal.v1\n"
                "id: PROP-002\n"
                "status: proposed\n"
                "update:\n"
                "  - id: CORE-001\n"
                "    text: Keep builds strictly deterministic\n"
                "remove:\n"
                "  - CORE-002\n"
            )
            ap2 = self.run_scrubbed("apply-proposal", str(prop2), "--repo", str(repo.path), "--by", "tester", "--ref", "REF-2")
            self.assertEqual(ap2.returncode, 0, ap2.stdout + ap2.stderr)
            req_text = (repo.path / "docs" / "REQUIREMENTS.md").read_text(encoding="utf-8")
            self.assertIn("strictly deterministic", req_text)
            self.assertNotIn("CORE-002", req_text)

            repo.git("add", "-A")
            repo.git("commit", "-q", "-m", "apply requirements proposals")
            dg = self.run_scrubbed("diff-guard", "--repo", str(repo.path), "--diff", f"{base}..HEAD")
            self.assertEqual(dg.returncode, 0, dg.stdout + dg.stderr)
            val = self.run_scrubbed("validate", "--repo", str(repo.path))
            self.assertEqual(val.returncode, 0, val.stdout + val.stderr)


class ScGx9PortabilityAndFallbackTests(unittest.TestCase):
    def test_resolve_rig_root_from_checks_scripts_and_pack_source(self):
        tmp = helpers.tmpdir("rigroot")
        self.addCleanup(shutil.rmtree, tmp)
        rig = tmp / "my-rig"
        (rig / ".git").mkdir(parents=True)
        checks = rig / ".gc-scripts" / "checks"
        checks.mkdir(parents=True)
        shutil.copy2(CHECKS / "lib-check-helpers.sh", checks / "lib-check-helpers.sh")
        shutil.copy2(CHECKS / "lib-check-helpers.sh", rig / ".gc-scripts" / "lib-check-helpers.sh")

        for arg, expected in ((checks, str(rig)), (rig / ".gc-scripts", str(rig))):
            with self.subTest(script_dir=str(arg)):
                proc = subprocess.run(
                    ["bash", "-euo", "pipefail", "-c", 'source "$1"; resolve_rig_root "$2"',
                     "bash", str(checks / "lib-check-helpers.sh"), str(arg)],
                    check=False, env={"PATH": "/usr/local/bin:/usr/bin:/bin"}, capture_output=True, text=True,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stdout.strip(), expected)

        bad = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", 'source "$1"; resolve_rig_root "$2"',
             "bash", str(CHECKS / "lib-check-helpers.sh"), str(CHECKS)],
            check=False, env={"PATH": "/usr/local/bin:/usr/bin:/bin"}, capture_output=True, text=True,
        )
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("pack source path", bad.stderr)

    def test_docker_cleanup_rootless_socket_fallback(self):
        tmp = helpers.tmpdir("dcleanup")
        self.addCleanup(shutil.rmtree, tmp)
        sock = socket.socket(socket.AF_UNIX)
        self.addCleanup(sock.close)
        sock_path = tmp / "docker.sock"
        sock.bind(str(sock_path))
        fake_bin = tmp / "bin"
        fake_bin.mkdir()
        docker = fake_bin / "docker"
        docker.write_text('#!/bin/sh\necho "DOCKER_HOST=${DOCKER_HOST:-unset}" >&2\nexit 1\n')
        docker.chmod(0o755)
        proc = subprocess.run(
            ["bash", str(PACK_DIR / "assets" / "scripts" / "docker-cleanup.sh")],
            check=False, env={"PATH": f"{fake_bin}:/usr/local/bin:/usr/bin:/bin", "XDG_RUNTIME_DIR": str(tmp)},
            capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn(f"unix://{sock_path}", proc.stdout + proc.stderr)

    def test_dolt_compact_errors_explicitly_without_city_toml(self):
        tmp = helpers.tmpdir("doltcompact")
        self.addCleanup(shutil.rmtree, tmp)
        # Copy into an isolated tree so walking ../.. ../../../.. cannot hit a parent city.toml.
        isolated_script = tmp / "a" / "b" / "c" / "d" / "assets" / "scripts" / "dolt-compact.sh"
        isolated_script.parent.mkdir(parents=True)
        shutil.copy2(PACK_DIR / "assets" / "scripts" / "dolt-compact.sh", isolated_script)
        isolated_cwd = tmp / "cwd"
        isolated_cwd.mkdir()
        proc = subprocess.run(
            ["bash", str(isolated_script)],
            check=False, cwd=isolated_cwd, env={"PATH": "/usr/local/bin:/usr/bin:/bin"}, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("city.toml", proc.stderr)

    def test_settings_json_hook_fallback_prefixes(self):
        raw = (PACK_DIR / "overlay" / "per-provider" / "claude" / ".claude" / "settings.json").read_text()
        data = json.loads(raw)
        expected_prefix = "${GC_RIG_ROOT:-${GC_DIR:-${GC_BEADS_SCOPE_ROOT:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}}}/.gc-scripts/"
        found = 0
        for event_entries in data["hooks"].values():
            for entry in event_entries:
                for hook in entry.get("hooks", []):
                    cmd = hook.get("command", "")
                    if ".gc-scripts/" in cmd:
                        self.assertIn(expected_prefix, cmd)
                        found += 1
        self.assertEqual(found, 5)


class FailClosedAuditRegressions(MockCase):
    """Negative regression tests for follow-up audit P1 #1-#6 and P2 #7-#10."""

    GC_OPS = OVERLAY_SCRIPTS / "gc_ops.py"

    def run_ops(self, *args: str) -> subprocess.CompletedProcess:
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run(
            ["python3", str(self.GC_OPS), *args],
            check=False, capture_output=True, text=True, env=env, timeout=30,
        )

    def test_p1_1_committed_bugfix_requirements_mutation_and_head_drift_rejected(self):
        with TempGitRepo() as repo:
            sha_a = repo.commit({"docs/REQUIREMENTS.md": "# Req\n", "app.py": "x = 1\n"}, "base")
            sha_b = repo.commit({"app.py": "x = 2\n"}, "clean fix")
            sha_c = repo.commit({"docs/REQUIREMENTS.md": "# Req mutated\n"}, "unapproved req mutation")

            # Bugfix root keys must be resolved by repo-guard-check.sh and catch mutation at HEAD (C).
            self.mock.set_beads(
                bead("bf-step", metadata={"gc.root_bead_id": "bf-root", "gc.guard.mode": "gate", "gc.guard.bundle": "work"}),
                bead("bf-root", metadata={"gc.work_dir": str(repo.path), "gc.bugfix.base_sha": sha_a, "gc.bugfix.head_sha": sha_c}),
            )
            proc = self.check("repo-guard-check.sh", "bf-step", GC_RIG_ROOT=str(repo.path))
            self.assertExit(proc, 1, "unapproved_requirements_mutation")

            # Claiming head=B while live HEAD=C must be rejected by worktree-commit-hygiene.sh,
            # and checkpoint ref must NOT be created on failure.
            self.mock.set_beads(
                bead("hy-step", metadata={"gc.root_bead_id": "hy-root", "base_sha": sha_a, "commit_sha": sha_b, "gc.worktree.checkpoint": "true"}),
                bead("hy-root", metadata={"gc.work_dir": str(repo.path)}),
            )
            proc2 = self.check("worktree-commit-hygiene.sh", "hy-step", GC_RIG_ROOT=str(repo.path))
            self.assertExit(proc2, 1, "does not match live HEAD")
            cp = subprocess.run(
                ["git", "-C", str(repo.path), "show-ref", "--verify", "refs/gc-checkpoints/hy-root/hy-step"],
                check=False, capture_output=True, text=True,
            )
            self.assertNotEqual(cp.returncode, 0, "checkpoint ref must not be created on failed hygiene")

            # Missing base_sha on committed hygiene check must fail closed.
            self.mock.set_beads(
                bead("nb-step", metadata={"gc.root_bead_id": "nb-root"}),
                bead("nb-root", metadata={"gc.work_dir": str(repo.path)}),
            )
            proc3 = self.check("worktree-commit-hygiene.sh", "nb-step", GC_RIG_ROOT=str(repo.path))
            self.assertExit(proc3, 1, "base_sha")

    def test_p1_3_review_ledger_carries_forward_blockers_from_missing_lanes(self):
        tmp = helpers.tmpdir("ledger_cov")
        self.addCleanup(shutil.rmtree, tmp)
        iter1 = tmp / "attempt-1"
        iter2 = tmp / "attempt-2"
        manifest = {
            "schema": "gc.evidence.lanes_manifest.v1", "workflow_id": "wf", "kind": "design", "attempt": 1,
            "candidate_sha": SHA_A, "required_lanes": ["coherence", "feasibility", "scope"],
            "optional_lanes": [], "skipped_lanes": [],
        }
        write_json(iter1 / "lanes-manifest.json", manifest)
        write_json(iter2 / "lanes-manifest.json", {**manifest, "attempt": 2})
        finding = {
            "title": "Critical plan gap", "severity": "P0", "confidence": 100, "section": "plan",
            "why_it_matters": "w", "finding_type": "omission", "autofix_class": "manual", "evidence": ["e"],
        }
        write_lane(iter1, "coherence", manifest, [finding])
        write_lane(iter1, "feasibility", manifest)
        write_lane(iter1, "scope", manifest)

        def ledger(directory, attempt, *extra):
            return self.run_ops(
                "review-ledger", "--input-dir", str(directory), "--manifest", str(directory / "lanes-manifest.json"),
                "--workflow-id", "wf", "--attempt", str(attempt), "--reviewed-sha", SHA_A, "--mode", "plan",
                "--max-attempts", "4", "--output", str(directory / "ledger.json"), *extra,
            )

        p1 = ledger(iter1, 1)
        self.assertEqual(p1.returncode, 0, p1.stderr)
        d1 = json.loads(p1.stdout)
        self.assertEqual((d1["open_blocking"], d1["verdict"]), (1, "changes_required"))

        # Attempt 2 drops coherence & feasibility — only scope.json present.
        write_lane(iter2, "scope", {**manifest, "attempt": 2})
        p2 = ledger(iter2, 2, "--prior-ledger", str(iter1 / "ledger.json"), "--fail-on-blocking")
        self.assertEqual(p2.returncode, 1, p2.stderr)
        d2 = json.loads(p2.stdout)
        self.assertEqual((d2["open_blocking"], d2["carried_forward_count"], d2["resolved_count"]), (1, 1, 0))
        self.assertEqual(d2["verdict"], "changes_required")
        self.assertIn("coherence", d2["missing_lanes"])

    def test_p1_4_bare_approval_proposal_without_schema_and_provenance_rejected(self):
        with TempGitRepo() as repo:
            base = repo.commit({"docs/REQUIREMENTS.md": "# Req v1\n"}, "init")
            head = repo.commit({"docs/REQUIREMENTS.md": "# Req v2\n"}, "mutate")
            cur_sha = hashlib.sha256((repo.path / "docs/REQUIREMENTS.md").read_bytes()).hexdigest()
            prop = repo.path / "plans" / "requirements-proposals" / "forged.yaml"
            prop.parent.mkdir(parents=True, exist_ok=True)
            prop.write_text(f"status: approved\napproved_sha256: {cur_sha}\n", encoding="utf-8")

            proc = self.run_ops("diff-guard", "--repo", str(repo.path), "--base-sha", base, "--head-sha", head)
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)

    def test_p1_5_fix_green_fails_without_red_evidence(self):
        with TempGitRepo() as repo:
            repo.commit({"README.md": "# hi\n"}, "init")
            self.mock.set_beads(
                bead("fg-step", metadata={"gc.root_bead_id": "fg-root", "gc.verify.mode": "fix-green"}),
                bead("fg-root", metadata={
                    "gc.work_dir": str(repo.path), "gc.bugfix.artifact_root": str(self.mock.root / "fg-art"),
                    "gc.bugfix.base_sha": repo.head(),
                }),
            )
            proc = self.check("verify-project.sh", "fg-step", GC_RIG_ROOT=str(repo.path))
            self.assertExit(proc, 1, "repro_cmd")

    def test_p1_6_teardown_preserves_unmerged_detached_worktree(self):
        with TempGitRepo() as repo:
            base = repo.commit({"README.md": "# hi\n"}, "init")
            wt = repo.path / "worktrees" / "unmerged-wt"
            wt.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "-C", str(repo.path), "worktree", "add", "--detach", str(wt), base], check=True, capture_output=True)
            (wt / "unique.txt").write_text("unmerged work\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(wt), "add", "unique.txt"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(wt), "commit", "-m", "unmerged commit"], check=True, capture_output=True)

            self.mock.set_beads(
                bead("td-step", metadata={"gc.root_bead_id": "td-root", "gc.transition.action": "teardown"}),
                bead("td-root", status="closed", metadata={
                    "gc.work_dir": str(repo.path),
                    "gc.build.default_branch": "main",
                    "gc.build.integration_worktree": str(wt),
                    "gc.var.publish_mode": "ff_local",
                }),
            )
            proc = self.check("transition.sh", "td-step", GC_RIG_ROOT=str(repo.path))
            self.assertExit(proc, 0)
            self.assertTrue(wt.is_dir(), "unmerged detached worktree must be preserved by teardown")
            self.assertIn(f"preserving {wt}: unmerged", proc.stderr)

    def test_p2_10_validate_verdict_vocabulary_and_require_approve(self):
        tmp = helpers.tmpdir("verdict_vocab")
        self.addCleanup(shutil.rmtree, tmp)
        for status in ("changes_required", "blocked"):
            vf = tmp / f"{status}.md"
            vf.write_text(f"---\nstatus: {status}\n---\n# Report\n", encoding="utf-8")
            ok = self.run_ops("validate-verdict", "--path", str(vf), "--mode", "code")
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            rej = self.run_ops("validate-verdict", "--path", str(vf), "--mode", "code", "--require-approve")
            self.assertEqual(rej.returncode, 1)

    def test_formula_agnostic_custom_namespace_context_resolution(self):
        with TempGitRepo() as repo:
            base = repo.commit({"a.txt": "1\n"}, "init")
            head = repo.commit({"a.txt": "2\n"}, "change")
            self.mock.set_beads(
                bead("cx-step", metadata={"gc.root_bead_id": "cx-root", "gc.context.namespace": "mycustom"}),
                bead("cx-root", metadata={
                    "gc.mycustom.worktree": str(repo.path),
                    "gc.mycustom.base_sha": base,
                    "gc.mycustom.head_sha": head,
                    "gc.mycustom.artifact_root": str(repo.path / "out"),
                }),
            )
            proc = self.check("repo-guard-check.sh", "cx-step", GC_RIG_ROOT=str(repo.path))
            self.assertExit(proc, 0)

    def test_adversarial_bypasses_closed(self):
        """Regression tests for P0/P1 bypasses caught by the 3-agent adversarial review."""
        with TempGitRepo() as repo:
            base = repo.commit({"docs/REQUIREMENTS.md": "# Req v1\n", "app.py": "x = 1\n"}, "init")
            # 1. Linked worktree cannot self-approve via its own gitignored plans/requirements-proposals/.
            wt = repo.path / "worktrees" / "wt-self"
            wt.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "-C", str(repo.path), "worktree", "add", "--detach", str(wt), base], check=True, capture_output=True)
            (wt / "docs/REQUIREMENTS.md").write_text("# Mutated in WT\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(wt), "add", "docs/REQUIREMENTS.md"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(wt), "commit", "-m", "mutate req"], check=True, capture_output=True)
            wt_head = subprocess.run(["git", "-C", str(wt), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
            wt_sha = hashlib.sha256((wt / "docs/REQUIREMENTS.md").read_bytes()).hexdigest()
            self_prop = wt / "plans" / "requirements-proposals" / "self.yaml"
            self_prop.parent.mkdir(parents=True, exist_ok=True)
            self_prop.write_text(
                f"schema: requirements-approval.v1\nstatus: approved\ntarget_path: docs/REQUIREMENTS.md\n"
                f"approved_sha256: {wt_sha}\napproved_by: worker\napproval_ref: fake\n",
                encoding="utf-8",
            )
            p_wt = self.run_ops("diff-guard", "--repo", str(wt), "--base-sha", base, "--head-sha", wt_head)
            self.assertEqual(p_wt.returncode, 1, "linked worktree self-approval must be rejected")

            # 1b. Linked worktree of a bare repo must ALSO fail closed on self-approval.
            bare = repo.path.parent / "bare-repo.git"
            self.addCleanup(shutil.rmtree, bare, True)
            subprocess.run(["git", "clone", "--bare", str(repo.path), str(bare)], check=True, capture_output=True)
            bare_wt = repo.path.parent / "bare-wt"
            self.addCleanup(shutil.rmtree, bare_wt, True)
            subprocess.run(["git", "-C", str(bare), "worktree", "add", "--detach", str(bare_wt), base], check=True, capture_output=True)
            (bare_wt / "docs/REQUIREMENTS.md").write_text("# Mutated in bare WT\n", encoding="utf-8")
            b_sha = hashlib.sha256((bare_wt / "docs/REQUIREMENTS.md").read_bytes()).hexdigest()
            b_prop = bare_wt / "plans" / "requirements-proposals" / "self.yaml"
            b_prop.parent.mkdir(parents=True, exist_ok=True)
            b_prop.write_text(
                f"schema: requirements-approval.v1\nstatus: approved\ntarget_path: docs/REQUIREMENTS.md\n"
                f"approved_sha256: {b_sha}\napproved_by: worker\napproval_ref: fake\n",
                encoding="utf-8",
            )
            p_bwt = self.run_ops("diff-guard", "--repo", str(bare_wt))
            self.assertEqual(p_bwt.returncode, 1, "bare-repo linked worktree self-approval must be rejected")

            # 2. approved_by: null / blank approval_ref must be rejected (not stringified to 'None').
            null_prop = repo.path / "plans" / "requirements-proposals" / "null-prov.yaml"
            null_prop.parent.mkdir(parents=True, exist_ok=True)
            null_prop.write_text(
                f"schema: requirements-approval.v1\nstatus: approved\ntarget_path: docs/REQUIREMENTS.md\n"
                f"approved_sha256: {wt_sha}\napproved_by: null\napproval_ref:\n",
                encoding="utf-8",
            )
            p_null = self.run_ops("diff-guard", "--repo", str(wt), "--base-sha", base, "--head-sha", wt_head)
            self.assertEqual(p_null.returncode, 1, "null approved_by/approval_ref must be rejected")

            # 3. Single-rev --diff <rev> must hash working-tree bytes, not old committed blob at <rev>.
            v1_sha = hashlib.sha256((repo.path / "docs/REQUIREMENTS.md").read_bytes()).hexdigest()
            ok_prop = repo.path / "plans" / "requirements-proposals" / "v1.yaml"
            ok_prop.write_text(
                f"schema: requirements-approval.v1\nstatus: approved\ntarget_path: docs/REQUIREMENTS.md\n"
                f"approved_sha256: {v1_sha}\napproved_by: owner\napproval_ref: OK-1\n",
                encoding="utf-8",
            )
            (repo.path / "docs/REQUIREMENTS.md").write_text("# Uncommitted mutation\n", encoding="utf-8")
            p_single = self.run_ops("diff-guard", "--repo", str(repo.path), "--diff", base)
            self.assertEqual(p_single.returncode, 1, "single-rev --diff must inspect working tree")

            # 4. --preflight with base_sha must inspect working tree, not empty HEAD..HEAD.
            p_pre = self.check("repo-guard-check.sh", "", "--mode", "gate", "--bundle", "work", "--preflight", "--repo", str(repo.path), "--base-sha", base)
            self.assertExit(p_pre, 1, "unapproved_requirements_mutation")

            # 5. git mv docs/REQUIREMENTS.md must not bypass deletion detection (--no-renames).
            subprocess.run(["git", "-C", str(repo.path), "checkout", "--", "docs/REQUIREMENTS.md"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo.path), "mv", "docs/REQUIREMENTS.md", "docs/OLD.md"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo.path), "commit", "-m", "rename req"], check=True, capture_output=True)
            mv_head = repo.head()
            p_mv = self.run_ops("diff-guard", "--repo", str(repo.path), "--base-sha", base, "--head-sha", mv_head)
            self.assertEqual(p_mv.returncode, 1, "git mv of REQUIREMENTS.md must be caught")

        # 6. review-ledger must NEVER silently resolve an open P0 blocker when that lane is skipped on attempt 2.
        tmp = helpers.tmpdir("ledger_skip")
        self.addCleanup(shutil.rmtree, tmp)
        i1, i2 = tmp / "attempt-1", tmp / "attempt-2"
        a1 = lane_cli_args(i1, ["security", "correctness"])
        write_lane(i1, "security", {"workflow_id": "wf", "attempt": 1, "candidate_sha": SHA_A},
                   [code_finding("auth.py", "Auth bypass", "P0", 100)])
        write_lane(i1, "correctness", {"workflow_id": "wf", "attempt": 1, "candidate_sha": SHA_A})
        self.assertEqual(self.run_ops("review-ledger", *a1, "--max-attempts", "4", "--output", str(i1 / "ledger.json")).returncode, 0)

        a2 = lane_cli_args(i2, ["correctness"], attempt=2, skipped=["security"])
        write_lane(i2, "correctness", {"workflow_id": "wf", "attempt": 2, "candidate_sha": SHA_A})
        p_skip = self.run_ops("review-ledger", *a2, "--max-attempts", "4", "--output", str(i2 / "ledger.json"),
                              "--prior-ledger", str(i1 / "ledger.json"), "--fail-on-blocking")
        self.assertEqual(p_skip.returncode, 1, "skipped lane must not auto-resolve prior P0 blocker")
        d_skip = json.loads(p_skip.stdout)
        self.assertEqual((d_skip["open_blocking"], d_skip["verdict"]), (1, "changes_required"))

        # 7. fix-green must reject when repro_red_verified / repro_red_cmd_sha256 are unset.
        with TempGitRepo() as repo:
            repo.commit({"repro.sh": "#!/bin/sh\nexit 0\n"}, "init")
            rsha = hashlib.sha256((repo.path / "repro.sh").read_bytes()).hexdigest()
            self.mock.set_beads(
                bead("fg2-step", metadata={"gc.root_bead_id": "fg2-root", "gc.verify.mode": "fix-green"}),
                bead("fg2-root", metadata={
                    "gc.work_dir": str(repo.path),
                    "gc.bugfix.repro_cmd": "true",
                    "gc.bugfix.repro_file": "repro.sh",
                    "gc.bugfix.repro_sha256": rsha,
                    "gc.bugfix.artifact_root": str(self.mock.root / "fg2-art"),
                    "gc.bugfix.base_sha": repo.head(),
                }),
            )
            p_fg2 = self.check("verify-project.sh", "fg2-step", GC_RIG_ROOT=str(repo.path))
            self.assertExit(p_fg2, 1, "repro_red_verified")


class Wave1AFixAndSimplifyRegressions(MockCase):
    """Regression coverage for Wave 1A fix-and-simplify pass."""

    GC_OPS = OVERLAY_SCRIPTS / "gc_ops.py"

    def run_ops(self, *args: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        env = {"PATH": f"{self.mock.bin}:/usr/local/bin:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            ["python3", str(self.GC_OPS), *args],
            check=False, capture_output=True, text=True, env=env, timeout=30,
        )

    def test_mint_convoy_build_structured_validation_and_deps(self):
        with TempGitRepo() as repo:
            plan = repo.path / "plan.md"
            plan.write_text(
                "# Plan\n\n### U1-core: Core module\n\n### U1.2.3: Edge handling\n\n## UNIT-1-auth\n",
                encoding="utf-8",
            )
            art = repo.path / "plans" / "mint"
            root_meta = {
                "gc.work_dir": str(repo.path),
                "gc.build.plan_path": str(plan),
                "gc.build.artifact_root": str(art),
            }
            write_approval(art, "design", "dr-root", plan_digest=hashlib.sha256(plan.read_bytes()).hexdigest())
            self.mock.set_beads(bead("dr-root", metadata=root_meta))
            env_gc = {
                **self.mock.env,
                "GC_BIN": str(self.mock.bin / "gc"),
                "GC_RIG_ROOT": str(repo.path),
            }

            def mint(name: str, text: str, mode: str = "build") -> subprocess.CompletedProcess:
                p = repo.path / name
                p.write_text(text, encoding="utf-8")
                return self.run_ops(
                    "mint-convoy", "--root", "dr-root", "--plan", str(p), "--mode", mode, "--dry-run",
                    env_extra=env_gc,
                )

            # Empty work_items rejected in build mode.
            empty = "---\nschema: gc.build.decomposition.v1\nwork_items: []\n---\n# Empty\n"
            self.assertEqual(mint("empty.md", empty, "build").returncode, 1)

            # Invalid depends_on: non-list, non-string, unknown, self-dep, cycle.
            full_desc = "Implement the core handler logic and verify deterministic behavior across edge cases."
            bad_deps = [
                ("dep-str.md", 'depends_on: "ITEM-2"'),
                ("dep-int.md", "depends_on:\n      - 123"),
                ("dep-unknown.md", "depends_on:\n      - MISSING"),
                ("dep-self.md", "depends_on:\n      - ITEM-1"),
            ]
            for fname, dep_yaml in bad_deps:
                doc = (
                    "---\nschema: gc.build.decomposition.v1\nwork_items:\n"
                    f"  - id: ITEM-1\n    title: One\n    files:\n      - a.py\n    {dep_yaml}\n"
                    "    metadata:\n      plan_unit: U1-core\n"
                    f"---\n### ITEM-1\n{full_desc}\n"
                )
                self.assertEqual(mint(fname, doc).returncode, 1, fname)

            cycle_doc = (
                "---\nschema: gc.build.decomposition.v1\nwork_items:\n"
                "  - id: ITEM-1\n    title: One\n    files:\n      - a.py\n    depends_on:\n      - ITEM-2\n"
                "    metadata:\n      plan_unit: U1-core\n"
                "  - id: ITEM-2\n    title: Two\n    files:\n      - b.py\n    depends_on:\n      - ITEM-1\n"
                "    metadata:\n      plan_unit: U1.2.3\n"
                f"---\n### ITEM-1\n{full_desc}\n\n### ITEM-2\n{full_desc}\n"
            )
            cyc = mint("cycle.md", cycle_doc)
            self.assertEqual(cyc.returncode, 1)
            self.assertIn("cycle", cyc.stderr.lower())

            # Plan unit matching must not truncate at '-' or '.', and rejects placeholders.
            for bad_pu in ("U1", "TBD", "none"):
                doc = (
                    "---\nschema: gc.build.decomposition.v1\nwork_items:\n"
                    "  - id: ITEM-1\n    title: One\n    files:\n      - a.py\n"
                    f"    metadata:\n      plan_unit: {bad_pu}\n"
                    f"---\n### ITEM-1\n{full_desc}\n"
                )
                self.assertEqual(mint(f"pu-{bad_pu}.md", doc).returncode, 1, bad_pu)

            # ITEM-1-extra must not collide with ITEM-1; backticked `ITEM-1` must match.
            collide_doc = (
                "---\nschema: gc.build.decomposition.v1\nwork_items:\n"
                "  - id: ITEM-1\n    title: One\n    files:\n      - a.py\n"
                "    metadata:\n      plan_unit: U1-core\n"
                f"---\n### ITEM-1-extra\n{full_desc}\n"
            )
            self.assertEqual(mint("collide.md", collide_doc).returncode, 1)

            backtick_doc = (
                "---\nschema: gc.build.decomposition.v1\nwork_items:\n"
                "  - id: ITEM-1\n    title: One\n    files:\n      - a.py\n"
                "    metadata:\n      plan_unit: UNIT-1-auth\n"
                f"---\n### `ITEM-1`\n{full_desc}\n"
            )
            ok = mint("ok.md", backtick_doc)
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

            # Explicit short YAML description must not truncate detailed ### ITEM-1 section.
            trunc_doc = (
                "---\nschema: gc.build.decomposition.v1\nwork_items:\n"
                "  - id: ITEM-1\n    title: One\n    files:\n      - a.py\n"
                '    description: "Short summary covering only a tiny fraction."\n'
                "    metadata:\n      plan_unit: U1.2.3\n"
                f"---\n### ITEM-1\n{full_desc} Extra details on failure modes and cleanup.\n"
            )
            self.assertEqual(mint("trunc.md", trunc_doc).returncode, 1)

            # Empty files list rejected.
            nofiles_doc = (
                "---\nschema: gc.build.decomposition.v1\nwork_items:\n"
                "  - id: ITEM-1\n    title: One\n    files: []\n"
                "    metadata:\n      plan_unit: U1-core\n"
                f"---\n### ITEM-1\n{full_desc}\n"
            )
            self.assertEqual(mint("nofiles.md", nofiles_doc).returncode, 1)

            # Missing gc.build.plan_path fails closed.
            self.mock.set_beads(bead("dr-root", metadata={
                "gc.work_dir": str(repo.path),
                "gc.build.plan_path": str(repo.path / "does-not-exist.md"),
            }))
            self.assertEqual(mint("ok2.md", backtick_doc).returncode, 1)

            # Without gc.build.plan_path there is no approved plan to bind to, so nothing is minted.
            self.mock.set_beads(bead("dr-root", metadata={"gc.work_dir": str(repo.path), "gc.build.artifact_root": str(art)}))
            self_doc = (
                "---\nschema: gc.build.decomposition.v1\nwork_items:\n"
                "  - id: ITEM-1\n    title: One\n    files:\n      - a.py\n"
                "    metadata:\n      plan_unit: U2-other\n"
                f"---\n### U1-real\nHeading in decomp itself.\n\n### ITEM-1\n{full_desc}\n"
            )
            unbound = mint("no-ext-plan.md", self_doc)
            self.assertEqual(unbound.returncode, 1)
            self.assertIn("gc.build.plan_path", unbound.stderr)

    def test_mint_convoy_requires_an_approved_unchanged_plan(self):
        """A8: minting is bound to the plan bytes the design review approved."""
        with TempGitRepo() as repo:
            art = repo.path / "plans" / "b"
            plan = repo.write("plans/b/plan.md", "# Plan\n\n### U1: Core module\n")
            decomp = repo.write("plans/b/decomp.md", (
                "---\nschema: gc.build.decomposition.v1\nwork_items:\n"
                "  - id: ITEM-1\n    title: One\n    files:\n      - a.py\n    metadata:\n      plan_unit: U1\n"
                "---\n### ITEM-1\nImplement the core handler and verify deterministic behavior across edge cases.\n"
            ))
            self.mock.set_beads(bead("dr-root", metadata={
                "gc.work_dir": str(repo.path), "gc.build.plan_path": str(plan), "gc.build.artifact_root": str(art),
            }))
            env_gc = {**self.mock.env, "GC_RIG_ROOT": str(repo.path)}

            def mint() -> subprocess.CompletedProcess:
                return self.run_ops(
                    "mint-convoy", "--root", "dr-root", "--plan", str(decomp), "--mode", "build", "--dry-run", env_extra=env_gc,
                )

            digest = hashlib.sha256(plan.read_bytes()).hexdigest()
            self.assertExit(mint(), 1, "latest-approval.json")
            write_approval(art, "design", "dr-root", verdict="changes_required", plan_digest=digest)
            self.assertExit(mint(), 1, "expected 'approved'")
            write_approval(art, "design", "dr-other", plan_digest=digest)
            self.assertExit(mint(), 1, "workflow_id")
            write_approval(art, "design", "dr-root", plan_digest=digest)
            self.assertExit(mint(), 0)
            plan.write_text(plan.read_text() + "\nQuiet change after approval.\n")
            self.assertExit(mint(), 1, "changed after design approval")
            # A plan that defines no units cannot satisfy the membership check by default.
            plan.write_text("# Plan without units\n")
            write_approval(art, "design", "dr-root", plan_digest=hashlib.sha256(plan.read_bytes()).hexdigest())
            self.assertExit(mint(), 1, "defines no plan units")

    def test_transition_short_circuit_resolution_batch_skip_and_teardown(self):
        with TempGitRepo() as repo:
            zero_docs = repo.path / "docs-plan.md"
            zero_docs.write_text("---\nschema: docs-sweep.plan.v1\nmode: full\nedit_units: []\n---\n# Empty\n", encoding="utf-8")
            keep_kinds = ("workflow", "cleanup", "workflow-finalize", "scope", "scope-check", "ralph", "retry", "drain", "spec")
            controls = [
                bead(f"dr-ctl-{i}", status="open", metadata={"gc.root_bead_id": "dr-root", "gc.kind": k})
                for i, k in enumerate(keep_kinds)
            ]
            self.mock.set_beads(
                bead("dr-mint", metadata={"gc.root_bead_id": "dr-root", "gc.transition.action": "mint-convoy", "gc.transition.mode": "docs-sweep"}),
                bead("dr-root", metadata={"gc.work_dir": str(repo.path), "gc.docs_sweep.plan_path": str(zero_docs)}),
                bead("dr-step", status="open", metadata={"gc.root_bead_id": "dr-root", "gc.step_ref": "docs-sweep.integrate-edits"}),
                bead("dr-foreign", status="open", metadata={"gc.root_bead_id": "other-root"}),
                *controls,
            )
            p_sc = self.check("transition.sh", "dr-mint", GC_RIG_ROOT=str(repo.path))
            self.assertExit(p_sc, 0, "short-circuited")
            self.assertEqual(self.mock.bead("dr-step")["status"], "closed")
            self.assertEqual(self.mock.bead("dr-step")["metadata"].get("gc.outcome"), "skipped")
            self.assertEqual(self.mock.bead("dr-foreign")["status"], "open")
            for b in controls:
                self.assertEqual(self.mock.bead(b["id"])["status"], "open", b["metadata"]["gc.kind"])

            # Verify gc.outcome=skipped is stamped BEFORE bd close --force.
            log = [" ".join(a) for a in self.mock.calls("gc")]
            stamp_idx = next(i for i, c in enumerate(log) if "bd update dr-step" in c and "gc.outcome=skipped" in c)
            close_idx = next(i for i, c in enumerate(log) if "bd close dr-step --force" in c)
            self.assertLess(stamp_idx, close_idx)

            # batch_skip_beads rejects "labels": false.
            self.mock.set_beads(bead("dr-bad", labels=False))
            p_lbl = self.mock.run(
                ["bash", "-c", f'source "{OVERLAY_SCRIPTS / "checks" / "lib-check-helpers.sh"}" && batch_skip_beads "skip" dr-bad'],
                GC_BIN=str(self.mock.bin / "gc"),
            )
            self.assertNotEqual(p_lbl.returncode, 0)
            self.assertEqual(self.mock.bead("dr-bad")["status"], "open")

            # Build mode mint-convoy resolves gc.build.decomposition_path over gc.var.plan_path.
            plan_file = repo.path / "wrong-plan.md"
            plan_file.write_text("---\nschema: gc.build.plan.v1\n---\n# Not a decomp\n", encoding="utf-8")
            decomp = repo.path / "decomp.md"
            decomp.write_text(
                "---\nschema: gc.build.decomposition.v1\nwork_items:\n"
                "  - id: ITEM-1\n    title: One\n    files:\n      - a.py\n"
                "    metadata:\n      plan_unit: U1-core\n"
                "---\n### ITEM-1\nImplement feature one with clean behavior and targeted unit test coverage.\n",
                encoding="utf-8",
            )
            # Invoke via transition.sh without a bd create mock: error from gc_ops mentions decomp/plan, never wrong-plan.
            self.mock.set_beads(
                bead("dr-mint", metadata={"gc.root_bead_id": "dr-root", "gc.transition.action": "mint-convoy", "gc.transition.mode": "build"}),
                bead("dr-root", metadata={
                    "gc.work_dir": str(repo.path),
                    "gc.var.plan_path": str(plan_file),
                    "gc.build.decomposition_path": str(decomp),
                }),
            )
            p_res = self.check("transition.sh", "dr-mint", GC_RIG_ROOT=str(repo.path))
            self.assertNotIn("work_items", p_res.stderr)

            # Teardown removes clean merged separate-drain item worktree from convoy child.
            base = repo.head()
            clean_wt = repo.path / "worktrees" / "item-merged"
            clean_wt.parent.mkdir(parents=True, exist_ok=True)
            repo.add_worktree(clean_wt, base)
            self.mock.set_beads(
                bead("td-step", metadata={"gc.root_bead_id": "td-root", "gc.transition.action": "teardown"}),
                bead("td-root", status="closed", metadata={
                    "gc.work_dir": str(repo.path),
                    "gc.build.default_branch": "main",
                    "gc.build.implementation_convoy_id": "cv-1",
                    "gc.var.publish_mode": "ff_local",
                }),
                bead("item-1", status="closed", metadata={
                    "gc.build.root_bead_id": "td-root",
                    "gc.work_dir": str(clean_wt),
                }),
            )
            p_td = self.check("transition.sh", "td-step", GC_RIG_ROOT=str(repo.path))
            self.assertExit(p_td, 0, "removed")
            self.assertFalse(clean_wt.exists(), "clean merged item worktree should be removed on teardown")

    def test_verify_project_fd3_mutation_before_infra_crash_and_discover_gates(self):
        with TempGitRepo() as repo:
            marker = self.mock.root / "ran-second.txt"
            repo.commit({
                "go.mod": "module example.com/demo\n\ngo 1.22\n",
                "docs/REQUIREMENTS.md": (
                    "---\nschema: gc.requirements.v1\n---\n# Req\n\n## Canonical Contract\n\n```yaml\n"
                    "components:\n  core:\n    verify: \"echo req-check\"\n```\n"
                ),
                ".gc-verify.toml": (
                    "[gates]\n"
                    f"test = [\"cat\", \"touch {marker}\"]\n"
                ),
            }, "init")

            dg = json.loads(self.run_ops("discover-gates", "--repo", str(repo.path), "--format", "json").stdout)
            self.assertIn("echo req-check", dg["gates"]["test"]["commands"])
            self.assertEqual(dg["gates"]["format"]["commands"], ['command -v gofmt >/dev/null 2>&1 && out="$(gofmt -l .)" && test -z "$out"'])

            # FD 3 isolation: gate 1 (`cat`) cannot swallow gate 2.
            repo.commit({".gc-verify.toml": f'[gates]\ntest = ["cat", "touch {marker}"]\nformat = []\nlint = []\ntypecheck = []\ncoverage = []\n'}, "fd3")
            art = self.mock.root / "art-fd3"
            p_fd3 = self.check("verify-project.sh", "", "--repo", str(repo.path), "--artifact-root", str(art), "--mode", "item", GC_RIG_ROOT=str(repo.path))
            self.assertEqual(p_fd3.returncode, 0, p_fd3.stderr)
            self.assertTrue(marker.is_file(), "second gate was swallowed by first gate reading stdin")

            # Mutation + timeout exit 124 must fail as mutation (exit 1), NOT infra (75).
            repo.commit({"tracked.txt": "orig\n", ".gc-verify.toml": '[gates]\ntest = ["sh -c \'echo dirty >> tracked.txt; exit 124\'"]\nformat = []\nlint = []\ntypecheck = []\ncoverage = []\n'}, "mut")
            art = self.mock.root / "art-mut"
            p_mut = self.check("verify-project.sh", "", "--repo", str(repo.path), "--artifact-root", str(art), "--mode", "item", GC_RIG_ROOT=str(repo.path))
            self.assertExit(p_mut, 1, "verification_mutated_tree")

            # Native crash signal 139 (SIGSEGV) must be treated as failure (exit 1), NOT infra (75).
            repo.commit({".gc-verify.toml": '[gates]\ntest = ["sh -c \'exit 139\'"]\nformat = []\nlint = []\ntypecheck = []\ncoverage = []\n'}, "segv")
            art = self.mock.root / "art-segv"
            p_segv = self.check("verify-project.sh", "", "--repo", str(repo.path), "--artifact-root", str(art), "--mode", "item", GC_RIG_ROOT=str(repo.path))
            self.assertEqual(p_segv.returncode, 1, p_segv.stderr)

    def test_findings_mechanics_and_review_ledger_logical_lanes_and_floats(self):
        tmp = helpers.tmpdir("wave1a_lanes")
        self.addCleanup(shutil.rmtree, tmp)
        args = lane_cli_args(tmp, ["correctness", "gap-analysis"])
        for lane in ("correctness", "gap-analysis"):
            (tmp / f"{lane}.json").write_text(json.dumps({
                "review_key": lane, "reviewer": "ce-corr-rev", "agent": "ce-corr-rev", **BOUND,
                "findings": [], "residual_risks": [], "testing_gaps": [],
            }))
        fm = self.run_ops("findings-mechanics", *args)
        self.assertEqual(fm.returncode, 0, fm.stdout + fm.stderr)
        rl = self.run_ops("review-ledger", *args, "--max-attempts", "4", "--output", str(tmp / "ledger.json"))
        self.assertEqual(rl.returncode, 0, rl.stdout + rl.stderr)

        # Non-finite float confidence must return exit 1 (not 75).
        bad_dir = tmp / "bad-float"
        bad_args = lane_cli_args(bad_dir, ["correctness"])
        for label, val in (("inf", "Infinity"), ("nan", "NaN")):
            lane = {"reviewer": "ce-corr-rev", **BOUND, "residual_risks": [], "testing_gaps": [],
                    "findings": [{**code_finding(severity="P0"), "confidence": "VALUE"}]}
            (bad_dir / "correctness.json").write_text(json.dumps(lane).replace('"VALUE"', val))
            p_f = self.run_ops("review-ledger", *bad_args, "--max-attempts", "4", "--output", str(bad_dir / "ledger.json"))
            self.assertEqual(p_f.returncode, 1, f"{label}: {p_f.stdout + p_f.stderr}")
            self.assertIn("confidence", p_f.stderr)

        # A plan review missing lanes names each one.
        plan_dir = tmp / "plan"
        plan = lane_cli_args(plan_dir, ["coherence", "feasibility", "scope"], kind="design", mode="plan")
        (plan_dir / "coherence.json").write_text(json.dumps({
            "reviewer": "coherence", **BOUND, "findings": [], "residual_risks": [], "deferred_questions": [],
        }))
        fm_mix = self.run_ops("findings-mechanics", *plan)
        self.assertEqual(fm_mix.returncode, 1)
        self.assertIn("missing required lane output for 'feasibility'", fm_mix.stderr)
        self.assertIn("missing required lane output for 'scope'", fm_mix.stderr)

    def test_repo_guard_diff_guard_catches_uncommitted_requirements(self):
        with TempGitRepo() as repo:
            base = repo.commit({"docs/REQUIREMENTS.md": "# Req v1\n", "app.py": "x = 1\n"}, "base")
            head = repo.commit({"app.py": "x = 2\n"}, "clean code commit")
            (repo.path / "docs/REQUIREMENTS.md").write_text("# Uncommitted mutation\n", encoding="utf-8")
            self.mock.set_beads(
                bead("dg-step", metadata={"gc.root_bead_id": "dg-root", "gc.guard.mode": "diff-guard"}),
                bead("dg-root", metadata={"gc.work_dir": str(repo.path), "gc.build.base_sha": base, "gc.build.head_sha": head}),
            )
            proc = self.check("repo-guard-check.sh", "dg-step", GC_RIG_ROOT=str(repo.path))
            self.assertExit(proc, 1, "unapproved REQUIREMENTS.md mutation")

    def test_publish_research_light_digest_and_fail_closed_outcomes(self):
        with TempGitRepo() as repo:
            art = repo.path / "plans" / "res"
            art.mkdir(parents=True)
            dossier_path = art / "dossier.md"
            dossier_path.write_text(dossier("light"), encoding="utf-8")
            dsha = hashlib.sha256(dossier_path.read_bytes()).hexdigest()
            base_sha = repo.head()

            def run_pub(root_meta: dict[str, str]) -> subprocess.CompletedProcess:
                self.mock.set_beads(
                    bead("pr-step", status="in_progress", assignee=self.mock.session_id, metadata={"gc.root_bead_id": "pr-root"}),
                    bead("pr-root", metadata={
                        "gc.work_dir": str(repo.path),
                        "gc.research.artifact_root": str(art),
                        "gc.research.output_path": "docs/research/fixture.md",
                        "gc.research.slug": "fixture",
                        "gc.research.depth": "light",
                        "gc.research.output_mode": "report",
                        "gc.research.base_branch": "main",
                        "gc.research.base_sha": base_sha,
                        **root_meta,
                    }),
                )
                return self.mock.run(
                    [str(OVERLAY_SCRIPTS / "publish-research.sh")],
                    cwd=repo.path,
                    GC_BIN=str(self.mock.bin / "gc"),
                    GC_SESSION_ID=self.mock.session_id,
                    GC_TEMPLATE="demo-rig/demo.ce-work",
                    GC_RIG_ROOT=str(repo.path),
                    GIT_AUTHOR_NAME="t",
                    GIT_AUTHOR_EMAIL="t@example.invalid",
                    GIT_COMMITTER_NAME="t",
                    GIT_COMMITTER_EMAIL="t@example.invalid",
                )

            # 1. Light depth requires an approval record binding the dossier digest.
            p_noappr = run_pub({"gc.research.publish_mode": "branch"})
            self.assertEqual(p_noappr.returncode, 1, p_noappr.stderr)
            self.assertIn("latest-approval", self.mock.bead("pr-root")["metadata"].get("gc.research.publish_error", ""))
            write_approval(art, "research", "pr-root", approved_blob_sha256=dsha)

            # 2. push mode without an origin fails and keeps the recovery branch.
            p_noorig = run_pub({"gc.research.publish_mode": "push"})
            self.assertEqual(p_noorig.returncode, 1, p_noorig.stderr)
            self.assertIn("origin", p_noorig.stderr)
            self.assertTrue(repo.git("show-ref", "--verify", "refs/heads/research/fixture-pr-root"))

            # 3. ff_local mode with dirty launcher fails and keeps the recovery branch.
            repo.git("update-ref", "-d", "refs/heads/research/fixture-pr-root")
            (repo.path / "README.md").write_text("modified\n", encoding="utf-8")
            p_dirty = run_pub({"gc.research.publish_mode": "ff_local"})
            self.assertEqual(p_dirty.returncode, 1, p_dirty.stderr)
            self.assertIn("dirty", p_dirty.stderr)
            self.assertTrue(repo.git("show-ref", "--verify", "refs/heads/research/fixture-pr-root"))

    def test_publish_build_fail_closed_and_modes(self):
        with TempGitRepo() as repo:
            base_sha = repo.commit({"app.py": "v1\n", "docs/REQUIREMENTS.md": "# Req v1\n"}, "base")
            int_wt = self.mock.root / "int-wt"
            int_branch = "build/pb-root"
            repo.git("worktree", "add", "-b", int_branch, str(int_wt), base_sha)
            (int_wt / "app.py").write_text("v2\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(int_wt), "add", "app.py"], check=True)
            subprocess.run(["git", "-C", str(int_wt), "commit", "-q", "-m", "feat"], check=True, env={
                **os.environ,
                "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
            })
            int_sha = subprocess.check_output(["git", "-C", str(int_wt), "rev-parse", "HEAD"], text=True).strip()
            art_dir = self.mock.root / "pb-art"

            def run_pb(meta: dict[str, str], *, use_step: bool = False) -> subprocess.CompletedProcess:
                root_meta = {
                    "gc.work_dir": str(repo.path),
                    "gc.build.base_sha": base_sha,
                    "gc.build.default_branch": "main",
                    "gc.build.integration_branch": int_branch,
                    "gc.build.integration_worktree": str(int_wt),
                    "gc.build.integration_sha": int_sha,
                    "gc.build.code_review_status": "approved",
                    "gc.build.code_review_sha": int_sha,
                    "gc.build.integration_verified": "true",
                    "gc.build.integration_verified_sha": int_sha,
                    "gc.build.artifact_root": str(art_dir),
                    "gc.var.review_mode": "agent",
                    "gc.var.publish_mode": "ff_local",
                    **meta,
                }
                if Path(root_meta["gc.build.artifact_root"]) == art_dir:
                    kind = "report" if root_meta["gc.var.review_mode"] == "report" else "implementation"
                    sha = root_meta["gc.build.integration_sha"]
                    write_approval(art_dir, kind, "pb-root", candidate_sha=sha, approved_sha=sha)
                self.mock.set_beads(
                    bead("pb-step", status="in_progress", assignee=self.mock.session_id, metadata={"gc.root_bead_id": "pb-root"}),
                    bead("pb-root", metadata=root_meta),
                )
                extra_env = {} if use_step else {"GC_ROOT_BEAD_ID": "pb-root"}
                return self.mock.run(
                    [str(OVERLAY_SCRIPTS / "publish-build.sh")],
                    cwd=repo.path,
                    GC_BIN=str(self.mock.bin / "gc"),
                    GC_SESSION_ID=self.mock.session_id,
                    GC_RIG_ROOT=str(repo.path),
                    **extra_env,
                )

            # Fail-closed gates before any Git landing.
            for label, override in (
                ("report+ff_local", {"gc.var.review_mode": "report", "gc.var.publish_mode": "ff_local"}),
                ("report+push", {"gc.var.review_mode": "report", "gc.var.publish_mode": "push"}),
                ("unapproved", {"gc.build.code_review_status": "draft"}),
                ("review sha mismatch", {"gc.build.code_review_sha": base_sha}),
                ("unverified", {"gc.build.integration_verified": "false"}),
                ("verified sha mismatch", {"gc.build.integration_verified_sha": base_sha}),
            ):
                with self.subTest(gate=label):
                    proc = run_pb(override)
                    self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                    self.assertEqual(self.mock.bead("pb-root")["metadata"].get("gc.build.publish_status"), "failed")
                    self.assertTrue(self.mock.bead("pb-root")["metadata"].get("gc.build.publish_error"))
                    self.assertEqual(repo.head(), base_sha)

            # Dirty integration worktree is rejected before landing.
            (int_wt / "docs" / "REQUIREMENTS.md").write_text("# Tampered\n", encoding="utf-8")
            p_wt_dirty = run_pb({"gc.var.publish_mode": "branch"})
            self.assertNotEqual(p_wt_dirty.returncode, 0, p_wt_dirty.stdout + p_wt_dirty.stderr)
            self.assertIn("dirty", p_wt_dirty.stderr)

            # Committed unapproved REQUIREMENTS.md mutation is rejected by diff-guard.
            git_env = {
                **os.environ,
                "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
            }
            subprocess.run(["git", "-C", str(int_wt), "add", "docs/REQUIREMENTS.md"], check=True)
            subprocess.run(["git", "-C", str(int_wt), "commit", "-q", "-m", "tamper"], check=True, env=git_env)
            tamper_sha = subprocess.check_output(["git", "-C", str(int_wt), "rev-parse", "HEAD"], text=True).strip()
            p_dg = run_pb({
                "gc.var.publish_mode": "branch",
                "gc.build.integration_sha": tamper_sha,
                "gc.build.code_review_sha": tamper_sha,
                "gc.build.integration_verified_sha": tamper_sha,
            })
            self.assertNotEqual(p_dg.returncode, 0, p_dg.stdout + p_dg.stderr)
            self.assertIn("diff-guard", p_dg.stderr)
            subprocess.run(["git", "-C", str(int_wt), "reset", "--hard", int_sha], check=True)

            # branch mode preserves integration branch without moving main (also tests workflow-meta path).
            p_br = run_pb({"gc.var.publish_mode": "branch"}, use_step=True)
            self.assertEqual(p_br.returncode, 0, p_br.stderr)
            bm = self.mock.bead("pb-root")["metadata"]
            self.assertEqual(bm.get("gc.build.publish_status"), "noop")
            self.assertEqual(bm.get("gc.build.publish_action"), "branch_kept")
            self.assertEqual(bm.get("gc.build.published_sha"), int_sha)
            self.assertEqual(repo.head(), base_sha)
            self.assertTrue((art_dir / "publish-result.md").is_file())

            # report+branch with reported status succeeds as noop without modifying main.
            p_rep = run_pb({"gc.var.review_mode": "report", "gc.build.code_review_status": "reported", "gc.var.publish_mode": "branch"})
            self.assertEqual(p_rep.returncode, 0, p_rep.stderr)
            self.assertEqual(self.mock.bead("pb-root")["metadata"].get("gc.build.publish_action"), "branch_kept")
            self.assertEqual(repo.head(), base_sha)

            # push mode without origin fails closed.
            p_noorig = run_pb({"gc.var.publish_mode": "push"})
            self.assertNotEqual(p_noorig.returncode, 0, p_noorig.stderr)
            self.assertEqual(self.mock.bead("pb-root")["metadata"].get("gc.build.publish_remote_status"), "failed")

            # push mode with bare origin pushes and verifies remote ref.
            bare = self.mock.root / "origin.git"
            subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
            repo.git("remote", "add", "origin", str(bare))
            p_push = run_pb({"gc.var.publish_mode": "push"})
            self.assertEqual(p_push.returncode, 0, p_push.stderr)
            pm = self.mock.bead("pb-root")["metadata"]
            self.assertEqual(pm.get("gc.build.publish_status"), "published")
            self.assertEqual(pm.get("gc.build.publish_action"), "push")
            self.assertEqual(pm.get("gc.build.publish_remote_status"), "pushed")
            self.assertEqual(pm.get("gc.build.published_sha"), int_sha)
            rem_sha = subprocess.check_output(["git", "--git-dir", str(bare), "rev-parse", f"refs/heads/{int_branch}"], text=True).strip()
            self.assertEqual(rem_sha, int_sha)

            # Unwritable/blocked artifact root fails closed BEFORE moving main.
            blocked_art = self.mock.root / "blocked-art-file"
            blocked_art.write_text("not a dir\n", encoding="utf-8")
            p_art = run_pb({"gc.var.publish_mode": "ff_local", "gc.build.artifact_root": str(blocked_art)})
            self.assertNotEqual(p_art.returncode, 0, p_art.stderr)
            self.assertEqual(self.mock.bead("pb-root")["metadata"].get("gc.build.publish_status"), "failed")
            self.assertEqual(repo.head(), base_sha)

            # ff_local fails closed on dirty launcher, then succeeds when clean.
            (repo.path / "app.py").write_text("local edit\n", encoding="utf-8")
            p_dirty = run_pb({"gc.var.publish_mode": "ff_local"})
            self.assertNotEqual(p_dirty.returncode, 0, p_dirty.stderr)
            self.assertEqual(repo.head(), base_sha)
            repo.git("checkout", "-q", "--", "app.py")

            p_ff = run_pb({"gc.var.publish_mode": "ff_local"})
            self.assertEqual(p_ff.returncode, 0, p_ff.stderr)
            fm = self.mock.bead("pb-root")["metadata"]
            self.assertEqual(fm.get("gc.build.publish_status"), "published")
            self.assertEqual(fm.get("gc.build.publish_action"), "ff_local")
            self.assertEqual(fm.get("gc.build.published_sha"), int_sha)
            self.assertEqual(repo.head(), int_sha)

    def test_publish_docs_sweep_fail_closed_and_modes(self):
        with TempGitRepo() as repo:
            base_sha = repo.commit({"docs/README.md": "# v1\n", "docs/REQUIREMENTS.md": "# Req v1\n"}, "base")
            sweep_wt = self.mock.root / "sweep-wt"
            sweep_branch = "docs-sweep/ds-root"
            repo.git("worktree", "add", "-b", sweep_branch, str(sweep_wt), base_sha)
            (sweep_wt / "docs" / "README.md").write_text("# v2\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(sweep_wt), "add", "docs/README.md"], check=True)
            subprocess.run(["git", "-C", str(sweep_wt), "commit", "-q", "-m", "docs"], check=True, env={
                **os.environ,
                "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
            })
            final_sha = subprocess.check_output(["git", "-C", str(sweep_wt), "rev-parse", "HEAD"], text=True).strip()

            def run_ds(meta: dict[str, str], *, use_step: bool = False) -> subprocess.CompletedProcess:
                root_meta = {
                    "gc.work_dir": str(repo.path),
                    "gc.docs_sweep.base_sha": base_sha,
                    "gc.docs_sweep.base_branch": "main",
                    "gc.docs_sweep.branch": sweep_branch,
                    "gc.docs_sweep.worktree": str(sweep_wt),
                    "gc.docs_sweep.final_sha": final_sha,
                    "gc.docs_sweep.reviewed_sha": final_sha,
                    "gc.docs_sweep.review_verdict": "pass",
                    "gc.docs_sweep.artifact_root": str(self.mock.root / "ds-art"),
                    "gc.var.publish_mode": "ff_local",
                    **meta,
                }
                sha = root_meta["gc.docs_sweep.final_sha"] or final_sha
                write_approval(self.mock.root / "ds-art", "docs-sweep", "ds-root", candidate_sha=sha, approved_sha=sha)
                self.mock.set_beads(
                    bead("ds-step", status="in_progress", assignee=self.mock.session_id, metadata={"gc.root_bead_id": "ds-root"}),
                    bead("ds-root", metadata=root_meta),
                )
                extra_env = {} if use_step else {"GC_ROOT_BEAD_ID": "ds-root"}
                return self.mock.run(
                    [str(OVERLAY_SCRIPTS / "publish-docs-sweep.sh")],
                    cwd=repo.path,
                    GC_BIN=str(self.mock.bin / "gc"),
                    GC_SESSION_ID=self.mock.session_id,
                    GC_RIG_ROOT=str(repo.path),
                    **extra_env,
                )

            # Missing or non-pass review_verdict, missing final_sha, or missing/drifted reviewed_sha fail closed.
            for label, override in (
                ("empty verdict", {"gc.docs_sweep.review_verdict": ""}),
                ("needs-fixes verdict", {"gc.docs_sweep.review_verdict": "needs-fixes"}),
                ("missing final_sha", {"gc.docs_sweep.final_sha": "", "gc.docs_sweep.head_sha": ""}),
                ("missing reviewed_sha", {"gc.docs_sweep.reviewed_sha": ""}),
                ("drifted reviewed_sha", {"gc.docs_sweep.reviewed_sha": base_sha}),
            ):
                with self.subTest(gate=label):
                    p = run_ds(override)
                    self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
                    self.assertEqual(self.mock.bead("ds-root")["metadata"].get("gc.docs_sweep.publish_status"), "failed")
                    self.assertEqual(repo.head(), base_sha)

            # Dirty sweep worktree is rejected before landing.
            (sweep_wt / "docs" / "REQUIREMENTS.md").write_text("# Tampered\n", encoding="utf-8")
            p_sw_dirty = run_ds({"gc.var.publish_mode": "branch"})
            self.assertNotEqual(p_sw_dirty.returncode, 0, p_sw_dirty.stdout + p_sw_dirty.stderr)
            self.assertIn("dirty", p_sw_dirty.stderr)

            # Committed unapproved REQUIREMENTS.md mutation is rejected by diff-guard.
            git_env = {
                **os.environ,
                "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
            }
            subprocess.run(["git", "-C", str(sweep_wt), "add", "docs/REQUIREMENTS.md"], check=True)
            subprocess.run(["git", "-C", str(sweep_wt), "commit", "-q", "-m", "tamper"], check=True, env=git_env)
            tamper_sha = subprocess.check_output(["git", "-C", str(sweep_wt), "rev-parse", "HEAD"], text=True).strip()
            p_dg = run_ds({
                "gc.var.publish_mode": "branch",
                "gc.docs_sweep.final_sha": tamper_sha,
                "gc.docs_sweep.reviewed_sha": tamper_sha,
            })
            self.assertNotEqual(p_dg.returncode, 0, p_dg.stdout + p_dg.stderr)
            self.assertIn("diff-guard", p_dg.stderr)
            subprocess.run(["git", "-C", str(sweep_wt), "reset", "--hard", final_sha], check=True)

            # branch mode preserves sweep branch without modifying main (also tests workflow-meta path).
            p_br = run_ds({"gc.var.publish_mode": "branch"}, use_step=True)
            self.assertEqual(p_br.returncode, 0, p_br.stderr)
            bm = self.mock.bead("ds-root")["metadata"]
            self.assertEqual(bm.get("gc.docs_sweep.publish_status"), "noop")
            self.assertEqual(bm.get("gc.docs_sweep.publish_action"), "branch_kept")
            self.assertEqual(bm.get("gc.docs_sweep.published_sha"), final_sha)
            self.assertEqual(bm.get("gc.docs_sweep.pushed"), "false")
            self.assertEqual(repo.head(), base_sha)

            # ff_local fails closed when launcher switched off base_branch.
            repo.git("checkout", "-q", "-b", "other")
            p_sw = run_ds({"gc.var.publish_mode": "ff_local"})
            self.assertNotEqual(p_sw.returncode, 0, p_sw.stderr)
            self.assertIn("base_branch", p_sw.stderr)
            repo.git("checkout", "-q", "main")

            # push mode with bare origin pushes and verifies remote ref.
            bare = self.mock.root / "ds-origin.git"
            subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
            repo.git("remote", "add", "origin", str(bare))
            p_push = run_ds({"gc.var.publish_mode": "push"})
            self.assertEqual(p_push.returncode, 0, p_push.stderr)
            pm = self.mock.bead("ds-root")["metadata"]
            self.assertEqual(pm.get("gc.docs_sweep.publish_status"), "published")
            self.assertEqual(pm.get("gc.docs_sweep.publish_action"), "push")
            self.assertEqual(pm.get("gc.docs_sweep.pushed"), "true")
            rem_sha = subprocess.check_output(["git", "--git-dir", str(bare), "rev-parse", f"refs/heads/{sweep_branch}"], text=True).strip()
            self.assertEqual(rem_sha, final_sha)

            # ff_local lands cleanly on main (using head_sha fallback when final_sha empty).
            p_ff = run_ds({"gc.var.publish_mode": "ff_local", "gc.docs_sweep.final_sha": "", "gc.docs_sweep.head_sha": final_sha})
            self.assertEqual(p_ff.returncode, 0, p_ff.stderr)
            fm = self.mock.bead("ds-root")["metadata"]
            self.assertEqual(fm.get("gc.docs_sweep.publish_status"), "published")
            self.assertEqual(fm.get("gc.docs_sweep.publish_action"), "ff_local")
            self.assertEqual(fm.get("gc.docs_sweep.published_sha"), final_sha)
            self.assertEqual(repo.head(), final_sha)


class OpsCase(MockCase):
    """Direct gc_ops.py calls against the mocked gc."""

    def ops(self, *args, **env):
        return self.mock.run(["python3", OVERLAY_SCRIPTS / "gc_ops.py", *args], **env)


class ExecutionContext(OpsCase):
    def item(self, repo, base, head, *, root=None, anchor=None, step=None):
        self.mock.set_beads(
            bead("it-step", metadata={
                "gc.root_bead_id": "it-root", "gc.step_id": "implement",
                "gc.transition.action": "close-anchor", **(step or {}),
            }),
            bead("it-root", metadata={"gc.input_convoy_id": "it-unit", **(root or {})}),
            bead("it-unit", issue_type="convoy", metadata={
                "gc.synthetic_kind": "drain-unit-convoy", "gc.drain_member_id": "it-anchor",
            }),
            bead("it-anchor", metadata={
                "work_dir": str(repo.path), "gc.work_dir": str(repo.path),
                "gc.implementation.base_sha": base, "gc.implementation.head_sha": head,
                "gc.build.artifact_root": str(self.mock.root / "art"), **(anchor or {}),
            }),
            bead("it-other", metadata={}),
        )

    def test_missing_claimed_head_is_not_replaced_by_live_head(self):
        """B4: a committed check without a recorded head SHA fails instead of trusting HEAD."""
        repo = self.repo()
        base = repo.head()
        repo.commit({"a.py": "x = 1\n"}, "work")
        proc = self.ops("resolve-context", "--repo", str(repo.path), "--base-sha", base, "--require-committed")
        self.assertExit(proc, 1, "requires a recorded head SHA")

    def test_committed_context_reports_full_oids(self):
        repo = self.repo()
        base = repo.head()
        head = repo.commit({"a.py": "x = 1\n"}, "work")
        proc = self.ops("resolve-context", "--repo", str(repo.path), "--base-sha", base[:10],
                        "--head-sha", head[:10], "--require-committed")
        self.assertExit(proc, 0)
        ctx = json.loads(proc.stdout)
        self.assertEqual((ctx["base_sha"], ctx["claimed_head_sha"], ctx["live_head_sha"]), (base, head, head))
        # Unrelated history is not a valid range even when both commits exist.
        repo.git("checkout", "-q", "--orphan", "other")
        orphan = repo.commit({"b.py": "y = 1\n"}, "orphan")
        proc = self.ops("resolve-context", "--repo", str(repo.path), "--base-sha", base,
                        "--head-sha", orphan, "--require-committed")
        self.assertExit(proc, 1, "not an ancestor")

    def test_step_metadata_cannot_redirect_an_anchor(self):
        """B4: only the anchor says which checkout and commits were produced for it."""
        repo = self.repo()
        base = repo.head()
        head = repo.commit({"a.py": "x = 1\n"}, "work")
        decoy = self.repo()
        self.item(repo, base, head, step={
            "gc.work_dir": str(decoy.path), "gc.context.work_dir": str(decoy.path),
            "gc.base_sha": decoy.head(), "commit_sha": decoy.head(),
        })
        proc = self.ops("resolve-context", "--bead-id", "it-step", "--require-committed")
        self.assertExit(proc, 0)
        ctx = json.loads(proc.stdout)
        self.assertEqual(ctx["scope"], "anchor")
        self.assertEqual((ctx["anchor_id"], ctx["repo_path"], ctx["base_sha"], ctx["claimed_head_sha"]),
                         ("it-anchor", str(repo.path), base, head))
        proc = self.ops("resolve-context", "--bead-id", "it-step", "--repo", str(decoy.path))
        self.assertExit(proc, 1, "does not match anchor")

    def test_anchor_scope_rejects_missing_or_conflicting_sources(self):
        repo = self.repo()
        head = repo.head()
        self.item(repo, head, head, root={"gc.source_anchor_id": "it-other"})
        self.assertExit(self.ops("resolve-context", "--bead-id", "it-step", "--scope", "anchor"), 1, "conflicting source anchors")
        self.item(repo, head, head, root={"gc.source_anchor_id": "it-anchor"})
        self.assertExit(self.ops("resolve-context", "--bead-id", "it-step", "--scope", "anchor"), 0)
        self.item(repo, head, head, root={"gc.input_convoy_id": ""})
        self.assertExit(self.ops("resolve-context", "--bead-id", "it-step", "--scope", "anchor"), 1, "no source anchor")
        self.item(repo, head, head, anchor={"commit_sha": SHA_B})
        self.assertExit(self.ops("resolve-context", "--bead-id", "it-step", "--scope", "anchor"), 1, "conflicting head SHAs")

    def test_attempt_comes_from_the_innermost_loop(self):
        """R3: nested loops must not share the outer iteration number."""
        def attempt(meta: dict, *args, **env) -> str:
            self.mock.set_beads(bead("at-step", metadata={"gc.root_bead_id": "at-step", **meta}))
            proc = self.ops("resolve-context", "--bead-id", "at-step", *args, **env)
            self.assertExit(proc, 0)
            return json.loads(proc.stdout)["attempt"]

        nested = {"gc.scope_ref": "outer.iteration.2.inner.iteration.5", "gc.attempt": "1"}
        self.assertEqual(attempt(nested, GC_ITERATION="9"), "5")
        self.assertEqual(attempt({"gc.scope_ref": "body", "gc.attempt": "1"}, GC_ITERATION="3"), "3")
        self.assertEqual(attempt({"gc.attempt": "4"}), "4")
        self.assertEqual(attempt({}), "1")
        self.assertEqual(attempt(nested, "--attempt", "7"), "7")
        self.assertExit(self.ops("resolve-context", "--bead-id", "at-step", "--attempt", "0"), 2)

class VerdictBinding(OpsCase):
    def verdict(self, *args, **fields):
        path = write_json(self.mock.root / "verdict.json", {"verdict": "approve", **fields})
        return self.ops("validate-verdict", "--path", str(path), *args)

    def test_expected_sha_matches_only_reviewed_sha(self):
        """A4: no other digest field can stand in for the reviewed commit."""
        self.assertExit(self.verdict("--expected-sha", SHA_A, reviewed_sha=SHA_A, commit_sha=SHA_A), 0)
        self.assertExit(self.verdict("--expected-sha", SHA_A, reviewed_sha=SHA_A, commit_sha=SHA_B), 1, "commit_sha mismatch")
        self.assertExit(self.verdict("--expected-sha", SHA_A, commit_sha=SHA_A), 1, "reviewed_sha mismatch")
        self.assertExit(self.verdict("--expected-sha", SHA_A, dossier_sha256=SHA_A), 1, "reviewed_sha mismatch")
        self.assertExit(self.verdict("--expected-sha", SHA_A, reviewed_sha=SHA_B, commit_sha=SHA_A), 1, "reviewed_sha mismatch")

    def test_expected_values_must_be_full_digests(self):
        for bad in ("abc123", SHA_A.upper(), SHA_A + "0"):
            with self.subTest(bad):
                self.assertExit(self.verdict("--expected-sha", bad, reviewed_sha=bad), 1, "40-hex")
        digest = "d" * 64
        research = ("--mode", "research", "--expected-dossier-sha256")
        self.assertExit(self.verdict(*research, digest, dossier_sha256=digest), 0)
        self.assertExit(self.verdict(*research, digest, reviewed_sha=digest), 1, "dossier_sha256 mismatch")
        self.assertExit(self.verdict(*research, SHA_A, dossier_sha256=SHA_A), 1, "64-hex")
        self.assertExit(self.verdict("--expected-dossier-sha256", digest, dossier_sha256=digest), 1, "--mode research")


class RequirementsHistory(OpsCase):
    REL = "docs/REQUIREMENTS.md"

    def setUp(self):
        super().setUp()
        self.git_repo = self.repo()
        self.base = self.git_repo.commit({self.REL: "# Req v1\n", "a.py": "x = 1\n"}, "base")

    def approve(self, text: str, name="ok"):
        digest = hashlib.sha256(text.encode()).hexdigest()
        self.git_repo.write(f"plans/requirements-proposals/{name}.yaml", (
            "schema: requirements-approval.v1\nstatus: approved\ntarget_path: docs/REQUIREMENTS.md\n"
            f"approved_sha256: {digest}\napproved_by: owner\napproval_ref: OK-1\n"
        ))

    def guard(self, *, sub="diff-guard"):
        return self.ops(sub, "--repo", str(self.git_repo.path), "--base-sha", self.base, "--head-sha", self.git_repo.head())

    def test_reverted_intermediate_mutation_is_still_reported(self):
        self.git_repo.commit({self.REL: "# Smuggled\n"}, "mutate")
        self.git_repo.commit({self.REL: "# Req v1\n"}, "revert")
        self.assertEqual(self.git_repo.git("diff", "--name-only", f"{self.base}..HEAD"), "")
        self.assertExit(self.guard(), 1, "in commit", "no matching approved SHA")
        self.assertExit(self.guard(sub="gate"), 1, "unapproved_requirements_mutation")

    def test_every_intermediate_state_can_be_approved(self):
        self.git_repo.commit({self.REL: "# Req v2\n"}, "v2")
        self.git_repo.commit({self.REL: "# Req v3\n"}, "v3")
        self.approve("# Req v3\n", "v3")
        self.assertExit(self.guard(), 1, "in commit")
        self.approve("# Req v2\n", "v2")
        self.assertExit(self.guard(), 0)

    def test_symlink_is_forbidden_even_when_reverted(self):
        path = self.git_repo.path / self.REL
        self.git_repo.write("docs/target.md", "# Req v1\n")
        self.git_repo.git("add", "docs/target.md")
        path.unlink()
        path.symlink_to("target.md")
        self.git_repo.git("add", self.REL)
        self.git_repo.git("commit", "-q", "-m", "link")
        self.assertExit(self.guard(), 1, "requirements_symlink_forbidden")
        path.unlink()
        self.git_repo.commit({self.REL: "# Req v1\n"}, "restore")
        self.approve("# Req v1\n")
        self.assertExit(self.guard(), 1, "requirements_symlink_forbidden")

    def test_deletion_is_reported_even_when_restored(self):
        self.git_repo.git("rm", "-q", self.REL)
        self.git_repo.git("commit", "-q", "-m", "drop")
        self.assertExit(self.guard(), 1, "requirements_deleted_unapproved")
        self.git_repo.commit({self.REL: "# Req v1\n"}, "restore")
        self.approve("# Req v1\n")
        self.assertExit(self.guard(), 1, "requirements_deleted_unapproved")

    def test_merge_commit_content_is_checked_against_the_first_parent(self):
        repo = self.git_repo
        repo.git("checkout", "-q", "-b", "side")
        repo.commit({"b.py": "y = 1\n"}, "side")
        repo.git("checkout", "-q", "main")
        repo.commit({"c.py": "z = 1\n"}, "main")
        repo.git("merge", "-q", "--no-ff", "--no-commit", "side")
        repo.write(self.REL, "# Changed inside the merge\n")
        repo.git("add", "-A")
        repo.git("commit", "-q", "-m", "merge")
        self.assertExit(self.guard(), 1, "in commit", "no matching approved SHA")

    def test_unusual_file_names_do_not_break_the_scan(self):
        self.git_repo.commit({"docs/n\u00e4me \"q\"\n.md": "x\n"}, "odd name")
        self.assertExit(self.guard(), 0, "no REQUIREMENTS.md changes")


class IntegrationInvalidation(MockCase):
    def arrange(self, *, artifact_root=True, gate="true"):
        self.git_repo = self.repo()
        base = self.git_repo.commit({"Makefile": f"test:\n\t@{gate}\n"}, "base")
        head = self.git_repo.commit({"a.py": "x = 1\n"}, "work")
        self.head, self.art = head, self.mock.root / "art"
        self.mock.set_beads(
            bead("in-step", metadata={
                "gc.root_bead_id": "in-root", "gc.attempt": "1", "gc.transition.action": "integrate",
                "gc.transition.pre_checks": "worktree-commit-hygiene.sh,verify-project.sh,repo-guard-check.sh",
                "gc.verify.mode": "integration", "gc.guard.mode": "gate", "gc.guard.bundle": "integration",
            }),
            bead("in-root", metadata={
                "gc.work_dir": str(self.git_repo.path), "gc.build.integration_worktree": str(self.git_repo.path),
                "gc.build.base_sha": base, "gc.build.integration_sha": head, "gc.build.integration_branch": "main",
                "gc.build.integration_verified": "true", "gc.build.integration_verified_sha": head,
                **({"gc.build.artifact_root": str(self.art)} if artifact_root else {}),
            }),
        )

    def integrate(self, **env):
        return self.check("transition.sh", "in-step", GC_RIG_ROOT=str(self.git_repo.path), **env)

    def stamps(self):
        meta = self.mock.bead("in-root")["metadata"]
        return meta["gc.build.integration_verified"], meta["gc.build.integration_verified_sha"]

    def test_failed_recheck_clears_the_previous_stamp(self):
        """R4: an old pass must not survive a new failing attempt."""
        self.arrange(gate="false")
        self.assertExit(self.integrate(), 1)
        self.assertEqual(self.stamps(), ("false", ""))

    def test_stamp_is_cleared_even_when_context_resolution_fails(self):
        """R4: nothing that can fail runs before the old stamp is dropped."""
        self.arrange()
        self.mock.run(["gc", "bd", "update", "in-root", "--set-metadata", "work_dir=/elsewhere"])
        self.assertExit(self.integrate(), 1)
        self.assertEqual(self.stamps(), ("false", ""))

    def test_pass_stamps_the_root_after_verification_for_this_step_and_attempt(self):
        self.arrange()
        self.assertExit(self.integrate(GC_ITERATION="2"), 0)
        self.assertEqual(self.stamps(), ("true", self.head))
        verify = json.loads((self.art / "evidence/checks/verify-integration-in-step-attempt-2.json").read_text())
        self.assertEqual((verify["schema"], verify["step_id"], verify["attempt"], verify["status"]),
                         ("gc.evidence.verify.v1", "in-step", 2, "pass"))
        self.assertEqual([(c["category"], c["cmd"], c["exit_code"]) for c in verify["commands"]], [("test", "make test", 0)])

    def test_missing_artifact_root_fails_closed(self):
        """R5: there is no path that stamps verification without stored evidence."""
        self.arrange(artifact_root=False)
        self.assertExit(self.integrate(), 1, "artifact_root")

    def test_evidence_from_another_binding_is_refused(self):
        """R5: verification evidence counts only for its own workflow, step, attempt, repo, and commit."""
        self.arrange()
        self.assertExit(self.integrate(), 0)
        path = self.art / "evidence/checks/verify-integration-in-step-attempt-1.json"
        good = json.loads(path.read_text())

        def validate():
            return self.mock.run([
                "python3", OVERLAY_SCRIPTS / "gc_ops.py", "validate-verify-evidence", "--artifact-root", str(self.art),
                "--workflow-id", "in-root", "--step-id", "in-step", "--attempt", "1", "--mode", "integration",
                "--repo", str(self.git_repo.path), "--candidate-sha", self.head,
            ])

        self.assertExit(validate(), 0)
        for field, value in (("workflow_id", "other"), ("step_id", "other"), ("attempt", 2), ("repo", "/nowhere"),
                             ("candidate_sha", SHA_A), ("status", "fail"), ("schema", "gc.verify_result.v1")):
            with self.subTest(field=field):
                path.write_text(json.dumps({**good, field: value}))
                self.assertExit(validate(), 1)
        for text in ("", "[]", "{"):
            with self.subTest(text=text):
                path.write_text(text)
                self.assertExit(validate(), 1)
        path.unlink()
        self.assertExit(validate(), 1, "missing evidence file")


if __name__ == "__main__":
    unittest.main()
