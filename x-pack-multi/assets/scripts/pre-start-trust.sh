#!/usr/bin/env sh
# Pre-start hook: pre-trust GC_DIR for the session's own provider so unattended
# agents do not stall on workspace trust dialogs in new rigs or worktrees.
#
# Every entry is keyed strictly to GC_DIR and only the provider named by
# GC_PROVIDER (claude, codex or antigravity) is touched; an existing Codex
# trust_level (including "untrusted") is never changed. Set
# GC_AUTO_TRUST_PROVIDERS=0 (e.g. in city.toml [workspace.env]) to opt out.
set -eu

[ "${GC_AUTO_TRUST_PROVIDERS:-1}" != "0" ] || exit 0
case "${GC_PROVIDER:-}" in
  claude|codex|antigravity) PROVIDER="$GC_PROVIDER" ;;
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

if [ "$PROVIDER" = claude ]; then
  if [ -n "${CLAUDE_CONFIG_DIR:-}" ]; then
    trust_claude_cfg "${CLAUDE_CONFIG_DIR}/.claude.json"
  else
    trust_claude_cfg "${HOME}/.claude.json"
  fi
fi

# 2. Antigravity CLI (~/.gemini/antigravity-cli/settings.json)
AGY_DIR="${HOME}/.gemini/antigravity-cli"
AGY_CFG="${AGY_DIR}/settings.json"
if [ "$PROVIDER" = antigravity ] && [ -d "$AGY_DIR" ]; then
  [ -f "$AGY_CFG" ] || printf '{}' > "$AGY_CFG"
  tmp=$(mktemp "${AGY_CFG}.XXXXXX")
  if jq --arg d "$DIR" '
    .trustedWorkspaces = (((.trustedWorkspaces // []) + [$d]) | unique)
  ' "$AGY_CFG" > "$tmp" && jq empty "$tmp" >/dev/null 2>&1; then
    chmod 600 "$tmp" && mv "$tmp" "$AGY_CFG"
  else
    rm -f "$tmp"
  fi
fi

# 3. Codex CLI (${CODEX_HOME:-~/.codex}/config.toml project trust — in-place update + TOML parse validation)
CODEX_DIR="${CODEX_HOME:-${HOME}/.codex}"
CODEX_CFG="${CODEX_DIR}/config.toml"
if [ "$PROVIDER" = codex ] && [ -d "$CODEX_DIR" ]; then
  if ! PYTHONDONTWRITEBYTECODE=1 uv run --no-project python - "$CODEX_CFG" "$DIR" <<'PY'
import os
import re
import sys
import tempfile
import tomllib
from pathlib import Path

cfg_path = Path(sys.argv[1])
target_dir = sys.argv[2]
text = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else ""
try:
    parsed = tomllib.loads(text) if text.strip() else {}
except Exception:
    sys.exit(0)

projects = parsed.get("projects") or {}
existing_entry = projects.get(target_dir) if isinstance(projects, dict) else None
# Any recorded decision, including "untrusted", belongs to the user.
if isinstance(existing_entry, dict) and "trust_level" in existing_entry:
    sys.exit(0)

escaped = target_dir.replace("\\", "\\\\").replace('"', '\\"')
lines = text.splitlines(keepends=True)

# Find an existing [projects."<target_dir>"] or [projects.'<target_dir>'] table header.
header_idx = None
table_re = re.compile(r"^\s*\[(.+)\]\s*(?:#.*)?$")
for idx, line in enumerate(lines):
    m = table_re.match(line)
    if not m:
        continue
    # Parse just this header via tomllib to match exact TOML key semantics.
    try:
        hdr_parsed = tomllib.loads(f"[{m.group(1)}]\n")
    except Exception:
        continue
    hdr_projects = hdr_parsed.get("projects")
    if isinstance(hdr_projects, dict) and list(hdr_projects.keys()) == [target_dir]:
        header_idx = idx
        break

if header_idx is not None:
    # The table has no trust_level yet, so add one right after its header.
    if not lines[header_idx].endswith("\n"):
        lines[header_idx] += "\n"
    lines.insert(header_idx + 1, 'trust_level = "trusted"\n')
    new_text = "".join(lines)
elif isinstance(existing_entry, dict):
    # Table exists via dotted/inline syntax we shouldn't duplicate; refuse to corrupt TOML.
    sys.exit(0)
else:
    sep = "" if (not text or text.endswith("\n")) else "\n"
    block = f'{sep}\n[projects."{escaped}"]\ntrust_level = "trusted"\n'
    new_text = text + block

# Parse-validate resulting TOML before atomic replacement.
try:
    validated = tomllib.loads(new_text)
    if validated.get("projects", {}).get(target_dir, {}).get("trust_level") != "trusted":
        sys.exit(0)
except Exception:
    sys.exit(0)

fd, tmp = tempfile.mkstemp(dir=str(cfg_path.parent), prefix=".config.toml.", suffix=".tmp")
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(new_text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, cfg_path)
except Exception:
    try:
        os.unlink(tmp)
    except OSError:
        pass
    raise
PY
  then
    echo "pre-start-trust: warning: failed updating Codex trust in $CODEX_CFG" >&2
  fi
fi
