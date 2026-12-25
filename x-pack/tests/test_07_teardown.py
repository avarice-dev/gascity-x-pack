"""Teardown: transition.sh --action teardown against real git worktrees."""

from __future__ import annotations

import json
import os
import unittest

import helpers
from helpers import OVERLAY_SCRIPTS, MockGCEnv, TempGitRepo, bead

ROOT = "ab-1"


class TeardownCase(unittest.TestCase):
    def setUp(self):
        self.mock = MockGCEnv()
        self.addCleanup(self.mock.cleanup)
        self.repo = TempGitRepo(self.mock.root / "rig")
        self.base = self.repo.commit({"a.txt": "1\n"}, "base")
        self.wts = self.repo.path / ".git" / "gc-worktrees"

    def worktree(self, name, ref="HEAD", *, branch="", parent=None):
        path = (parent or self.wts) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        self.repo.git("worktree", "add", "-q", *(["-b", branch] if branch else ["--detach"]), str(path), ref)
        return path

    def beads(self, *extra, status="closed", **root):
        meta = {"gc.work_dir": str(self.repo.path), "gc.build.default_branch": "main", **root}
        self.mock.set_beads(
            bead("td", metadata={"gc.root_bead_id": ROOT, "gc.transition.action": "teardown"}),
            bead(ROOT, status=status, metadata=meta),
            *extra,
        )

    def teardown(self, code=0):
        proc = self.mock.run(
            [OVERLAY_SCRIPTS / "checks" / "transition.sh"], GC_BEAD_ID="td", GC_RIG_ROOT=str(self.repo.path))
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return proc.stderr

    def assertPreserved(self, log, path, reason):
        self.assertTrue(path.is_dir(), f"{path} was removed\n{log}")
        self.assertIn(f"preserving {path}: {reason}", log)

    def test_t1_open_root_defers_and_touches_nothing(self):
        wt = self.worktree(f"compound-build-{ROOT}")
        art = self.mock.root / "art"
        self.beads(status="open", **{"gc.build.artifact_root": str(art)})
        self.assertIn("not yet closed", self.teardown(75))
        self.assertTrue(wt.is_dir())
        self.assertFalse((art / "receipt.json").exists())

    def test_t5_only_exact_names_and_recorded_paths_are_owned(self):
        owned = [self.worktree(f"{kind}-{ROOT}") for kind in ("compound-build", "docs-sweep", "bugfix")]
        step = self.worktree("docs-sweep-edit-ab-7")
        member = self.worktree("compound-work-ab-8")
        legacy = self.worktree("ab-9", parent=self.repo.path / "worktrees")
        foreign = [
            self.worktree("compound-build-ab-12"),
            self.worktree("scratch-ab-1"),
            self.worktree("compound-build-ab-1", parent=self.mock.root / "elsewhere"),
        ]
        agent_home = self.worktree("agent-home", parent=self.mock.root)
        self.repo.write(".git/info/exclude", "worktrees/\n")
        self.beads(
            bead("ab-7", metadata={"gc.root_bead_id": ROOT, "gc.work_dir": str(agent_home)}),
            bead("ab-8", status="closed", parent="cv", metadata={}),
            bead("ab-9", status="closed", metadata={"gc.build.root_bead_id": ROOT, "work_dir": str(legacy)}),
            **{"gc.build.implementation_convoy_id": "cv"},
        )
        log = self.teardown()
        for path in [*owned, step, member, legacy]:
            self.assertFalse(path.exists(), f"{path}\n{log}")
        for path in [*foreign, agent_home]:
            self.assertPreserved(log, path, "not owned by this workflow")
        self.assertPreserved(log, self.repo.path, "launcher checkout")

    def test_t5_live_sessions_block_at_or_below_but_not_above(self):
        at, below, free = (self.worktree(f"{k}-{ROOT}") for k in ("compound-build", "docs-sweep", "bugfix"))
        (below / "sub").mkdir()
        link = self.mock.root / "link"
        link.symlink_to(below)
        self.mock.set_state(sessions=[
            {"state": "suspended", "work_dir": str(at)},
            {"state": "active", "work_dir": str(self.mock.root), "worker_dir": str(link / "sub")},
            {"state": "active", "work_dir": str(self.repo.path)},
            {"state": "", "closed": True, "work_dir": str(free)},
        ])
        self.beads()
        log = self.teardown()
        self.assertPreserved(log, at, "a session is working in it")
        self.assertPreserved(log, below, "a session is working in it")
        self.assertFalse(free.exists(), log)

    def test_t5_unknown_sessions_preserve_everything(self):
        wt = self.worktree(f"compound-build-{ROOT}")
        self.beads()
        self.mock.set_state(fail={"gc session list": 1})
        self.assertIn("session list failed", self.teardown(75))
        garbled = self.mock.root / "gc-garbled"
        garbled.write_text(
            f'#!/bin/sh\n[ "$1 $2" = "session list" ] && {{ echo "not json"; exit 0; }}\nexec {self.mock.bin}/gc "$@"\n')
        garbled.chmod(0o755)
        self.mock.env["GC_BIN"] = str(garbled)
        self.assertIn("cannot read gc session list", self.teardown(75))
        self.assertTrue(wt.is_dir())

    def test_t5_dirty_unmerged_and_locked_are_preserved(self):
        dirty = self.worktree(f"compound-build-{ROOT}")
        (dirty / "new.txt").write_text("untracked\n")
        unmerged = self.worktree(f"docs-sweep-{ROOT}")
        head = self.repo.commit({"b.txt": "x\n"}, "only here", cwd=unmerged)
        locked = self.worktree(f"bugfix-{ROOT}")
        self.repo.git("worktree", "lock", str(locked))
        # A branch other than the destination does not retain anything in ff_local mode.
        self.repo.git("branch", "keep", head)
        self.beads()
        log = self.teardown()
        self.assertPreserved(log, dirty, "dirty")
        self.assertPreserved(log, unmerged, "unmerged")
        self.assertPreserved(log, locked, "locked")

    def test_t5_branch_mode_needs_the_retained_branch(self):
        wt = self.worktree(f"compound-build-{ROOT}", branch="compound-build/ab-1")
        head = self.repo.commit({"b.txt": "x\n"}, "work", cwd=wt)
        other = self.worktree(f"bugfix-{ROOT}")
        self.repo.commit({"c.txt": "x\n"}, "elsewhere", cwd=other)
        self.beads(**{"gc.var.publish_mode": "branch", "gc.build.integration_branch": "compound-build/ab-1"})
        log = self.teardown()
        self.assertFalse(wt.exists(), log)
        self.assertPreserved(log, other, "unmerged")
        self.assertEqual(self.repo.git("rev-parse", "compound-build/ab-1"), head)

    def test_cherry_picked_item_worktrees_are_removed(self):
        landed = self.worktree("docs-sweep-edit-ab-2", self.base)
        first = self.repo.commit({"one.md": "1\n"}, "one", cwd=landed)
        partial = self.worktree("docs-sweep-edit-ab-3", self.base)
        second = self.repo.commit({"two.md": "2\n"}, "two", cwd=partial)
        self.repo.commit({"three.md": "3\n"}, "three", cwd=partial)
        self.repo.commit({"a.txt": "moved on\n"}, "main moves")
        self.repo.git("cherry-pick", first, second)
        self.beads(
            bead("ab-2", parent="cv", status="closed", metadata={"work_dir": str(landed), "commit_sha": first}),
            bead("ab-3", parent="cv", status="closed", metadata={"work_dir": str(partial), "commit_sha": second}),
            **{"gc.docs_sweep.edit_convoy_id": "cv", "gc.build.default_branch": "",
               "gc.docs_sweep.base_branch": "main"},
        )
        log = self.teardown()
        self.assertFalse(landed.exists(), log)
        self.assertPreserved(log, partial, "unmerged")

    def test_missing_destination_preserves(self):
        wt = self.worktree(f"compound-build-{ROOT}")
        self.beads(**{"gc.build.default_branch": ""})
        self.assertPreserved(self.teardown(), wt, "unmerged")

    def test_t4_removal_failure_is_reported_and_retryable(self):
        stuck = self.worktree(f"docs-sweep-{ROOT}", parent=self.mock.root / "ro")
        last = self.worktree(f"compound-build-{ROOT}")
        self.beads(**{"gc.work_dir": str(last), "gc.docs_sweep.worktree": str(stuck)})
        os.chmod(stuck.parent, 0o555)
        self.addCleanup(os.chmod, stuck.parent, 0o755)
        log = self.teardown(75)
        self.assertIn("worktree remove", log)
        # The retry runs with the root's work_dir as cwd, so it must survive a failure.
        self.assertPreserved(log, last, "kept for the retry")

    def test_t4_bead_listing_failure_is_not_swallowed(self):
        wt = self.worktree(f"compound-build-{ROOT}")
        self.beads()
        self.mock.set_state(fail={"bd list": 1})
        self.teardown(75)
        self.assertTrue(wt.is_dir())

    def test_the_root_work_dir_is_removed_and_the_rerun_is_clean(self):
        wt = self.worktree(f"compound-build-{ROOT}")
        art = self.mock.root / "art"
        self.beads(**{
            "gc.work_dir": str(wt), "gc.build.shared_worktree": str(wt), "gc.build.artifact_root": str(art),
        })
        self.teardown()
        self.assertFalse(wt.exists())
        self.teardown()
        self.assertTrue((art / "receipt.json").is_file())

    def receipt(self, **root):
        art = self.mock.root / "art"
        self.beads(**{"gc.build.artifact_root": str(art), "gc.build.base_sha": self.base, **root})
        self.teardown()
        return json.loads((art / "receipt.json").read_text())

    def test_t3_missing_head_sha_is_not_taken_from_the_checkout(self):
        self.repo.commit({"b.txt": "x\n"}, "unrelated")
        record = self.receipt()
        self.assertEqual(record["head_sha"], "")
        self.assertEqual(record["commits"], [])
        self.assertIn("missing head_sha", record["warnings"])

    def test_q20_failed_build_records_failed(self):
        self.assertEqual(self.receipt(**{"gc.outcome": "fail"})["publish_outcome"], "failed")
        self.assertEqual(self.receipt(**{"gc.build.publish_status": "failed"})["publish_outcome"], "failed")
        self.assertEqual(self.receipt(**{"gc.build.publish_status": "published"})["publish_outcome"], "landed")

    def test_successful_research_records_its_outcome(self):
        done = {"gc.research.committed": "true", "gc.research.pushed": "false", "gc.research.publish_error": ""}
        self.assertEqual(self.receipt(**done, **{"gc.research.ff_local": "true"})["publish_outcome"], "landed")
        self.assertEqual(self.receipt(**done, **{"gc.research.ff_local": "false"})["publish_outcome"], "skipped")


class TeardownFormulas(unittest.TestCase):
    def test_t2_check_is_attached_and_finalize_does_not_wait_for_it(self):
        seen = set()
        for name, _, graph in helpers.compiled_matrix():
            steps = {s["id"]: s for s in graph["steps"]}
            control = steps.get(f"{name}.teardown")
            if control is None:
                continue
            seen.add(name)
            meta = control["metadata"]
            self.assertEqual(
                (meta["gc.kind"], meta["gc.max_attempts"], meta["gc.check_path"]),
                ("ralph", "4", ".gc-scripts/checks/transition.sh"))
            needs = {}
            for dep in graph["deps"]:
                if dep["type"] == "blocks":
                    needs.setdefault(dep["step_id"], []).append(dep["depends_on_id"])
            reached, queue = set(), [f"{name}.workflow-finalize"]
            while queue:
                for dep in needs.get(queue.pop(), []):
                    if dep not in reached:
                        reached.add(dep)
                        queue.append(dep)
            self.assertIn(f"{name}.body", reached)
            self.assertEqual({s for s in reached if ".teardown" in s}, set())
        self.assertEqual(seen, {"compound-build", "docs-sweep", "research"})


if __name__ == "__main__":
    unittest.main()
