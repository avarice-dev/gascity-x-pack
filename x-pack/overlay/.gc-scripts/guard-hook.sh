#!/usr/bin/env sh
# Claude Code / provider-agnostic PreToolUse & PostToolUse fast-path hook wrapper.
# Uses a pure POSIX `case` match so unrelated tool calls exit 0 in <5ms with
# zero python3 spawn. Delegates matching calls to gc_ops.py hook-pre / hook-post
# with a <2s timeout, failing open on infrastructure errors.
#
# Usage:
#   guard-hook.sh pre|post
set -eu

MODE="${1:-pre}"
case "$MODE" in
  pre|post) ;;
  *) exit 0 ;;
esac

INPUT=$(cat || true)
[ -n "$INPUT" ] || exit 0

# Fast-path: zero python3 spawn unless input touches REQUIREMENTS.md, git commit,
# or doc-write paths.
case "$INPUT" in
  *REQUIREMENTS.md*|*requirements.md*|*git*commit*|*docs/*|*plans/*|*AGENTS.md*|*CLAUDE.md*|*CONCEPTS.md*|*README.md*)
    ;;
  *)
    exit 0
    ;;
esac

SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
GC_OPS="$SCRIPT_DIR/gc_ops.py"
[ -f "$GC_OPS" ] || exit 0
command -v python3 >/dev/null 2>&1 || exit 0

SUBCMD="hook-${MODE}"
REPO_ARG=""
if [ -n "${GC_WORK_DIR:-}" ] && [ -d "${GC_WORK_DIR}" ]; then
  REPO_ARG="$GC_WORK_DIR"
elif [ -n "${GC_RIG_ROOT:-}" ] && [ -d "${GC_RIG_ROOT}" ]; then
  REPO_ARG="$GC_RIG_ROOT"
elif [ -n "${GC_DIR:-}" ] && [ -d "${GC_DIR}" ]; then
  REPO_ARG="$GC_DIR"
fi

RC=0
if command -v timeout >/dev/null 2>&1; then
  if [ -n "$REPO_ARG" ]; then
    printf '%s' "$INPUT" | PYTHONDONTWRITEBYTECODE=1 timeout 2 python3 "$GC_OPS" "$SUBCMD" --repo "$REPO_ARG" || RC=$?
  else
    printf '%s' "$INPUT" | PYTHONDONTWRITEBYTECODE=1 timeout 2 python3 "$GC_OPS" "$SUBCMD" || RC=$?
  fi
else
  if [ -n "$REPO_ARG" ]; then
    printf '%s' "$INPUT" | PYTHONDONTWRITEBYTECODE=1 python3 "$GC_OPS" "$SUBCMD" --repo "$REPO_ARG" || RC=$?
  else
    printf '%s' "$INPUT" | PYTHONDONTWRITEBYTECODE=1 python3 "$GC_OPS" "$SUBCMD" || RC=$?
  fi
fi

# For hook-pre, exit 2 is an explicit policy block. All other non-zero codes
# (timeout 124, EX_TEMPFAIL 75, python crash) fail open per hook contract.
if [ "$MODE" = "pre" ] && [ "$RC" -eq 2 ]; then
  exit 2
fi
exit 0
