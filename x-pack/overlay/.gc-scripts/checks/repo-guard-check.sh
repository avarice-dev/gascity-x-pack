#!/usr/bin/env bash
# Thin [steps.check] wrapper for gc_ops.py diff-guard / gate.
# Uses the unified formula-agnostic gc_ops.py resolve-context resolver so
# checkout, base_sha, live HEAD, and artifact_root agree across all workflows.
#
# Usage:
#   repo-guard-check.sh [--mode gate|diff-guard] [--bundle work|integration|docs|all]
#                       [--diff RANGE] [--base-sha SHA] [--head-sha SHA]
#                       [--expected-sha SHA] [--approval FILE] [--repo PATH]
#                       [--artifact-root PATH] [--full] [--strict]
#                       [--skip-diff-guard] [--preflight]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC2034
CHECK_NAME="repo-guard-check"
# shellcheck source=lib-check-helpers.sh
source "$SCRIPT_DIR/lib-check-helpers.sh"

MODE=""
BUNDLE=""
DIFF_RANGE=""
BASE_SHA=""
HEAD_SHA=""
EXPECTED_SHA=""
APPROVAL_FILE=""
REPO_PATH=""
ARTIFACT_ROOT=""
FULL=0
STRICT=0
SKIP_DIFF_GUARD=0
PREFLIGHT=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --mode) MODE="${2:-}"; shift 2 ;;
    --mode=*) MODE="${1#--mode=}"; shift ;;
    --bundle) BUNDLE="${2:-}"; shift 2 ;;
    --bundle=*) BUNDLE="${1#--bundle=}"; shift ;;
    --diff) DIFF_RANGE="${2:-}"; shift 2 ;;
    --diff=*) DIFF_RANGE="${1#--diff=}"; shift ;;
    --base-sha) BASE_SHA="${2:-}"; shift 2 ;;
    --base-sha=*) BASE_SHA="${1#--base-sha=}"; shift ;;
    --head-sha) HEAD_SHA="${2:-}"; shift 2 ;;
    --head-sha=*) HEAD_SHA="${1#--head-sha=}"; shift ;;
    --expected-sha) EXPECTED_SHA="${2:-}"; shift 2 ;;
    --expected-sha=*) EXPECTED_SHA="${1#--expected-sha=}"; shift ;;
    --approval) APPROVAL_FILE="${2:-}"; shift 2 ;;
    --approval=*) APPROVAL_FILE="${1#--approval=}"; shift ;;
    --repo) REPO_PATH="${2:-}"; shift 2 ;;
    --repo=*) REPO_PATH="${1#--repo=}"; shift ;;
    --artifact-root) ARTIFACT_ROOT="${2:-}"; shift 2 ;;
    --artifact-root=*) ARTIFACT_ROOT="${1#--artifact-root=}"; shift ;;
    --full) FULL=1; shift ;;
    --strict) STRICT=1; shift ;;
    --skip-diff-guard) SKIP_DIFF_GUARD=1; shift ;;
    --preflight) PREFLIGHT=1; shift ;;
    -h|--help)
      echo "Usage: repo-guard-check.sh [--mode gate|diff-guard] [--bundle work|integration|docs|all] [--diff RANGE] [--base-sha SHA] [--head-sha SHA] [--expected-sha SHA] [--approval FILE] [--repo PATH] [--artifact-root PATH] [--full] [--strict] [--skip-diff-guard] [--preflight]"
      exit 0
      ;;
    *)
      fail_infra "unknown argument: $1"
      ;;
  esac
done

GC_OPS="$SCRIPT_DIR/../gc_ops.py"
[ -f "$GC_OPS" ] || fail_infra "gc_ops.py not found at $GC_OPS"
command -v python3 >/dev/null 2>&1 || fail_infra "python3 is required on PATH"
command -v jq >/dev/null 2>&1 || fail_infra "jq is required on PATH"

# Read mode/bundle flags from step bead when invoked under [steps.check].
if [ -n "${GC_BEAD_ID:-}" ] && command -v "${GC_BIN:-gc}" >/dev/null 2>&1; then
  GC_ERR="$(mktemp)"
  trap 'rm -f "$GC_ERR"' EXIT INT TERM HUP
  BEAD_JSON="$(fetch_bead_json "$GC_BEAD_ID" "$GC_ERR")"
  [ -n "$MODE" ] || MODE="$(metadata_value "$BEAD_JSON" "gc.guard.mode")"
  [ -n "$BUNDLE" ] || BUNDLE="$(metadata_value "$BEAD_JSON" "gc.guard.bundle")"
  if [ "$FULL" -eq 0 ] && [ "$(metadata_value "$BEAD_JSON" "gc.guard.full")" = "true" ]; then
    FULL=1
  fi
  if [ "$STRICT" -eq 0 ] && [ "$(metadata_value "$BEAD_JSON" "gc.guard.strict")" = "true" ]; then
    STRICT=1
  fi
  if [ "$SKIP_DIFF_GUARD" -eq 0 ] && [ "$(metadata_value "$BEAD_JSON" "gc.guard.skip_diff_guard")" = "true" ]; then
    SKIP_DIFF_GUARD=1
  fi
  if [ "$PREFLIGHT" -eq 0 ] && [ "$(metadata_value "$BEAD_JSON" "gc.guard.preflight")" = "true" ]; then
    PREFLIGHT=1
  fi
fi

[ -n "$MODE" ] || MODE="gate"
[ -n "$BUNDLE" ] || BUNDLE="work"
case "$MODE" in
  gate|diff-guard) ;;
  *) fail_infra "invalid --mode / gc.guard.mode '$MODE' (expected gate|diff-guard)" ;;
esac

# Resolve checkout, base_sha, live HEAD, and artifact_root via the single fail-closed resolver.
FALLBACK_REPO=""
if [ -z "$REPO_PATH" ]; then
  FALLBACK_REPO="$(resolve_rig_root "$SCRIPT_DIR" 2>/dev/null || true)"
fi

CTX_ARGS=()
[ -n "${GC_BEAD_ID:-}" ] && CTX_ARGS+=(--bead-id "$GC_BEAD_ID")
[ -n "$REPO_PATH" ] && CTX_ARGS+=(--repo "$REPO_PATH")
[ -n "$BASE_SHA" ] && CTX_ARGS+=(--base-sha "$BASE_SHA")
[ -n "$HEAD_SHA" ] && CTX_ARGS+=(--head-sha "$HEAD_SHA")
[ -n "$ARTIFACT_ROOT" ] && CTX_ARGS+=(--artifact-root "$ARTIFACT_ROOT")
[ -n "$FALLBACK_REPO" ] && CTX_ARGS+=(--fallback-repo "$FALLBACK_REPO")
if [ "$BUNDLE" = "integration" ]; then
  CTX_ARGS+=(--scope integration)
fi

# For committed checks (non-preflight, non-explicit-diff, with bead or base/head),
# enforce clean tree + real base + claimed head == live HEAD.
if [ "$PREFLIGHT" -eq 0 ] && [ -z "$DIFF_RANGE" ]; then
  if [ "$MODE" = "gate" ] && { [ -n "${GC_BEAD_ID:-}" ] || [ -n "$BASE_SHA" ] || [ -n "$HEAD_SHA" ]; }; then
    CTX_ARGS+=(--require-clean --require-committed --allow-empty-range)
  elif [ "$MODE" = "diff-guard" ] && { [ -n "$BASE_SHA" ] || [ -n "$HEAD_SHA" ]; }; then
    CTX_ARGS+=(--require-committed --allow-empty-range)
  fi
fi

CHECK_WT_DIFF_GUARD=0
if [ -n "${GC_BEAD_ID:-}" ] || [ -n "$BASE_SHA" ] || [ -n "$HEAD_SHA" ]; then
  CTX_JSON="$(resolve_context_json "$GC_OPS" "${CTX_ARGS[@]}")"
  if [ "$MODE" = "diff-guard" ] && [ "$PREFLIGHT" -eq 0 ] && [ -z "$DIFF_RANGE" ] && [ -z "$BASE_SHA" ] && [ -z "$HEAD_SHA" ]; then
    _ctx_base="$(printf '%s' "$CTX_JSON" | jq -r '.base_sha // ""')"
    _ctx_claimed_head="$(printf '%s' "$CTX_JSON" | jq -r '.claimed_head_sha // ""')"
    if [ -n "$_ctx_base" ] || [ -n "$_ctx_claimed_head" ]; then
      if [ -z "$_ctx_claimed_head" ]; then
        # Baseline steps run before anything is committed, so the live HEAD is the only head to guard.
        CTX_ARGS+=(--head-sha "$(printf '%s' "$CTX_JSON" | jq -r '.live_head_sha // ""')")
      fi
      CTX_JSON="$(resolve_context_json "$GC_OPS" "${CTX_ARGS[@]}" --require-committed --allow-empty-range)"
    fi
  fi
  REPO_PATH="$(printf '%s' "$CTX_JSON" | jq -r '.repo_path // ""')"
  [ -n "$ARTIFACT_ROOT" ] || ARTIFACT_ROOT="$(printf '%s' "$CTX_JSON" | jq -r '.artifact_root // ""')"
  if [ "$PREFLIGHT" -eq 1 ] && [ -z "$DIFF_RANGE" ]; then
    # Explicit working-tree preflight: never pass committed range overrides.
    BASE_SHA=""
    HEAD_SHA=""
  elif [ -z "$DIFF_RANGE" ]; then
    BASE_SHA="$(printf '%s' "$CTX_JSON" | jq -r '.base_sha // ""')"
    HEAD_SHA="$(printf '%s' "$CTX_JSON" | jq -r '.head_sha // ""')"
  fi
  if [ "$MODE" = "diff-guard" ] && [ "$PREFLIGHT" -eq 0 ] && [ -z "$DIFF_RANGE" ] && [ -n "${GC_BEAD_ID:-}" ] && { [ -n "$BASE_SHA" ] || [ -n "$HEAD_SHA" ]; }; then
    CHECK_WT_DIFF_GUARD=1
  fi
fi

if [ -z "$REPO_PATH" ]; then
  REPO_PATH="$(resolve_rig_root "$SCRIPT_DIR")"
fi

ARGS=("$MODE" --repo "$REPO_PATH")
if [ "$MODE" = "gate" ]; then
  ARGS+=(--bundle "$BUNDLE")
  [ -n "$ARTIFACT_ROOT" ] && ARGS+=(--artifact-root "$ARTIFACT_ROOT")
  [ -n "$EXPECTED_SHA" ] && ARGS+=(--expected-sha "$EXPECTED_SHA")
  [ -n "$APPROVAL_FILE" ] && ARGS+=(--approval "$APPROVAL_FILE")
  [ "$FULL" -eq 1 ] && ARGS+=(--full)
  [ "$STRICT" -eq 1 ] && ARGS+=(--strict)
  [ "$SKIP_DIFF_GUARD" -eq 1 ] && ARGS+=(--skip-diff-guard)
else
  [ -n "$EXPECTED_SHA" ] && ARGS+=(--expected-sha "$EXPECTED_SHA")
  [ -n "$APPROVAL_FILE" ] && ARGS+=(--approval "$APPROVAL_FILE")
fi
[ -n "$DIFF_RANGE" ] && ARGS+=(--diff "$DIFF_RANGE")
[ -n "$BASE_SHA" ] && ARGS+=(--base-sha "$BASE_SHA")
[ -n "$HEAD_SHA" ] && ARGS+=(--head-sha "$HEAD_SHA")

OUT=""
RC=0
OUT="$(run_py "$GC_OPS" "${ARGS[@]}" 2>&1)" || RC=$?
if [ "$RC" -eq 0 ] && [ "$CHECK_WT_DIFF_GUARD" -eq 1 ]; then
  WT_ARGS=(diff-guard --repo "$REPO_PATH")
  [ -n "$EXPECTED_SHA" ] && WT_ARGS+=(--expected-sha "$EXPECTED_SHA")
  [ -n "$APPROVAL_FILE" ] && WT_ARGS+=(--approval "$APPROVAL_FILE")
  WT_OUT=""
  WT_RC=0
  WT_OUT="$(run_py "$GC_OPS" "${WT_ARGS[@]}" 2>&1)" || WT_RC=$?
  if [ "$WT_RC" -ne 0 ]; then
    OUT="$WT_OUT"
    RC="$WT_RC"
  fi
fi

case "$RC" in
  0)
    [ -n "$OUT" ] && printf '%s\n' "$OUT"
    exit 0
    ;;
  "$EX_TEMPFAIL")
    fail_infra "gc_ops.py $MODE reported infra error: $(printf '%s' "$OUT" | head -c 500)"
    ;;
  1)
    if [ "$MODE" = "diff-guard" ]; then
      fail_hard "unapproved REQUIREMENTS.md mutation: $(printf '%s' "$OUT" | head -c 400)"
    fi
    emit_digest_and_fail "$MODE" "$OUT" 1
    ;;
  *)
    fail_infra "gc_ops.py $MODE unexpected exit $RC: $(printf '%s' "$OUT" | head -c 500)"
    ;;
esac
