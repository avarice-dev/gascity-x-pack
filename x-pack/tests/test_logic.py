"""Fast pure-logic unit tests for gc_ops and validate_docs_sweep."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

PACK_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_ROOT = PACK_ROOT / "overlay" / ".gc-scripts"
CHECKS_ROOT = SCRIPTS_ROOT / "checks"

for _p in (str(SCRIPTS_ROOT), str(CHECKS_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import gc_ops  # noqa: E402
import validate_docs_sweep  # noqa: E402
import validate_research  # noqa: E402

SAMPLE_REQUIREMENTS = """---
schema: requirements.v1
version: 1
project: demo
enforce_mode: strict
---

# Requirements

```yaml
components:
  api:
    paths: ["src/api/**"]
  ui:
    paths: ["src/ui/**"]
requirements:
  - id: SYS-1
    title: Always-on system invariant
    statement: Every response must be UTF-8.
  - id: NG-1
    title: Non-goal
    statement: No legacy XML endpoints.
  - id: API-1
    component: api
    title: API auth
    statement: Require bearer tokens on API routes.
  - id: UI-1
    component: ui
    title: UI theme
    statement: Support dark mode.
```
"""


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_git_repo(repo: Path, files: dict[str, str] | None = None) -> str:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    for rel, content in (files or {"README.md": "# Demo\n"}).items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial")
    return _git(repo, "rev-parse", "HEAD")


def _run_gc_ops(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = gc_ops.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


def _lane_payload(
    reviewer: str,
    reviewed_sha: str,
    findings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "reviewer": reviewer,
        "reviewed_sha": reviewed_sha,
        "findings": findings or [],
        "residual_risks": [],
        "testing_gaps": [],
    }


def _blocking_finding(title: str = "Missing auth check", file_path: str = "src/auth.py") -> dict[str, Any]:
    return {
        "title": title,
        "severity": "P1",
        "file": file_path,
        "line": 10,
        "why_it_matters": "Unauthenticated access",
        "autofix_class": "manual",
        "owner": "downstream-resolver",
        "requires_verification": True,
        "confidence": 75,
        "evidence": ["src/auth.py:10 lacks token verification"],
        "pre_existing": False,
    }


class TestRequirementsAndDiffGuard(unittest.TestCase):
    def test_validate_query_and_diff_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            base_sha = _init_git_repo(repo, {
                "docs/REQUIREMENTS.md": SAMPLE_REQUIREMENTS,
                "src/api/routes.py": "def route(): pass\n",
            })

            # 1. validate passes on valid tracked docs/REQUIREMENTS.md
            rc, out, err = _run_gc_ops("validate", "--repo", str(repo), "--format", "json")
            self.assertEqual(rc, 0, err)
            val_data = json.loads(out)
            self.assertTrue(val_data["ok"])
            self.assertEqual(val_data["ids"], ["API-1", "NG-1", "SYS-1", "UI-1"])

            # 2. query filters by path while always retaining SYS-* and NG-*
            rc, out, err = _run_gc_ops(
                "query", "--repo", str(repo), "--paths", "src/api/routes.py", "--format", "json"
            )
            self.assertEqual(rc, 0, err)
            q_ids = [r["id"] for r in json.loads(out)["requirements"]]
            self.assertEqual(q_ids, ["SYS-1", "NG-1", "API-1"])

            # 3. diff-guard allows unrelated edits
            (repo / "src/api/routes.py").write_text("def route(): return 1\n", encoding="utf-8")
            _git(repo, "add", "src/api/routes.py")
            _git(repo, "commit", "-m", "update route")
            rc, _, err = _run_gc_ops("diff-guard", "--repo", str(repo), "--base-sha", base_sha)
            self.assertEqual(rc, 0, err)

            # 4. diff-guard blocks unapproved edits to docs/REQUIREMENTS.md
            updated_req = SAMPLE_REQUIREMENTS + "\n<!-- unapproved -->\n"
            (repo / "docs/REQUIREMENTS.md").write_text(updated_req, encoding="utf-8")
            _git(repo, "add", "docs/REQUIREMENTS.md")
            _git(repo, "commit", "-m", "edit requirements")
            head_sha = _git(repo, "rev-parse", "HEAD")

            rc, out, _ = _run_gc_ops(
                "diff-guard", "--repo", str(repo), "--base-sha", base_sha, "--head-sha", head_sha, "--format", "json"
            )
            self.assertEqual(rc, 1)
            self.assertFalse(json.loads(out)["ok"])

            # 5. diff-guard allows when expected SHA matches
            expected_sha = gc_ops.sha256_text(updated_req)
            rc, _, err = _run_gc_ops(
                "diff-guard", "--repo", str(repo), "--base-sha", base_sha, "--head-sha", head_sha,
                "--expected-sha", expected_sha,
            )
            self.assertEqual(rc, 0, err)

            # 6. diff-guard also blocks legacy root REQUIREMENTS.md edits
            (repo / "REQUIREMENTS.md").write_text("# Legacy\n", encoding="utf-8")
            _git(repo, "add", "REQUIREMENTS.md")
            _git(repo, "commit", "-m", "add legacy requirements")
            rc, _, _ = _run_gc_ops("diff-guard", "--repo", str(repo), "--base-sha", head_sha)
            self.assertEqual(rc, 1)


class TestDocsSweepPathRules(unittest.TestCase):
    def test_path_rule_error(self) -> None:
        fn = validate_docs_sweep.path_rule_error

        # Allowed canonical markdown paths
        self.assertEqual(fn("README.md"), "")
        self.assertEqual(fn("docs/guide.md"), "")
        self.assertEqual(fn("docs/archive/README.md", include_archive=False), "")

        # Non-markdown rejected
        self.assertNotEqual(fn("src/app.py"), "")
        self.assertNotEqual(fn("docs/diagram.png"), "")

        # Protected REQUIREMENTS.md rejected
        self.assertNotEqual(fn("REQUIREMENTS.md"), "")
        self.assertNotEqual(fn("docs/REQUIREMENTS.md"), "")

        # Archive policy
        self.assertNotEqual(fn("docs/archive/old.md", include_archive=False), "")
        self.assertEqual(fn("docs/archive/old.md", include_archive=True), "")

        # Scope filtering
        self.assertEqual(fn("docs/api/ref.md", scope="docs/api"), "")
        self.assertNotEqual(fn("docs/guide.md", scope="docs/api"), "")

        # Excluded dirs and traversal
        self.assertNotEqual(fn("../escape.md"), "")
        self.assertNotEqual(fn("plans/spec.md"), "")
        self.assertNotEqual(fn(".git/README.md"), "")


class TestReviewLaneAndLedgerTracking(unittest.TestCase):
    def test_select_lanes_and_review_ledger_cross_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            artifact_root = root / "artifacts"
            base_sha = _init_git_repo(repo, {"src/auth/login.py": "def login(): pass\n"})

            # Attempt 1: touch auth file -> security lane is required
            (repo / "src/auth/login.py").write_text("def login(tok): return bool(tok)\n", encoding="utf-8")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "touch auth")
            sha1 = _git(repo, "rev-parse", "HEAD")

            rc, out, err = _run_gc_ops(
                "select-lanes", "--repo", str(repo), "--base-sha", base_sha, "--head-sha", sha1,
                "--tier", "tiny", "--kind", "implementation",
                "--workflow-id", "wf-1", "--attempt", "1", "--artifact-root", str(artifact_root),
            )
            self.assertEqual(rc, 0, err)
            m1 = json.loads(out)
            self.assertIn("security", m1["required_lanes"])

            # Write attempt 1 lane outputs: security raises a blocking finding
            dir1 = artifact_root / "evidence" / "review" / "implementation" / "attempt-1"
            for lane in m1["required_lanes"]:
                findings = [_blocking_finding()] if lane == "security" else []
                (dir1 / f"{lane}.json").write_text(
                    json.dumps(_lane_payload(lane, sha1, findings)), encoding="utf-8"
                )

            ledger1_path = dir1 / "ledger.json"
            rc, out, err = _run_gc_ops(
                "review-ledger", "--input-dir", str(dir1), "--manifest", str(dir1 / "lanes-manifest.json"),
                "--workflow-id", "wf-1", "--attempt", "1", "--reviewed-sha", sha1,
                "--mode", "code", "--max-attempts", "3", "--output", str(ledger1_path),
            )
            self.assertEqual(rc, 0, err)
            l1 = json.loads(out)
            self.assertEqual(l1["verdict"], "changes_required")
            self.assertEqual(l1["open_blocking"], 1)

            # Attempt 2: select-lanes on a non-security file list STILL requires security due to attempt-1 blocker
            rc, out, err = _run_gc_ops(
                "select-lanes", "--repo", str(repo), "--files", "README.md", "--head-sha", sha1,
                "--tier", "tiny", "--kind", "implementation",
                "--workflow-id", "wf-1", "--attempt", "2", "--artifact-root", str(artifact_root),
            )
            self.assertEqual(rc, 0, err)
            m2 = json.loads(out)
            self.assertIn("security", m2["required_lanes"])
            self.assertIn("attempt 1", m2["reasons"]["security"])

            # Attempt 2a: security re-runs clean -> finding resolves and verdict is approved
            dir2 = artifact_root / "evidence" / "review" / "implementation" / "attempt-2"
            for lane in m2["required_lanes"]:
                (dir2 / f"{lane}.json").write_text(json.dumps(_lane_payload(lane, sha1)), encoding="utf-8")

            rc, out, err = _run_gc_ops(
                "review-ledger", "--input-dir", str(dir2), "--manifest", str(dir2 / "lanes-manifest.json"),
                "--prior-ledger", str(ledger1_path),
                "--workflow-id", "wf-1", "--attempt", "2", "--reviewed-sha", sha1,
                "--mode", "code", "--max-attempts", "3", "--output", str(dir2 / "ledger.json"),
            )
            self.assertEqual(rc, 0, err)
            l2 = json.loads(out)
            self.assertEqual(l2["verdict"], "approved")
            self.assertEqual(l2["open_blocking"], 0)
            self.assertEqual(l2["resolved_count"], 1)

            # Attempt 2b: if security is skipped/absent, finding carries forward as open blocking
            dir2_skip = root / "attempt-2-skip"
            dir2_skip.mkdir()
            skip_manifest = {
                "required_lanes": ["correctness"],
                "optional_lanes": [],
                "skipped_lanes": ["security"],
                "kind": "implementation",
            }
            (dir2_skip / "lanes-manifest.json").write_text(json.dumps(skip_manifest), encoding="utf-8")
            (dir2_skip / "correctness.json").write_text(json.dumps(_lane_payload("correctness", sha1)), encoding="utf-8")

            rc, out, err = _run_gc_ops(
                "review-ledger", "--input-dir", str(dir2_skip), "--manifest", str(dir2_skip / "lanes-manifest.json"),
                "--prior-ledger", str(ledger1_path),
                "--workflow-id", "wf-1", "--attempt", "2", "--reviewed-sha", sha1,
                "--mode", "code", "--max-attempts", "3", "--output", str(dir2_skip / "ledger.json"),
            )
            self.assertEqual(rc, 0, err)
            l2_skip = json.loads(out)
            self.assertEqual(l2_skip["verdict"], "changes_required")
            self.assertEqual(l2_skip["open_blocking"], 1)
            self.assertEqual(l2_skip["carried_forward_count"], 1)
            self.assertEqual(l2_skip["findings"][0]["carried_forward_reason"], "unresolved_from_skipped_lane")


class TestOwnerBeadResolution(unittest.TestCase):
    def test_owner_bead_attempt_2_control_and_iteration_subject(self) -> None:
        beads = [
            {
                "id": "b-synth-1",
                "status": "closed",
                "metadata": {"gc.step_ref": "docs-sweep.review.iteration.1.synthesize-review", "gc.attempt": "1"},
            },
            {
                "id": "b-synth-2",
                "status": "closed",
                "metadata": {"gc.step_ref": "docs-sweep.review.iteration.2.synthesize-review", "gc.attempt": "2"},
            },
            {
                "id": "b-light-2",
                "status": "closed",
                "metadata": {"gc.step_ref": "research.light-verify.iteration.2", "gc.attempt": "2"},
            },
        ]

        # Logical control bead on attempt 2
        ctrl_meta = {"gc.step_ref": "docs-sweep.review", "gc.step_id": "review"}
        self.assertEqual(gc_ops._owner_bead(ctrl_meta, beads, "synthesize-review", 2)["id"], "b-synth-2")

        # Live gc v1.5.1 iteration-2 subject bead (already suffixed with .iteration.2)
        subj_meta = {"gc.step_ref": "docs-sweep.review.iteration.2", "gc.step_id": "review.iteration.2"}
        self.assertEqual(gc_ops._owner_bead(subj_meta, beads, "synthesize-review", 2)["id"], "b-synth-2")

        # Self-owned leaf step resolves its latest .iteration.M bead
        self_meta = {"gc.step_ref": "research.light-verify.iteration.2", "gc.step_id": "light-verify.iteration.2"}
        self.assertEqual(gc_ops._owner_bead(self_meta, beads, "light-verify", 2)["id"], "b-light-2")


class TestGitIntegrityHelpers(unittest.TestCase):
    def test_picked_commits_requires_cherry_pick_trailer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            base_sha = _init_git_repo(repo)

            # Create a source commit on an edit branch
            _git(repo, "checkout", "-b", "edit-1")
            (repo / "README.md").write_text("# Demo\nUpdated\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            _git(repo, "commit", "-m", "docs edit")
            src_sha = _git(repo, "rev-parse", "HEAD")

            # Cherry-pick with -x onto sweep branch -> accepted
            _git(repo, "checkout", "-b", "sweep", base_sha)
            _git(repo, "cherry-pick", "-x", src_sha)
            self.assertEqual(gc_ops._picked_commits(repo, base_sha, "sweep"), {src_sha})

            # Adding a direct commit without cherry-pick trailer -> rejected
            (repo / "extra.md").write_text("stray\n", encoding="utf-8")
            _git(repo, "add", "extra.md")
            _git(repo, "commit", "-m", "stray commit without trailer")
            with self.assertRaises(ValueError):
                gc_ops._picked_commits(repo, base_sha, "sweep")

    def test_commits_landed_preserves_detached_head_without_patch_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            base_sha = _init_git_repo(repo)

            # Advance main by one unrelated commit so cherry-picking produces a distinct commit SHA
            (repo / "other.txt").write_text("main moved\n", encoding="utf-8")
            _git(repo, "add", "other.txt")
            _git(repo, "commit", "-m", "advance main")

            # Detached commit based on base_sha, cherry-picked onto main (same patch, different SHA)
            _git(repo, "checkout", "--detach", base_sha)
            (repo / "README.md").write_text("# Demo\nChange\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            _git(repo, "commit", "-m", "worker change")
            detached_sha = _git(repo, "rev-parse", "HEAD")

            _git(repo, "checkout", "main")
            _git(repo, "cherry-pick", detached_sha)

            # With allow_patch_match=True (recorded completed SHA), patch-equivalent detached commit counts as landed
            self.assertTrue(
                gc_ops._commits_landed(repo, detached_sha, ["refs/heads/main"], detached=True, allow_patch_match=True)
            )
            # With allow_patch_match=False (e.g. amended/whitespace-changed detached HEAD != recorded SHA), preserved!
            self.assertFalse(
                gc_ops._commits_landed(repo, detached_sha, ["refs/heads/main"], detached=True, allow_patch_match=False)
            )
            # Direct ancestor always counts as landed
            main_sha = _git(repo, "rev-parse", "main")
            self.assertTrue(
                gc_ops._commits_landed(repo, main_sha, ["refs/heads/main"], detached=True, allow_patch_match=False)
            )


class TestReceiptDocsSweep(unittest.TestCase):
    def test_receipt_with_docs_sweep_approval_and_not_applicable_verify(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            artifact_root = root / "artifacts"
            artifact_root.mkdir()

            base_sha = _init_git_repo(repo)
            (repo / "README.md").write_text("# Demo\nPolished docs\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            _git(repo, "commit", "-m", "docs sweep polish")
            head_sha = _git(repo, "rev-parse", "HEAD")

            approval_path = artifact_root / "latest-approval.json"
            approval_path.write_text(
                json.dumps({
                    "schema": "gc.evidence.approval.v1",
                    "kind": "docs-sweep",
                    "verdict": "approved",
                    "approved_sha": head_sha,
                    "open_blocking": 0,
                }),
                encoding="utf-8",
            )

            with mock.patch.object(gc_ops, "_fetch_root_metadata", return_value={}):
                rc, out, err = _run_gc_ops(
                    "receipt",
                    "--repo", str(repo),
                    "--artifact-root", str(artifact_root),
                    "--base-sha", base_sha,
                    "--head-sha", head_sha,
                    "--ledger", str(approval_path),
                    "--verify-status", "not-applicable",
                    "--publish-mode", "ff_local",
                    "--publish-outcome", "ff_local",
                    "--workflow-id", "wf-docs-1",
                    "--strict",
                )
            self.assertEqual(rc, 0, err)
            rec = json.loads(out)
            self.assertEqual(rec["warnings"], [])
            self.assertEqual(rec["verify_status"], "not-applicable")
            self.assertEqual(rec["vars"], {})
            self.assertTrue((artifact_root / "receipt.json").is_file())
            self.assertTrue((artifact_root / "receipt.md").is_file())
            self.assertNotIn("Launch Vars", (artifact_root / "receipt.md").read_text(encoding="utf-8"))

    def test_receipt_launch_vars_filtering_sorting_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            artifact_root = root / "artifacts"
            artifact_root.mkdir()
            base_sha = _init_git_repo(repo)
            (repo / "README.md").write_text("# Demo\nUpdated\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            _git(repo, "commit", "-m", "update")
            head_sha = _git(repo, "rev-parse", "HEAD")

            approval_path = artifact_root / "latest-approval.json"
            approval_path.write_text(
                json.dumps({
                    "schema": "gc.evidence.approval.v1",
                    "kind": "docs-sweep",
                    "verdict": "approved",
                    "approved_sha": head_sha,
                    "open_blocking": 0,
                }),
                encoding="utf-8",
            )

            root_meta = {
                "gc.var.scope": "docs/**",
                "gc.var.mode": "full",
                "gc.var.include_archive": False,
                "gc.var.retries": 0,
                "gc.var.none_val": None,
                "gc.var.repro_cmd": "check `parse()` and ```code```",
                "gc.var.topic": "line one\n\nline two",
                "gc.var.empty_val": "   ",
                "gc.var.binding_prefix": "x.",
                "gc.var.binding_name": "x",
                "gc.var.convoy_id": "cv-1",
                "gc.var.rig_name": "demo",
                "gc.var.artifact_root": str(artifact_root),
                "gc.var.": "ignored",
                "gc.context.base_sha": base_sha,
            }
            base_argv = (
                "receipt",
                "--repo", str(repo),
                "--artifact-root", str(artifact_root),
                "--base-sha", base_sha,
                "--head-sha", head_sha,
                "--ledger", str(approval_path),
                "--verify-status", "not-applicable",
                "--publish-mode", "ff_local",
                "--publish-outcome", "landed",
                "--workflow-id", "wf-vars-1",
                "--strict",
            )

            with mock.patch.object(gc_ops, "_fetch_root_metadata", return_value=root_meta):
                rc, out, err = _run_gc_ops(*base_argv)
            self.assertEqual(rc, 0, err)
            rec = json.loads(out)
            expected_vars = {
                "include_archive": "false",
                "mode": "full",
                "repro_cmd": "check `parse()` and ```code```",
                "retries": "0",
                "scope": "docs/**",
                "topic": "line one\n\nline two",
            }
            self.assertEqual(rec["vars"], expected_vars)
            disk_text = (artifact_root / "receipt.json").read_text(encoding="utf-8")
            self.assertEqual(json.loads(disk_text)["vars"], expected_vars)
            self.assertEqual(list(json.loads(disk_text)["vars"].keys()), sorted(expected_vars))
            md_text = (artifact_root / "receipt.md").read_text(encoding="utf-8")
            self.assertIn(
                "- **Launch Vars:** `include_archive=false`, `mode=full`, ```` repro_cmd=check `parse()` and ```code``` ````, `retries=0`, `scope=docs/**`, `topic=line one line two`",
                md_text,
            )

            # Unreachable bd / OpsError must not break receipt generation (even under --strict).
            with mock.patch.object(gc_ops, "_fetch_root_metadata", side_effect=gc_ops.OpsError("bd unavailable")):
                rc, out, err = _run_gc_ops(*base_argv)
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["vars"], {})
            self.assertNotIn("Launch Vars", (artifact_root / "receipt.md").read_text(encoding="utf-8"))

            # Teardown passes already-fetched root metadata directly without calling _fetch_root_metadata.
            t_args = argparse.Namespace(root_id="wf-vars-1", artifact_root=str(artifact_root), tier="standard")
            with mock.patch.object(gc_ops, "_fetch_root_metadata", side_effect=AssertionError("unexpected fetch")):
                rc = gc_ops._teardown_receipt(
                    t_args,
                    {
                        **root_meta,
                        "gc.context.base_sha": base_sha,
                        "gc.context.head_sha": head_sha,
                    },
                    repo,
                )
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads((artifact_root / "receipt.json").read_text(encoding="utf-8"))["vars"], expected_vars)

            # docs-sweep count=0 short-circuit receipt: no approval file, gc.publish.outcome=skipped -> verify_status=not-applicable.
            ds_art = root / "ds-empty"
            ds_art.mkdir()
            ds_args = argparse.Namespace(root_id="wf-docs-empty", artifact_root=str(ds_art), tier="standard")
            rc = gc_ops._teardown_receipt(
                ds_args,
                {
                    "gc.formula": "x.docs-sweep",
                    "gc.context.base_sha": base_sha,
                    "gc.context.head_sha": base_sha,
                    "gc.context.no_changes": "true",
                    "gc.mint.item_count": "0",
                    "gc.publish.outcome": "skipped",
                },
                repo,
            )
            self.assertEqual(rc, 0)
            ds_rec = json.loads((ds_art / "receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(ds_rec["verify_status"], "not-applicable")
            self.assertEqual(ds_rec["publish_outcome"], "skipped")

            # _reduce_docs_sweep derives review paths and enforces frontmatter verdict + blocking_count without root verdict key.
            ds_rev = ds_art / "evidence" / "review" / "docs-sweep" / "attempt-1"
            ds_rev.mkdir(parents=True)
            for fname, stage, verdict in (
                ("fact-check.md", "fact-check", "pass"),
                ("loss-and-style-check.md", "loss-and-style-check", "pass"),
                ("review-synthesis.md", "synthesize-review", "pass"),
            ):
                (ds_rev / fname).write_text(
                    f"---\nschema: docs-sweep.review.v1\nstage: {stage}\nverdict: {verdict}\n"
                    f"workflow_id: wf-docs-1\nattempt: 1\nreviewed_sha: {head_sha}\n"
                    f"blocking_count: 0\nnon_blocking_count: 0\nfindings: []\n---\n\nOK.\n",
                    encoding="utf-8",
                )
            ds_owner = {"id": "s-ds-1", "metadata": {"gc.outcome": "pass"}}
            ds_review = gc_ops._Review(
                "wf-docs-1", "docs-sweep", 1, ds_art,
                {"gc.context.base_sha": base_sha, "gc.context.worktree": str(repo)},
                ds_owner,
            )
            rec_ds, reasons_ds = gc_ops._reduce_docs_sweep(ds_review)
            self.assertEqual(reasons_ds, [])
            self.assertEqual(rec_ds["open_blocking"], 0)
            self.assertEqual(rec_ds["completed_reviews"], ["fact-check", "loss-and-style-check", "synthesize-review"])

            # Only internal keys -> empty vars dict and no Launch Vars line.
            internal_only = {k: v for k, v in root_meta.items() if k.endswith(("binding_prefix", "binding_name", "convoy_id", "rig_name", "artifact_root"))}
            self.assertEqual(gc_ops._extract_launch_vars(internal_only), {})
            self.assertEqual(gc_ops._extract_launch_vars(None), {})


class TestSimplifySweep(unittest.TestCase):
    def test_mint_convoy_simplify_sweep_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def run_mint(plan_text: str, root_meta: dict[str, Any] | None = None) -> tuple[int, str, str]:
                plan = root / "sweep-plan.md"
                plan.write_text(plan_text, encoding="utf-8")
                with mock.patch.object(gc_ops, "_fetch_root_metadata", return_value=root_meta or {"gc.var.max_items": "2"}):
                    return _run_gc_ops("mint-convoy", "--root", "cs-1", "--plan", str(plan), "--mode", "simplify-sweep", "--dry-run")

            # Valid disjoint items pass
            rc, out, err = run_mint(
                "---\nschema: simplify-sweep.plan.v1\nmode: sweep\nitems:\n"
                "  - id: SIMP-01\n    title: Flatten guard\n    files: [src/a.py]\n"
                "  - id: SIMP-02\n    title: Inline helper\n    files: [src/b.py]\n---\n\n### SIMP-01\nFlatten.\n"
            )
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["items"], ["SIMP-01", "SIMP-02"])

            # Empty items short-circuit cleanly
            rc, out, err = run_mint("---\nschema: simplify-sweep.plan.v1\nmode: audit\nitems: []\n---\n\nNo changes.\n")
            self.assertEqual(rc, 0, err)
            self.assertTrue(json.loads(out)["short_circuit"])

            # Overlapping files rejected
            rc, _, err = run_mint(
                "---\nschema: simplify-sweep.plan.v1\nitems:\n"
                "  - id: SIMP-01\n    title: A\n    files: [src/a.py]\n"
                "  - id: SIMP-02\n    title: B\n    files: [src/a.py]\n---\n"
            )
            self.assertEqual(rc, 1)
            self.assertIn("overlaps", err)

            # REQUIREMENTS.md and excluded dirs rejected
            rc, _, err = run_mint(
                "---\nschema: simplify-sweep.plan.v1\nitems:\n"
                "  - id: SIMP-01\n    title: Bad\n    files: [docs/REQUIREMENTS.md]\n---\n"
            )
            self.assertEqual(rc, 1)
            self.assertIn("read-only", err)

            rc, _, err = run_mint(
                "---\nschema: simplify-sweep.plan.v1\nitems:\n"
                "  - id: SIMP-01\n    title: Bad\n    files: [plans/foo.py]\n---\n"
            )
            self.assertEqual(rc, 1)
            self.assertIn("excluded", err)

            # Exceeding max_items rejected
            rc, _, err = run_mint(
                "---\nschema: simplify-sweep.plan.v1\nitems:\n"
                "  - id: SIMP-01\n    title: A\n    files: [a.py]\n"
                "  - id: SIMP-02\n    title: B\n    files: [b.py]\n"
                "  - id: SIMP-03\n    title: C\n    files: [c.py]\n---\n"
            )
            self.assertEqual(rc, 1)
            self.assertIn("max_items=2", err)

            # gc.var.scope enforcement: directory prefix, globs, and "all"
            scoped_plan = (
                "---\nschema: simplify-sweep.plan.v1\nmode: sweep\nitems:\n"
                "  - id: SIMP-01\n    title: A\n    files: [src/a.py]\n"
                "  - id: SIMP-02\n    title: B\n    files: [lib/sub/b.py]\n---\n"
            )
            rc, _, err = run_mint(scoped_plan, {"gc.var.max_items": "2", "gc.var.scope": "src/"})
            self.assertEqual(rc, 1)
            self.assertIn("outside the sweep scope", err)
            self.assertIn("lib/sub/b.py", err)

            rc, out, err = run_mint(scoped_plan, {"gc.var.max_items": "2", "gc.var.scope": "src/*.py lib/**/*.py"})
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["items"], ["SIMP-01", "SIMP-02"])

            rc, _, err = run_mint(scoped_plan, {"gc.var.max_items": "2", "gc.var.scope": "src/*.py lib/*.py"})
            self.assertEqual(rc, 1)
            self.assertIn("outside the sweep scope", err)
            self.assertIn("lib/sub/b.py", err)

            rc, out, err = run_mint(scoped_plan, {"gc.var.max_items": "2", "gc.var.scope": "all"})
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["items"], ["SIMP-01", "SIMP-02"])

    def test_integrate_code_dispositions_and_no_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, art = root / "repo", root / "art"
            repo.mkdir()
            art.mkdir()
            base_sha = _init_git_repo(repo, {"src/a.py": "x = 1\n", "src/b.py": "y = 2\n"})
            root_meta = {
                "gc.work_dir": str(repo),
                "gc.context.base_sha": base_sha,
                "gc.context.artifact_root": str(art),
                "gc.mint.item_count": "2",
                "gc.mint.convoy_id": "conv-1",
            }

            # Case 1: all items unnecessary / deferred -> clean no_changes=True
            no_change_beads = [
                {"id": "b1", "status": "closed", "metadata": {"gc.outcome": "pass", "sweep_item": "SIMP-01", "disposition": "unnecessary", "base_sha": base_sha, "commit_sha": base_sha, "owned_files": "src/a.py"}},
                {"id": "b2", "status": "closed", "metadata": {"gc.outcome": "pass", "sweep_item": "SIMP-02", "disposition": "deferred", "base_sha": base_sha, "commit_sha": base_sha, "owned_files": "src/b.py"}},
            ]
            bd_calls: list[tuple[str, ...]] = []

            def fake_bd(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
                bd_calls.append(args)
                if args and args[0] == "list":
                    return subprocess.CompletedProcess(args, 0, json.dumps(current_beads), "")
                return subprocess.CompletedProcess(args, 0, "", "")

            current_beads = no_change_beads
            with mock.patch.object(gc_ops, "_fetch_root_metadata", return_value=root_meta), mock.patch.object(gc_ops, "_gc_bd_run", side_effect=fake_bd):
                rc, out, err = _run_gc_ops("integrate-code", "--root", "cs-1")
            self.assertEqual(rc, 0, err)
            res = json.loads(out)
            self.assertTrue(res["no_changes"])
            self.assertEqual(res["simplified"], 0)
            self.assertTrue(any("gc.context.no_changes=true" in c for c in bd_calls))

            # Case 2: one simplified commit + one deferred -> cherry-picks onto simplify-sweep/cs-1
            _git(repo, "checkout", "--detach", base_sha)
            (repo / "src/a.py").write_text("x = 2\n", encoding="utf-8")
            _git(repo, "add", "src/a.py")
            _git(repo, "commit", "-m", "simplify a")
            simp_sha = _git(repo, "rev-parse", "HEAD")
            _git(repo, "checkout", "main")

            current_beads = [
                {"id": "b1", "status": "closed", "metadata": {"gc.outcome": "pass", "sweep_item": "SIMP-01", "disposition": "simplified", "base_sha": base_sha, "commit_sha": simp_sha, "owned_files": "src/a.py"}},
                {"id": "b2", "status": "closed", "metadata": {"gc.outcome": "pass", "sweep_item": "SIMP-02", "disposition": "deferred", "base_sha": base_sha, "commit_sha": base_sha, "owned_files": "src/b.py"}},
            ]
            with mock.patch.object(gc_ops, "_fetch_root_metadata", return_value=root_meta), mock.patch.object(gc_ops, "_gc_bd_run", side_effect=fake_bd):
                rc, out, err = _run_gc_ops("integrate-code", "--root", "cs-1")
            self.assertEqual(rc, 0, err)
            res2 = json.loads(out)
            self.assertFalse(res2["no_changes"])
            self.assertEqual(res2["branch"], "simplify-sweep/cs-1")
            self.assertEqual(res2["simplified"], 1)
            self.assertTrue((art / "combined.diff").is_file())

    def test_simplify_sweep_approval_evaluation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, art = root / "repo", root / "art"
            repo.mkdir()
            art.mkdir()
            base_sha = _init_git_repo(repo, {"src/a.py": "x = 1\n"})
            (repo / "src/a.py").write_text("x = 2\n", encoding="utf-8")
            _git(repo, "add", "src/a.py")
            _git(repo, "commit", "-m", "simplify")
            head_sha = _git(repo, "rev-parse", "HEAD")

            owner = {"id": "s-1", "metadata": {"gc.outcome": "pass"}}

            # 1. Clean no_changes approves without requiring ledger files
            nc_review = gc_ops._Review("cs-1", "simplify-sweep", 1, art, {"gc.context.base_sha": base_sha, "gc.context.no_changes": "true"}, owner)
            rec, reasons = gc_ops._reduce_simplify_sweep(nc_review)
            self.assertEqual(reasons, [])
            self.assertEqual(rec["open_blocking"], 0)

            # 2. With changes: passing ledger + matching SHAs + clean worktree approves
            rdir = art / "evidence" / "review" / "simplify-sweep" / "attempt-1"
            rdir.mkdir(parents=True)
            manifest = {"required_lanes": ["correctness", "maintainability", "testing"], "optional_lanes": [], "skipped_lanes": [], "kind": "simplify-sweep"}
            (rdir / "lanes-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            ledger = {"completed_lanes": ["correctness", "maintainability", "testing"], "open_blocking": 0, "verdict": "approved", "candidate_sha": head_sha}
            (rdir / "ledger.json").write_text(json.dumps(ledger), encoding="utf-8")

            root_meta = {
                "gc.context.base_sha": base_sha,
                "gc.context.worktree": str(repo),
                "gc.context.head_sha": head_sha,
                "gc.context.no_changes": "false",
            }
            rec, reasons = gc_ops._reduce_simplify_sweep(gc_ops._Review("cs-1", "simplify-sweep", 1, art, root_meta, owner))
            self.assertEqual(reasons, [])
            self.assertEqual(rec["candidate_sha"], head_sha)

            # 3. Open blocker rejects approval
            (rdir / "ledger.json").write_text(json.dumps({**ledger, "open_blocking": 1, "verdict": "changes_required"}), encoding="utf-8")
            _, reasons = gc_ops._reduce_simplify_sweep(gc_ops._Review("cs-1", "simplify-sweep", 1, art, root_meta, owner))
            self.assertTrue(any("open_blocking=1" in r for r in reasons))

            # 4. x.simplify-sweep default publish_mode is "branch"
            self.assertEqual(gc_ops._formula_defaults({"gc.formula": "x.simplify-sweep"}), ("branch", "standard"))

    def test_prepare_sweep_ref_branch_and_mode_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, art = root / "repo", root / "art"
            repo.mkdir()
            art.mkdir()
            sha1 = _init_git_repo(repo, {"src/a.py": "x = 1\n"})
            _git(repo, "checkout", "-b", "feat/target")
            (repo / "src/a.py").write_text("x = 2\n", encoding="utf-8")
            _git(repo, "add", "src/a.py")
            _git(repo, "commit", "-m", "second")
            sha2 = _git(repo, "rev-parse", "HEAD")
            _git(repo, "checkout", "main")

            # 1. base_ref pointing to a non-HEAD local branch resolves that branch (not launcher HEAD)
            rc, out, err = _run_gc_ops(
                "prepare-sweep", "--repo", str(repo), "--base-ref", "feat/target",
                "--mode", "sweep", "--publish-mode", "ff_local",
            )
            self.assertEqual(rc, 0, err)
            res = json.loads(out)
            self.assertEqual(res["base_sha"], sha2)
            self.assertEqual(res["base_branch"], "feat/target")

            # 2. Full refs/heads/<branch> also resolves to short local branch name
            rc, out, err = _run_gc_ops(
                "prepare-sweep", "--repo", str(repo), "--base-ref", "refs/heads/feat/target",
                "--mode", "sweep", "--publish-mode", "ff_local",
            )
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["base_branch"], "feat/target")

            # 3. mode=diff with empty compare_ref fails closed
            rc, _, err = _run_gc_ops(
                "prepare-sweep", "--repo", str(repo), "--base-ref", "feat/target",
                "--mode", "diff", "--compare-ref", "", "--publish-mode", "branch",
            )
            self.assertEqual(rc, 1)
            self.assertIn("compare-ref", err)

            # 4. mode=diff with valid compare_ref writes scope-diff.txt
            scope_diff = art / "scope-diff.txt"
            rc, out, err = _run_gc_ops(
                "prepare-sweep", "--repo", str(repo), "--base-ref", "feat/target",
                "--mode", "diff", "--compare-ref", "main", "--publish-mode", "branch",
                "--scope-diff-output", str(scope_diff),
            )
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["compare_sha"], sha1)
            self.assertTrue(scope_diff.is_file())
            self.assertIn("src/a.py", scope_diff.read_text(encoding="utf-8"))

            # 5. mode=diff with invalid compare_ref fails closed
            rc, _, err = _run_gc_ops(
                "prepare-sweep", "--repo", str(repo), "--base-ref", "feat/target",
                "--mode", "diff", "--compare-ref", "refs/does-not-exist", "--publish-mode", "branch",
            )
            self.assertEqual(rc, 1)
            self.assertIn("compare_ref", err)

            # 6. Non-branch base_ref (raw SHA) fails closed on publish_mode=ff_local, succeeds on branch
            rc, _, err = _run_gc_ops(
                "prepare-sweep", "--repo", str(repo), "--base-ref", sha2,
                "--mode", "sweep", "--publish-mode", "ff_local",
            )
            self.assertEqual(rc, 1)
            self.assertIn("ff_local", err)

            rc, out, err = _run_gc_ops(
                "prepare-sweep", "--repo", str(repo), "--base-ref", sha2,
                "--mode", "sweep", "--publish-mode", "branch",
            )
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["base_branch"], "")

            # 7. Detached HEAD: ff_local fails closed, branch succeeds with empty base_branch,
            #    and explicit branch base_ref still resolves that branch even while HEAD is detached.
            _git(repo, "checkout", "--detach", sha1)
            rc, _, err = _run_gc_ops(
                "prepare-sweep", "--repo", str(repo), "--base-ref", "HEAD",
                "--mode", "sweep", "--publish-mode", "ff_local",
            )
            self.assertEqual(rc, 1)
            self.assertIn("ff_local", err)

            rc, out, err = _run_gc_ops(
                "prepare-sweep", "--repo", str(repo), "--base-ref", "HEAD",
                "--mode", "sweep", "--publish-mode", "branch",
            )
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["base_branch"], "")

            rc, out, err = _run_gc_ops(
                "prepare-sweep", "--repo", str(repo), "--base-ref", "feat/target",
                "--mode", "sweep", "--publish-mode", "ff_local",
            )
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["base_branch"], "feat/target")

    def test_validate_commit_range_and_integrate_code_invariants(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, art = root / "repo", root / "art"
            repo.mkdir()
            art.mkdir()
            base_sha = _init_git_repo(repo, {"src/a.py": "x = 1\n", "src/b.py": "y = 2\n"})

            # 1. Empty commit rejected
            _git(repo, "checkout", "--detach", base_sha)
            _git(repo, "commit", "--allow-empty", "-m", "empty commit")
            empty_sha = _git(repo, "rev-parse", "HEAD")
            errs = gc_ops._validate_commit_range(repo, base_sha, empty_sha, owned=["src/a.py"], label="SIMP-01")
            self.assertTrue(any("no net file changes" in e for e in errs), errs)

            # 2. Self-cancelling commits rejected
            _git(repo, "checkout", "--detach", base_sha)
            (repo / "src/a.py").write_text("x = 99\n", encoding="utf-8")
            _git(repo, "add", "src/a.py")
            _git(repo, "commit", "-m", "edit a")
            (repo / "src/a.py").write_text("x = 1\n", encoding="utf-8")
            _git(repo, "add", "src/a.py")
            _git(repo, "commit", "-m", "revert a")
            cancel_sha = _git(repo, "rev-parse", "HEAD")
            errs = gc_ops._validate_commit_range(repo, base_sha, cancel_sha, owned=["src/a.py"], label="SIMP-01")
            self.assertTrue(any("no net file changes" in e for e in errs), errs)

            # 3. Merge commit in base..head rejected
            _git(repo, "checkout", "-b", "side", base_sha)
            (repo / "src/a.py").write_text("x = 2\n", encoding="utf-8")
            _git(repo, "add", "src/a.py")
            _git(repo, "commit", "-m", "side edit")
            _git(repo, "checkout", "--detach", base_sha)
            _git(repo, "merge", "--no-ff", "side", "-m", "merge side")
            merge_sha = _git(repo, "rev-parse", "HEAD")
            errs = gc_ops._validate_commit_range(repo, base_sha, merge_sha, owned=["src/a.py"], label="SIMP-01")
            self.assertTrue(any("merge commit" in e for e in errs), errs)

            # 4. Valid edit anchored on a DIFFERENT base commit (wrong base_sha != root_base)
            _git(repo, "checkout", "main")
            (repo / "src/b.py").write_text("y = 3\n", encoding="utf-8")
            _git(repo, "add", "src/b.py")
            _git(repo, "commit", "-m", "advance main")
            other_base = _git(repo, "rev-parse", "HEAD")
            _git(repo, "checkout", "--detach", other_base)
            (repo / "src/a.py").write_text("x = 4\n", encoding="utf-8")
            _git(repo, "add", "src/a.py")
            _git(repo, "commit", "-m", "edit on wrong base")
            wrong_base_head = _git(repo, "rev-parse", "HEAD")
            _git(repo, "checkout", "main")

            root_meta = {
                "gc.work_dir": str(repo),
                "gc.context.base_sha": base_sha,
                "gc.context.artifact_root": str(art),
                "gc.mint.item_count": "1",
                "gc.mint.convoy_id": "conv-1",
            }

            def run_integrate(bead_meta: dict[str, str]) -> tuple[int, str, str]:
                beads = [{"id": "b1", "status": "closed", "metadata": {"gc.outcome": "pass", "sweep_item": "SIMP-01", "owned_files": "src/a.py", **bead_meta}}]
                def fake_bd(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
                    return subprocess.CompletedProcess(args, 0, json.dumps(beads) if args and args[0] == "list" else "", "")
                with mock.patch.object(gc_ops, "_fetch_root_metadata", return_value=root_meta), mock.patch.object(gc_ops, "_gc_bd_run", side_effect=fake_bd):
                    return _run_gc_ops("integrate-code", "--root", "cs-inv")

            # Mismatched base_sha rejected for simplified item
            rc, _, err = run_integrate({"disposition": "simplified", "base_sha": other_base, "commit_sha": wrong_base_head})
            self.assertEqual(rc, 1)
            self.assertIn("root base_sha", err)

            # Mismatched base_sha rejected for unnecessary item
            rc, _, err = run_integrate({"disposition": "unnecessary", "base_sha": other_base, "commit_sha": other_base})
            self.assertEqual(rc, 1)
            self.assertIn("root base_sha", err)

            # Empty commit rejected in integrate-code
            rc, _, err = run_integrate({"disposition": "simplified", "base_sha": base_sha, "commit_sha": empty_sha})
            self.assertEqual(rc, 1)
            self.assertIn("no net file changes", err)

            # Merge commit rejected in integrate-code
            rc, _, err = run_integrate({"disposition": "simplified", "base_sha": base_sha, "commit_sha": merge_sha})
            self.assertEqual(rc, 1)
            self.assertIn("merge commit", err)

    def test_complete_anchor_simplify_sweep_dispositions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            base_sha = _init_git_repo(repo, {"src/a.py": "x = 1\n", "src/b.py": "y = 2\n"})

            def run_complete(disp: str, cand: str, owned: str = "src/a.py") -> tuple[int, str, str, list[tuple[str, ...]]]:
                anchor = {
                    "id": "anc-1",
                    "status": "open",
                    "labels": [],
                    "metadata": {
                        "disposition": disp,
                        "gc.work_dir": str(repo),
                        "base_sha": base_sha,
                        "owned_files": owned,
                    },
                }
                bd_calls: list[tuple[str, ...]] = []
                def fake_bd(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
                    bd_calls.append(args)
                    return subprocess.CompletedProcess(args, 0, "", "")
                with mock.patch.object(gc_ops, "_fetch_anchor", return_value=anchor), mock.patch.object(gc_ops, "_gc_bd_run", side_effect=fake_bd):
                    rc, out, err = _run_gc_ops(
                        "complete-anchor",
                        "--anchor-id", "anc-1",
                        "--root-id", "root-1",
                        "--step-id", "step-1",
                        "--mode", "simplify-sweep",
                        "--candidate-sha", cand,
                    )
                return rc, out, err, bd_calls

            # 1. unnecessary and deferred at base_sha succeed
            for disp in ("unnecessary", "deferred"):
                rc, _, err, calls = run_complete(disp, base_sha)
                self.assertEqual(rc, 0, err)
                self.assertTrue(any(c[0] == "close" for c in calls))

            # 2. simplified with valid owned edit succeeds
            (repo / "src/a.py").write_text("x = 2\n", encoding="utf-8")
            _git(repo, "add", "src/a.py")
            _git(repo, "commit", "-m", "simplify a")
            good_sha = _git(repo, "rev-parse", "HEAD")

            rc, _, err, calls = run_complete("simplified", good_sha)
            self.assertEqual(rc, 0, err)
            self.assertTrue(any(c[0] == "close" for c in calls))

            # 3. unnecessary with HEAD != base_sha fails
            rc, _, err, _ = run_complete("unnecessary", good_sha)
            self.assertEqual(rc, 1)
            self.assertIn("HEAD == base_sha", err)

            # 4. dirty worktree fails
            (repo / "src/a.py").write_text("x = 3\n", encoding="utf-8")
            rc, _, err, _ = run_complete("simplified", good_sha)
            self.assertEqual(rc, 1)
            self.assertIn("dirty", err)
            (repo / "src/a.py").write_text("x = 2\n", encoding="utf-8")

            # 5. unowned file touched fails
            _git(repo, "checkout", "--detach", base_sha)
            (repo / "src/b.py").write_text("y = 9\n", encoding="utf-8")
            _git(repo, "add", "src/b.py")
            _git(repo, "commit", "-m", "touch unowned")
            unowned_sha = _git(repo, "rev-parse", "HEAD")
            rc, _, err, _ = run_complete("simplified", unowned_sha, owned="src/a.py")
            self.assertEqual(rc, 1)
            self.assertIn("unowned", err)

            # 6. empty commit with simplified fails
            _git(repo, "checkout", "--detach", base_sha)
            _git(repo, "commit", "--allow-empty", "-m", "empty")
            empty_sha = _git(repo, "rev-parse", "HEAD")
            rc, _, err, _ = run_complete("simplified", empty_sha)
            self.assertEqual(rc, 1)
            self.assertIn("no net file changes", err)

    def test_publish_hygiene_universal_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            base_sha = _init_git_repo(repo, {
                ".gitignore": "deps/\n*.log\n",
                "src/a.py": "x = 1\n",
                "overlay/.gc-scripts/existing": "#!/bin/sh\necho ok\n",
            })
            art = repo / "plans" / "wf-1"

            def commit_file(rel: str, content: str) -> str:
                _git(repo, "checkout", "--detach", base_sha)
                p = repo / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
                _git(repo, "add", "-f", rel)
                _git(repo, "commit", "-m", f"touch {rel}")
                return _git(repo, "rev-parse", "HEAD")

            # 1. Editing an already-tracked .gc-scripts file is allowed (e.g. x-pack itself).
            tracked_gc = commit_file("overlay/.gc-scripts/existing", "#!/bin/sh\necho ok2\n")
            gc_ops._require_publish_hygiene(repo, repo, base_sha, tracked_gc, art)

            # 2. Newly added .gc-scripts file is rejected.
            new_gc = commit_file(".gc-scripts/injected", "#!/bin/sh\n")
            with self.assertRaisesRegex(gc_ops.PublishError, "newly added .gc-scripts"):
                gc_ops._require_publish_hygiene(repo, repo, base_sha, new_gc, art)

            # 3. .beads/ and .gc/ state directories are always rejected.
            beads_sha = commit_file(".beads/state.json", "{}\n")
            with self.assertRaisesRegex(gc_ops.PublishError, "Gas City state"):
                gc_ops._require_publish_hygiene(repo, repo, base_sha, beads_sha, art)

            # 4. Committing into workflow artifact_root is rejected.
            art_sha = commit_file("plans/wf-1/plan.md", "# plan\n")
            with self.assertRaisesRegex(gc_ops.PublishError, "workflow artifact_root"):
                gc_ops._require_publish_hygiene(repo, repo, base_sha, art_sha, art)

            # 5. Force-added .gitignore-matched file is rejected without hardcoded dep lists.
            ign_sha = commit_file("deps/pkg.js", "module.exports = 1;\n")
            with self.assertRaisesRegex(gc_ops.PublishError, r"\.gitignore"):
                gc_ops._require_publish_hygiene(repo, repo, base_sha, ign_sha, art)

    def test_mint_convoy_audit_guard_and_teardown_receipt_and_publish(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            base_sha = _init_git_repo(repo, {"src/a.py": "x = 1\n"})
            art = Path(tmp) / "artifacts"
            art.mkdir()

            # 1. mint-convoy rejects non-empty items when gc.var.mode == "audit".
            plan = art / "plan.md"
            plan.write_text(
                "---\nschema: simplify-sweep.plan.v1\nitems:\n"
                "  - id: SIMP-01\n    title: Clean a\n    files: [src/a.py]\n---\n\n"
                "### SIMP-01\nSimplify src/a.py.\n",
                encoding="utf-8",
            )
            audit_meta = {
                "gc.var.mode": "audit",
                "gc.var.max_items": "5",
                "gc.context.base_sha": base_sha,
            }
            with mock.patch.object(gc_ops, "_fetch_root_metadata", return_value=audit_meta):
                rc, _, err = _run_gc_ops(
                    "mint-convoy", "--root", "r-aud", "--plan", str(plan),
                    "--mode", "simplify-sweep", "--artifact-root", str(art), "--format", "json",
                )
            self.assertEqual(rc, 1)
            self.assertIn("audit", err)

            # 2. publish --kind simplify-sweep: no_changes=true, branch, and ff_local.
            rev_dir = art / "evidence" / "review" / "simplify-sweep"
            (rev_dir / "attempt-1").mkdir(parents=True, exist_ok=True)
            _git(repo, "checkout", "-b", "simplify-sweep/r-pub")
            (repo / "src/a.py").write_text("x = 2\n", encoding="utf-8")
            _git(repo, "add", "src/a.py")
            _git(repo, "commit", "-m", "simplify a")
            head_sha = _git(repo, "rev-parse", "HEAD")

            approval_path = rev_dir / "latest-approval.json"
            approval_path.write_text(json.dumps({
                "schema": "gc.evidence.approval.v1",
                "workflow_id": "r-pub",
                "kind": "simplify-sweep",
                "attempt": 1,
                "verdict": "approved",
                "approved_sha": base_sha,
            }), encoding="utf-8")

            pub_no_changes = gc_ops._Publication(
                root_id="r-pub", kind="simplify-sweep", mode="branch",
                meta={
                    "gc.work_dir": str(repo),
                    "gc.context.artifact_root": str(art),
                    "gc.context.base_sha": base_sha,
                    "gc.context.no_changes": "true",
                },
            )
            updates = gc_ops._publish_reviewed(pub_no_changes)
            self.assertIn("gc.publish.outcome=skipped", updates)
            self.assertIn(f"gc.context.head_sha={base_sha}", updates)

            # Normal branch + ff_local publish using an isolated sweep worktree.
            _git(repo, "checkout", "main")
            wt = Path(tmp) / "wt-pub"
            _git(repo, "worktree", "add", str(wt), "simplify-sweep/r-pub")
            approval_path.write_text(json.dumps({
                "schema": "gc.evidence.approval.v1",
                "workflow_id": "r-pub",
                "kind": "simplify-sweep",
                "attempt": 1,
                "verdict": "approved",
                "approved_sha": head_sha,
            }), encoding="utf-8")
            base_pub_meta = {
                "gc.work_dir": str(repo),
                "gc.context.artifact_root": str(art),
                "gc.context.base_sha": base_sha,
                "gc.context.base_branch": "main",
                "gc.context.branch": "simplify-sweep/r-pub",
                "gc.context.worktree": str(wt),
                "gc.context.head_sha": head_sha,
            }
            branch_updates = gc_ops._publish_reviewed(
                gc_ops._Publication(root_id="r-pub", kind="simplify-sweep", mode="branch", meta=base_pub_meta)
            )
            self.assertIn("gc.publish.outcome=retained", branch_updates)
            self.assertEqual(_git(repo, "rev-parse", "main"), base_sha)

            ff_updates = gc_ops._publish_reviewed(
                gc_ops._Publication(root_id="r-pub", kind="simplify-sweep", mode="ff_local", meta=base_pub_meta)
            )
            self.assertIn("gc.publish.outcome=landed", ff_updates)
            self.assertEqual(_git(repo, "rev-parse", "main"), head_sha)

            # 3. _teardown_receipt across normal ledger, no_changes approval, and count=0 short-circuit.
            t_args = argparse.Namespace(root_id="r-pub", artifact_root=str(art), tier="standard")
            # 3a. Normal ledger path
            (rev_dir / "attempt-1" / "ledger.json").write_text(json.dumps({
                "schema": "gc.review.ledger.v1",
                "workflow_id": "r-pub",
                "attempt": 1,
                "verdict": "approve",
                "blocking_open": 0,
                "findings": [],
            }), encoding="utf-8")
            rc = gc_ops._teardown_receipt(t_args, {**base_pub_meta, "gc.publish.outcome": "landed"}, repo)
            self.assertEqual(rc, 0)
            self.assertTrue((art / "receipt.json").is_file())

            # 3b. no_changes approval path (no ledger.json, only latest-approval.json)
            (rev_dir / "attempt-1" / "ledger.json").unlink()
            rc = gc_ops._teardown_receipt(
                t_args,
                {
                    "gc.context.base_sha": base_sha,
                    "gc.context.head_sha": base_sha,
                    "gc.context.no_changes": "true",
                    "gc.publish.outcome": "skipped",
                },
                repo,
            )
            self.assertEqual(rc, 0)

            # 3c. count=0 short-circuit path (neither ledger.json nor latest-approval.json)
            approval_path.unlink()
            rc = gc_ops._teardown_receipt(
                t_args,
                {
                    "gc.context.base_sha": base_sha,
                    "gc.context.head_sha": base_sha,
                    "gc.context.no_changes": "true",
                    "gc.publish.outcome": "skipped",
                },
                repo,
            )
            self.assertEqual(rc, 0)
            nc_rec = json.loads((art / "receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(nc_rec["verify_status"], "not-applicable")
            self.assertEqual(nc_rec["publish_outcome"], "skipped")

    def test_mint_convoy_metadata_omits_root_bead_id_and_sets_parent_workflow_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            art = Path(tmp) / "artifacts"
            art.mkdir()
            plan = art / "plan.md"
            plan.write_text(
                "---\nschema: simplify-sweep.plan.v1\nitems:\n"
                "  - id: SIMP-01\n    title: Clean a\n    files: [src/a.py]\n---\n\n"
                "### SIMP-01\nSimplify src/a.py.\n",
                encoding="utf-8",
            )
            calls: list[tuple[str, ...]] = []
            next_id = 0

            def fake_bd(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
                nonlocal next_id
                calls.append(args)
                stdout = ""
                if args and args[0] == "create":
                    next_id += 1
                    stdout = json.dumps({"id": f"bd-{next_id}"})
                return subprocess.CompletedProcess(args=["gc", "bd", *args], returncode=0, stdout=stdout, stderr="")

            root_meta = {
                "gc.var.mode": "apply",
                "gc.var.max_items": "5",
                "gc.context.artifact_root": str(art),
            }
            with (
                mock.patch.object(gc_ops, "_fetch_root_metadata", return_value=root_meta),
                mock.patch.object(gc_ops, "_gc_bd_run", side_effect=fake_bd),
            ):
                rc, out, err = _run_gc_ops(
                    "mint-convoy", "--root", "r-meta", "--plan", str(plan),
                    "--mode", "simplify-sweep", "--artifact-root", str(art), "--format", "json",
                )
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["convoy_id"], "bd-1")

            convoy_creates = [c for c in calls if c[:1] == ("create",) and "-t" in c and c[c.index("-t") + 1] == "convoy"]
            self.assertEqual(len(convoy_creates), 1)
            convoy_meta = json.loads(convoy_creates[0][convoy_creates[0].index("--metadata") + 1])
            self.assertNotIn("gc.root_bead_id", convoy_meta)
            self.assertEqual(convoy_meta.get("gc.parent_workflow_id"), "r-meta")

            task_creates = [c for c in calls if c[:1] == ("create",) and "-t" in c and c[c.index("-t") + 1] == "task"]
            self.assertEqual(len(task_creates), 1)
            task_meta = json.loads(task_creates[0][task_creates[0].index("--metadata") + 1])
            self.assertNotIn("gc.root_bead_id", task_meta)
            self.assertEqual(task_meta.get("gc.parent_workflow_id"), "r-meta")


class TestCollectFullRepoFilesAndRepoMap(unittest.TestCase):
    def test_git_repo_respects_gitignore_runtime_skips_and_ignore_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_git_repo(repo, {
                ".gitignore": "plans/\ndist/\nnode_modules/\n__pycache__/\n",
                ".gc-hygiene.toml": 'ignore_paths = ["generated/**"]\n',
                "README.md": "# Demo\n",
                "src/app.py": "print('ok')\n",
                "src/deleted.py": "print('bye')\n",
                "build/script.sh": "#!/bin/sh\necho ok\n",
                "docs/café notes.md": "# Notes\n",
                "generated/out.py": "x = 1\n",
                ".beads/state.json": "{}\n",
                ".gc-scripts/hook.sh": "#!/bin/sh\n",
                ".claude/settings.json": "{}\n",
                "sub/keep.py": "y = 1\n",
            })
            _git(repo, "config", "core.excludesfile", "/dev/null")

            # Gitignored artifacts and plans/ exist on disk but are excluded.
            for rel, text in (
                ("plans/wf-1/notes.md", "broken [link](missing.md) TODO\n"),
                ("dist/bundle.js", "console.log(1)\n"),
                ("node_modules/pkg/index.js", "module.exports = {}\n"),
                ("__pycache__/app.cpython-313.pyc", "bin"),
                ("src/new.py", "z = 2\n"),
                ("sub/ignored_in_root.js", "1\n"),
            ):
                p = repo / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text, encoding="utf-8")

            # Add sub/ignored_in_root.js to root .gitignore and delete tracked src/deleted.py.
            (repo / ".gitignore").write_text(
                "plans/\ndist/\nnode_modules/\n__pycache__/\nsub/ignored_in_root.js\n",
                encoding="utf-8",
            )
            (repo / "src/deleted.py").unlink()

            # Untracked nested git repo directory is skipped cleanly.
            nested = repo / "nested_repo"
            nested.mkdir()
            _init_git_repo(nested, {"inner.txt": "nested\n"})

            files = gc_ops._collect_full_repo_files(repo, ["generated/**"])
            self.assertEqual(
                files,
                [
                    ".gc-hygiene.toml",
                    ".gitignore",
                    "README.md",
                    "build/script.sh",
                    "docs/café notes.md",
                    "src/app.py",
                    "src/new.py",
                    "sub/keep.py",
                ],
            )

            # Subdirectory invocation returns subdir-relative paths and honors parent .gitignore.
            self.assertEqual(gc_ops._collect_full_repo_files(repo / "sub", []), ["keep.py"])

            # repo-map respects .gitignore, deleted files, runtime SKIP_DIRS, and .gc-hygiene.toml ignore_paths.
            rc, out, err = _run_gc_ops("repo-map", "--repo", str(repo))
            self.assertEqual(rc, 0, err)
            for present in ("README.md", "build/", "script.sh", "café notes.md", "app.py", "new.py"):
                self.assertIn(present, out)
            for absent in ("plans/", "dist/", "node_modules/", "__pycache__", "generated/", "deleted.py", ".beads", ".gc-scripts", ".claude", "nested_repo"):
                self.assertNotIn(absent, out)

            # Hygiene checks and doc-prescan keep working and skip gitignored plans/ and dist/.
            self.assertEqual(gc_ops.run_doc_bloat(repo, None, True, []), [])
            self.assertEqual(gc_ops.run_provenance(repo, None, True, []), [])
            self.assertEqual(gc_ops.run_comments(repo, None, True, []), [])
            self.assertEqual(gc_ops.run_stale_refs(repo, None, True, []), [])
            rc, prescan_out, err = _run_gc_ops("doc-prescan", "--repo", str(repo), "--format", "json")
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(prescan_out)["error_count"], 0)

    def test_plans_not_gitignored_still_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_git_repo(repo, {"README.md": "# Demo\n"})
            _git(repo, "config", "core.excludesfile", "/dev/null")
            (repo / "plans" / "wf-1").mkdir(parents=True)
            (repo / "plans" / "wf-1" / "note.md").write_text("draft\n", encoding="utf-8")

            findings = gc_ops.run_doc_bloat(repo, None, True, [])
            self.assertTrue(any(f["rule"] == "plans_not_gitignored" for f in findings), findings)

    def test_non_git_and_git_failure_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "plain"
            for rel, text in (
                ("README.md", "# Plain\n"),
                ("build/script.sh", "#!/bin/sh\n"),
                ("generated/out.py", "x = 1\n"),
                (".git/HEAD", "ref: refs/heads/main\n"),
                (".beads/state.json", "{}\n"),
                (".gc/runtime.json", "{}\n"),
                (".gc-scripts/hook.sh", "#!/bin/sh\n"),
                (".claude/settings.json", "{}\n"),
            ):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text, encoding="utf-8")

            self.assertEqual(
                gc_ops._collect_full_repo_files(root, ["generated/**"]),
                ["README.md", "build/script.sh"],
            )

            # If git ls-files fails inside a git repo, fall back cleanly to os.walk.
            fail_proc = subprocess.CompletedProcess(["git", "ls-files"], 128, "", "corrupt index")
            with mock.patch.object(gc_ops, "is_git_repo", return_value=True), mock.patch.object(
                gc_ops, "git_run", return_value=fail_proc
            ):
                self.assertEqual(
                    gc_ops._collect_full_repo_files(root, ["generated/**"]),
                    ["README.md", "build/script.sh"],
                )


class TestWorktreeRigConfigFallback(unittest.TestCase):
    def test_worktree_resolves_untracked_main_checkout_and_dot_gc_configs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            _init_git_repo(repo)
            wt = root / "wt"
            _git(repo, "worktree", "add", "-b", "wt-branch", str(wt), "HEAD")

            # No config anywhere -> empty defaults.
            self.assertEqual(gc_ops.load_verify_config(wt), {})
            self.assertEqual(gc_ops.load_hygiene_config(wt)["ignore_paths"], [])

            # Level 4: <main>/.gc/{verify,hygiene}.toml (zero footprint in repo root).
            (repo / ".gc").mkdir()
            (repo / ".gc" / "verify.toml").write_text('test = ["make test-gc"]\n', encoding="utf-8")
            (repo / ".gc" / "hygiene.toml").write_text('ignore_paths = ["from-gc/**"]\n', encoding="utf-8")
            self.assertEqual(gc_ops.load_verify_config(wt), {"test": ["make test-gc"]})
            self.assertEqual(gc_ops.load_hygiene_config(wt)["ignore_paths"], ["from-gc/**"])

            # Level 3: untracked <main>/.gc-{verify,hygiene}.toml beats <main>/.gc/.
            (repo / ".gc-verify.toml").write_text('test = ["make test-main"]\n', encoding="utf-8")
            (repo / ".gc-hygiene.toml").write_text('ignore_paths = ["from-main/**"]\n', encoding="utf-8")
            self.assertEqual(gc_ops.load_verify_config(wt), {"test": ["make test-main"]})
            self.assertEqual(gc_ops.load_hygiene_config(wt)["ignore_paths"], ["from-main/**"])

            # Level 2: worktree-local <wt>/.gc/{verify,hygiene}.toml beats main checkout.
            (wt / ".gc").mkdir()
            (wt / ".gc" / "verify.toml").write_text('test = ["make test-wt-gc"]\n', encoding="utf-8")
            (wt / ".gc" / "hygiene.toml").write_text('ignore_paths = ["from-wt-gc/**"]\n', encoding="utf-8")
            self.assertEqual(gc_ops.load_verify_config(wt), {"test": ["make test-wt-gc"]})
            self.assertEqual(gc_ops.load_hygiene_config(wt)["ignore_paths"], ["from-wt-gc/**"])

            # Level 1: worktree-local (e.g. committed) .gc-{verify,hygiene}.toml wins over all.
            (wt / ".gc-verify.toml").write_text('test = ["make test-wt"]\n', encoding="utf-8")
            (wt / ".gc-hygiene.toml").write_text('ignore_paths = ["from-wt/**"]\n', encoding="utf-8")
            self.assertEqual(gc_ops.load_verify_config(wt), {"test": ["make test-wt"]})
            self.assertEqual(gc_ops.load_hygiene_config(wt)["ignore_paths"], ["from-wt/**"])

    def test_non_git_dir_supports_dot_gc_config_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / "plain"
            (plain / ".gc").mkdir(parents=True)
            (plain / ".gc" / "verify.toml").write_text('lint = ["ruff check ."]\n', encoding="utf-8")
            (plain / ".gc" / "hygiene.toml").write_text('max_doc_line_growth = 123\n', encoding="utf-8")
            self.assertEqual(gc_ops.load_verify_config(plain), {"lint": ["ruff check ."]})
            self.assertEqual(gc_ops.load_hygiene_config(plain)["max_doc_line_growth"], 123)


class TestResearchOptionB(unittest.TestCase):
    @staticmethod
    def _write_dossier(art: Path, depth: str, slug: str, output_mode: str = "report") -> str:
        sections = [
            "## Executive Summary\nConcise framing of the researched topic and key findings.",
            "## Verified Findings & Evidence\nFinding backed by README.md:1 in the target repository.",
            "## Analysis & Synthesis\nDetailed explanation of how the component works end to end.",
            "## Caveats, Limitations & Related Context\nKnown constraints and operational realities observed directly.",
            "## Open Unknowns & Assumptions\nNo open unknowns remain after verification of the citations.",
            "## Sources & Citations\n- README.md:1 (verified in local repository checkout)",
        ]
        dossier = art / "dossier.md"
        dossier.write_text(
            "---\n"
            "schema: research.dossier.v1\n"
            'topic: "Example research topic"\n'
            f"depth: {depth}\n"
            f"output_mode: {output_mode}\n"
            f"slug: {slug}\n"
            "sources_count: 1\n"
            "---\n\n" + "\n\n".join(sections) + "\n",
            encoding="utf-8",
        )
        return gc_ops.sha256_file(dossier)

    @staticmethod
    def _write_review(path: Path, workflow_id: str, attempt: int, stage: str, digest: str) -> None:
        path.write_text(
            "---\n"
            "schema: research.review.v1\n"
            f"workflow_id: {workflow_id}\n"
            f"attempt: {attempt}\n"
            f"stage: {stage}\n"
            "status: approved\n"
            f'dossier_sha256: "{digest}"\n'
            "blocking_gaps: []\n"
            "unverified_claims: []\n"
            "---\n\nVerified all claims and citations against disk.\n",
            encoding="utf-8",
        )

    def test_reduce_research_and_teardown_receipt_canonical_keys(self) -> None:
        self.assertNotIn("research", gc_ops.PUBLISH_KINDS)

        for depth in ("light", "deep"):
            with self.subTest(depth=depth), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                repo = root / "repo"
                repo.mkdir()
                art = root / "artifacts"
                art.mkdir()
                base_sha = _init_git_repo(repo)
                wf_id = f"wf-res-{depth}"
                slug = f"demo-{depth}"
                digest = self._write_dossier(art, depth, slug)

                if depth == "light":
                    self._write_review(art / "review-light.md", wf_id, 1, "light-verify", digest)
                    owner = {"id": "step-lv", "status": "closed", "metadata": {"gc.outcome": "pass"}}
                    expected_reviews = ["light-verify"]
                else:
                    self._write_review(art / "review-fact-check.md", wf_id, 1, "fact-check", digest)
                    self._write_review(art / "review-adversarial.md", wf_id, 1, "adversarial-critique", digest)
                    (art / "gap-fill.md").write_text(
                        "---\n"
                        "schema: research.gap_fill.v1\n"
                        f"workflow_id: {wf_id}\n"
                        "attempt: 1\n"
                        "status: skipped\n"
                        "gaps_addressed: []\n"
                        "claims: []\n"
                        "remaining_unknowns: []\n"
                        "---\n\nSkipped gap-fill because both reviews approved.\n",
                        encoding="utf-8",
                    )
                    owner = {
                        "id": "step-rev",
                        "status": "closed",
                        "metadata": {"gc.outcome": "pass", "research_review.verdict": "approved"},
                    }
                    expected_reviews = ["fact-check", "adversarial-critique"]

                root_meta = {
                    "gc.context.artifact_root": str(art),
                    "gc.context.base_sha": base_sha,
                    "gc.context.head_sha": base_sha,
                    "gc.context.slug": slug,
                    "gc.publish.outcome": "skipped",
                    "gc.var.depth": depth,
                    "gc.var.output_mode": "report",
                    "gc.var.run_spike": "auto",
                }
                review = gc_ops._Review(wf_id, "research", 1, art, root_meta, owner)
                record, reasons = gc_ops._reduce_research(review)
                self.assertEqual(reasons, [])
                self.assertEqual(record["base_sha"], base_sha)
                self.assertEqual(record["candidate_sha"], base_sha)
                self.assertEqual(record["approved_blob_sha256"], digest)
                self.assertEqual(record["required_reviews"], expected_reviews)
                self.assertEqual(record["completed_reviews"], expected_reviews)

                # Simulate _evaluate_approval writing latest-approval.json and run _teardown_receipt.
                record["approved_sha"] = record["candidate_sha"]
                gc_ops._write_approval(art, {
                    **record,
                    "workflow_id": wf_id,
                    "kind": "research",
                    "attempt": 1,
                    "verdict": "approved",
                    "owner_step_id": owner["id"],
                })
                t_args = argparse.Namespace(root_id=wf_id, artifact_root=str(art), tier="standard")
                rc = gc_ops._teardown_receipt(t_args, root_meta, repo)
                self.assertEqual(rc, 0)
                rec = json.loads((art / "receipt.json").read_text(encoding="utf-8"))
                self.assertEqual(rec["warnings"], [])
                self.assertEqual(rec["verify_status"], "not-applicable")
                self.assertEqual(rec["publish_outcome"], "skipped")
                self.assertEqual(rec["base_sha"], base_sha)
                self.assertEqual(rec["head_sha"], base_sha)

    def test_evaluate_approval_rejects_invalid_var_depth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            art = Path(tmp)
            args = argparse.Namespace(
                kind="research", root_id="wf-bad", step_id="step-1", attempt=1, artifact_root=str(art)
            )
            with (
                mock.patch.object(
                    gc_ops,
                    "_fetch_bead_meta_with_retry",
                    side_effect=[
                        ({}, {"gc.root_bead_id": "wf-bad"}),
                        ({}, {"gc.var.depth": "ultra"}),
                    ],
                ),
                self.assertRaisesRegex(ValueError, r"gc\.var\.depth must be light\|deep"),
            ):
                gc_ops._evaluate_approval(args)

    def test_validate_scope_run_spike_rules(self) -> None:
        def write_scope(path: Path, depth: str, spike_needed: bool) -> None:
            spec = (
                "spike_spec:\n"
                '  hypothesis: "Caching cuts latency by half."\n'
                '  method: "Run benchmark before and after."\n'
                '  success_signal: "Median latency drops >= 50%."\n'
                if spike_needed
                else ""
            )
            path.write_text(
                "---\n"
                "schema: research.scope.v1\n"
                'topic: "Example research topic"\n'
                f"depth: {depth}\n"
                "output_mode: report\n"
                "slug: demo-scope\n"
                "questions:\n"
                '  - "How does the component behave under load?"\n'
                f"spike_needed: {'true' if spike_needed else 'false'}\n"
                f"{spec}"
                "---\n\n"
                "Sufficiently detailed scope body explaining the research framing and boundaries.\n",
                encoding="utf-8",
            )

        with tempfile.TemporaryDirectory() as tmp:
            scope = Path(tmp) / "scope.md"

            # Invalid run_spike is rejected regardless of depth.
            for depth in ("light", "deep"):
                with self.subTest(case="invalid", depth=depth):
                    write_scope(scope, depth, spike_needed=False)
                    errs = validate_research.validate_scope(scope, depth, "demo-scope", "bogus")
                    self.assertTrue(any("run_spike must be auto|always|never" in e for e in errs), errs)

            # depth=light rejects run_spike=always.
            write_scope(scope, "light", spike_needed=False)
            errs = validate_research.validate_scope(scope, "light", "demo-scope", "always")
            self.assertIn("run_spike=always is incompatible with depth=light", errs)

            # depth=light accepts run_spike=auto and run_spike=never when spike_needed=false.
            for mode in ("auto", "never"):
                with self.subTest(depth="light", run_spike=mode):
                    errs = validate_research.validate_scope(scope, "light", "demo-scope", mode)
                    self.assertEqual(errs, [])

            # depth=deep enforces run_spike=always requires spike_needed=true.
            write_scope(scope, "deep", spike_needed=False)
            errs = validate_research.validate_scope(scope, "deep", "demo-scope", "always")
            self.assertIn("spike_needed must be true when run_spike is 'always'", errs)
            write_scope(scope, "deep", spike_needed=True)
            errs = validate_research.validate_scope(scope, "deep", "demo-scope", "always")
            self.assertEqual(errs, [])

            # depth=deep enforces run_spike=never requires spike_needed=false.
            write_scope(scope, "deep", spike_needed=True)
            errs = validate_research.validate_scope(scope, "deep", "demo-scope", "never")
            self.assertIn("spike_needed must be false when run_spike is 'never'", errs)
            write_scope(scope, "deep", spike_needed=False)
            errs = validate_research.validate_scope(scope, "deep", "demo-scope", "never")
            self.assertEqual(errs, [])


class TestBugfixCanonicalFlow(unittest.TestCase):
    @staticmethod
    def _setup_bugfix_repo(root: Path, wf_id: str) -> tuple[Path, Path, Path, str, str]:
        launcher = root / "repo"
        launcher.mkdir()
        art = root / "artifacts"
        art.mkdir()
        base_sha = _init_git_repo(launcher, {"app.py": "def add(a, b):\n    return a - b\n"})
        common = Path(_git(launcher, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        wt = common / "gc-worktrees" / f"bugfix-{wf_id}"
        branch = f"bugfix/{wf_id}"
        _git(launcher, "worktree", "add", "-b", branch, str(wt), base_sha)
        (wt / "repro.py").write_text("from app import add\nassert add(1, 2) == 3\n", encoding="utf-8")
        (wt / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        _git(wt, "add", "-A")
        _git(wt, "commit", "-m", "fix add")
        head_sha = _git(wt, "rev-parse", "HEAD")
        return launcher, wt, art, base_sha, head_sha

    @staticmethod
    def _write_fix_green(art: Path, wf_id: str, base_sha: str, head_sha: str, wt: Path) -> None:
        ev = art / "evidence" / "checks" / "verify-fix-green-step-fix-attempt-1.json"
        ev.parent.mkdir(parents=True, exist_ok=True)
        ev.write_text(
            json.dumps({
                "schema": "gc.evidence.verify.v1",
                "workflow_id": wf_id,
                "step_id": "step-fix",
                "attempt": 1,
                "mode": "fix-green",
                "repo": str(wt),
                "base_sha": base_sha,
                "candidate_sha": head_sha,
                "status": "pass",
                "commands": [],
                "repro": {"file": "repro.py", "sha256": gc_ops.sha256_file(wt / "repro.py")},
                "recorded_at": "2026-12-28T10:00:00Z",
            }),
            encoding="utf-8",
        )

    def test_publish_bugfix_branch_ff_local_and_missing_approval(self) -> None:
        for mode, want_outcome in (("branch", "retained"), ("ff_local", "landed")):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                wf_id = f"wf-bf-{mode}"
                launcher, wt, art, base_sha, head_sha = self._setup_bugfix_repo(Path(tmp), wf_id)
                meta = {
                    "gc.work_dir": str(launcher),
                    "work_dir": str(launcher),
                    "gc.context.artifact_root": str(art),
                    "gc.context.worktree": str(wt),
                    "gc.context.branch": f"bugfix/{wf_id}",
                    "gc.context.base_sha": base_sha,
                    "gc.context.base_branch": "main",
                    "gc.context.head_sha": head_sha,
                    "gc.var.base_ref": "",
                    "gc.var.publish_mode": mode,
                }
                # Missing approval must be refused.
                recorded_meta: list[str] = []
                with (
                    mock.patch.object(gc_ops, "_fetch_bead_meta_with_retry", return_value=({}, meta)),
                    mock.patch.object(gc_ops, "_set_root_meta", side_effect=lambda _r, u: recorded_meta.extend(u)),
                ):
                    rc = gc_ops.cmd_publish(argparse.Namespace(kind="bugfix", root_id=wf_id))
                self.assertEqual(rc, gc_ops.EXIT_FAIL)
                self.assertIn("gc.publish.outcome=failed", recorded_meta)
                self.assertTrue(any(u.startswith("gc.publish.error=") and len(u) > len("gc.publish.error=") for u in recorded_meta))

                # With valid approval (and blank gc.var.base_ref using gc.context.base_branch), publish succeeds.
                gc_ops._write_approval(art, {
                    "workflow_id": wf_id,
                    "kind": "bugfix",
                    "attempt": 1,
                    "verdict": "approved",
                    "owner_step_id": "step-rev",
                    "base_sha": base_sha,
                    "candidate_sha": head_sha,
                    "approved_sha": head_sha,
                })
                recorded_meta.clear()
                with (
                    mock.patch.object(gc_ops, "_fetch_bead_meta_with_retry", return_value=({}, meta)),
                    mock.patch.object(gc_ops, "_set_root_meta", side_effect=lambda _r, u: recorded_meta.extend(u)),
                ):
                    rc = gc_ops.cmd_publish(argparse.Namespace(kind="bugfix", root_id=wf_id))
                self.assertEqual(rc, gc_ops.EXIT_OK)
                self.assertIn(f"gc.publish.outcome={want_outcome}", recorded_meta)
                self.assertIn(f"gc.context.head_sha={head_sha}", recorded_meta)
                self.assertIn("gc.publish.error=", recorded_meta)
                if mode == "ff_local":
                    self.assertEqual(_git(launcher, "rev-parse", "refs/heads/main"), head_sha)
                else:
                    self.assertEqual(_git(launcher, "rev-parse", "refs/heads/main"), base_sha)

    def test_teardown_receipt_bugfix_defaults_and_real_verify_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wf_id = "wf-bf-rcpt"
            launcher, wt, art, base_sha, head_sha = self._setup_bugfix_repo(Path(tmp), wf_id)
            self._write_fix_green(art, wf_id, base_sha, head_sha, wt)
            gc_ops._write_approval(art, {
                "workflow_id": wf_id,
                "kind": "bugfix",
                "attempt": 1,
                "verdict": "approved",
                "owner_step_id": "step-rev",
                "base_sha": base_sha,
                "candidate_sha": head_sha,
                "approved_sha": head_sha,
            })
            root_meta = {
                "gc.formula_name": "x.compound-bugfix",
                "gc.work_dir": str(launcher),
                "gc.context.artifact_root": str(art),
                "gc.context.worktree": str(wt),
                "gc.context.branch": f"bugfix/{wf_id}",
                "gc.context.base_sha": base_sha,
                "gc.context.base_branch": "main",
                "gc.context.head_sha": head_sha,
                "gc.publish.outcome": "landed",
            }
            t_args = argparse.Namespace(root_id=wf_id, artifact_root=str(art), tier="")
            rc = gc_ops._teardown_receipt(t_args, root_meta, launcher)
            self.assertEqual(rc, 0)
            rec = json.loads((art / "receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(rec["warnings"], [])
            self.assertEqual(rec["tier"], "tiny")
            self.assertEqual(rec["publish_mode"], "ff_local")
            self.assertEqual(rec["publish_outcome"], "landed")
            self.assertEqual(rec["verify_status"], "pass")
            self.assertEqual(rec["base_sha"], base_sha)
            self.assertEqual(rec["head_sha"], head_sha)

    def test_cleanup_worktrees_bugfix_preserves_launcher_dirty_and_unmerged(self) -> None:
        orig_cwd = Path.cwd()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                wf_id = "wf-bf-clean"
                launcher, wt, art, base_sha, head_sha = self._setup_bugfix_repo(Path(tmp), wf_id)
                root_meta = {
                    "gc.formula_name": "x.compound-bugfix",
                    "gc.work_dir": str(launcher),
                    "gc.context.artifact_root": str(art),
                    "gc.context.worktree": str(wt),
                    "gc.context.branch": f"bugfix/{wf_id}",
                    "gc.context.base_sha": base_sha,
                    "gc.context.base_branch": "main",
                    "gc.context.head_sha": head_sha,
                    "gc.var.publish_mode": "ff_local",
                }
                with (
                    mock.patch.object(gc_ops, "_list_beads", return_value=[]),
                    mock.patch.object(gc_ops, "_list_root_beads", return_value=[]),
                    mock.patch.object(gc_ops, "_live_session_dirs", return_value=[]),
                ):
                    # Unmerged worktree must be preserved.
                    rc = gc_ops._cleanup_worktrees(wf_id, root_meta, launcher)
                    self.assertEqual(rc, 0)
                    self.assertTrue(launcher.is_dir())
                    self.assertTrue(wt.is_dir())

                    # Landed but dirty worktree must be preserved.
                    _git(launcher, "merge", "--ff-only", head_sha)
                    (wt / "scratch.txt").write_text("dirty\n", encoding="utf-8")
                    rc = gc_ops._cleanup_worktrees(wf_id, root_meta, launcher)
                    self.assertEqual(rc, 0)
                    self.assertTrue(launcher.is_dir())
                    self.assertTrue(wt.is_dir())

                    # Clean landed worktree must be removed while launcher stays.
                    (wt / "scratch.txt").unlink()
                    rc = gc_ops._cleanup_worktrees(wf_id, root_meta, launcher)
                    self.assertEqual(rc, 0)
                    self.assertTrue(launcher.is_dir())
                    self.assertFalse(wt.exists())
        finally:
            import os
            os.chdir(orig_cwd)

    def test_run_gates_repro_red_and_fix_green_canonical_verify_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            art = root / "artifacts"
            art.mkdir()
            base_sha = _init_git_repo(repo, {
                "app.py": "def val():\n    return 0\n",
                "repro.py": "from app import val\nassert val() == 1\n",
            })
            repro_sha = gc_ops.sha256_file(repo / "repro.py")
            wf_id = "wf-bf-gates"
            root_meta = {
                "gc.verify.repro_cmd": f"{sys.executable} -B repro.py",
                "gc.verify.repro_file": "repro.py",
            }
            updates: list[tuple[str, ...]] = []

            def fake_bd(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
                updates.append(args)
                return subprocess.CompletedProcess(args=["gc", "bd", *args], returncode=0, stdout="", stderr="")

            # fix-green must fail when gc.verify.repro_sha256 has not been written by repro-red.
            green_args = argparse.Namespace(
                mode="fix-green",
                repo=str(repo),
                artifact_root=str(art),
                workflow_id=wf_id,
                step_id="step-fix",
                attempt=1,
                base_sha=base_sha,
                candidate_sha=base_sha,
                logical_step_key="fix",
                anchor_id="",
                components="",
            )
            with (
                mock.patch.object(gc_ops, "_fetch_bead_meta_with_retry", return_value=({}, root_meta)),
                self.assertRaisesRegex(ValueError, r"gc\.verify\.repro_sha256"),
            ):
                gc_ops._run_gates(green_args)

            # repro-red writes solely gc.verify.repro_sha256 (never repro_red_verified).
            red_args = argparse.Namespace(**{**vars(green_args), "mode": "repro-red", "step_id": "step-repro"})
            with (
                mock.patch.object(gc_ops, "_fetch_bead_meta_with_retry", return_value=({}, root_meta)),
                mock.patch.object(gc_ops, "_gc_bd_run", side_effect=fake_bd),
            ):
                rc = gc_ops._run_gates(red_args)
            self.assertEqual(rc, gc_ops.EXIT_OK)
            flat = [tok for tup in updates for tok in tup]
            self.assertEqual(flat, ["update", wf_id, "--set-metadata", f"gc.verify.repro_sha256={repro_sha}"])

            # Commit fix with repro.py untouched and verify fix-green passes.
            (repo / "app.py").write_text("def val():\n    return 1\n", encoding="utf-8")
            _git(repo, "add", "app.py")
            _git(repo, "commit", "-m", "fix val")
            head_sha = _git(repo, "rev-parse", "HEAD")
            root_meta_after_red = {**root_meta, "gc.verify.repro_sha256": repro_sha}
            green_args.candidate_sha = head_sha
            with mock.patch.object(gc_ops, "_fetch_bead_meta_with_retry", return_value=({}, root_meta_after_red)):
                rc = gc_ops._run_gates(green_args)
            self.assertEqual(rc, gc_ops.EXIT_OK)

    def test_resolve_context_prefers_root_worktree_over_step_work_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wf_id = "wf-bf-ctx"
            launcher, wt, art, base_sha, _head_sha = self._setup_bugfix_repo(Path(tmp), wf_id)
            root_meta = {
                "gc.work_dir": str(launcher),
                "gc.context.worktree": str(wt),
                "gc.context.base_sha": base_sha,
                "gc.context.artifact_root": str(art),
            }
            step_meta = {
                "gc.root_bead_id": wf_id,
                "gc.work_dir": str(launcher),
                "gc.verify.mode": "fix-green",
            }
            with mock.patch.object(
                gc_ops,
                "_fetch_bead_meta_with_retry",
                side_effect=[({}, step_meta), ({}, root_meta)],
            ):
                ctx = gc_ops.resolve_execution_context(bead_id="step-fix")
            self.assertEqual(ctx["repo_path"], str(wt))

            # Anchor work_dir still takes precedence over root gc.context.worktree on drained items.
            anchor_wt = Path(tmp) / "anchor-wt"
            anchor_meta = {"gc.work_dir": str(anchor_wt)}
            step_with_anchor = {**step_meta, "gc.source_anchor_id": "anc-1"}
            root_with_anchor = {**root_meta, "gc.source_anchor_id": "anc-1"}
            with mock.patch.object(
                gc_ops,
                "_fetch_bead_meta_with_retry",
                side_effect=[({}, step_with_anchor), ({}, root_with_anchor), ({}, anchor_meta)],
            ):
                ctx_anchor = gc_ops.resolve_execution_context(bead_id="step-item")
            self.assertEqual(ctx_anchor["repo_path"], str(anchor_wt))

    def test_resolve_context_requires_canonical_artifact_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wf_id = "wf-art-canon"
            launcher, wt, art, base_sha, _head_sha = self._setup_bugfix_repo(Path(tmp), wf_id)
            root_meta = {
                "gc.work_dir": str(launcher),
                "gc.context.worktree": str(wt),
                "gc.context.base_sha": base_sha,
                "gc.var.artifact_root": str(art),
            }
            step_meta = {"gc.root_bead_id": wf_id, "gc.work_dir": str(launcher)}
            with mock.patch.object(
                gc_ops,
                "_fetch_bead_meta_with_retry",
                side_effect=[({}, step_meta), ({}, root_meta)],
            ):
                ctx = gc_ops.resolve_execution_context(bead_id="step-post-prepare")
            self.assertEqual(ctx["artifact_root"], "")

            root_with_canonical = {**root_meta, "gc.context.artifact_root": str(art / "canon")}
            with mock.patch.object(
                gc_ops,
                "_fetch_bead_meta_with_retry",
                side_effect=[({}, step_meta), ({}, root_with_canonical)],
            ):
                ctx_canon = gc_ops.resolve_execution_context(bead_id="step-post-prepare")
            self.assertEqual(ctx_canon["artifact_root"], str(art / "canon"))

    def test_formula_defaults_and_cmd_publish_fails_closed_without_mode(self) -> None:
        expected = {
            "compound-build": ("ff_local", "standard"),
            "compound-bugfix": ("ff_local", "tiny"),
            "docs-sweep": ("ff_local", "standard"),
            "simplify-sweep": ("branch", "standard"),
        }
        self.assertEqual(gc_ops._FORMULA_DEFAULTS, expected)
        for name, (want_mode, want_tier) in expected.items():
            root = {
                "gc.formula_name": f"x.{name}",
                "gc.context.base_branch": "main",
                "gc.context.branch": f"{name}/wf-1",
            }
            self.assertEqual(gc_ops._formula_defaults(root), (want_mode, want_tier))
            refs = gc_ops._destination_refs(root)
            if want_mode == "branch":
                self.assertIn(f"refs/heads/{name}/wf-1", refs)
            else:
                self.assertNotIn(f"refs/heads/{name}/wf-1", refs)

        with tempfile.TemporaryDirectory() as tmp:
            wf_id = "wf-no-mode"
            launcher, wt, art, base_sha, head_sha = self._setup_bugfix_repo(Path(tmp), wf_id)
            meta = {
                "gc.formula_name": "x.compound-bugfix",
                "gc.work_dir": str(launcher),
                "gc.context.artifact_root": str(art),
                "gc.context.worktree": str(wt),
                "gc.context.branch": f"bugfix/{wf_id}",
                "gc.context.base_sha": base_sha,
                "gc.context.base_branch": "main",
                "gc.context.head_sha": head_sha,
            }
            recorded_meta: list[str] = []
            with (
                mock.patch.object(gc_ops, "_fetch_bead_meta_with_retry", return_value=({}, meta)),
                mock.patch.object(gc_ops, "_set_root_meta", side_effect=lambda _r, u: recorded_meta.extend(u)),
            ):
                rc = gc_ops.cmd_publish(argparse.Namespace(kind="bugfix", root_id=wf_id))
            self.assertNotEqual(rc, gc_ops.EXIT_OK)
            self.assertIn("gc.publish.outcome=failed", recorded_meta)
            self.assertTrue(any("gc.var.publish_mode" in u for u in recorded_meta))
