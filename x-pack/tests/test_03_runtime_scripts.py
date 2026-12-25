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
import tempfile
import tomllib
import unittest
from pathlib import Path

import helpers
import yaml
from helpers import OVERLAY_SCRIPTS, PACK_DIR, MockGCEnv, TempGitRepo, bead

CHECKS = OVERLAY_SCRIPTS / "checks"
TRUST = PACK_DIR / "assets" / "scripts" / "pre-start-trust.sh"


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


def build_artifact(schema_id: str, *, status="approved", sections=None, table_status="covered") -> str:
    sections = SCHEMAS[schema_id]["required_sections"] if sections is None else sections
    front = {
        "schema": schema_id,
        "workflow": {"id": "dr-root", "formula": "compound-build"},
        "methodology": {"pack": "x-pack", "name": "compound-build"},
        "producer": {"formula": "compound-build", "stage": "fixture", "attempt": 1},
        "status": status,
        "trace": {
            "upstream": [{"path": "upstream.md", "hash": "sha256:0", "ids": ["REQ-001"]}],
            "coverage": [{"id": "REQ-001", "status": "covered"}],
        },
    }
    body = f"| ID | Status |\n| --- | --- |\n| REQ-001 | {table_status} |\n\n"
    body += "".join(f"## {name}\n\nFixture content.\n\n" for name in sections)
    return f"---\n{yaml.safe_dump(front, sort_keys=False)}---\n{body}"


class BuildArtifactCheck(MockCase):
    def arrange(self, schema_id: str, text: str | None, recorded="artifacts/a.md"):
        rig = self.mock.root / "rig"
        if text is not None:
            self.write(rig / "artifacts" / "a.md", text)
        self.mock.set_beads(
            bead("dr-check", metadata={
                "gc.root_bead_id": "dr-root", "gc.build.artifact_schema": schema_id,
                "gc.build.artifact_path_keys": "gc.build.first_path,gc.build.second_path",
            }),
            bead("dr-root", metadata={"gc.build.second_path": recorded} if recorded else {}),
        )
        return rig

    def validate(self, rig):
        return self.check("build-artifact-valid.sh", GC_RIG_ROOT=str(rig))

    def test_every_schema_accepts_a_complete_artifact(self):
        self.assertEqual(len(SCHEMAS), 6)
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
            ("other schema", build_artifact("gc.build.review.v1"), "schema must be"),
        ):
            with self.subTest(label):
                rig = self.arrange("gc.build.plan.v1", text)
                self.assertExit(self.validate(rig), 1, message)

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


class ImplementationReviewGate(MockCase):
    def arrange(self, mode="agent", verdict="done", reviewed="abc", head="abc", report="/r.md", verified="true", verified_sha=None):
        root = {
            "gc.var.review_mode": mode, "gc.build.code_review_sha": reviewed,
            "gc.build.integration_sha": head, "gc.build.code_review_report_path": report,
        }
        if verified is not None:
            root["gc.build.integration_verified"] = verified
        vsha = head if verified_sha is None else verified_sha
        if vsha is not None:
            root["gc.build.integration_verified_sha"] = vsha
        rows = [
            bead("dr-check", metadata={"gc.root_bead_id": "dr-root", "gc.attempt": "1", "gc.step_id": "loop"}),
            bead("dr-root", metadata=root),
        ]
        if verdict:
            rows.append(bead("dr-apply", status="closed", metadata={
                "gc.root_bead_id": "dr-root", "gc.attempt": "1",
                "gc.outcome": "pass", "code_review.verdict": verdict,
            }))
        self.mock.set_beads(*rows)

    def gate(self):
        return self.check("review-approved.sh", "dr-check", "--kind", "implementation")

    def test_survives_one_transient_read_failure(self):
        self.arrange()
        self.mock.set_state(fail={"bd show": 1})
        proc = self.gate()
        self.assertEqual(proc.returncode, 0, "review-approved.sh: one failed bead read fails the "
                         f"gate and spends a review attempt\n{proc.stderr}")

    def test_report_mode_needs_only_the_report(self):
        report_file = self.mock.root / "review-report.md"
        report_file.write_text("---\nstatus: changes_required\nreviewed_sha: deadbeef\n---\n# Code Review Report\n", encoding="utf-8")
        # Round 2 hardening: report mode requires non-empty matching integration_sha and code_review_sha.
        self.arrange(mode="report", verdict="", reviewed="", head="", report=str(report_file))
        self.assertExit(self.gate(), 1, "SHA mismatch")
        self.arrange(mode="report", verdict="", reviewed="deadbeef", head="deadbeef", report=str(report_file))
        self.assertExit(self.gate(), 0, "report mode satisfied")
        self.arrange(mode="report", verdict="", reviewed="deadbeef", head="deadbeef", report=str(self.mock.root / "missing.md"))
        self.assertExit(self.gate(), 1)
        self.arrange(mode="report", verdict="", reviewed="deadbeef", head="deadbeef", report="")
        self.assertExit(self.gate(), 1)

    def test_approval_of_the_integration_head_passes(self):
        self.arrange(mode="agent")
        self.assertExit(self.gate(), 0, "approved")

    def test_approval_of_another_sha_does_not_count(self):
        for reviewed, head in (("abc", "def"), ("", "")):
            with self.subTest(reviewed=reviewed, head=head):
                self.arrange(mode="agent", reviewed=reviewed, head=head)
                self.assertExit(self.gate(), 1, "does not match integration_sha")

    def test_iterate_or_missing_verdict_loops_again(self):
        for verdict in ("iterate", ""):
            with self.subTest(verdict=verdict):
                self.arrange(verdict=verdict)
                self.assertExit(self.gate(), 1, "another iteration")

    def test_failed_member_query_is_not_an_approval(self):
        self.arrange()
        self.mock.set_state(fail={"bd ready": 1})
        self.assertNotEqual(self.gate().returncode, 0)


class DesignAndResearchReviewGates(MockCase):
    def arrange(self, key: str, verdict: str, root_metadata: dict | None = None):
        rows = [
            bead("dr-check", metadata={"gc.root_bead_id": "dr-root", "gc.attempt": "1", "gc.scope_ref": "s"}),
            bead("dr-root", metadata=root_metadata or {}),
        ]
        if verdict:
            rows.append(bead("dr-fix", status="closed", metadata={
                "gc.root_bead_id": "dr-root", "gc.attempt": "1", "gc.scope_ref": "s",
                "gc.outcome": "pass", key: verdict,
            }))
        self.mock.set_beads(*rows)

    def test_design_review_survives_one_transient_read_failure(self):
        self.arrange("design_review.verdict", "done", {"gc.build.plan_review_status": "approved"})
        self.mock.set_state(fail={"bd show": 1})
        proc = self.check("review-approved.sh", "dr-check", "--kind", "design")
        self.assertEqual(proc.returncode, 0, "review-approved.sh --kind design: one failed bead read fails the gate "
                         f"and spends a review attempt\n{proc.stderr}")

    def test_research_review_survives_one_transient_read_failure(self):
        artifacts = self.mock.root / "research"
        self.write(artifacts / "dossier.md", dossier("light"))
        self.arrange("research_review.verdict", "approved", {
            "gc.research.artifact_root": str(artifacts), "gc.research.depth": "light",
            "gc.research.slug": "fixture",
        })
        self.mock.set_state(fail={"bd show": 1})
        self.assertExit(self.check("review-approved.sh", "dr-check", "--kind", "research"), 0)

    def test_design_review_verdicts(self):
        for verdict, code in (("done", 0), ("approved", 0), ("iterate", 1), ("", 1), ("maybe", 1)):
            with self.subTest(verdict=verdict):
                self.arrange("design_review.verdict", verdict, {"gc.build.plan_review_status": "approved"})
                self.assertExit(self.check("review-approved.sh", "dr-check", "--kind", "design"), code)

    def test_research_review_needs_a_valid_dossier_and_a_verdict(self):
        artifacts = self.mock.root / "research"
        self.write(artifacts / "dossier.md", dossier("light"))
        metadata = {
            "gc.research.artifact_root": str(artifacts), "gc.research.depth": "light",
            "gc.research.output_mode": "report", "gc.research.slug": "fixture",
        }
        for verdict, code in (("approved", 0), ("iterate", 1), ("", 1)):
            with self.subTest(verdict=verdict):
                self.arrange("research_review.verdict", verdict, metadata)
                self.assertExit(self.check("review-approved.sh", "dr-check", "--kind", "research"), code)
        self.write(artifacts / "dossier.md", "no front matter")
        self.arrange("research_review.verdict", "approved", metadata)
        self.assertExit(self.check("review-approved.sh", "dr-check", "--kind", "research"), 1, "frontmatter")

    def test_generic_review_verdict(self):
        self.mock.set_beads(
            bead("dr-check", metadata={
                "gc.root_bead_id": "dr-root", "gc.attempt": "1",
                "gc.review.kind": "generic", "gc.review.verdict_key": "custom.verdict",
            }),
            bead("dr-root", metadata={}),
            bead("dr-fix", status="closed", metadata={
                "gc.root_bead_id": "dr-root", "gc.attempt": "1",
                "gc.outcome": "pass", "custom.verdict": "pass",
            }),
        )
        self.assertExit(self.check("review-approved.sh"), 0, "Generic review approved")

    def test_generic_review_verdict_root_fallback(self):
        self.mock.set_beads(
            bead("dr-check", metadata={
                "gc.root_bead_id": "dr-root", "gc.attempt": "1",
                "gc.review.kind": "generic", "gc.review.verdict_key": "gc.docs_sweep.review_verdict",
            }),
            bead("dr-root", metadata={"gc.docs_sweep.review_verdict": " PASS "}),
            bead("dr-synth", status="closed", metadata={
                "gc.root_bead_id": "dr-root", "gc.attempt": "1",
                "gc.outcome": "pass",
            }),
        )
        self.assertExit(self.check("review-approved.sh"), 0, "Generic review approved")

        self.mock.set_beads(
            bead("dr-check", metadata={
                "gc.root_bead_id": "dr-root", "gc.attempt": "1",
                "gc.review.kind": "generic", "gc.review.verdict_key": "gc.docs_sweep.review_verdict",
            }),
            bead("dr-root", metadata={"gc.docs_sweep.review_verdict": "needs-fixes"}),
        )
        self.assertExit(self.check("review-approved.sh"), 1, "needs another iteration")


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
            "status": "ran", "gaps_addressed": ["a gap"], "claims": [], "remaining_unknowns": [],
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

    def test_light_verify_also_validates_the_dossier(self):
        self.arrange(
            "light", "research.review.v1", "review-light.md",
            **{"gc.research.review_stage": "light-verify", "gc.research.also_validate_dossier": "true"},
        )
        path = self.write(self.artifacts / "dossier.md", dossier("light", sources_count=0))
        self.write(self.artifacts / "review-light.md", front_matter({
            "schema": "research.review.v1", "stage": "light-verify", "status": "approved",
            "dossier_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "blocking_gaps": [], "unverified_claims": [],
        }, "Spot-checked every citation."))
        self.assertExit(self.check("research-check.sh"), 1, "sources_count")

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
        self.arrange(
            "light", "research.review.v1", "review-light.md",
            **{"gc.research.review_stage": "light-verify", "gc.research.require_approved": "true"},
        )
        path = self.write(self.artifacts / "dossier.md", dossier("light"))
        review = {
            "schema": "research.review.v1", "stage": "light-verify", "status": "approved",
            "dossier_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "blocking_gaps": [], "unverified_claims": [],
        }
        self.write(self.artifacts / "review-light.md", front_matter(review, "Spot-checked every citation."))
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
            ("missing", (["docs/nope.md"],), "does not exist"),
            ("escape", (["../x.md"],), "repo-relative"),
        ):
            with self.subTest(label):
                self.assertExit(self.plan_fixture(*batches), 1, message)

    def test_synthesis_verdict_must_match_the_root(self):
        artifact = self.write(self.mock.root / "review.md", front_matter({
            "schema": "docs-sweep.review.v1", "stage": "synthesize-review", "verdict": "pass",
            "blocking_count": 0, "non_blocking_count": 0, "findings": [],
        }, "Notes.\n"))
        for root_verdict, code in (("pass", 0), ("needs-fixes", 1), ("", 1)):
            with self.subTest(root_verdict=root_verdict):
                self.mock.set_beads(
                    bead("dr-check", metadata={
                        "gc.root_bead_id": "dr-root", "gc.docs_sweep.schema": "docs-sweep.review.v1",
                        "gc.docs_sweep.artifact_path_key": "gc.docs_sweep.review_synthesis_path",
                        "gc.docs_sweep.review_stage": "synthesize-review",
                    }),
                    bead("dr-root", metadata={
                        "gc.docs_sweep.review_synthesis_path": str(artifact),
                        "gc.docs_sweep.review_verdict": root_verdict,
                    }),
                )
                self.assertExit(self.check("docs-sweep-check.sh", GC_RIG_ROOT=str(self.mock.root)), code)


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
        self.claim()
        self.assertExit(self.finish("--outcome", "pass", SUMMARY, GC_WORK_DIR=str(self.mock.root)), 1, "git worktree")
        self.assertEqual(self.mock.bead("dr-step")["status"], "in_progress")

    def test_dirty_tree_blocks_unless_allowed(self):
        self.claim()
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
        self.claim()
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


class SkipReviewGate(WorkerCase):
    def arrange(self, paired_labels=()):
        self.artifacts = self.mock.root / "artifacts"
        common = {"gc.root_bead_id": "dr-root"}
        self.mock.set_beads(
            bead("dr-gate", status="in_progress", assignee=self.mock.session_id, metadata={
                **common, "gc.step_ref": "loop.security-review-gate", "ce.review_key": "security",
                "ce.review_artifact_name": "security.md",
            }),
            bead("dr-lane", labels=list(paired_labels),
                 metadata={**common, "gc.step_ref": "loop.security-review"}),
            bead("dr-root", metadata={"gc.kind": "workflow", "gc.build.artifact_root": str(self.artifacts)}),
        )

    def skip(self):
        return self.script(
            "skip-conditional-review-gate.sh", "--reason", "no auth surface changed",
            GC_TEMPLATE="demo-rig/demo.ce-cr-selector",
            GC_RIG_ROOT=str(self.mock.root),
        )

    def test_hold_then_gate_then_lane(self):
        self.arrange()
        self.assertExit(self.skip(), 0, "skipped paired bead dr-lane")
        updates = self.mock.bd_calls("update")
        closes = [c[0] for c in self.mock.bd_calls("close")]
        self.assertEqual(closes, ["dr-gate", "dr-lane"])
        log = [" ".join(a) for a in self.mock.calls("gc")]
        hold = next(i for i, c in enumerate(log) if "--add-label hold:mayor" in c)
        close = next(i for i, c in enumerate(log) if c.startswith("bd close dr-gate"))
        self.assertLess(hold, close, updates)
        lane = self.mock.bead("dr-lane")
        self.assertEqual(lane["status"], "closed")
        self.assertNotIn("hold:mayor", lane["labels"])
        self.assertEqual(lane["metadata"]["code_review.gate_decision"], "skipped")
        self.assertIn("selected: false", (self.artifacts / "code-review" / "security.md").read_text())

    def test_existing_operator_hold_is_preserved(self):
        self.arrange(paired_labels=["hold:mayor"])
        self.assertExit(self.skip(), 0)
        self.assertIn("hold:mayor", self.mock.bead("dr-lane")["labels"])

    def test_hold_is_released_when_the_skip_fails_midway(self):
        self.arrange()
        self.mock.set_state(fail={"bd close": 1})
        self.assertNotEqual(self.skip().returncode, 0)
        self.assertEqual(self.mock.bead("dr-gate")["status"], "in_progress")
        self.assertNotIn("hold:mayor", self.mock.bead("dr-lane")["labels"])


    def test_lane_that_cannot_be_closed_is_released_to_its_reviewer(self):
        self.arrange()
        self.mock.set_state(fail={"bd close dr-lane": 3})
        self.assertExit(self.skip(), 0, "released skipped bead dr-lane")
        self.assertEqual(self.mock.bead("dr-gate")["status"], "closed")
        lane = self.mock.bead("dr-lane")
        self.assertEqual(lane["status"], "open")
        self.assertNotIn("hold:mayor", lane["labels"])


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

            lane_file = art / "correctness.json"
            lane_file.write_text(json.dumps({
                "reviewer": "ce-corr-rev",
                "verdict": "approve",
                "findings": [],
                "residual_risks": [],
                "testing_gaps": [],
            }))
            fm = self.run_ops("findings-mechanics", "--input-dir", str(art))
            self.assertEqual(fm.returncode, 0, fm.stdout + fm.stderr)

            rl = self.run_ops("review-ledger", "--input-dir", str(art))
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

    def test_mint_convoy_auto_generic_docs_zero_edit_and_protected_req(self):
        with TempGitRepo() as repo:
            art = repo.path / "plans" / "m"
            art.mkdir(parents=True)
            # 1. Generic custom schema dry-run
            custom_plan = art / "custom.md"
            custom_plan.write_text(
                "---\nitems:\n  - id: T1\n    title: Do work\n    files:\n      - a.txt\n---\n# Custom Plan\n"
            )
            p_gen = self.run_ops(
                "mint-convoy", "--mode", "auto", "--plan", str(custom_plan),
                "--root", "dr-root", "--dry-run",
            )
            self.assertEqual(p_gen.returncode, 0, p_gen.stdout + p_gen.stderr)

            # 2. docs-sweep 0-edit short-circuit
            zero_plan = art / "zero-docs.md"
            zero_plan.write_text("---\nschema: docs-sweep.plan.v1\nmode: full\nedit_units: []\n---\n# Empty\n")
            p_zero = self.run_ops(
                "mint-convoy", "--mode", "auto", "--plan", str(zero_plan),
                "--root", "dr-root", "--dry-run",
            )
            self.assertEqual(p_zero.returncode, 0, p_zero.stdout + p_zero.stderr)

            # 3. Protected REQUIREMENTS.md rejection
            bad_plan = art / "bad-docs.md"
            bad_plan.write_text(
                "---\nschema: docs-sweep.plan.v1\nmode: full\n"
                "edit_units:\n  - id: EDIT-01\n    title: Touch req\n    files:\n      - docs/REQUIREMENTS.md\n---\n"
            )
            p_bad = self.run_ops(
                "mint-convoy", "--mode", "auto", "--plan", str(bad_plan),
                "--root", "dr-root", "--dry-run",
            )
            self.assertNotEqual(p_bad.returncode, 0, p_bad.stdout + p_bad.stderr)

    def test_findings_mechanics_ignores_metadata_and_validates_modes_and_owner(self):
        with TempGitRepo() as repo:
            code_dir = repo.path / "code-iter"
            code_dir.mkdir()
            (code_dir / "lanes.json").write_text(json.dumps({"selected": ["ce-corr-rev"], "skipped": []}))
            (code_dir / "ledger-summary.json").write_text(json.dumps({"schema": "gc.review_ledger.v1", "findings": []}))
            (code_dir / "correctness.json").write_text(json.dumps({
                "reviewer": "ce-corr-rev",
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
            fm_code = self.run_ops("findings-mechanics", "--input-dir", str(code_dir))
            self.assertEqual(fm_code.returncode, 0, fm_code.stdout + fm_code.stderr)
            payload = json.loads(fm_code.stdout)
            self.assertEqual(payload["files_checked"], 1)
            self.assertEqual(payload["total_findings"], 2)

            # Strict code mode rejects plan-review findings lacking file/line/owner/etc.
            plan_dir = repo.path / "plan-iter"
            plan_dir.mkdir()
            (plan_dir / "lanes.json").write_text(json.dumps({"selected": ["ce-coher-rev"]}))
            (plan_dir / "ledger-summary.json").write_text(json.dumps({"findings": []}))
            (plan_dir / "coherence.json").write_text(json.dumps({
                "reviewer": "ce-coher-rev-1",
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
                "reviewer": "ce-feas-rev-1",
                "findings": [],
                "residual_risks": [],
                "deferred_questions": [],
            }))
            fm_plan_auto = self.run_ops("findings-mechanics", "--input-dir", str(plan_dir))
            self.assertEqual(fm_plan_auto.returncode, 0, fm_plan_auto.stdout + fm_plan_auto.stderr)
            self.assertEqual(json.loads(fm_plan_auto.stdout)["files_checked"], 2)

            fm_plan_explicit = self.run_ops("findings-mechanics", "--input-dir", str(plan_dir), "--mode", "plan")
            self.assertEqual(fm_plan_explicit.returncode, 0, fm_plan_explicit.stdout + fm_plan_explicit.stderr)

            fm_plan_as_code = self.run_ops("findings-mechanics", "--input-dir", str(plan_dir), "--mode", "code")
            self.assertNotEqual(fm_plan_as_code.returncode, 0, fm_plan_as_code.stdout + fm_plan_as_code.stderr)

            fm_generic = self.run_ops("findings-mechanics", "--input-dir", str(plan_dir), "--mode", "generic")
            self.assertEqual(fm_generic.returncode, 0, fm_generic.stdout + fm_generic.stderr)

    def test_review_ledger_persists_across_iterations_and_ignores_line_shifts(self):
        with TempGitRepo() as repo:
            root = repo.path / "review"
            iter1 = root / "iter-1"
            iter2 = root / "iter-2"
            iter3 = root / "iter-3"
            for d in (iter1, iter2, iter3):
                d.mkdir(parents=True)
            ledger = root / "findings-ledger.json"

            # Iter 1: 2 findings (one fixed in iter 2, one shifts lines in iter 2)
            (iter1 / "lanes.json").write_text(json.dumps({"selected": ["ce-corr-rev"]}))
            (iter1 / "ledger-summary.json").write_text(json.dumps({"findings": [{"key": "stale"}]}))
            (iter1 / "correctness.json").write_text(json.dumps({
                "reviewer": "ce-corr-rev",
                "findings": [
                    {"title": "Fixed bug", "severity": "P1", "file": "a.py", "line": 10, "confidence": 100, "autofix_class": "gated_auto", "pre_existing": False},
                    {"title": "Shifted  bug", "severity": "P2", "file": "b.py", "line": 20, "confidence": 75, "autofix_class": "manual", "pre_existing": False},
                ],
            }))
            r1 = self.run_ops(
                "review-ledger", "--input-dir", str(iter1),
                "--ledger", str(ledger), "--output", str(iter1 / "ledger-summary.json"),
                "--attempt", "1", "--max-attempts", "4", "--mode", "code",
            )
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            self.assertTrue(ledger.is_file())
            s1 = json.loads((iter1 / "ledger-summary.json").read_text())
            self.assertEqual((s1["open_blocking"], s1["open_advisory"], s1["resolved_count"]), (1, 1, 0))
            self.assertEqual(s1["verdict"], "revise")

            # Iter 2: "Fixed bug" gone, "Shifted bug" moves from line 20 -> 21 with normalized spacing
            (iter2 / "correctness.json").write_text(json.dumps({
                "reviewer": "ce-corr-rev",
                "findings": [
                    {"title": "shifted bug", "severity": "P2", "file": "b.py", "line": 21, "confidence": 75, "autofix_class": "manual", "pre_existing": False},
                ],
            }))
            r2 = self.run_ops(
                "review-ledger", "--input-dir", str(iter2),
                "--ledger", str(ledger), "--output", str(iter2 / "ledger-summary.json"),
                "--attempt", "2", "--max-attempts", "4", "--mode", "code",
            )
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            s2 = json.loads((iter2 / "ledger-summary.json").read_text())
            self.assertEqual((s2["open_blocking"], s2["open_advisory"], s2["resolved_count"]), (0, 1, 1))
            self.assertEqual(s2["verdict"], "approve")
            shifted = next(f for f in s2["findings"] if f["status"] == "open")
            self.assertEqual((shifted["first_seen_attempt"], shifted["last_seen_attempt"]), (1, 2))
            cum2 = json.loads(ledger.read_text())
            self.assertEqual(len(cum2["findings"]), 2)

            # Iter 3: same shifted bug remains; already-resolved finding must NOT be double-counted
            (iter3 / "correctness.json").write_text(json.dumps({
                "reviewer": "ce-corr-rev",
                "findings": [
                    {"title": "shifted bug", "severity": "P2", "file": "b.py", "line": 22, "confidence": 75, "autofix_class": "manual", "pre_existing": False},
                ],
            }))
            r3 = self.run_ops(
                "review-ledger", "--input-dir", str(iter3),
                "--ledger", str(ledger), "--output", str(iter3 / "ledger-summary.json"),
                "--attempt", "3", "--max-attempts", "4", "--mode", "code",
            )
            self.assertEqual(r3.returncode, 0, r3.stdout + r3.stderr)
            s3 = json.loads((iter3 / "ledger-summary.json").read_text())
            self.assertEqual(s3["resolved_count"], 0)
            self.assertEqual(len(s3["findings"]), 1)
            cum3 = json.loads(ledger.read_text())
            self.assertEqual(len(cum3["findings"]), 2)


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
    def test_real_compound_code_review_toml_skips_unselected_lanes(self):
        repo = self.repo()
        base = repo.head()
        repo.commit({"main.go": "package main\nfunc main() {}\n", "README.md": "# docs\n"}, "small go and md")
        head = repo.head()
        art = self.mock.root / "artifacts"
        formula = tomllib.loads((PACK_DIR / "formulas" / "compound-code-review.toml").read_text())
        children = []
        for tmpl in formula.get("template", []):
            children.extend(tmpl.get("children", []))

        lane_beads = []
        for idx, child in enumerate(children):
            meta = dict(child.get("metadata") or {})
            if "ce.review_key" not in meta:
                continue
            step_ref = child["id"].replace("{target}", "review")
            run_target = meta.get("gc.run_target", "").replace("{binding_prefix}", "demo.")
            lane_beads.append(bead(
                f"dr-lane-{idx}",
                status="open",
                metadata={
                    "gc.root_bead_id": "dr-root",
                    "gc.step_ref": step_ref,
                    "gc.run_target": run_target,
                    "ce.review_key": meta["ce.review_key"],
                    # Intentionally omit gc.attempt to match real iteration-1 beads.
                },
            ))

        self.assertGreaterEqual(len(lane_beads), 10)
        self.mock.set_beads(
            bead("dr-check", metadata={
                "gc.root_bead_id": "dr-root",
                "gc.transition.action": "setup-review",
            }),
            bead("dr-root", metadata={
                "gc.work_dir": str(repo.path),
                "gc.build.artifact_root": str(art),
                "gc.build.base_sha": base,
                "gc.build.integration_sha": head,
                "gc.var.tier": "standard",
            }),
            *lane_beads,
        )
        proc = self.check("transition.sh", "dr-check", "--action", "setup-review", GC_RIG_ROOT=str(repo.path))
        self.assertExit(proc, 0, "transition (setup-review)")

        by_key = {b["metadata"]["ce.review_key"]: self.mock.bead(b["id"]) for b in lane_beads}
        self.assertNotEqual(by_key["correctness"]["status"], "closed")
        self.assertNotEqual(by_key["gap-analysis"]["status"], "closed")
        skipped_lanes = [k for k, b in by_key.items() if b["status"] == "closed"]
        self.assertTrue(skipped_lanes, "expected unselected lanes to be skipped")
        for key in skipped_lanes:
            self.assertEqual(by_key[key]["metadata"].get("code_review.gate_decision"), "skipped", key)

    def test_skip_on_verdict_matches_step_ref_and_step_id_and_noop_on_mismatch(self):
        def arrange(verdict_val: str):
            self.mock.set_beads(
                bead("dr-check", metadata={
                    "gc.root_bead_id": "dr-root",
                    "gc.transition.action": "skip-on-verdict",
                    "gc.transition.verdict_key": "gc.var.tier",
                    "gc.transition.skip_values": "tiny",
                    "gc.transition.skip_step_ref": "plan-review,apply-review-findings",
                }),
                bead("dr-root", metadata={"gc.var.tier": verdict_val}),
                bead("dr-exact", status="open", metadata={
                    "gc.root_bead_id": "dr-root",
                    "gc.step_ref": "loop.apply-review-findings",
                }),
                bead("dr-container", status="open", metadata={
                    "gc.root_bead_id": "dr-root",
                    "gc.step_id": "plan-review",
                }),
                bead("dr-child", status="in_progress", metadata={
                    "gc.root_bead_id": "dr-root",
                    "gc.step_id": "plan-review.iteration.1",
                }),
                bead("dr-keep", status="open", metadata={
                    "gc.root_bead_id": "dr-root",
                    "gc.step_ref": "implement-tiny",
                    "gc.step_id": "implement-tiny",
                }),
            )

        arrange("standard")
        proc = self.check("transition.sh", "dr-check", GC_RIG_ROOT=str(self.mock.root))
        self.assertExit(proc, 0, "did not match")
        for bid in ("dr-exact", "dr-container", "dr-child", "dr-keep"):
            self.assertNotEqual(self.mock.bead(bid)["status"], "closed", bid)

        arrange("tiny")
        proc = self.check("transition.sh", "dr-check", GC_RIG_ROOT=str(self.mock.root))
        self.assertExit(proc, 0, "matched")
        for bid in ("dr-exact", "dr-container"):
            self.assertEqual(self.mock.bead(bid)["status"], "closed", bid)
        # P2 #9: skip-on-verdict must NEVER close an already-claimed in_progress step.
        self.assertEqual(self.mock.bead("dr-child")["status"], "in_progress")
        self.assertEqual(self.mock.bead("dr-keep")["status"], "open")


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

    def test_p1_2_implementation_review_requires_verification_and_accessible_worktree(self):
        self.mock.set_beads(
            bead("dr-check", metadata={"gc.root_bead_id": "dr-root", "gc.attempt": "1", "gc.step_id": "loop"}),
            bead("dr-root", metadata={
                "gc.var.review_mode": "agent",
                "gc.build.code_review_sha": "abc",
                "gc.build.integration_sha": "abc",
                "gc.build.integration_worktree": str(self.mock.root / "nonexistent-wt"),
            }),
            bead("dr-apply", status="closed", metadata={
                "gc.root_bead_id": "dr-root", "gc.attempt": "1",
                "gc.outcome": "pass", "code_review.verdict": "done",
            }),
        )
        proc = self.check("review-approved.sh", "dr-check", "--kind", "implementation")
        self.assertExit(proc, 1, "integration_verified")

        # Even with verification flags, nonexistent integration worktree must fail closed.
        self.mock.set_beads(
            bead("dr-check", metadata={"gc.root_bead_id": "dr-root", "gc.attempt": "1", "gc.step_id": "loop"}),
            bead("dr-root", metadata={
                "gc.var.review_mode": "agent",
                "gc.build.code_review_sha": "abc",
                "gc.build.integration_sha": "abc",
                "gc.build.integration_verified": "true",
                "gc.build.integration_verified_sha": "abc",
                "gc.build.integration_worktree": str(self.mock.root / "nonexistent-wt"),
            }),
            bead("dr-apply", status="closed", metadata={
                "gc.root_bead_id": "dr-root", "gc.attempt": "1",
                "gc.outcome": "pass", "code_review.verdict": "done",
            }),
        )
        proc2 = self.check("review-approved.sh", "dr-check", "--kind", "implementation")
        self.assertExit(proc2, 1, "does not exist")

    def test_p1_3_review_ledger_carries_forward_blockers_from_missing_lanes(self):
        tmp = helpers.tmpdir("ledger_cov")
        self.addCleanup(shutil.rmtree, tmp)
        iter1 = tmp / "iter-1"
        iter2 = tmp / "iter-2"
        iter1.mkdir()
        iter2.mkdir()
        ledger = tmp / "ledger.json"

        (iter1 / "coherence.json").write_text(json.dumps({
            "reviewer": "coherence",
            "findings": [{
                "title": "Critical plan gap",
                "severity": "P0",
                "confidence": 90,
                "section": "plan",
            }],
        }))
        (iter1 / "feasibility.json").write_text(json.dumps({"reviewer": "feasibility", "findings": []}))
        (iter1 / "scope.json").write_text(json.dumps({"reviewer": "scope", "findings": []}))

        p1 = self.run_ops("review-ledger", "--input-dir", str(iter1), "--ledger", str(ledger), "--mode", "plan", "--attempt", "1")
        self.assertEqual(p1.returncode, 0, p1.stderr)
        d1 = json.loads(p1.stdout)
        self.assertEqual(d1["open_blocking"], 1)
        self.assertEqual(d1["verdict"], "revise")

        # Iter 2 drops coherence & feasibility — only scope.json present.
        (iter2 / "scope.json").write_text(json.dumps({"reviewer": "scope", "findings": []}))
        p2 = self.run_ops("review-ledger", "--input-dir", str(iter2), "--ledger", str(ledger), "--mode", "plan", "--attempt", "2", "--fail-on-blocking")
        self.assertEqual(p2.returncode, 1)
        d2 = json.loads(p2.stdout)
        self.assertEqual(d2["open_blocking"], 1)
        self.assertEqual(d2["carried_forward_count"], 1)
        self.assertEqual(d2["resolved_count"], 0)
        self.assertEqual(d2["verdict"], "revise")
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
                bead("fg-root", metadata={"gc.work_dir": str(repo.path)}),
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
                bead("td-root", metadata={
                    "gc.work_dir": str(repo.path),
                    "gc.build.integration_worktree": str(wt),
                    "gc.var.publish_mode": "ff_local",
                }),
            )
            proc = self.check("transition.sh", "td-step", GC_RIG_ROOT=str(repo.path))
            self.assertExit(proc, 0, "complete")
            self.assertTrue(wt.is_dir(), "unmerged detached worktree must be preserved by teardown")
            self.assertIn("preserving unmerged/unretained worktree", proc.stderr)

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

        # 6. review-ledger must NEVER silently resolve an open P0 blocker when that lane is skipped on iter 2.
        tmp = helpers.tmpdir("ledger_skip")
        self.addCleanup(shutil.rmtree, tmp)
        i1, i2 = tmp / "iter-1", tmp / "iter-2"
        i1.mkdir()
        i2.mkdir()
        ledger = tmp / "ledger.json"
        (i1 / "lanes.json").write_text(json.dumps({"selected": ["ce-sec-rev", "ce-corr-rev"], "skipped": []}))
        (i1 / "sec.json").write_text(json.dumps({"reviewer": "ce-sec-rev", "findings": [{"title": "Auth bypass", "severity": "P0", "confidence": 95, "file": "auth.py"}]}))
        (i1 / "corr.json").write_text(json.dumps({"reviewer": "ce-corr-rev", "findings": []}))
        self.assertEqual(self.run_ops("review-ledger", "--input-dir", str(i1), "--ledger", str(ledger), "--mode", "code", "--attempt", "1").returncode, 0)

        (i2 / "lanes.json").write_text(json.dumps({"selected": ["ce-corr-rev"], "skipped": ["ce-sec-rev"]}))
        (i2 / "corr.json").write_text(json.dumps({"reviewer": "ce-corr-rev", "findings": []}))
        p_skip = self.run_ops("review-ledger", "--input-dir", str(i2), "--ledger", str(ledger), "--mode", "code", "--attempt", "2", "--fail-on-blocking")
        self.assertEqual(p_skip.returncode, 1, "skipped lane must not auto-resolve prior P0 blocker")
        d_skip = json.loads(p_skip.stdout)
        self.assertEqual(d_skip["open_blocking"], 1)
        self.assertEqual(d_skip["verdict"], "revise")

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
                }),
            )
            p_fg2 = self.check("verify-project.sh", "fg2-step", GC_RIG_ROOT=str(repo.path))
            self.assertExit(p_fg2, 1, "repro_red_verified")

        # 8. report mode with non-empty integration_sha succeeds when code_review_sha matches.
        rep = self.mock.root / "code-report.md"
        rep.write_text("---\nstatus: changes_required\nreviewed_sha: deadbeef\n---\n# Report\n", encoding="utf-8")
        self.mock.set_beads(
            bead("rp-check", metadata={"gc.root_bead_id": "rp-root", "gc.attempt": "1", "gc.step_id": "loop"}),
            bead("rp-root", metadata={
                "gc.var.review_mode": "report",
                "gc.build.integration_sha": "deadbeef",
                "gc.build.code_review_sha": "deadbeef",
                "gc.build.code_review_report_path": str(rep),
            }),
        )
        p_rep = self.check("review-approved.sh", "rp-check", "--kind", "implementation")
        self.assertExit(p_rep, 0, "report mode satisfied")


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
            self.mock.set_beads(bead("dr-root", metadata={
                "gc.work_dir": str(repo.path),
                "gc.build.plan_path": str(plan),
            }))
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

            # Empty work_items rejected in build mode (explicit & auto).
            empty = "---\nschema: gc.build.decomposition.v1\nwork_items: []\n---\n# Empty\n"
            self.assertEqual(mint("empty.md", empty, "build").returncode, 1)
            self.assertEqual(mint("empty.md", empty, "auto").returncode, 1)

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

            # Without gc.build.plan_path, never fall back to decomp_path to reject/approve plan_unit.
            self.mock.set_beads(bead("dr-root", metadata={"gc.work_dir": str(repo.path)}))
            self_doc = (
                "---\nschema: gc.build.decomposition.v1\nwork_items:\n"
                "  - id: ITEM-1\n    title: One\n    files:\n      - a.py\n"
                "    metadata:\n      plan_unit: U2-other\n"
                f"---\n### U1-real\nHeading in decomp itself.\n\n### ITEM-1\n{full_desc}\n"
            )
            self.assertEqual(mint("no-ext-plan.md", self_doc).returncode, 0)

    def test_transition_short_circuit_resolution_batch_skip_and_teardown(self):
        with TempGitRepo() as repo:
            zero_docs = repo.path / "docs-plan.md"
            zero_docs.write_text("---\nschema: docs-sweep.plan.v1\nedit_units: []\n---\n# Empty\n", encoding="utf-8")
            keep_kinds = ("workflow", "cleanup", "workflow-finalize", "scope", "scope-check", "ralph", "retry", "drain", "spec")
            controls = [
                bead(f"dr-ctl-{i}", status="open", metadata={"gc.root_bead_id": "dr-root", "gc.kind": k})
                for i, k in enumerate(keep_kinds)
            ]
            self.mock.set_beads(
                bead("dr-mint", metadata={"gc.root_bead_id": "dr-root", "gc.transition.action": "mint-convoy", "gc.transition.mode": "docs-sweep"}),
                bead("dr-root", metadata={"gc.work_dir": str(repo.path), "gc.docs_sweep.plan_path": str(zero_docs)}),
                bead("dr-step", status="open", metadata={"gc.root_bead_id": "dr-root"}),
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
                bead("td-root", metadata={
                    "gc.work_dir": str(repo.path),
                    "gc.build.implementation_convoy_id": "cv-1",
                    "gc.var.publish_mode": "ff_local",
                }),
                bead("item-1", status="closed", metadata={
                    "gc.build.root_bead_id": "td-root",
                    "gc.work_dir": str(clean_wt),
                }),
            )
            p_td = self.check("transition.sh", "td-step", GC_RIG_ROOT=str(repo.path))
            self.assertExit(p_td, 0, "complete")
            self.assertFalse(clean_wt.exists(), "clean merged item worktree should be removed on teardown")

    def test_verify_project_fd3_mutation_before_infra_crash_and_discover_gates(self):
        with TempGitRepo() as repo:
            marker = repo.path / "ran-second.txt"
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
            self.assertEqual(dg["gates"]["format"]["commands"], ['test -z "$(gofmt -l .)"'])

            # FD 3 isolation: gate 1 (`cat`) cannot swallow gate 2.
            repo.commit({".gc-verify.toml": f'[gates]\ntest = ["cat", "touch {marker}"]\nformat = []\nlint = []\ntypecheck = []\ncoverage = []\n'}, "fd3")
            p_fd3 = self.check("verify-project.sh", "", "--repo", str(repo.path), "--mode", "item", GC_RIG_ROOT=str(repo.path))
            self.assertEqual(p_fd3.returncode, 0, p_fd3.stderr)
            self.assertTrue(marker.is_file(), "second gate was swallowed by first gate reading stdin")

            # Mutation + timeout exit 124 must fail as mutation (exit 1), NOT infra (75).
            repo.commit({"tracked.txt": "orig\n", ".gc-verify.toml": '[gates]\ntest = ["sh -c \'echo dirty >> tracked.txt; exit 124\'"]\nformat = []\nlint = []\ntypecheck = []\ncoverage = []\n'}, "mut")
            p_mut = self.check("verify-project.sh", "", "--repo", str(repo.path), "--mode", "item", GC_RIG_ROOT=str(repo.path))
            self.assertExit(p_mut, 1, "mutated tracked files")

            # Native crash signal 139 (SIGSEGV) must be treated as failure (exit 1), NOT infra (75).
            repo.commit({".gc-verify.toml": '[gates]\ntest = ["sh -c \'exit 139\'"]\nformat = []\nlint = []\ntypecheck = []\ncoverage = []\n'}, "segv")
            p_segv = self.check("verify-project.sh", "", "--repo", str(repo.path), "--mode", "item", GC_RIG_ROOT=str(repo.path))
            self.assertEqual(p_segv.returncode, 1, p_segv.stderr)

    def test_findings_mechanics_and_review_ledger_logical_lanes_and_floats(self):
        tmp = helpers.tmpdir("wave1a_lanes")
        self.addCleanup(shutil.rmtree, tmp)
        (tmp / "lanes.json").write_text(json.dumps({"selected": ["correctness", "gap-analysis"], "skipped": []}))
        (tmp / "correctness.json").write_text(json.dumps({
            "review_key": "correctness",
            "reviewer": "ce-corr-rev",
            "findings": [],
            "residual_risks": [],
            "testing_gaps": [],
        }))
        (tmp / "gap-analysis.json").write_text(json.dumps({
            "review_key": "gap-analysis",
            "reviewer": "ce-corr-rev",
            "agent": "ce-corr-rev",
            "findings": [],
            "residual_risks": [],
            "testing_gaps": [],
        }))
        fm = self.run_ops("findings-mechanics", "--input-dir", str(tmp))
        self.assertEqual(fm.returncode, 0, fm.stdout + fm.stderr)
        rl = self.run_ops("review-ledger", "--input-dir", str(tmp), "--mode", "code")
        self.assertEqual(rl.returncode, 0, rl.stdout + rl.stderr)

        # Also works when lanes.json uses legacy agent name "ce-corr-rev" alongside "gap-analysis".
        (tmp / "lanes.json").write_text(json.dumps({"selected": ["ce-corr-rev", "gap-analysis"], "skipped": []}))
        fm_leg = self.run_ops("findings-mechanics", "--input-dir", str(tmp))
        self.assertEqual(fm_leg.returncode, 0, fm_leg.stdout + fm_leg.stderr)

        # Non-finite float confidence must return exit 1 (not 75).
        bad_dir = tmp / "bad-float"
        bad_dir.mkdir()
        for label, val in (("inf", "Infinity"), ("nan", "NaN")):
            (bad_dir / "correctness.json").write_text(
                f'{{"reviewer":"ce-corr-rev","findings":[{{"title":"t","severity":"P0","confidence":{val},"file":"a.py"}}]}}'
            )
            p_f = self.run_ops("review-ledger", "--input-dir", str(bad_dir), "--mode", "code")
            self.assertEqual(p_f.returncode, 1, f"{label}: {p_f.stdout + p_f.stderr}")

        # Mixed plan + code in auto mode without lanes.json must still enforce _DEFAULT_PLAN_LANES.
        mix_dir = tmp / "mix"
        mix_dir.mkdir()
        (mix_dir / "coherence.json").write_text(json.dumps({
            "reviewer": "coherence", "findings": [], "residual_risks": [], "deferred_questions": [],
        }))
        (mix_dir / "other.json").write_text(json.dumps({
            "reviewer": "ce-corr-rev", "findings": [], "residual_risks": [], "testing_gaps": [],
        }))
        fm_mix = self.run_ops("findings-mechanics", "--input-dir", str(mix_dir))
        self.assertEqual(fm_mix.returncode, 1)
        self.assertIn("feasibility", fm_mix.stdout + fm_mix.stderr)
        self.assertIn("scope", fm_mix.stdout + fm_mix.stderr)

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

            # 1. Light depth requires approved_dossier_sha256.
            p_nodig = run_pub({"gc.research.publish_mode": "branch"})
            self.assertEqual(p_nodig.returncode, 0, p_nodig.stderr)
            self.assertIn("approved_dossier_sha256", self.mock.bead("pr-step")["metadata"].get("gc.blocker_reason", "") + p_nodig.stderr + json.dumps(self.mock.bd_calls("update")))

            # 2. push mode with has_origin=false records --outcome fail and keeps recovery branch.
            p_noorig = run_pub({
                "gc.research.approved_dossier_sha256": dsha,
                "gc.research.publish_mode": "push",
                "gc.research.has_origin": "false",
            })
            self.assertEqual(p_noorig.returncode, 0, p_noorig.stderr)
            self.assertEqual(self.mock.bead("pr-step")["metadata"].get("gc.outcome"), "fail")
            self.assertTrue(repo.git("show-ref", "--verify", "refs/heads/research/fixture-pr-root"))

            # 3. ff_local mode with dirty launcher records --outcome fail and keeps recovery branch.
            repo.git("update-ref", "-d", "refs/heads/research/fixture-pr-root")
            (repo.path / "dirty.txt").write_text("untracked\n", encoding="utf-8")
            p_dirty = run_pub({
                "gc.research.approved_dossier_sha256": dsha,
                "gc.research.publish_mode": "ff_local",
            })
            self.assertEqual(p_dirty.returncode, 0, p_dirty.stderr)
            self.assertEqual(self.mock.bead("pr-step")["metadata"].get("gc.outcome"), "fail")
            self.assertTrue(repo.git("show-ref", "--verify", "refs/heads/research/fixture-pr-root"))

    def test_review_approved_requires_approving_ledger_when_iter_dir_set(self):
        iter_dir = self.mock.root / "code-review-iter"
        iter_dir.mkdir(parents=True)
        rep = self.mock.root / "rep.md"
        rep.write_text("---\nstatus: changes_required\nreviewed_sha: abc\n---\n# Report\n", encoding="utf-8")

        for mode in ("agent", "report"):
            root_meta = {
                "gc.var.review_mode": mode,
                "gc.build.integration_sha": "abc",
                "gc.build.code_review_sha": "abc",
                "gc.build.integration_verified": "true",
                "gc.build.integration_verified_sha": "abc",
                "gc.build.code_review_iter_dir": str(iter_dir),
                "gc.build.code_review_report_path": str(rep),
            }
            beads = [
                bead("ra-check", metadata={"gc.root_bead_id": "ra-root", "gc.attempt": "1", "gc.step_id": "loop"}),
                bead("ra-root", metadata=root_meta),
                bead("ra-apply", status="closed", metadata={
                    "gc.root_bead_id": "ra-root", "gc.attempt": "1",
                    "gc.outcome": "pass", "code_review.verdict": "done",
                }),
            ]
            self.mock.set_beads(*beads)

            ledger_file = iter_dir / "ledger-summary.json"
            if ledger_file.exists():
                ledger_file.unlink()
            self.assertExit(self.check("review-approved.sh", "ra-check", "--kind", "implementation"), 1, "ledger-summary.json")

            for bad in (
                {"schema": "gc.review_ledger.v1", "reviewed_sha": "wrong", "coverage_errors": [], "open_blocking": 0, "verdict": "approve"},
                {"schema": "gc.review_ledger.v1", "reviewed_sha": "abc", "coverage_errors": ["missing"], "open_blocking": 0, "verdict": "approve"},
                {"schema": "gc.review_ledger.v1", "reviewed_sha": "abc", "coverage_errors": [], "open_blocking": 1, "verdict": "approve"},
                {"schema": "gc.review_ledger.v1", "reviewed_sha": "abc", "coverage_errors": [], "open_blocking": 0, "verdict": "revise"},
            ):
                ledger_file.write_text(json.dumps(bad), encoding="utf-8")
                self.assertExit(self.check("review-approved.sh", "ra-check", "--kind", "implementation"), 1, "ledger-summary.json")

            ledger_file.write_text(json.dumps({
                "schema": "gc.review_ledger.v1", "reviewed_sha": "abc", "coverage_errors": [], "open_blocking": 0, "verdict": "approve",
            }), encoding="utf-8")
            self.assertExit(self.check("review-approved.sh", "ra-check", "--kind", "implementation"), 0)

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
            dirty = repo.path / "dirty.txt"
            dirty.write_text("x\n", encoding="utf-8")
            p_dirty = run_pb({"gc.var.publish_mode": "ff_local"})
            self.assertNotEqual(p_dirty.returncode, 0, p_dirty.stderr)
            self.assertEqual(repo.head(), base_sha)
            dirty.unlink()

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
                    "gc.var.publish_mode": "ff_local",
                    **meta,
                }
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


if __name__ == "__main__":
    unittest.main()
