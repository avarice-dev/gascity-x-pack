#!/usr/bin/env bash
# Shared helper library (v2) for Graph v2 workflow check scripts.
# Pure POSIX/bash + jq + python3 (zero uv dependency; conditionPATH() strips uv).
# Distinguishes infrastructure/runtime unavailability (exit 75, EX_TEMPFAIL)
# from genuine artifact validation failures (exit 1), and retries transient
# bead reads briefly in-script so blips do not consume ralph attempts.

EX_TEMPFAIL=75
DIGEST_MAX_BYTES=3500

CHECK_NAME="${CHECK_NAME:-workflow-check}"

# gc runs step checks with an allowlisted environment: HOME is the city, and
# DOCKER_HOST and XDG_RUNTIME_DIR are dropped, so docker would fall back to the
# rootful socket. Point it at this user's rootless socket when there is one.
if [ -z "${DOCKER_HOST:-}" ]; then
  _docker_sock="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/docker.sock"
  if [ -S "$_docker_sock" ]; then
    export DOCKER_HOST="unix://${_docker_sock}"
  fi
  unset _docker_sock
fi

fail_infra() {
  echo "${CHECK_NAME}: [infra] $*" >&2
  exit "$EX_TEMPFAIL"
}

fail_artifact() {
  echo "${CHECK_NAME}: $*" >&2
  exit 1
}

# Stamp gc.failure_class=hard + gc.failure_reason on the active bead and exit 1
# so Ralph loops stop immediately on unrecoverable deterministic failures.
fail_hard() {
  local reason="$*"
  if [ -n "${GC_BEAD_ID:-}" ] && command -v "${GC_BIN:-gc}" >/dev/null 2>&1; then
    "${GC_BIN:-gc}" bd update "$GC_BEAD_ID" \
      --set-metadata "gc.failure_class=hard" \
      --set-metadata "gc.failure_reason=${reason:0:500}" >/dev/null 2>&1 || true
  fi
  echo "${CHECK_NAME}: [hard] ${reason}" >&2
  exit 1
}

require_check_env() {
  [ -n "${GC_BEAD_ID:-}" ] || fail_infra "GC_BEAD_ID is required"
  for _bin in "$@"; do
    command -v "$_bin" >/dev/null 2>&1 || fail_infra "$_bin is required on PATH"
  done
}

# Resolve rig/repository root safely inside [steps.check] ConditionEnv where
# GC_RIG_ROOT and GC_DIR may be unset. Order:
#   GC_RIG_ROOT -> GC_BEADS_SCOPE_ROOT -> GC_STORE_PATH -> GC_DIR -> $SCRIPT_DIR/../../..
# Never falls back to GC_WORK_DIR or $(pwd).
resolve_rig_root() {
  local script_dir="${1:-${SCRIPT_DIR:-}}" candidate=""
  for candidate in \
    "${GC_RIG_ROOT:-}" \
    "${GC_BEADS_SCOPE_ROOT:-}" \
    "${GC_STORE_PATH:-}" \
    "${GC_DIR:-}"; do
    if [ -n "$candidate" ] && [ -d "$candidate" ]; then
      # If GC_STORE_PATH points inside .beads or .gc, step up to the repo/rig root.
      case "$candidate" in
        */.beads|*/.beads/*)
          candidate="${candidate%%/.beads*}"
          ;;
        */.gc|*/.gc/*)
          candidate="${candidate%%/.gc*}"
          ;;
      esac
      if [ -n "$candidate" ] && [ -d "$candidate" ]; then
        printf '%s\n' "$candidate"
        return 0
      fi
    fi
  done
  if [ -n "$script_dir" ]; then
    local base_dir="" rel_up=""
    # Avoid returning a pack source directory when invoked from overlay/.gc-scripts[/checks].
    case "$script_dir" in
      */overlay/.gc-scripts|*/overlay/.gc-scripts/*)
        fail_infra "cannot infer rig root from pack source path ($script_dir); set GC_RIG_ROOT/GC_BEADS_SCOPE_ROOT/GC_STORE_PATH/GC_DIR"
        ;;
    esac
    base_dir="$(basename -- "$script_dir")"
    case "$base_dir" in
      checks)
        rel_up="../.."
        ;;
      .gc-scripts)
        rel_up=".."
        ;;
      *)
        rel_up="../../.."
        ;;
    esac
    candidate="$(CDPATH='' cd -- "$script_dir/$rel_up" 2>/dev/null && pwd)" || candidate=""
    if [ -n "$candidate" ] && { [ -d "$candidate/.gc" ] || [ -d "$candidate/.beads" ] || [ -d "$candidate/.git" ]; }; then
      printf '%s\n' "$candidate"
      return 0
    fi
  fi
  fail_infra "could not resolve rig root from GC_RIG_ROOT/GC_BEADS_SCOPE_ROOT/GC_STORE_PATH/GC_DIR"
}

resolve_artifact_path() {
  local p="$1" base="${2:-${REPO_ROOT:-}}"
  case "$p" in
    /*) printf '%s\n' "$p" ;;
    *)
      if [ -z "$base" ]; then
        base="$(resolve_rig_root)"
      fi
      printf '%s\n' "${base%/}/$p"
      ;;
  esac
}

# Run a GC operational Python script directly via python3 (zero uv).
run_py() {
  local script="$1" rc=0
  shift
  command -v python3 >/dev/null 2>&1 || fail_infra "python3 is required on PATH"
  PYTHONDONTWRITEBYTECODE=1 python3 "$script" "$@" || rc=$?
  return "$rc"
}

run_check_validator() {
  local validator="$1" rc=0
  shift
  run_py "$validator" "$@" || rc=$?
  case "$rc" in
    0|1) return "$rc" ;;
    "$EX_TEMPFAIL") fail_infra "validator $(basename "$validator") reported infra error (exit $rc)" ;;
    *) fail_infra "validator $(basename "$validator") failed to run (exit $rc)" ;;
  esac
}

# Write full output to $ARTIFACT_ROOT/checks/<name>-<bead>-iter<N>.log and emit a
# <= 3,500 byte digest to stderr (staying safely under v1.5.1 MaxOutputBytes=4096).
emit_digest_and_fail() {
  local name="$1" full_text="$2" exit_code="${3:-1}"
  local attempt="${GC_ITERATION:-${ATTEMPT:-0}}"
  local subj="${GC_BEAD_ID:-local}"
  subj="${subj//[^A-Za-z0-9._-]/_}"
  local log_dir="${ARTIFACT_ROOT:-${TMPDIR:-/tmp}}/checks"
  local log_file=""
  mkdir -p "$log_dir" 2>/dev/null || log_dir="${TMPDIR:-/tmp}"
  log_file="${log_dir}/${name}-${subj}-iter${attempt}.log"
  printf '%s\n' "$full_text" > "$log_file" 2>/dev/null || log_file=""

  local byte_len header="" footer="" budget="$DIGEST_MAX_BYTES"
  byte_len="$(printf '%s' "$full_text" | wc -c | tr -d ' ')"
  header="${CHECK_NAME}: ${name} failed (exit ${exit_code})"
  if [ -n "$log_file" ]; then
    footer="[full output: ${log_file} (${byte_len} bytes)]"
  fi
  budget=$(( DIGEST_MAX_BYTES - ${#header} - ${#footer} - 16 ))
  if [ "$budget" -lt 200 ]; then
    budget=200
  fi

  printf '%s\n' "$header" >&2
  if [ "$byte_len" -le "$budget" ]; then
    printf '%s\n' "$full_text" >&2
  else
    printf '%s\n' "$full_text" | head -c "$budget" >&2
    printf '\n... [truncated %s bytes]\n' "$(( byte_len - budget ))" >&2
  fi
  if [ -n "$footer" ]; then
    printf '%s\n' "$footer" >&2
  fi
  exit "$exit_code"
}

fetch_bead_json() {
  local bead_id="$1"
  local err_file="$2"
  local out="" attempt
  for attempt in 1 2 3; do
    if out="$("${GC_BIN:-gc}" bd show "$bead_id" --json 2>"$err_file")" && [ -n "$out" ]; then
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

# Resolve work_dir from step bead -> root bead -> unwrapped source anchor bead
# (gc.source_anchor_id or gc.input_convoy_id -> gc.drain_member_id).
# Usage: resolve_anchor_work_dir "$BEAD_JSON" "$ROOT_JSON" "$GC_ERR"
resolve_anchor_work_dir() {
  local bead_json="$1" root_json="$2" err_file="$3"
  local wd="" anchor_id="" input_convoy="" convoy_json="" synth_kind="" anchor_json=""

  wd="$(metadata_value "$bead_json" "gc.work_dir")"
  [ -n "$wd" ] || wd="$(metadata_value "$bead_json" "work_dir")"
  if [ -n "$wd" ]; then
    printf '%s\n' "$wd"
    return 0
  fi

  wd="$(metadata_value "$root_json" "gc.work_dir")"
  [ -n "$wd" ] || wd="$(metadata_value "$root_json" "work_dir")"
  if [ -n "$wd" ]; then
    printf '%s\n' "$wd"
    return 0
  fi

  anchor_id="$(metadata_value "$root_json" "gc.source_anchor_id")"
  if [ -z "$anchor_id" ]; then
    input_convoy="$(metadata_value "$root_json" "gc.input_convoy_id")"
    if [ -n "$input_convoy" ]; then
      convoy_json="$(fetch_bead_json "$input_convoy" "$err_file")"
      synth_kind="$(metadata_value "$convoy_json" "gc.synthetic_kind")"
      if [ "$synth_kind" = "drain-unit-convoy" ]; then
        anchor_id="$(metadata_value "$convoy_json" "gc.drain_member_id")"
      else
        anchor_id="$input_convoy"
      fi
    fi
  fi

  if [ -n "$anchor_id" ]; then
    anchor_json="$(fetch_bead_json "$anchor_id" "$err_file")"
    wd="$(metadata_value "$anchor_json" "gc.work_dir")"
    [ -n "$wd" ] || wd="$(metadata_value "$anchor_json" "work_dir")"
    if [ -n "$wd" ]; then
      printf '%s\n' "$wd"
      return 0
    fi
  fi
  return 0
}

# 4-leg federated molecule member reader using `gc ready` (never `gc bd list --metadata-field`).
# Runs all 4 status legs concurrently and fails closed if any leg fails.
gmol_ready() {
  local root="$1" tmp st rc=0
  [ -n "$root" ] || { echo "gmol_ready: root bead id is required" >&2; return 1; }
  tmp="$(mktemp -d)" || return 1
  for st in open in_progress blocked closed; do
    { "${GC_BIN:-gc}" ready --metadata-field "gc.root_bead_id=$root" --status "$st" --limit 0 --json \
        >"$tmp/$st.json" || printf '%s\n' "$st" >>"$tmp/failed"; } &
  done
  wait
  if [ -s "$tmp/failed" ]; then
    echo "gmol_ready: gc ready failed for status: $(tr '\n' ' ' <"$tmp/failed")" >&2
    rc=1
  fi
  if [ "$rc" -eq 0 ]; then
    jq -es 'if length == 4 and all(.[]; type == "array") then (add // [] | unique_by(.id)) else error("expected 4 arrays") end' "$tmp"/*.json || rc=1
  fi
  rm -rf "$tmp"
  return "$rc"
}

# Resolve execution context via the single formula-agnostic gc_ops.py resolve-context helper.
# Separates stderr from stdout so Python warnings never corrupt JSON stdout, and maps
# unexpected exit codes (e.g. argparse exit 2) to EX_TEMPFAIL (75).
# Usage: resolve_context_json "$GC_OPS" [resolve-context args...]
resolve_context_json() {
  local gc_ops="$1"
  shift
  local err_file out="" rc=0
  err_file="$(mktemp)"
  out="$(run_py "$gc_ops" resolve-context "$@" 2>"$err_file")" || rc=$?
  local err_msg=""
  [ -s "$err_file" ] && err_msg="$(head -c 500 "$err_file" | tr '\n' ' ')"
  rm -f "$err_file"
  case "$rc" in
    0)
      printf '%s\n' "$out"
      return 0
      ;;
    1)
      fail_artifact "${err_msg:-$(printf '%s' "$out" | head -c 500)}"
      ;;
    "$EX_TEMPFAIL")
      fail_infra "resolve-context infra error: ${err_msg:-$(printf '%s' "$out" | head -c 500)}"
      ;;
    *)
      fail_infra "resolve-context unexpected exit $rc: ${err_msg:-$(printf '%s' "$out" | head -c 500)}"
      ;;
  esac
}

# Safely skip one or more step beads without triggering worker scale-up or leaving
# stray hold:mayor labels (doctor_hold_label_routed_to.go safe).
# Runs in a subshell to avoid clobbering caller EXIT traps, preserves pre-existing
# hold:mayor labels, and stamps gc.outcome before bd close --force so scope-check
# never observes a closed bead without gc.outcome.
# Optional caller env:
#   BATCH_SKIP_META_ARGS (newline-separated key=value pairs)
#   BATCH_SKIP_OUTCOME   (defaults to "skipped"; e.g. "pass" for close-anchor)
# Usage: batch_skip_beads "<reason>" <bead_id> [<bead_id>...]
batch_skip_beads() {
  local reason="$1"
  shift
  [ "$#" -gt 0 ] || return 0
  (
    set -euo pipefail
    local gc_bin="${GC_BIN:-gc}"
    local skip_outcome="${BATCH_SKIP_OUTCOME:-skipped}"
    local held_ids=()
    local id kv show_out has_hold release_failed=0

    _batch_skip_release_holds() {
      local hid attempt released
      local to_release=("${held_ids[@]+"${held_ids[@]}"}")
      held_ids=()
      for hid in "${to_release[@]+"${to_release[@]}"}"; do
        released=0
        for attempt in 1 2 3; do
          if "$gc_bin" bd update "$hid" --remove-label "hold:mayor" >/dev/null 2>&1; then
            released=1
            break
          fi
          [ "$attempt" -eq 3 ] || sleep 1
        done
        if [ "$released" -ne 1 ]; then
          echo "${CHECK_NAME}: batch_skip_beads: failed to release hold:mayor on $hid after 3 attempts" >&2
          release_failed=1
        fi
      done
    }
    trap '_batch_skip_release_holds' EXIT
    trap 'trap - EXIT; _batch_skip_release_holds; exit 130' INT
    trap 'trap - EXIT; _batch_skip_release_holds; exit 143' TERM
    trap 'trap - EXIT; _batch_skip_release_holds; exit 129' HUP

    local extra_meta=()
    if [ -n "${BATCH_SKIP_META_ARGS:-}" ]; then
      while IFS= read -r kv; do
        [ -n "$kv" ] && extra_meta+=(--set-metadata "$kv")
      done <<< "$BATCH_SKIP_META_ARGS"
    fi

    local rc=0 hold_state=""
    for id in "$@"; do
      [ -n "$id" ] || continue
      has_hold=0
      if ! show_out="$("$gc_bin" bd show "$id" --json 2>/dev/null)" || [ -z "$show_out" ]; then
        echo "${CHECK_NAME}: batch_skip_beads: failed to inspect existing labels on $id" >&2
        rc=1
        continue
      fi
      if ! hold_state="$(printf '%s' "$show_out" | jq -esr '
        if length == 1 then .[0] else error("expected single JSON value") end
        | if type == "array" then
            if length == 1 then .[0] else error("expected single bead object") end
          else . end
        | if type != "object" then error("expected bead object") else . end
        | if ((.id // null) | type) != "string" or (.id == "") then error("missing bead id") else . end
        | if (.labels == null or (.labels | type == "array")) then (.labels // []) else error("expected labels array or null") end
        | if all(.[]; type == "string") then
            if (index("hold:mayor") != null) then "true" else "false" end
          else error("expected string labels") end
      ' 2>/dev/null)"; then
        echo "${CHECK_NAME}: batch_skip_beads: malformed bd show JSON for $id" >&2
        rc=1
        continue
      fi
      if [ "$hold_state" = "true" ]; then
        has_hold=1
      fi
      if [ "$has_hold" -eq 0 ]; then
        if "$gc_bin" bd update "$id" --add-label "hold:mayor" >/dev/null; then
          held_ids+=("$id")
        else
          echo "${CHECK_NAME}: batch_skip_beads: failed to add hold:mayor on $id" >&2
          rc=1
          continue
        fi
      fi
      if ! "$gc_bin" bd update "$id" \
          --set-metadata "gc.outcome=$skip_outcome" \
          --set-metadata "gc.skip_reason=${reason:0:500}" \
          "${extra_meta[@]+"${extra_meta[@]}"}" >/dev/null; then
        echo "${CHECK_NAME}: batch_skip_beads: failed to stamp outcome before close on $id" >&2
        rc=1
        continue
      fi
      if ! "$gc_bin" bd close "$id" --force --reason "$reason" >/dev/null; then
        echo "${CHECK_NAME}: batch_skip_beads: failed to close $id" >&2
        rc=1
      fi
    done

    _batch_skip_release_holds
    trap - EXIT INT TERM HUP
    if [ "$release_failed" -ne 0 ]; then
      exit 1
    fi
    exit "$rc"
  )
}
