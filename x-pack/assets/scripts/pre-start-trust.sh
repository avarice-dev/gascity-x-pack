#!/usr/bin/env sh
# Pre-start hook: pre-trust GC_DIR for Claude Code so unattended agents do not
# stall on workspace trust dialogs in new rigs or worktrees.
#
# Every entry is keyed strictly to GC_DIR and only runs for Claude providers.
# Set GC_AUTO_TRUST_PROVIDERS=0 (e.g. in city.toml [workspace.env]) to opt out.
set -eu

[ "${GC_AUTO_TRUST_PROVIDERS:-1}" != "0" ] || exit 0
case "${GC_PROVIDER:-}:${GC_PROVIDER_KIND:-}" in
  claude:*|claude-*:*|*:claude|*:claude-*) ;;
  *) exit 0 ;;
esac

# Require GC_DIR explicitly; never fall back to arbitrary cwd.
DIR="${GC_DIR:-}"
[ -n "$DIR" ] || exit 0
case "$DIR" in
  /*) ;;
  *) exit 0 ;;
esac
mkdir -p "$DIR"
DIR=$(cd "$DIR" && pwd -P)

# Serialize concurrent pool starts using flock (immune to SIGKILL stale locks),
# falling back to mkdir spin-lock only if flock is unavailable.
LOCK_FILE="${HOME}/.gc-pre-start-trust.flock"
LOCK_DIR="${HOME}/.gc-pre-start-trust.lock"
if command -v flock >/dev/null 2>&1; then
  exec 9>"$LOCK_FILE"
  flock -w 10 9 || exit 0
else
  i=0
  while ! mkdir "$LOCK_DIR" 2>/dev/null; do
    i=$((i + 1))
    [ "$i" -lt 100 ] || exit 0
    sleep 0.1
  done
  trap 'rmdir "$LOCK_DIR" 2>/dev/null || true' EXIT
fi

# 1. Claude Code (~/.claude.json and $CLAUDE_CONFIG_DIR/.claude.json if set)
trust_claude_cfg() {
  cfg="$1"
  mkdir -p "$(dirname "$cfg")"
  [ -f "$cfg" ] || printf '{}' > "$cfg"
  tmp=$(mktemp "${cfg}.XXXXXX")
  if jq --arg d "$DIR" '
    .projects = (.projects // {}) |
    .projects[$d] = ((.projects[$d] // {}) + {
      hasTrustDialogAccepted: true,
      hasCompletedProjectOnboarding: true
    })
  ' "$cfg" > "$tmp" && jq empty "$tmp" >/dev/null 2>&1; then
    mv "$tmp" "$cfg"
  else
    rm -f "$tmp"
  fi
}

if [ -n "${CLAUDE_CONFIG_DIR:-}" ]; then
  trust_claude_cfg "${CLAUDE_CONFIG_DIR}/.claude.json"
else
  trust_claude_cfg "${HOME}/.claude.json"
fi
