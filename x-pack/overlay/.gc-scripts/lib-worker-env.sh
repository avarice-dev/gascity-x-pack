#!/usr/bin/env sh
# Shared POSIX-sh helper for worker wrappers and hooks.
# Provides:
#   worker_identities       - print all non-empty session identity values in priority order (deduped)
#   gc_bd <args...>         - invoke `gc bd` (fails with exit 127 if gc is missing; never falls back to bare bd),
#                             keeping stdout/stderr separate and stripping `^gc bd: ` banners on --json
#   find_active_step_bead   - print compact JSON for this session's first in_progress non-container step bead
#                             (returns 1 = none, 2 = ambiguous, 3 = query failed)

worker_identities() {
  _seen="|"
  for _id in \
    "${GC_SESSION_ID:-}" \
    "${GC_SESSION_NAME:-}" \
    "${GC_ALIAS:-}" \
    "${BEADS_ACTOR:-}" \
    "${GC_AGENT:-}"; do
    [ -n "$_id" ] || continue
    case "$_seen" in
      *"|${_id}|"*) continue ;;
    esac
    _seen="${_seen}${_id}|"
    printf '%s\n' "$_id"
  done
}

_ensure_valid_cwd() {
  if pwd >/dev/null 2>&1; then
    return 0
  fi
  if [ -n "${GC_DIR:-}" ] && [ -d "${GC_DIR}" ]; then
    cd "${GC_DIR}" || return 1
    return 0
  fi
  echo "ERROR: current working directory no longer exists and GC_DIR is not set" >&2
  return 1
}

gc_bd() {
  _ensure_valid_cwd || return 1
  _is_json=0
  for _arg in "$@"; do
    case "$_arg" in
      --json) _is_json=1 ;;
    esac
  done

  if command -v "${GC_BIN:-gc}" >/dev/null 2>&1; then
    if [ "$_is_json" -eq 1 ]; then
      _out=$("${GC_BIN:-gc}" bd "$@") || return $?
      printf '%s\n' "$_out" | sed '/^gc bd: /d'
    else
      "${GC_BIN:-gc}" bd "$@"
    fi
  else
    echo "ERROR: ${GC_BIN:-gc} not found on PATH" >&2
    return 127
  fi
}

# Bead metadata key and value marking "this claim reported a blocker". The value
# names the session incarnation, so a restarted session never inherits it.
# shellcheck disable=SC2034
BLOCKED_CLAIM_KEY="gc.blocked_claim"

claim_token() {
  printf '%s:%s:%s' "${GC_SESSION_ID:-${GC_SESSION_NAME:-default}}" \
    "${GC_RUNTIME_EPOCH:-0}" "${GC_CONTINUATION_EPOCH:-0}"
}

# Shared runnable-step predicate used by discovery, scale-check, and active-step lookup.
RUNNABLE_STEP_JQ='
  select(((.issue_type // .type // "") | ascii_downcase) as $t |
      ($t != "epic" and $t != "molecule" and $t != "message" and $t != "convoy"))
  | select(((.metadata["gc.kind"] // "") | ascii_downcase) as $k |
      ($k != "workflow" and $k != "scope" and $k != "check" and $k != "fanout"
       and $k != "scope-check" and $k != "workflow-finalize" and $k != "drain"
       and $k != "loop" and $k != "gate" and $k != "ralph" and $k != "retry"
       and $k != "spec"))
'

find_active_step_bead() {
  _ensure_valid_cwd || return 3
  if ! command -v "${GC_BIN:-gc}" >/dev/null 2>&1; then
    echo "lib-worker-env: ${GC_BIN:-gc} not found on PATH" >&2
    return 3
  fi
  _all="[]"
  for _id in $(worker_identities); do
    # Use split-aware `gc beads list` with GC_NO_API=1 for fresh cross-store reads
    # covering city, rig, and relocated .gc/store graph beads (never `gc bd list`).
    if ! _raw=$(GC_NO_API=1 "${GC_BIN:-gc}" beads list --assignee="$_id" --status=in_progress --format=json 2>/dev/null) || [ -z "$_raw" ]; then
      echo "lib-worker-env: in_progress bead query failed for $_id" >&2
      return 3
    fi
    if ! _chunk=$(printf '%s\n' "$_raw" \
      | jq -ec '(if type == "array" then . elif type == "object" and (.beads | type == "array") then .beads else error("expected array") end) | [ .[] | '"$RUNNABLE_STEP_JQ"' ]' 2>/dev/null); then
      echo "lib-worker-env: unreadable bead query result for $_id" >&2
      return 3
    fi
    if ! _all=$(printf '%s\n%s\n' "$_all" "$_chunk" | jq -sc 'add | unique_by(.id)' 2>/dev/null); then
      echo "lib-worker-env: failed merging bead query results" >&2
      return 3
    fi
  done
  _count=$(printf '%s' "$_all" | jq 'length' 2>/dev/null || printf '0')
  if [ "$_count" -eq 1 ]; then
    printf '%s' "$_all" | jq -c '.[0]'
    return 0
  elif [ "$_count" -gt 1 ]; then
    _ids=$(printf '%s' "$_all" | jq -r '[.[].id] | join(", ")')
    echo "lib-worker-env: multiple active step beads assigned to session: $_ids" >&2
    return 2
  fi
  return 1
}
