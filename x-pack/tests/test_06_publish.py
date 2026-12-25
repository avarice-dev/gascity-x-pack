"""`gc_ops.py publish` through its wrappers, on real repositories with a bare origin and no global Git config."""

from __future__ import annotations

import hashlib
import unittest
from pathlib import Path

from helpers import OVERLAY_SCRIPTS, MockGCEnv, TempGitRepo, bead
from test_03_runtime_scripts import dossier, write_approval

WRAPPERS = {kind: OVERLAY_SCRIPTS / f"publish-{kind}.sh" for kind in ("build", "docs-sweep", "research")}
DOC = "docs/research/fixture.md"


class Publication:
    """One workflow ready to publish: an approved commit (or dossier), its root metadata, and a bare origin."""

    def __init__(self, case: unittest.TestCase, kind: str, mode: str = "branch"):
        self.kind = kind
        self.mock = MockGCEnv()
        case.addCleanup(self.mock.cleanup)
        self.repo = TempGitRepo(self.mock.root / "launcher", origin=True)
        self.base = self.repo.head()
        self.art = self.repo.path / "plans" / "run"  # deliberately not ignored
        self.art.mkdir(parents=True)
        ns = "docs_sweep" if kind == "docs-sweep" else kind
        self.meta = {"gc.work_dir": str(self.repo.path), f"gc.{ns}.base_sha": self.base, f"gc.{ns}.artifact_root": str(self.art)}
        if kind == "research":
            (self.art / "dossier.md").write_text(dossier("light"), encoding="utf-8")
            digest = hashlib.sha256((self.art / "dossier.md").read_bytes()).hexdigest()
            write_approval(self.art, "research", "root", approved_blob_sha256=digest)
            self.meta.update({
                "gc.research.publish_mode": mode, "gc.research.base_branch": "main", "gc.research.output_path": DOC,
                "gc.research.slug": "fixture", "gc.research.depth": "light",
            })
            return
        self.branch = f"work/{kind}"
        self.wt = self.repo.path / ".git" / "gc-worktrees" / f"{kind}-root"
        self.repo.git("worktree", "add", "-q", "-b", self.branch, str(self.wt), self.base)
        file_rel = "docs/sweep.md" if kind == "docs-sweep" else "app.txt"
        self.sha = self.repo.commit({file_rel: "new\n"}, "change", cwd=self.wt)
        self.meta["gc.var.publish_mode"] = mode
        self.approve(self.sha)
        if kind == "build":
            self.meta.update({f"gc.build.{k}": v for k, v in {
                "integration_sha": self.sha, "integration_branch": self.branch, "integration_worktree": str(self.wt),
                "default_branch": "main", "code_review_status": "approved", "code_review_sha": self.sha,
                "integration_verified": "true", "integration_verified_sha": self.sha,
            }.items()})
        elif kind == "docs-sweep":
            self.meta.update({f"gc.docs_sweep.{k}": v for k, v in {
                "final_sha": self.sha, "reviewed_sha": self.sha, "review_verdict": "pass", "branch": self.branch,
                "worktree": str(self.wt), "base_branch": "main",
            }.items()})
        else:
            self.meta.update({"gc.work_dir": str(self.wt), "gc.bugfix.head_sha": self.sha,
                              "gc.bugfix.branch": self.branch, "gc.var.base_ref": "main"})

    def approve(self, sha: str, **fields) -> None:
        kind = "implementation" if self.kind == "build" else self.kind
        write_approval(self.art, kind, "root", **{"candidate_sha": sha, "approved_sha": sha, **fields})

    def run(self, **env):
        if not hasattr(self, "seeded"):
            self.mock.set_beads(bead("root", metadata=self.meta))
            self.seeded = True
        argv = [WRAPPERS[self.kind]] if self.kind in WRAPPERS else [OVERLAY_SCRIPTS / "gc_ops.py", "publish", "--kind", self.kind]
        identity = {k: v for k, v in self.repo.env.items() if k.startswith(("GIT_AUTHOR", "GIT_COMMITTER"))}
        return self.mock.run(argv, cwd=self.repo.path, GC_ROOT_BEAD_ID="root", PYTHONDONTWRITEBYTECODE="1", **identity, **env)

    def root(self) -> dict:
        return self.mock.bead("root")["metadata"]

    def ref(self, name: str, *, origin: bool = False) -> str:
        where = self.repo.origin if origin else self.repo.path
        return self.repo.git("for-each-ref", "--format=%(objectname)", name, cwd=where)


class PublishCase(unittest.TestCase):
    def assertExit(self, proc, code: int, text: str = ""):
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        self.assertIn(text, proc.stderr)


class ApprovalBinding(PublishCase):
    """A1: only the approved commit lands, checked against live HEAD, with diff-guard always run."""

    def refused(self, pub: Publication, text: str) -> None:
        self.assertExit(pub.run(), 1, text)
        self.assertEqual(pub.ref("refs/heads/main"), pub.base, "a refused publish moved main")

    def test_refusals(self):
        def symbolic(p):
            p.meta.update({k: "HEAD" for k in p.meta if k.endswith(("integration_sha", "code_review_sha", "verified_sha"))})

        def moved(p):
            p.repo.commit({"late.txt": "x\n"}, "after approval", cwd=p.wt)

        def requirements(p):
            sha = p.repo.commit({"docs/REQUIREMENTS.md": "# changed\n"}, "req", cwd=p.wt)
            p.meta.update({k: sha for k, v in p.meta.items() if v == p.sha})
            p.approve(sha)

        for label, break_it, text in (
            ("symbolic HEAD", symbolic, "must be a commit SHA"),
            ("no base_sha", lambda p: p.meta.pop("gc.build.base_sha"), "gc.build.base_sha"),
            ("no approval", lambda p: (p.art / "evidence/review/implementation/latest-approval.json").unlink(), "latest-approval"),
            ("other workflow", lambda p: write_approval(p.art, "implementation", "other", approved_sha=p.sha), "workflow_id"),
            ("not approved", lambda p: p.approve(p.sha, verdict="changes_required"), "changes_required"),
            ("approval for another commit", lambda p: p.approve(p.base), "approval covers"),
            ("HEAD moved after approval", moved, "worktree HEAD does not match"),
            ("diff-guard", requirements, "diff-guard failed"),
        ):
            with self.subTest(label):
                pub = Publication(self, "build", "ff_local")
                break_it(pub)
                self.refused(pub, text)
                self.assertEqual(pub.root()["gc.build.publish_status"], "failed")

    def test_research_binds_the_approved_dossier_bytes(self):
        pub = Publication(self, "research", "ff_local")
        with (pub.art / "dossier.md").open("a") as fh:
            fh.write("edited after approval\n")
        self.refused(pub, "not the approved dossier")

    def test_report_mode_keeps_a_branch_on_a_non_approving_report(self):
        pub = Publication(self, "build", "branch")
        pub.meta.update({"gc.var.review_mode": "report", "gc.build.code_review_status": "reported"})
        write_approval(pub.art, "report", "root", verdict="changes_required", candidate_sha=pub.sha)
        self.assertExit(pub.run(), 0)
        self.assertEqual(pub.root()["gc.build.publish_action"], "branch_kept")


class RequiredDestination(PublishCase):
    def test_p1_missing_publish_mode_fails(self):
        for kind in ("build", "docs-sweep", "research", "bugfix"):
            with self.subTest(kind):
                pub = Publication(self, kind)
                pub.meta = {k: v for k, v in pub.meta.items() if not k.endswith("publish_mode")}
                self.assertExit(pub.run(), 1, "publish_mode")
                self.assertEqual(pub.ref("refs/heads/main"), pub.base)

    def test_p2_missing_target_branch_fails(self):
        for kind, key in (("build", "gc.build.default_branch"), ("docs-sweep", "gc.docs_sweep.base_branch"),
                          ("docs-sweep", "gc.docs_sweep.branch"), ("research", "gc.research.base_branch"),
                          ("bugfix", "gc.var.base_ref")):
            with self.subTest(f"{kind} {key}"):
                pub = Publication(self, kind, "ff_local")
                del pub.meta[key]
                self.assertExit(pub.run(), 1, key)
                self.assertEqual(pub.ref("refs/heads/main"), pub.base)


class LandingAndRetry(PublishCase):
    def test_ff_local_then_rerun_is_a_no_op(self):
        for kind in ("build", "docs-sweep", "bugfix"):
            with self.subTest(kind):
                pub = Publication(self, kind, "ff_local")
                self.assertExit(pub.run(), 0)
                self.assertEqual(pub.ref("refs/heads/main"), pub.sha)
                pub.repo.write("scratch.txt", "unrelated\n")  # no mutation left, so dirtiness no longer matters
                self.assertExit(pub.run(), 0)

    def test_push_lands_exactly_and_a_crash_before_metadata_recovers(self):
        for kind in ("build", "docs-sweep", "bugfix"):
            with self.subTest(kind):
                pub = Publication(self, kind, "push")
                pub.meta[f"gc.{'docs_sweep' if kind == 'docs-sweep' else kind}.publish_error"] = "old failure"
                pub.mock.set_state(fail={"bd update": 1})
                self.assertExit(pub.run(), 75)
                self.assertEqual(pub.ref(f"refs/heads/{pub.branch}", origin=True), pub.sha, "pushed before the crash")
                self.assertExit(pub.run(), 0)
                ns = "docs_sweep" if kind == "docs-sweep" else kind
                self.assertEqual(pub.root()[f"gc.{ns}.publish_error"], "")
                if kind == "build":
                    self.assertEqual(pub.root()["gc.build.publish_remote_status"], "pushed")
                    self.assertIn(f"published_sha: {pub.sha}", (pub.art / "publish-result.md").read_text())

    def test_p3_a_remote_that_is_merely_ahead_is_not_success_and_is_not_overwritten(self):
        pub = Publication(self, "build", "push")
        ahead = pub.repo.git("commit-tree", "-p", pub.sha, "-m", "someone else", f"{pub.sha}^{{tree}}")
        pub.repo.git("push", "-q", "origin", f"{ahead}:refs/heads/{pub.branch}")
        self.assertExit(pub.run(), 1, "rejected")
        self.assertEqual(pub.ref(f"refs/heads/{pub.branch}", origin=True), ahead)

    def test_unreachable_origin_is_transient_and_a_missing_one_is_not(self):
        pub = Publication(self, "build", "push")
        pub.repo.git("remote", "set-url", "origin", str(pub.mock.root / "nowhere.git"))
        self.assertExit(pub.run(), 75, "ls-remote")
        pub.repo.git("remote", "remove", "origin")
        self.assertExit(pub.run(), 1, "origin remote is unavailable")


class UntrackedLauncherFiles(PublishCase):
    """No ignore rules at all: the run's own plans/ is untracked in the launcher and must not block landing."""

    def test_ff_local_succeeds_over_untracked_run_artifacts(self):
        for kind in ("build", "docs-sweep", "research"):
            with self.subTest(kind):
                pub = Publication(self, kind, "ff_local")
                self.assertIn("?? plans/", pub.repo.git("status", "--porcelain"))
                self.assertExit(pub.run(), 0)
                self.assertNotEqual(pub.ref("refs/heads/main"), pub.base)

    def test_an_untracked_file_at_a_published_path_is_refused_and_kept(self):
        for kind, rel, text in (("build", "app.txt", "git refused to fast-forward"),
                                ("docs-sweep", "docs/sweep.md", "git refused to fast-forward"),
                                ("research", DOC, "unexpected changes at destination")):
            with self.subTest(kind):
                pub = Publication(self, kind, "ff_local")
                mine = pub.repo.write(rel, "mine\n")
                self.assertExit(pub.run(), 1, text)
                self.assertEqual((mine.read_text(), pub.ref("refs/heads/main")), ("mine\n", pub.base))


class Research(PublishCase):
    def commits(self, pub: Publication) -> list[str]:
        return pub.repo.git("log", "--all", "--format=%H", "--", DOC).split()

    def test_p7_commits_in_a_temp_worktree_outside_the_launcher_and_reruns_reuse_the_commit(self):
        for mode in ("branch", "ff_local", "push"):
            with self.subTest(mode):
                pub = Publication(self, "research", mode)
                tmp = pub.mock.root / "tmp"
                tmp.mkdir()
                where = pub.mock.root / "commit-cwd"
                hook = pub.repo.write(".git/hooks/post-commit", f'#!/bin/sh\npwd > "{where}"\n')
                hook.chmod(0o755)
                self.assertExit(pub.run(TMPDIR=str(tmp)), 0)
                self.assertEqual(Path(where.read_text().strip()).parent, tmp.resolve())
                self.assertEqual(list(tmp.iterdir()), [], "temp worktree left behind")
                self.assertEqual(len(pub.repo.git("worktree", "list").splitlines()), 1)
                first = pub.root()["gc.research.final_sha"]
                self.assertEqual(pub.root()["gc.research.committed"], "true")
                self.assertExit(pub.run(TMPDIR=str(tmp)), 0)
                self.assertEqual((self.commits(pub), pub.root()["gc.research.committed"]), ([first], "false"))
                landed = {
                    "branch": pub.ref("refs/heads/research/fixture-root"),
                    "ff_local": pub.ref("refs/heads/main"),
                    "push": pub.ref("refs/heads/main", origin=True),
                }[mode]
                self.assertEqual(landed, first)

    def test_a_crash_right_after_the_commit_does_not_create_a_second_one(self):
        pub = Publication(self, "research", "push")
        pub.mock.set_state(fail={"bd update": 1})
        self.assertExit(pub.run(GIT_COMMITTER_DATE="2001-01-01T00:00:00Z"), 75)
        self.assertEqual(pub.ref("refs/heads/main", origin=True), pub.base)
        self.assertExit(pub.run(), 0)
        self.assertEqual(self.commits(pub), [pub.ref("refs/heads/main", origin=True)])

    def test_push_refuses_to_carry_unpushed_local_commits(self):
        pub = Publication(self, "research", "push")
        pub.meta["gc.research.base_sha"] = pub.repo.commit({"local.txt": "x\n"}, "unpushed")
        self.assertExit(pub.run(), 1, "diverged")
        self.assertEqual(pub.ref("refs/heads/main", origin=True), pub.base)


if __name__ == "__main__":
    unittest.main()
