#!/usr/bin/env bash
# Verify uv projects in non-HQ rigs whose pyproject.toml comes with a uv.lock
# or a [tool.uv] table have uv.lock current and the environment synced with it.
# City root (x-pack ops use python3 stdlib) and non-Python repos are skipped.
set -euo pipefail

CITY_DIR="${GC_CITY_PATH:-${GC_CITY:-$(cd "$(dirname "$0")/../../.." && pwd)}}"
GC_BIN="${GC_BIN:-gc}"

fail() {
  printf 'check-uv-env: %s\n' "$1"
  exit 2
}

command -v jq >/dev/null 2>&1 || fail "jq is required on PATH"

# Repos to check: each non-HQ, non-suspended rig path (skip city root).
repos=()
ERR_FILE="$(mktemp)"
trap 'rm -f "$ERR_FILE"' EXIT
if ! RIG_JSON="$("$GC_BIN" --city "$CITY_DIR" rig list --json 2>"$ERR_FILE")"; then
  fail "gc rig list failed: $(head -n 1 "$ERR_FILE")"
fi
if ! RIG_PATHS="$(printf '%s' "$RIG_JSON" | jq -er '
  (.rigs // []) | map(select(.hq != true and .suspended != true) | (.path // empty)) | join("\n")
' 2>"$ERR_FILE")"; then
  fail "failed parsing gc rig list JSON: $(head -n 1 "$ERR_FILE")"
fi
while IFS= read -r rp; do
  [ -n "$rp" ] || continue
  case "$rp" in
    /*) repos+=("$rp") ;;
    *)  repos+=("$CITY_DIR/$rp") ;;
  esac
done <<< "$RIG_PATHS"

fails=0
checked=0
skipped=0
details=()
for root in "${repos[@]}"; do
  name="$(basename "$root")"
  if [ ! -d "$root" ]; then
    details+=("$name: repo directory missing ($root)")
    fails=$((fails + 1)); continue
  fi
  if [ ! -f "$root/pyproject.toml" ] ||
     { [ ! -f "$root/uv.lock" ] && ! grep -qE '^[[:space:]]*\[\[?tool\.uv[].]' "$root/pyproject.toml"; }; then
    skipped=$((skipped + 1))
    continue
  fi
  checked=$((checked + 1))
  if ! command -v uv >/dev/null 2>&1; then
    details+=("$name: uv is required on PATH for this Python uv project")
    fails=$((fails + 1)); continue
  fi
  if ! uv lock --check --project "$root" >/dev/null 2>&1; then
    details+=("$name: uv.lock missing or stale (run uv lock)")
    fails=$((fails + 1)); continue
  fi
  if ! uv sync --check --project "$root" >/dev/null 2>&1; then
    details+=("$name: environment not synced (run uv sync)")
    fails=$((fails + 1))
  fi
done

if [ "$fails" -gt 0 ]; then
  printf 'check-uv-env: %d uv project(s) with broken setup: %s\n' "$fails" "$(IFS='; '; echo "${details[*]}")"
  printf 'Run `uv lock` and `uv sync` in the affected repository.\n'
  exit 2
fi

printf 'check-uv-env: clean (%d uv project(s) ready, %d non-uv repo(s) skipped)\n' "$checked" "$skipped"
