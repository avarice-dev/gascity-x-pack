#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(pwd)"
BRANCH=""
TARGET="main"
MODE="ff-only"
DO_PUSH=0
JSON_MODE=0

usage() {
  cat <<'EOF'
Usage: gc <binding> land <branch> [--repo <path>] [--target <branch>] [--ff-only|--merge] [--push] [--json]

Directly land <branch> into <target> (default: main) with --ff-only (default)
or --merge. Optionally push <target> with --push. No PR workflow flags exist.
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --repo)
      [ $# -ge 2 ] || { echo "land: --repo requires a path" >&2; exit 2; }
      REPO_DIR="$2"; shift 2 ;;
    --repo=*) REPO_DIR="${1#--repo=}"; shift ;;
    --target)
      [ $# -ge 2 ] || { echo "land: --target requires a branch name" >&2; exit 2; }
      TARGET="$2"; shift 2 ;;
    --target=*) TARGET="${1#--target=}"; shift ;;
    --ff-only) MODE="ff-only"; shift ;;
    --merge) MODE="merge"; shift ;;
    --push) DO_PUSH=1; shift ;;
    --json) JSON_MODE=1; shift ;;
    --city)
      [ $# -ge 2 ] || { echo "land: --city requires a directory" >&2; exit 2; }
      shift 2 ;;
    --city=*) shift ;;
    -*) echo "land: unknown option: $1" >&2; usage >&2; exit 2 ;;
    *)
      if [ -z "$BRANCH" ]; then
        BRANCH="$1"
      else
        echo "land: unexpected argument: $1" >&2; usage >&2; exit 2
      fi
      shift ;;
  esac
done

[ -n "$BRANCH" ] || { echo "land: <branch> is required" >&2; usage >&2; exit 2; }

PYTHONDONTWRITEBYTECODE=1 python3 - "$REPO_DIR" "$BRANCH" "$TARGET" "$MODE" "$DO_PUSH" "$JSON_MODE" <<'PY'
import json
import subprocess
import sys

repo_dir, branch, target, mode, do_push, json_mode = (
    sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5] == "1", sys.argv[6] == "1"
)

def emit(ok, head="", msg="", code=0):
    payload = {
        "ok": ok,
        "repo": repo_dir,
        "branch": branch,
        "target": target,
        "mode": mode,
        "pushed": False,
        "head": head,
        "message": msg,
    }
    if json_mode:
        print(json.dumps(payload, indent=2))
    else:
        print(msg, file=(sys.stdout if ok else sys.stderr))
    sys.exit(code)

def git(*args):
    return subprocess.run(["git", "-C", repo_dir, *args], capture_output=True, text=True, timeout=60)

status = git("status", "--porcelain")
if status.returncode != 0:
    emit(False, msg=f"land: git status failed: {status.stderr.strip()}", code=1)
if status.stdout.strip():
    emit(False, msg="land: working tree is dirty; commit or stash changes before landing", code=1)

ref_check = git("rev-parse", "--verify", branch)
if ref_check.returncode != 0:
    emit(False, msg=f"land: branch {branch!r} not found", code=1)

co = git("checkout", target)
if co.returncode != 0:
    emit(False, msg=f"land: failed to checkout {target!r}: {co.stderr.strip()}", code=1)

merge_args = ["merge", "--ff-only", branch] if mode == "ff-only" else ["merge", "--no-ff", branch, "-m", f"Merge branch '{branch}' into {target}"]
mg = git(*merge_args)
if mg.returncode != 0:
    emit(False, msg=f"land: {mode} failed: {(mg.stderr or mg.stdout).strip()}", code=1)

head = git("rev-parse", "HEAD").stdout.strip()
pushed = False
if do_push:
    ps = git("push", "origin", target)
    if ps.returncode != 0:
        emit(False, head=head, msg=f"land: merged {branch} -> {target} ({head[:12]}), but push failed: {ps.stderr.strip()}", code=1)
    pushed = True

payload = {
    "ok": True,
    "repo": repo_dir,
    "branch": branch,
    "target": target,
    "mode": mode,
    "pushed": pushed,
    "head": head,
    "message": f"landed {branch} -> {target} ({mode}, head={head[:12]}{', pushed' if pushed else ''})",
}
if json_mode:
    print(json.dumps(payload, indent=2))
else:
    print(payload["message"])
PY
