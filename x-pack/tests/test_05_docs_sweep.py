"""docs-sweep regressions: path rule, strict minting, scan block, zero-edit skip and integration."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from helpers import OVERLAY_SCRIPTS, bead, shared_city
from test_03_runtime_scripts import MockCase, front_matter

GC_OPS = OVERLAY_SCRIPTS / "gc_ops.py"


class DocsCase(MockCase):
    def ops(self, *args: str, **env):
        return self.mock.run(["python3", GC_OPS, *args], **env)

    def plan(self, path: Path, files: list[list[str]], **extra) -> Path:
        units = [{"id": f"EDIT-{n:02d}", "title": "Tighten", "files": f} for n, f in enumerate(files, 1)]
        data = {"schema": "docs-sweep.plan.v1", "mode": "full", "edit_units": units, **extra}
        return self.write(path, front_matter(data, "".join(f"### {u['id']}: Tighten\nDo it.\n" for u in units)))


class PathRule(DocsCase):
    def check_plan(self, rel: str, **root):
        repo = self.repo()
        plan = self.plan(repo.path / "plans" / "sweep-plan.md", [[rel]])
        self.mock.set_beads(
            bead("dr-check", metadata={"gc.root_bead_id": "dr-root", "gc.docs_sweep.schema": "docs-sweep.plan.v1"}),
            bead("dr-root", metadata={"gc.docs_sweep.plan_path": str(plan), **root}),
        )
        return self.check("docs-sweep-check.sh", GC_RIG_ROOT=str(repo.path))

    def test_plan_rejects_what_a_sweep_may_not_change(self):
        for rel, message in (
            ("src/app.py", "only Markdown"),
            (".beads/notes.md", "excluded"),
            (".gc/a.md", "excluded"),
            ("plans/p.md", "excluded"),
            ("worktrees/x/a.md", "excluded"),
            ("web/node_modules/pkg/README.md", "excluded"),
            ("vendor/lib/README.md", "excluded"),
            (".venv/a.md", "excluded"),
            ("REQUIREMENTS.md", "protected"),
            ("docs/REQUIREMENTS.md", "protected"),
            ("docs/archive/old.md", "immutable"),
        ):
            with self.subTest(rel):
                self.assertExit(self.check_plan(rel), 1, message)

    def test_scope_archive_carve_out_and_new_files(self):
        scoped = {"gc.docs_sweep.scope": "docs/ guides/*.md"}
        for rel, code in (
            ("docs/new/page.md", 0),
            ("guides/intro.md", 0),
            ("guides/deep/intro.md", 1),
            ("README.md", 1),
            ("docs-old/a.md", 1),
        ):
            with self.subTest(rel):
                self.assertExit(self.check_plan(rel, **scoped), code)
        self.assertExit(self.check_plan("docs/archive/README.md"), 0)
        self.assertExit(self.check_plan("docs/archive/old.md", **{"gc.docs_sweep.include_archive": "true"}), 0)

    def test_each_commit_obeys_the_rule_even_for_owned_files(self):
        repo = self.repo()
        base = repo.head()
        head = repo.commit({"tool.py": "x = 1\n"}, "owned but not a doc")
        run = self.mock.run([
            "python3", OVERLAY_SCRIPTS / "checks" / "validate_docs_sweep.py", "--schema", "docs-sweep.range",
            "--work-dir", repo.path, "--base-sha", base, "--commit-sha", head, "--owned-files", "tool.py",
        ])
        self.assertExit(run, 1, "only Markdown")

    def test_edit_check_takes_scope_from_the_sweep_root(self):
        repo = self.repo()
        base = repo.head()
        head = repo.commit({"README.md": "# better\n"}, "edit")
        summary = self.write(self.mock.root / "summary.md", front_matter({
            "schema": "docs-sweep.edit.v1", "commit_sha": head, "owned_files": ["README.md"],
            "checks": {"loss_check": "pass", "fact_check": "pass", "links_and_fences": "pass"},
        }, "Summary.\n"))
        for scope, code in (("all", 0), ("docs", 1)):
            with self.subTest(scope):
                self.mock.set_beads(
                    bead("dr-check", metadata={"gc.root_bead_id": "dr-edit", "gc.docs_sweep.schema": "docs-sweep.edit.v1"}),
                    bead("dr-edit", metadata={"gc.input_convoy_id": "dr-anchor"}),
                    bead("dr-sweep", metadata={"gc.docs_sweep.scope": scope}),
                    bead("dr-anchor", metadata={
                        "work_dir": str(repo.path), "owned_files": "README.md", "commit_sha": head,
                        "summary_path": str(summary), "base_sha": base, "gc.docs_sweep.root_bead_id": "dr-sweep",
                    }),
                )
                self.assertExit(self.check("docs-sweep-check.sh", GC_RIG_ROOT=str(repo.path)), code)


class Mint(DocsCase):
    def mint(self, text: str, mode: str, **root):
        repo = self.repo()
        plan = self.write(repo.path / "plan.md", text)
        self.mock.set_beads(bead("dr-root", metadata={"gc.work_dir": str(repo.path), **root}))
        return self.ops("mint-convoy", "--root", "dr-root", "--plan", str(plan), "--mode", mode, "--dry-run")

    def docs_plan(self, extra: str = "", second: str = "") -> str:
        return (
            f"---\nschema: docs-sweep.plan.v1\nmode: full\n{extra}edit_units:\n"
            f"  - id: EDIT-01\n    title: One\n    files: [README.md]\n{second}---\n### EDIT-01\nA.\n\n### EDIT-02\nB.\n"
        )

    def test_only_the_two_modes_exist(self):
        for mode in ("auto", "generic", "custom"):
            with self.subTest(mode):
                self.assertExit(self.mint(self.docs_plan(), mode), 2, "invalid choice")

    def test_each_mode_reads_only_its_own_list(self):
        self.assertExit(self.mint(self.docs_plan(), "docs-sweep"), 0)
        self.assertExit(self.mint(self.docs_plan("items: []\n"), "docs-sweep"), 1, "under edit_units only")
        self.assertExit(self.mint("---\nitems: []\n---\n", "docs-sweep"), 1, "schema must be")
        self.assertExit(self.mint("---\nwork_items: []\nedit_units: []\n---\n", "build",
                                  **{"gc.build.artifact_root": "/nonexistent"}), 1)

    def test_docs_dependencies_are_checked(self):
        second = "  - id: EDIT-02\n    title: Two\n    files: [b.md]\n    depends_on: [{}]\n"
        first_dep = "    depends_on: [EDIT-02]\n"
        self.assertExit(self.mint(self.docs_plan(second=second.format("EDIT-01")), "docs-sweep"), 0)
        self.assertExit(self.mint(self.docs_plan(second=second.format("EDIT-09")), "docs-sweep"), 1, "unknown work item")
        cycle = self.docs_plan(second=second.format("EDIT-01")).replace("[README.md]\n", "[README.md]\n" + first_dep)
        self.assertExit(self.mint(cycle, "docs-sweep"), 1, "dependency cycle")
        alias = self.docs_plan(second=second.format("EDIT-01").replace("depends_on", "deps"))
        self.assertExit(self.mint(alias, "docs-sweep"), 1, "unsupported keys")

    def test_mint_applies_the_sweep_scope(self):
        self.assertExit(self.mint(self.docs_plan(), "docs-sweep", **{"gc.docs_sweep.scope": "docs"}), 1, "outside")


class EmptyPlan(DocsCase):
    def arrange(self, docs: dict[str, str], *, scope: str = "all", scans: bool = True):
        repo = self.repo()
        repo.commit(docs, "docs")
        art = repo.path / "plans" / "sweep"
        plan = self.plan(art / "sweep-plan.md", [])
        if scans:
            for args in (
                ("doc-prescan", "--output", str(art / "pre-scan.json")),
                ("stale-refs", "--full", "--output", str(art / "stale-refs.json"), "--no-fail-on-findings"),
            ):
                self.assertExit(self.ops(*args, "--repo", str(repo.path)), 0)
        self.mock.set_beads(
            bead("dr-check", metadata={"gc.root_bead_id": "dr-root", "gc.docs_sweep.schema": "docs-sweep.plan.v1"}),
            bead("dr-root", metadata={
                "gc.docs_sweep.plan_path": str(plan), "gc.docs_sweep.artifact_root": str(art),
                "gc.docs_sweep.scope": scope,
            }),
        )
        return self.check("docs-sweep-check.sh", GC_RIG_ROOT=str(repo.path))

    def test_clean_docs_allow_an_empty_plan(self):
        self.assertExit(self.arrange({"docs/a.md": "fine\n"}), 0)

    def test_a_broken_link_blocks_an_empty_plan(self):
        self.assertExit(self.arrange({"docs/a.md": "[gone](nope.md)\n"}), 1, "edit_units: []", "docs/a.md")

    def test_findings_a_sweep_cannot_fix_do_not_block(self):
        broken = "[gone](nope.md)\n"
        docs = {"docs/a.md": "fine\n", "plans/p.md": broken, "docs/REQUIREMENTS.md": broken, "other/b.md": broken}
        self.assertExit(self.arrange(docs, scope="docs"), 0)

    def test_missing_scan_results_block_an_empty_plan(self):
        self.assertExit(self.arrange({"docs/a.md": "fine\n"}, scans=False), 1, "cannot read scan result")

    def test_stale_refs_reports_findings_without_failing_only_when_asked(self):
        repo = self.repo()
        repo.commit({"docs/a.md": "[gone](nope.md)\n"}, "docs")
        out = self.mock.root / "stale.json"
        base = ("stale-refs", "--repo", str(repo.path), "--full", "--output", str(out))
        self.assertExit(self.ops(*base), 1)
        self.assertExit(self.ops(*base, "--no-fail-on-findings"), 0)
        self.assertEqual(json.loads(out.read_text())["blocking_count"], 1)
        missing = str(repo.path / "nope")
        self.assertExit(self.ops("stale-refs", "--repo", missing, "--no-fail-on-findings"), 75, "repo not found")


class ZeroEditSkip(DocsCase):
    BODY_STEPS = ("apply-edits", "integrate-edits", "review-loop", "finalize")

    def test_only_the_compiled_body_steps_are_skipped(self):
        graph = shared_city().formula_show("docs-sweep")
        refs = {}
        for step in graph["steps"]:
            meta = step.get("metadata") or {}
            # The engine stamps the formula-prefixed step id wherever the recipe set no ref.
            ref = meta.get("gc.step_ref") or step["id"]
            if step["id"] != "docs-sweep":
                refs[ref] = meta.get("gc.kind", "")
        later = {
            "docs-sweep.review-loop.iteration.2.fact-check": "ralph",
            "docs-sweep.review-loop.iteration.2.fix-findings.iteration.1": "",
            "docs-sweep.audit-and-plan.iteration.2": "",
        }
        repo = self.repo()
        plan = self.plan(repo.path / "plans" / "p.md", [])
        beads = [
            bead(f"dr-{n}", status="open", metadata={"gc.root_bead_id": "dr-root", "gc.step_ref": ref, "gc.kind": kind})
            for n, (ref, kind) in enumerate({**refs, **later}.items())
        ]
        self.mock.set_beads(
            bead("dr-mint", metadata={
                "gc.root_bead_id": "dr-root", "gc.transition.action": "mint-convoy", "gc.transition.mode": "docs-sweep",
            }),
            bead("dr-root", metadata={"gc.work_dir": str(repo.path), "gc.docs_sweep.plan_path": str(plan)}),
            bead("dr-unrelated", status="open", metadata={"gc.root_bead_id": "dr-root"}),
            *beads,
        )
        self.assertExit(self.check("transition.sh", "dr-mint", GC_RIG_ROOT=str(repo.path)), 0, "short-circuited")
        closed = {
            b["metadata"]["gc.step_ref"].removeprefix("docs-sweep.")
            for b in beads if self.mock.bead(b["id"])["status"] == "closed"
        }
        reviews = ("fact-check", "loss-and-style-check", "synthesize-review", "fix-findings")
        expected = set(self.BODY_STEPS)
        for name in reviews:
            expected |= {f"review-loop.iteration.1.{name}", f"review-loop.iteration.1.{name}.iteration.1"}
        expected |= {"review-loop.iteration.2.fact-check", "review-loop.iteration.2.fix-findings.iteration.1"}
        self.assertEqual(closed, expected)
        self.assertEqual(self.mock.bead("dr-unrelated")["status"], "open")


class Integrate(DocsCase):
    ROOT = "dr-sweep"

    def setUp(self):
        super().setUp()
        self.git = self.repo()
        self.git.commit({"docs/a.md": "a\n", "docs/b.md": "b\n"}, "docs")
        self.base = self.git.head()
        self.art = Path(tempfile.mkdtemp(prefix="art-", dir=self.mock.root))
        self.common = self.git.path / ".git"
        self.sweep = self.common / "gc-worktrees" / f"docs-sweep-{self.ROOT}"
        self.units: list[dict] = []
        self.items: list[Path] = []

    def unit(self, files: dict[str, str], *, owned: str = "", status: str = "closed", outcome: str = "pass"):
        number = len(self.units) + 1
        anchor = f"dr-item{number}"
        worktree = self.common / "gc-worktrees" / f"docs-sweep-edit-{anchor}"
        self.git.add_worktree(worktree, self.base)
        self.items.append(worktree)
        sha = self.git.commit(files, f"docs: unit {number}", cwd=worktree)
        self.units.append(bead(anchor, status=status, parent="dr-cv", metadata={
            "edit_unit": f"EDIT-{number:02d}", "base_sha": self.base, "commit_sha": sha,
            "owned_files": owned or ",".join(files), "gc.outcome": outcome,
        }))

    def integrate(self):
        if not any(b["id"] == self.ROOT for b in self.mock._read("beads.json")):
            self.mock.set_beads(*self.units, bead(self.ROOT, metadata={
                "gc.work_dir": str(self.git.path), "gc.docs_sweep.base_sha": self.base,
                "gc.docs_sweep.artifact_root": str(self.art), "gc.docs_sweep.edit_convoy_id": "dr-cv",
                "gc.docs_sweep.edit_count": str(len(self.units)),
            }))
        return self.ops("integrate-docs", "--root", self.ROOT, GIT_COMMITTER_NAME="t",
                        GIT_COMMITTER_EMAIL="t@example.invalid")

    def sweep_git(self, *args: str) -> str:
        return self.git.git(*args, cwd=self.sweep)

    def test_integrates_once_and_keeps_item_worktrees(self):
        self.unit({"docs/a.md": "better a\n"})
        self.unit({"docs/b.md": "better b\n", "docs/new.md": "new\n"})
        self.assertExit(self.integrate(), 0)
        head = self.sweep_git("rev-parse", "HEAD")
        self.assertEqual(self.sweep_git("rev-list", "--count", f"{self.base}..HEAD"), "2")
        meta = self.mock.bead(self.ROOT)["metadata"]
        self.assertEqual(
            (meta["gc.docs_sweep.branch"], meta["gc.docs_sweep.worktree"], meta["gc.docs_sweep.final_sha"]),
            (f"docs-sweep/{self.ROOT}", str(self.sweep), head),
        )
        self.assertIn("better b", (self.art / "combined.diff").read_text())
        self.assertExit(self.integrate(), 0)
        self.assertEqual(self.sweep_git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git.head(), self.base, "the launcher checkout must not move")
        self.assertTrue(all(path.is_dir() for path in self.items))

    def test_rerun_resumes_after_a_partial_run(self):
        self.unit({"docs/a.md": "better a\n"})
        self.unit({"docs/b.md": "better b\n"})
        self.git.git("worktree", "add", "-q", "-b", f"docs-sweep/{self.ROOT}", str(self.sweep), self.base)
        self.sweep_git("cherry-pick", "-x", self.units[0]["metadata"]["commit_sha"])
        self.assertExit(self.integrate(), 0)
        self.assertEqual(self.sweep_git("rev-list", "--count", f"{self.base}..HEAD"), "2")

    def test_a_changed_item_commit_after_integration_fails(self):
        self.unit({"docs/a.md": "better a\n"})
        self.assertExit(self.integrate(), 0)
        anchor = self.units[0]
        self.git.git("reset", "-q", "--hard", self.base, cwd=self.items[0])
        sha = self.git.commit({"docs/a.md": "different\n"}, "rewritten", cwd=self.items[0])
        beads = self.mock._read("beads.json")
        next(b for b in beads if b["id"] == anchor["id"])["metadata"]["commit_sha"] = sha
        self.mock.set_beads(*beads)
        self.assertExit(self.integrate(), 1, "no edit bead records")
        self.assertEqual((self.sweep / "docs" / "a.md").read_text(), "better a\n")

    def test_unfinished_or_unowned_units_leave_the_repo_untouched(self):
        for label, kwargs, message in (
            ("open", {"status": "open"}, "expected closed with pass"),
            ("failed", {"outcome": "fail"}, "expected closed with pass"),
            ("unowned", {"owned": "docs/b.md"}, "unowned files"),
        ):
            with self.subTest(label):
                self.units = []
                self.mock.set_beads()
                self.ROOT = f"dr-{label}"
                anchor_offset = len(self.items)
                worktree = self.common / "gc-worktrees" / f"docs-sweep-edit-{label}"
                self.git.add_worktree(worktree, self.base)
                sha = self.git.commit({"docs/a.md": f"{label}\n"}, label, cwd=worktree)
                self.units = [bead(f"dr-u{anchor_offset}", parent="dr-cv", **{
                    "status": kwargs.get("status", "closed"),
                    "metadata": {
                        "edit_unit": "EDIT-01", "base_sha": self.base, "commit_sha": sha,
                        "owned_files": kwargs.get("owned", "docs/a.md"), "gc.outcome": kwargs.get("outcome", "pass"),
                    },
                })]
                self.assertExit(self.integrate(), 1, message)
                self.assertEqual(self.git.git("branch", "--list", f"docs-sweep/dr-{label}"), "")

    def test_a_conflict_aborts_and_leaves_the_branch_usable(self):
        self.unit({"docs/a.md": "first\n"})
        self.unit({"docs/a.md": "second\n"})
        self.assertExit(self.integrate(), 1, "cherry-pick of")
        self.assertEqual(self.sweep_git("status", "--porcelain"), "")
        self.assertEqual((self.sweep / "docs" / "a.md").read_text(), "first\n")
        self.assertExit(self.integrate(), 1, "cherry-pick of")
        self.assertEqual(self.sweep_git("rev-list", "--count", f"{self.base}..HEAD"), "1")


if __name__ == "__main__":
    unittest.main()
