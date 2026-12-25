#!/usr/bin/env python3
"""Schema and boundary validators for the docs-sweep workflow.

Supports three schemas:
  - docs-sweep.plan.v1   (audit-and-plan -> sweep-plan.md)
  - docs-sweep.edit.v1   (edit-docs -> worktree git boundary + per-item summary)
  - docs-sweep.review.v1 (fact-check, loss-and-style-check, synthesize-review)

``--schema docs-sweep.range`` runs just the per-commit ownership check.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

_PARENT_DIR = str(Path(__file__).resolve().parent.parent)
if _PARENT_DIR not in sys.path:
    sys.path.insert(0, _PARENT_DIR)

from gc_ops import YamlError, parse_yaml_strict  # noqa: E402

PROTECTED_REQUIREMENTS_PATHS = frozenset({"REQUIREMENTS.md", "docs/REQUIREMENTS.md"})


def parse_frontmatter(path: Path) -> tuple[dict[str, Any], str]:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n") and not text.startswith("---\r\n"):
        raise ValueError(f"{path}: missing opening YAML frontmatter delimiter '---'")
    lines = text.splitlines()
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise ValueError(f"{path}: missing closing YAML frontmatter delimiter '---'")
    fm_raw = "\n".join(lines[1:end_idx])
    body = "\n".join(lines[end_idx + 1 :])
    try:
        data = parse_yaml_strict(fm_raw)
    except YamlError as exc:
        raise ValueError(f"{path}: invalid YAML frontmatter: {exc}") from exc
    if not isinstance(data, dict):
        raise TypeError(f"{path}: YAML frontmatter must be a mapping")
    return data, body


def validate_plan(path: Path, include_archive: bool, repo_root: Path | None) -> list[str]:
    errors: list[str] = []
    try:
        fm, body = parse_frontmatter(path)
    except (OSError, UnicodeDecodeError, ValueError, TypeError) as exc:
        return [str(exc)]

    if fm.get("schema") != "docs-sweep.plan.v1":
        errors.append(f"schema must be 'docs-sweep.plan.v1', got {fm.get('schema')!r}")

    mode = fm.get("mode")
    if mode not in ("full", "fact-check", "simplify"):
        errors.append(f"mode must be one of full|fact-check|simplify, got {mode!r}")

    units = fm.get("edit_units")
    if not isinstance(units, list):
        errors.append("edit_units must be a list (may be empty [])")
        return errors

    seen_ids: set[str] = set()
    seen_files: dict[str, str] = {}

    for i, unit in enumerate(units):
        prefix = f"edit_units[{i}]"
        if not isinstance(unit, dict):
            errors.append(f"{prefix} must be a mapping")
            continue
        uid = unit.get("id")
        if not isinstance(uid, str) or not re.match(r"^EDIT-\d+$", uid):
            errors.append(f"{prefix}.id must match 'EDIT-NN', got {uid!r}")
        elif uid in seen_ids:
            errors.append(f"duplicate edit unit id {uid!r}")
        else:
            seen_ids.add(uid)
            if not re.search(rf"(?m)^###\s+{re.escape(uid)}\b", body):
                errors.append(f"markdown body is missing '### {uid}' section")

        title = unit.get("title")
        if not isinstance(title, str) or not title.strip():
            errors.append(f"{prefix}.title must be a non-empty string")

        files = unit.get("files")
        if not isinstance(files, list) or not (1 <= len(files) <= 2):
            errors.append(
                f"{prefix} ({uid}): files must be a list of 1 to 2 file paths "
                f"(HARD 1-2 doc cap), got {files!r}"
            )
            continue

        for f in files:
            if not isinstance(f, str) or not f.strip():
                errors.append(f"{prefix} ({uid}): invalid file path {f!r}")
                continue
            raw_rel = f.strip()
            if raw_rel.startswith("/") or "\\" in raw_rel:
                errors.append(f"{prefix} ({uid}): file path must be repo-relative POSIX: {raw_rel!r}")
                continue
            raw_parts = raw_rel.split("/")
            if ".." in raw_parts or "." in raw_parts or "" in raw_parts or ".git" in raw_parts:
                errors.append(
                    f"{prefix} ({uid}): file path must be canonical repo-relative without '.', '..', empty segments, or '.git': {raw_rel!r}"
                )
                continue
            rel = os.path.normpath(raw_rel).replace("\\", "/")
            if rel != raw_rel:
                errors.append(f"{prefix} ({uid}): file path must be canonical (got {raw_rel!r}, expected {rel!r})")
                continue
            if rel in PROTECTED_REQUIREMENTS_PATHS:
                errors.append(
                    f"{prefix} ({uid}): {rel!r} is protected and cannot be edited by docs-sweep"
                )
            if rel.startswith("plans/") or rel == "plans":
                errors.append(f"{prefix} ({uid}): plans/ is excluded from docs-sweep: {raw_rel!r}")
            if not include_archive and (rel.startswith("docs/archive/") or rel == "docs/archive") and rel != "docs/archive/README.md":
                errors.append(
                    f"{prefix} ({uid}): docs/archive/ is immutable when include_archive=false: {raw_rel!r}"
                )
            if rel in seen_files:
                errors.append(
                    f"file {rel!r} appears in multiple edit units ({seen_files[rel]} and {uid}); "
                    "edit units must be disjoint"
                )
            else:
                seen_files[rel] = str(uid)
            if repo_root is not None:
                target = repo_root / rel
                cur = repo_root
                symlink_hit = False
                for part in Path(rel).parts:
                    cur = cur / part
                    if cur.is_symlink():
                        errors.append(f"{prefix} ({uid}): symlink component forbidden in {raw_rel!r}")
                        symlink_hit = True
                        break
                if symlink_hit:
                    continue
                if target.is_dir():
                    errors.append(f"{prefix} ({uid}): path is a directory, not a file: {raw_rel!r}")
                elif not target.exists() and not unit.get("allow_new_files"):
                    # Allow new index/doc files only if explicitly marked new_file: true
                    errors.append(
                        f"{prefix} ({uid}): file does not exist in repo: {raw_rel!r} "
                        "(set allow_new_files: true if intentionally creating it)"
                    )

    return errors


def commit_range_errors(work_dir: Path, base_sha: str, head_sha: str, owned_files: list[str]) -> list[str]:
    """Check every commit in base_sha..head_sha, not just the net diff.

    Integration cherry-picks each commit, so an unowned change that a later
    commit reverts would still reach the integrated branch.
    """

    def git(*args: str) -> str:
        proc = subprocess.run(["git", "-C", str(work_dir), *args], capture_output=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"git {args[0]} failed in {work_dir}: {proc.stderr.decode(errors='replace').strip()}")
        return proc.stdout.decode(errors="surrogateescape")

    errors: list[str] = []
    owned = set(owned_files)
    try:
        commits = git("rev-list", "--reverse", "--parents", f"{base_sha}..{head_sha}").splitlines()
        if not commits:
            return [f"no commits in {base_sha}..{head_sha}"]
        for line in commits:
            sha, *parents = line.split()
            if len(parents) > 1:
                errors.append(f"commit {sha} is a merge commit; edit branches must be linear")
                continue
            fields = git(
                "diff-tree", "-r", "-M", "--root", "--no-commit-id", "--name-status", "-z", sha
            ).split("\0")
            touched: list[str] = []
            i = 0
            while i < len(fields) and fields[i]:
                # Renames and copies carry both the old and the new path.
                width = 2 if fields[i][0] in "RC" else 1
                touched.extend(fields[i + 1 : i + 1 + width])
                i += 1 + width
            extra = sorted(set(touched) - owned)
            if extra:
                errors.append(f"commit {sha} modified unowned files {extra} (owned: {owned_files})")
    except RuntimeError as exc:
        errors.append(str(exc))
    return errors


def validate_edit(
    summary_path: Path,
    work_dir: Path,
    owned_files: list[str],
    expected_commit_sha: str,
    base_sha: str,
) -> list[str]:
    errors: list[str] = []

    if not (1 <= len(owned_files) <= 2):
        errors.append(f"owned_files must contain 1 to 2 files, got {owned_files!r}")

    if not work_dir.is_dir():
        errors.append(f"work_dir does not exist: {work_dir}")
        return errors

    # Verify clean working tree (including all untracked files)
    st = subprocess.run(
        ["git", "-C", str(work_dir), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        check=False,
    )
    if st.returncode != 0:
        errors.append(f"git status failed in {work_dir}: {st.stderr.strip()}")
        return errors
    if st.stdout.strip():
        errors.append(f"worktree {work_dir} has uncommitted/untracked files:\n{st.stdout.strip()}")

    # Verify HEAD matches recorded commit_sha
    head = subprocess.run(
        ["git", "-C", str(work_dir), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if head.returncode != 0:
        errors.append(f"git rev-parse HEAD failed in {work_dir}")
        return errors
    head_sha = head.stdout.strip()
    if not expected_commit_sha:
        errors.append("commit_sha metadata is missing on source anchor bead")
    elif head_sha != expected_commit_sha:
        errors.append(f"source anchor commit_sha ({expected_commit_sha}) != worktree HEAD ({head_sha})")

    if not base_sha:
        errors.append("base_sha is required for edit validation")
        return errors

    anc = subprocess.run(
        ["git", "-C", str(work_dir), "merge-base", "--is-ancestor", base_sha, "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if anc.returncode != 0:
        errors.append(f"base_sha ({base_sha}) is not an ancestor of HEAD ({head_sha}) in {work_dir}")
        return errors
    cnt = subprocess.run(
        ["git", "-C", str(work_dir), "rev-list", "--count", f"{base_sha}..HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if cnt.returncode != 0 or int((cnt.stdout or "0").strip() or "0") < 1:
        errors.append(f"worktree {work_dir} has no commits beyond base_sha ({base_sha})")
        return errors
    diff_range = f"{base_sha}..HEAD"

    diff = subprocess.run(
        ["git", "-C", str(work_dir), "diff", "--name-only", diff_range],
        capture_output=True,
        text=True,
        check=False,
    )
    if diff.returncode != 0:
        errors.append(f"git diff {diff_range} failed in {work_dir}: {diff.stderr.strip()}")
    else:
        changed = [line.strip() for line in diff.stdout.splitlines() if line.strip()]
        if not (1 <= len(changed) <= 2):
            errors.append(
                f"commit range {diff_range} ({head_sha}) must touch 1 to 2 files (HARD 1-2 doc cap), got {len(changed)}: {changed}"
            )
        errors.extend(commit_range_errors(work_dir, base_sha, head_sha, owned_files))

    # Validate summary frontmatter
    if not summary_path.is_file():
        errors.append(f"edit summary file does not exist: {summary_path}")
        return errors

    try:
        fm, _ = parse_frontmatter(summary_path)
    except (OSError, UnicodeDecodeError, ValueError, TypeError) as exc:
        errors.append(str(exc))
        return errors

    if fm.get("schema") != "docs-sweep.edit.v1":
        errors.append(f"summary schema must be 'docs-sweep.edit.v1', got {fm.get('schema')!r}")
    if fm.get("commit_sha") != head_sha:
        errors.append(f"summary commit_sha ({fm.get('commit_sha')!r}) != HEAD ({head_sha!r})")
    fm_files = fm.get("owned_files")
    if not isinstance(fm_files, list) or not (1 <= len(fm_files) <= 2):
        errors.append(f"summary owned_files must be a list of 1-2 files, got {fm_files!r}")
    elif {str(f).strip() for f in fm_files} != set(owned_files):
        errors.append(
            f"summary owned_files ({sorted(str(f).strip() for f in fm_files)}) "
            f"does not match expected owned_files ({sorted(owned_files)})"
        )

    checks = fm.get("checks")
    if not isinstance(checks, dict):
        errors.append("summary checks must be a mapping with loss_check, fact_check, links_and_fences")
    else:
        errors.extend(
            f"summary checks.{key} must be 'pass', got {checks.get(key)!r}"
            for key in ("loss_check", "fact_check", "links_and_fences")
            if checks.get(key) != "pass"
        )

    return errors


def validate_review(
    path: Path,
    expected_stage: str | None,
    root_verdict: str | None,
) -> list[str]:
    errors: list[str] = []
    try:
        fm, _ = parse_frontmatter(path)
    except (OSError, UnicodeDecodeError, ValueError, TypeError) as exc:
        return [str(exc)]

    if fm.get("schema") != "docs-sweep.review.v1":
        errors.append(f"schema must be 'docs-sweep.review.v1', got {fm.get('schema')!r}")

    stage = fm.get("stage")
    allowed_stages = ("fact-check", "loss-and-style-check", "synthesize-review")
    if stage not in allowed_stages:
        errors.append(f"stage must be one of {allowed_stages}, got {stage!r}")
    elif expected_stage and stage != expected_stage:
        errors.append(f"stage must be {expected_stage!r}, got {stage!r}")

    verdict = fm.get("verdict")
    if stage == "synthesize-review":
        if verdict not in ("pass", "needs-fixes"):
            errors.append(f"synthesize-review verdict must be 'pass' or 'needs-fixes', got {verdict!r}")
        if root_verdict and root_verdict != verdict:
            errors.append(
                f"workflow root gc.docs_sweep.review_verdict ({root_verdict!r}) "
                f"does not match artifact verdict ({verdict!r})"
            )
    else:
        if verdict not in ("pass", "findings"):
            errors.append(f"reviewer verdict must be 'pass' or 'findings', got {verdict!r}")

    findings = fm.get("findings")
    if not isinstance(findings, list):
        errors.append("findings must be a list (may be empty [])")
        return errors

    actual_blocking = 0
    actual_non_blocking = 0
    for i, item in enumerate(findings):
        prefix = f"findings[{i}]"
        if not isinstance(item, dict):
            errors.append(f"{prefix} must be a mapping")
            continue
        for req in ("id", "file", "severity", "summary"):
            val = item.get(req)
            if not isinstance(val, str) or not val.strip():
                errors.append(f"{prefix}.{req} must be a non-empty string")
        sev = item.get("severity")
        if sev == "blocking":
            actual_blocking += 1
        elif sev == "non-blocking":
            actual_non_blocking += 1
        else:
            errors.append(f"{prefix}.severity must be 'blocking' or 'non-blocking', got {sev!r}")

    bc = fm.get("blocking_count")
    nbc = fm.get("non_blocking_count")
    if not isinstance(bc, int) or bc != actual_blocking:
        errors.append(f"blocking_count ({bc!r}) must equal actual blocking findings ({actual_blocking})")
    if not isinstance(nbc, int) or nbc != actual_non_blocking:
        errors.append(
            f"non_blocking_count ({nbc!r}) must equal actual non-blocking findings ({actual_non_blocking})"
        )

    if actual_blocking > 0 and verdict == "pass":
        errors.append(f"verdict cannot be 'pass' when blocking_count is {actual_blocking}")
    if stage == "synthesize-review" and actual_blocking == 0 and verdict != "pass":
        errors.append("synthesize-review verdict must be 'pass' when blocking_count is 0")

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate docs-sweep artifacts and edit boundaries.")
    parser.add_argument(
        "--schema",
        required=True,
        choices=["docs-sweep.plan.v1", "docs-sweep.edit.v1", "docs-sweep.review.v1", "docs-sweep.range"],
        help="docs-sweep.range checks only the commit range (no artifact)",
    )
    parser.add_argument("--artifact", default="", help="Path to markdown artifact")
    parser.add_argument("--repo-root", default="", help="Repository root for file existence checks")
    parser.add_argument("--include-archive", default="false", help="true|false for plan validation")
    parser.add_argument("--work-dir", default="", help="Worktree path for edit validation")
    parser.add_argument("--owned-files", default="", help="Comma-separated owned files for edit validation")
    parser.add_argument("--commit-sha", default="", help="Expected commit SHA for edit validation")
    parser.add_argument("--base-sha", default="", help="Base commit SHA for full base..HEAD range validation")
    parser.add_argument("--stage", default="", help="Expected review stage name")
    parser.add_argument("--root-verdict", default="", help="Recorded gc.docs_sweep.review_verdict on root")
    args = parser.parse_args()

    owned = [f.strip() for f in args.owned_files.split(",") if f.strip()]
    artifact = Path(args.artifact)
    if args.schema != "docs-sweep.range" and not artifact.is_file():
        print(f"docs-sweep-check: artifact not found: {artifact}", file=sys.stderr)
        return 1

    if args.schema == "docs-sweep.range":
        if not (args.work_dir and args.base_sha.strip() and args.commit_sha.strip() and 1 <= len(owned) <= 2):
            errors = ["--work-dir, --base-sha, --commit-sha and 1 to 2 --owned-files are required"]
        else:
            errors = commit_range_errors(Path(args.work_dir), args.base_sha.strip(), args.commit_sha.strip(), owned)
    elif args.schema == "docs-sweep.plan.v1":
        repo_root = Path(args.repo_root) if args.repo_root else None
        errors = validate_plan(artifact, args.include_archive.lower() == "true", repo_root)
    elif args.schema == "docs-sweep.edit.v1":
        errors = validate_edit(artifact, Path(args.work_dir), owned, args.commit_sha.strip(), args.base_sha.strip())
    elif args.schema == "docs-sweep.review.v1":
        errors = validate_review(artifact, args.stage or None, args.root_verdict or None)
    else:
        errors = [f"unsupported schema: {args.schema}"]

    if errors:
        for err in errors:
            print(f"docs-sweep-check [{args.schema}]: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
