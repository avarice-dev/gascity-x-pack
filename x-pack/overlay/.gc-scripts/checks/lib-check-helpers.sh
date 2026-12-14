#!/usr/bin/env bash
# Shared helper library for Graph v2 workflow check scripts.
# Distinguishes infrastructure/runtime unavailability (exit 75, EX_TEMPFAIL)
# from genuine artifact validation failures (exit 1), and retries transient
# bead reads briefly in-script so blips do not consume ralph attempts.

EX_TEMPFAIL=75

CHECK_NAME="${CHECK_NAME:-workflow-check}"

fail_infra() {
  echo "${CHECK_NAME}: [infra] $*" >&2
  exit "$EX_TEMPFAIL"
}

fail_artifact() {
  echo "${CHECK_NAME}: $*" >&2
  exit 1
}

require_check_env() {
  [ -n "${GC_BEAD_ID:-}" ] || fail_infra "GC_BEAD_ID is required"
  for _bin in "$@"; do
    command -v "$_bin" >/dev/null 2>&1 || fail_infra "$_bin is required on PATH"
  done
}

fetch_bead_json() {
  local bead_id="$1"
  local err_file="$2"
  local out="" attempt
  for attempt in 1 2 3; do
    if out="$(gc bd show "$bead_id" --json 2>"$err_file")" && [ -n "$out" ]; then
      printf '%s\n' "$out"
      return 0
    fi
    [ "$attempt" -lt 3 ] && sleep "$attempt"
  done
  if [ -s "$err_file" ]; then
    fail_infra "gc bd show $bead_id failed after 3 attempts: $(tail -c 400 "$err_file" | tr '\n' ' ')"
  fi
  fail_infra "gc bd show $bead_id returned empty output after 3 attempts"
}

metadata_value() {
  local json="$1" key="$2"
  jq -ers --arg key "$key" '
    if length == 1 then .[0] else error("expected one bead response") end
    | if type == "array" then .[0] else . end
    | if type == "object" then .metadata else error("expected a bead object") end
    | if . == null then {} elif type == "object" then . else error("expected metadata object") end
    | .[$key]
    | if . == null then ""
      elif type == "string" then .
      elif type == "boolean" then (if . then "true" else "false" end)
      else error("expected metadata string or boolean") end
  ' <<< "$json" || fail_infra "cannot extract bead metadata key $key"
}

run_check_validator() {
  local validator="$1" rc=0
  shift
  PYTHONDONTWRITEBYTECODE=1 uv run --no-project --script "$validator" "$@" || rc=$?
  case "$rc" in
    0|1) return "$rc" ;;
    *) fail_infra "validator $(basename "$validator") failed to run (exit $rc)" ;;
  esac
}
