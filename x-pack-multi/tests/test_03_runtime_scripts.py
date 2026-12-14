"""Layer 3: run the real check scripts, wrappers and hooks against mocks in /tmp."""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

import yaml

import helpers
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

    def check(self, name: str, bead_id: str = "dr-check", **env):
        return self.mock.run([CHECKS / name], GC_BEAD_ID=bead_id, **env)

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
    def arrange(self, mode="agent", verdict="done", reviewed="abc", head="abc", report="/r.md"):
        root = {
            "gc.var.review_mode": mode, "gc.build.code_review_sha": reviewed,
            "gc.build.integration_sha": head, "gc.build.code_review_report_path": report,
        }
        rows = [
            bead("dr-check", metadata={"gc.root_bead_id": "dr-root", "gc.attempt": "1", "gc.step_id": "loop"}),
            bead("dr-root", metadata=root),
        ]
        if verdict:
            rows.append(bead("dr-apply", status="closed", metadata={
                "gc.root_bead_id": "dr-root", "gc.attempt": "1", "code_review.verdict": verdict,
            }))
        self.mock.set_beads(*rows)

    def gate(self):
        return self.check("implementation-review-approved.sh")

    def test_survives_one_transient_read_failure(self):
        self.arrange()
        self.mock.set_state(fail={"bd show": 1})
        proc = self.gate()
        self.assertEqual(proc.returncode, 0, "implementation-review-approved.sh: one failed bead read fails the "
                         f"gate and spends a review attempt\n{proc.stderr}")

    def test_report_mode_needs_only_the_report(self):
        report_file = self.mock.root / "review-report.md"
        report_file.write_text("# Code Review Report\n", encoding="utf-8")
        self.arrange(mode="report", verdict="", reviewed="", head="", report=str(report_file))
        self.assertExit(self.gate(), 0, "report mode satisfied")
        self.arrange(mode="report", verdict="", report=str(self.mock.root / "missing.md"))
        self.assertExit(self.gate(), 1)
        self.arrange(mode="report", verdict="", report="")
        self.assertExit(self.gate(), 1)

    def test_approval_of_the_integration_head_passes(self):
        for mode in ("agent", "interactive"):
            with self.subTest(mode=mode):
                self.arrange(mode=mode)
                self.assertExit(self.gate(), 0, "approved")

    def test_approval_of_another_sha_does_not_count(self):
        for mode in ("agent", "interactive"):
            for reviewed, head in (("abc", "def"), ("", "")):
                with self.subTest(mode=mode, reviewed=reviewed, head=head):
                    self.arrange(mode=mode, reviewed=reviewed, head=head)
                    self.assertExit(self.gate(), 1, "does not match integration head")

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
                "gc.root_bead_id": "dr-root", "gc.attempt": "1", "gc.scope_ref": "s", key: verdict,
            }))
        self.mock.set_beads(*rows)

    def test_design_review_survives_one_transient_read_failure(self):
        self.arrange("design_review.verdict", "done")
        self.mock.set_state(fail={"bd show": 1})
        proc = self.check("design-review-approved.sh")
        self.assertEqual(proc.returncode, 0, "design-review-approved.sh: one failed bead read fails the gate "
                         f"and spends a review attempt\n{proc.stderr}")

    def test_research_review_survives_one_transient_read_failure(self):
        artifacts = self.mock.root / "research"
        self.write(artifacts / "dossier.md", dossier("light"))
        self.arrange("research_review.verdict", "approved", {
            "gc.research.artifact_root": str(artifacts), "gc.research.depth": "light",
            "gc.research.slug": "fixture",
        })
        self.mock.set_state(fail={"bd show": 1})
        self.assertExit(self.check("research-review-approved.sh"), 0)

    def test_design_review_verdicts(self):
        for verdict, code in (("done", 0), ("approved", 0), ("iterate", 1), ("", 1), ("maybe", 1)):
            with self.subTest(verdict=verdict):
                self.arrange("design_review.verdict", verdict)
                self.assertExit(self.check("design-review-approved.sh"), code)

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
                self.assertExit(self.check("research-review-approved.sh"), code)
        self.write(artifacts / "dossier.md", "no front matter")
        self.arrange("research_review.verdict", "approved", metadata)
        self.assertExit(self.check("research-review-approved.sh"), 1, "frontmatter")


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
        return self.check("docs-sweep-check.sh")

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
                self.assertExit(self.check("docs-sweep-check.sh"), code)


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
    WORKER = {"GC_TEMPLATE": "demo-rig/demo.ce-work"}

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
        self.assertExit(self.finish("--outcome", "pass", SUMMARY), 1, "git worktree")
        self.assertEqual(self.mock.bead("dr-step")["status"], "in_progress")

    def test_dirty_tree_blocks_unless_allowed(self):
        self.claim()
        repo = self.repo()
        repo.write("untracked.txt", "x")
        self.assertExit(self.finish("--outcome", "pass", SUMMARY, cwd=repo.path), 1, "uncommitted changes")
        self.assertExit(self.finish("--allow-dirty", "--outcome", "pass", SUMMARY, cwd=repo.path), 0)

    def test_clean_tree_records_metadata_and_closes(self):
        self.claim()
        proc = self.finish(
            "--outcome", "pass", "--meta", "code_review.verdict=done", SUMMARY, cwd=self.repo().path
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
        self.assertExit(self.finish("--outcome", "pass", SUMMARY, cwd=repo.path), 1, "git status failed")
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
            any("--if-status" in call and "in_progress" in call and "--if-assignee" in call for call in block_updates),
            block_updates,
        )
        self.assertExit(self.finish("--allow-dirty", "--outcome", "pass", SUMMARY), 0)
        finish_updates = self.mock.bd_calls("update")
        self.assertGreaterEqual(len(finish_updates), 2)
        self.assertIn("--if-status", finish_updates[-1])
        self.assertIn("--if-assignee", finish_updates[-1])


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

    def test_antigravity_payload_shape(self):
        self.claim()
        self.assertEqual(json.loads(self.stop({"hookEventName": "Stop"}).stdout)["decision"], "continue")
        cancelled = self.stop({"terminationReason": "USER_CANCELED"})
        self.assertEqual(json.loads(cancelled.stdout), {"decision": "allow"})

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

    def test_antigravity_denial_is_json(self):
        self.arrange()
        proc = self.hook("guard-bd-close.sh", {"toolCall": {"args": {"CommandLine": "bd close dr-mine"}}})
        self.assertExit(proc, 0)
        self.assertEqual(json.loads(proc.stdout)["decision"], "deny")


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
            "if args[:2] == ['mail', 'send']:\n"
            "    with open(sent_log, 'a') as fh:\n"
            "        fh.write(json.dumps({'args': args[2:]}) + '\\n')\n"
            "    sys.exit(0)\n"
            "sys.exit(2)\n"
        )
        fake_gc.chmod(0o755)
        return fake_gc, sent_log

    def test_log_read_failure_skips_tick_without_paging(self):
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
        self.assertIn("failed to read logs for session s-1", proc.stderr)
        self.assertFalse(sent_log.exists())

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
    """Direct tests for notify-mayor-on-workflow-close.sh and notify-mayor-on-human-mail.sh."""

    WF_SCRIPT = PACK_DIR / "assets" / "scripts" / "notify-mayor-on-workflow-close.sh"
    MAIL_SCRIPT = PACK_DIR / "assets" / "scripts" / "notify-mayor-on-human-mail.sh"

    def make_fake_gc(
        self,
        *,
        head_seq: int,
        events: list[dict],
        beads: dict[str, dict | None] | None = None,
        fail_mail: bool = False,
    ) -> tuple[Path, Path]:
        sent_log = self.mock.root / "sent-mail.jsonl"
        data_file = self.mock.root / "fake-gc-data.json"
        data_file.write_text(json.dumps({
            "head_seq": head_seq,
            "events": events,
            "beads": beads or {},
            "fail_mail": fail_mail,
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
            "if args[:2] == ['mail', 'send']:\n"
            "    if data['fail_mail']:\n"
            "        sys.stderr.write('simulated mail send failure\\n')\n"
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
        self.assertExit(proc, 0, "notified x.mayor for 1 bead")
        self.assertIn("rebasing to lookback", proc.stderr)
        sent = [json.loads(line) for line in sent_log.read_text().splitlines()]
        self.assertEqual(len(sent), 1)
        self.assertIn("WORKFLOW CLOSED [pass]: ci-wf-1 (compound-build)", sent[0]["args"])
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
        env = dict(
            GC_BIN=str(fake_gc),
            GC_CITY_PATH=str(self.mock.city),
            GC_PACK_STATE_DIR=str(state_dir),
            GC_NOTIFY_WF_RECIPIENT="x.mayor",
            GC_NOTIFY_WF_MAX_EMPTY_RETRIES="2",
        )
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

    def test_human_mail_truncates_long_body_and_caps_pending(self):
        state_dir = self.mock.root / "pack-state-mail"
        state_dir.mkdir()
        long_body = "A" * 1200
        ev = {
            "seq": 7,
            "type": "mail.sent",
            "message": "human",
            "payload": {
                "rig": "demo",
                "message": {
                    "id": "ci-mail-1",
                    "from": "demo/x.rig-owner",
                    "to": "human",
                    "subject": "Approval needed",
                    "body": long_body,
                    "thread_id": "t-1",
                },
            },
        }
        fake_gc, sent_log = self.make_fake_gc(head_seq=7, events=[ev])
        proc = self.mock.run(
            [self.MAIL_SCRIPT],
            GC_BIN=str(fake_gc),
            GC_CITY_PATH=str(self.mock.city),
            GC_PACK_STATE_DIR=str(state_dir),
            GC_NOTIFY_HUMAN_MAIL_RECIPIENT="x.mayor",
        )
        self.assertExit(proc, 0, "forwarded 1 human mail")
        sent = [json.loads(line) for line in sent_log.read_text().splitlines()]
        self.assertEqual(len(sent), 1)
        msg_body = sent[0]["args"][sent[0]["args"].index("-m") + 1]
        self.assertIn("gc mail read ci-mail-1", msg_body)
        self.assertIn("[truncated; run: gc mail read ci-mail-1]", msg_body)
        self.assertLess(len(msg_body), 800)

        # Verify failed send stores truncated pending row and respects MAX_PENDING cap.
        (state_dir / "notify-mayor-on-human-mail-state.json").write_text(
            json.dumps({
                "last_seq": 7,
                "sent": {},
                "pending": {
                    "old-1": {"id": "old-1", "from": "a", "rig": "", "subject": "s", "body": "b", "thread_id": "", "queued_at": "2020-01-01T00:00:00Z"},
                },
            })
        )
        ev2 = dict(ev, seq=8, payload={"rig": "demo", "message": {**ev["payload"]["message"], "id": "ci-mail-2"}})
        fake_gc_fail, _ = self.make_fake_gc(head_seq=8, events=[ev2], fail_mail=True)
        p_fail = self.mock.run(
            [self.MAIL_SCRIPT],
            GC_BIN=str(fake_gc_fail),
            GC_CITY_PATH=str(self.mock.city),
            GC_PACK_STATE_DIR=str(state_dir),
            GC_NOTIFY_HUMAN_MAIL_RECIPIENT="x.mayor",
        )
        self.assertExit(p_fail, 1)
        state = json.loads((state_dir / "notify-mayor-on-human-mail-state.json").read_text())
        self.assertNotIn("old-1", state["pending"])
        self.assertIn("ci-mail-2", state["pending"])
        self.assertLess(len(state["pending"]["ci-mail-2"]["body"]), 600)

    def test_partial_since_window_warning_refuses_to_advance_cursor(self):
        state_dir = self.mock.root / "pack-state-partial"
        state_dir.mkdir()
        (state_dir / "notify-mayor-on-human-mail-state.json").write_text(
            json.dumps({"last_seq": 100, "sent": {}, "pending": {}})
        )
        fake_gc = self.mock.root / "bin" / "fake-gc-partial"
        fake_gc.write_text(
            "#!/usr/bin/env bash\n"
            "if [[ \"$*\" == *\"events --seq\"* ]]; then echo 5; exit 0; fi\n"
            "if [[ \"$*\" == *\"--since\"* ]]; then\n"
            "  echo 'gc events: showing the newest 1 events in the window; the walk ran out of time before reaching the older end. Use a narrower --since to fetch a full window.' >&2\n"
            "  exit 0\n"
            "fi\n"
            "exit 0\n"
        )
        fake_gc.chmod(0o755)
        proc = self.mock.run(
            [self.MAIL_SCRIPT],
            GC_BIN=str(fake_gc),
            GC_CITY_PATH=str(self.mock.city),
            GC_PACK_STATE_DIR=str(state_dir),
            GC_NOTIFY_HUMAN_MAIL_RECIPIENT="x.mayor",
        )
        self.assertExit(proc, 1, "incomplete --since window")
        state = json.loads((state_dir / "notify-mayor-on-human-mail-state.json").read_text())
        self.assertEqual(state["last_seq"], 100)

    def test_expired_pending_is_not_sent_and_zero_cap_drops_pending(self):
        state_dir = self.mock.root / "pack-state-expire"
        state_dir.mkdir()
        (state_dir / "notify-mayor-on-human-mail-state.json").write_text(
            json.dumps({
                "last_seq": 10,
                "sent": {},
                "pending": {
                    "old-1": {
                        "id": "old-1", "from": "a", "rig": "", "subject": "old",
                        "body": "stale", "thread_id": "", "queued_at": "2020-01-01T00:00:00Z",
                    },
                },
            })
        )
        fake_gc_ok, sent_log = self.make_fake_gc(head_seq=10, events=[])
        p_ok = self.mock.run(
            [self.MAIL_SCRIPT],
            GC_BIN=str(fake_gc_ok),
            GC_CITY_PATH=str(self.mock.city),
            GC_PACK_STATE_DIR=str(state_dir),
            GC_NOTIFY_HUMAN_MAIL_RECIPIENT="x.mayor",
        )
        self.assertExit(p_ok, 0)
        self.assertFalse(sent_log.exists())
        # Now verify MAX_PENDING=0 retains zero failed entries.
        ev = {
            "seq": 11,
            "type": "mail.sent",
            "message": "human",
            "payload": {"rig": "demo", "message": {"id": "ci-m-11", "from": "u", "to": "human", "subject": "s", "body": "b"}},
        }
        fake_gc_fail, _ = self.make_fake_gc(head_seq=11, events=[ev], fail_mail=True)
        p_zero = self.mock.run(
            [self.MAIL_SCRIPT],
            GC_BIN=str(fake_gc_fail),
            GC_CITY_PATH=str(self.mock.city),
            GC_PACK_STATE_DIR=str(state_dir),
            GC_NOTIFY_HUMAN_MAIL_RECIPIENT="x.mayor",
            GC_NOTIFY_HUMAN_MAIL_MAX_PENDING="0",
        )
        self.assertExit(p_zero, 1)
        state = json.loads((state_dir / "notify-mayor-on-human-mail-state.json").read_text())
        self.assertEqual(state["pending"], {})


class MockFidelity(MockCase):
    """A shim that accepts a flag the real tool rejects would hide a broken script."""

    def advertised(self, *command: str) -> set[str]:
        proc = subprocess.run(
            [*command, "--help"], capture_output=True, text=True, cwd=self.mock.root, timeout=30,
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
        self.codex = self.mock.root / "codex-home"
        self.claude = self.mock.root / "claude-config"
        self.agy = self.mock.home / ".gemini" / "antigravity-cli"
        for path in (self.codex, self.claude, self.agy, self.mock.home / ".codex"):
            path.mkdir(parents=True)

    def provision(self, provider: str, **env):
        proc = self.mock.run(
            [TRUST], GC_DIR=str(self.work), GC_PROVIDER=provider,
            CODEX_HOME=str(self.codex), CLAUDE_CONFIG_DIR=str(self.claude), **env,
        )
        self.assertExit(proc, 0)

    def configs(self) -> set[str]:
        found = set()
        for root in (self.mock.home, self.codex, self.claude):
            found.update(
                str(p.relative_to(self.mock.root)) for p in root.rglob("*")
                if p.is_file() and not p.name.startswith(".gc-pre-start")
            )
        return found

    def test_opt_out_writes_nothing(self):
        uncreated = self.mock.root / "never-created-dir"
        proc = self.mock.run(
            [TRUST], GC_DIR=str(uncreated), GC_PROVIDER="codex",
            GC_AUTO_TRUST_PROVIDERS="0", CODEX_HOME=str(self.codex), CLAUDE_CONFIG_DIR=str(self.claude),
        )
        self.assertExit(proc, 0)
        self.assertEqual(self.configs(), set())
        self.assertFalse(uncreated.exists())

    def test_unknown_provider_alias_is_a_no_op(self):
        self.provision("claude-custom")
        self.assertEqual(self.configs(), set())

    def test_codex_uses_codex_home_only(self):
        self.provision("codex")
        self.assertEqual(self.configs(), {"codex-home/config.toml"})
        config = tomllib.loads((self.codex / "config.toml").read_text())
        self.assertEqual(config["projects"][str(self.work)]["trust_level"], "trusted")

    def test_codex_keeps_an_explicit_untrusted_decision(self):
        original = f'[projects."{self.work}"]\ntrust_level = "untrusted"\n'
        (self.codex / "config.toml").write_text(original)
        self.provision("codex")
        self.assertEqual((self.codex / "config.toml").read_text(), original)

    def test_claude_leaves_other_providers_alone(self):
        self.provision("claude")
        self.assertEqual(self.configs(), {"claude-config/.claude.json"})
        config = json.loads((self.claude / ".claude.json").read_text())
        self.assertTrue(config["projects"][str(self.work)]["hasTrustDialogAccepted"])

    def test_antigravity_adds_the_workspace(self):
        self.provision("antigravity")
        self.assertEqual(self.configs(), {"home/.gemini/antigravity-cli/settings.json"})
        config = json.loads((self.agy / "settings.json").read_text())
        self.assertEqual(config["trustedWorkspaces"], [str(self.work)])


class HookOverlays(unittest.TestCase):
    def test_every_hooked_script_ships_and_is_executable(self):
        overlays = helpers.PACK_DIR / "overlay" / "per-provider"
        for config in sorted(overlays.rglob("*.json")):
            names = re.findall(r"\.gc-scripts/([\w.-]+)", config.read_text())
            self.assertTrue(names, config)
            for name in names:
                with self.subTest(config=config.name, script=name):
                    self.assertTrue(os.access(OVERLAY_SCRIPTS / name, os.X_OK))


if __name__ == "__main__":
    unittest.main()
