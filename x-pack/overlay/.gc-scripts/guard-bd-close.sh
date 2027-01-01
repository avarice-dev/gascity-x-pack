#!/usr/bin/env sh
# Claude Code PreToolUse hook (Bash):
# Block raw `bd close`/`bd done` / `gc bd close`/`gc bd done` calls without --reason or on uninspectable
# beads, workflow/epic/molecule containers, or beads assigned to another session.
set -eu

SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
# shellcheck source=lib-worker-env.sh
. "$SCRIPT_DIR/lib-worker-env.sh"

INPUT=$(cat || true)

allow_exit() {
  exit 0
}

deny_exit() {
  msg="$1"
  printf '%s\n' "$msg" >&2
  exit 2
}

CMD=$(printf '%s' "$INPUT" | jq -r '.tool_input.command // ""' 2>/dev/null || true)

[ -n "$CMD" ] || allow_exit

# Fast-path: exit immediately with zero python3 spawn unless command may invoke bd close/done.
case "$CMD" in
  *bd*close*|*bd*done*) ;;
  *) allow_exit ;;
esac

# Tokenize like a shell (quotes, newlines, operators, comments, heredocs) and
# extract every `bd close` / `gc bd close` segment.
# Output lines:
#   MISSING_REASON
#   TARGET|<rig-or-dash>|<bead-id>
if ! PARSED=$(PYTHONDONTWRITEBYTECODE=1 python3 - "$CMD" 2>/dev/null <<'PY'
import re, sys

cmd = sys.argv[1]


def tokenize(text):
    """Return (is_operator, value) pairs. Newline is an operator; heredoc bodies are data."""
    tokens, heredocs = [], []
    word, pending = None, None  # pending: a `<<` still waiting for its delimiter
    i, n = 0, len(text)

    def flush():
        nonlocal word, pending
        if word is None:
            return
        if pending is not None:
            if not word.isdigit():  # `$((1<<2))` is a shift, not a heredoc
                heredocs.append((word, pending))
            pending = None
        tokens.append((False, word))
        word = None

    while i < n:
        c = text[i]
        if c == "\\":
            if text[i + 1 : i + 2] != "\n":
                word = (word or "") + text[i + 1 : i + 2]
            i += 2
        elif c == "'":
            end = text.index("'", i + 1)
            word = (word or "") + text[i + 1 : end]
            i = end + 1
        elif c == '"':
            word = word or ""
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\" and text[i + 1 : i + 2] in ("\\", '"', "$", "`", "\n"):
                    i += 1
                    if text[i] == "\n":
                        i += 1
                        continue
                word += text[i]
                i += 1
            if i >= n:
                raise ValueError("unterminated quote")
            i += 1
        elif c in " \t\r":
            flush()
            i += 1
        elif c == "#" and word is None:
            while i < n and text[i] != "\n":
                i += 1
        elif c == "\n":
            flush()
            tokens.append((True, c))
            i += 1
            for delimiter, strip_tabs in heredocs:
                while i < n:
                    end = text.find("\n", i)
                    end = n if end < 0 else end
                    line = text[i:end]
                    i = end + 1
                    if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                        break
            heredocs.clear()
        elif c in ";&|()<>`":
            flush()
            j = i + 1
            if c not in "()`":
                while j < n and text[j] in ";&|<>":
                    j += 1
            op = text[i:j]
            if op == "<<":
                pending = text[j : j + 1] == "-"
                if pending:
                    j += 1
            tokens.append((True, op))
            i = j
        else:
            word = (word or "") + c
            i += 1
    flush()
    return tokens


try:
    tokens = tokenize(cmd)
except ValueError:
    # Unbalanced quoting: inspect every line rather than hide what follows it.
    tokens = []
    for line in cmd.split("\n"):
        tokens += [(False, t.strip("\"'")) for t in line.split()] + [(True, "\n")]

segments, cur, skip_next = [], [], False
for is_op, value in tokens:
    if not is_op:
        if skip_next:
            skip_next = False
        else:
            cur.append(value)
    elif "<" in value or ">" in value:
        # Redirection: neither the descriptor nor the target is an argument.
        if cur and cur[-1].isdigit():
            cur.pop()
        skip_next = True
    else:
        skip_next = False
        if cur:
            segments.append(cur)
            cur = []
if cur:
    segments.append(cur)

# The pack's own spellings of the gc executable.
GC_BIN_RE = re.compile(r"^\$(GC|GC_BIN|\{(GC|GC_BIN)(:?[-=?][^}]*)?\})$")
# Words that may precede the command itself.
PREFIX_WORDS = {"env", "command", "exec", "nohup", "time", "if", "then", "elif", "else", "while", "until", "do", "!", "{"}
SHELL_NAMES = {"sh", "bash", "dash", "zsh", "ksh"}

GC_VAL_FLAGS = {"--city", "--city-name", "--city-url", "--context", "--rig", "--json-schema"}
BD_VAL_FLAGS = {
    "-r", "--reason", "--reason-file", "-m", "--message", "--resolution", "--comment",
    "--rig", "--actor", "--db", "--database", "--session", "--if-revision",
    "-C", "--directory", "-R", "--remote", "--city", "--city-name", "--city-url", "--context",
    "--dolt-auto-commit", "--cpu-profile", "--mem-profile",
}
BD_BOOL_FLAGS = {
    "-f", "--force", "--json", "--cascade", "--continue", "--no-color",
    "-q", "--quiet", "-v", "--verbose", "--readonly", "--sandbox",
    "--global", "--ignore-schema-skew",
}
NICE_VAL_FLAGS = {"-n", "--adjustment"}
XARGS_VAL_FLAGS = {
    "-I", "-i", "-L", "-l", "-n", "-P", "-d", "-s", "-a", "-E", "-e",
    "--replace", "--max-args", "--max-lines", "--max-procs", "--delimiter",
    "--max-chars", "--arg-file", "--eof",
}
SUDO_VAL_FLAGS = {"-u", "-g", "-C", "-D", "-R", "-T", "-h", "-p", "-U", "--user", "--group"}
ENV_VAL_FLAGS = {"-u", "-C", "--unset", "--chdir"}


def _segments_from_text(text):
    try:
        toks = tokenize(text)
    except ValueError:
        toks = []
        for line in text.split("\n"):
            toks += [(False, t.strip("\"'")) for t in line.split()] + [(True, "\n")]
    out, cur, skip_next = [], [], False
    for is_op, value in toks:
        if not is_op:
            if skip_next:
                skip_next = False
            else:
                cur.append(value)
        elif "<" in value or ">" in value:
            if cur and cur[-1].isdigit():
                cur.pop()
            skip_next = True
        else:
            skip_next = False
            if cur:
                out.append(cur)
                cur = []
    if cur:
        out.append(cur)
    return out


work = [(s, False) for s in segments]
max_steps = max(200, len(segments) * 20)
steps = 0
while work and steps < max_steps:
    steps += 1
    seg, via_xargs = work.pop(0)
    i = 0
    unwrapped = False
    # Skip env assignments (KEY=VAL), shell keywords, and command wrappers
    while i < len(seg):
        tok = seg[i]
        base = tok.rsplit("/", 1)[-1]
        if "=" in tok and not tok.startswith("-") and tok.split("=", 1)[0].replace("_", "").isalnum():
            i += 1
        elif tok == "env":
            i += 1
            while i < len(seg) and seg[i].startswith("-"):
                f = seg[i]
                if f in ("-S", "--split-string") and i + 1 < len(seg):
                    nested = _segments_from_text(seg[i + 1])
                    tail = seg[i + 2 :]
                    if nested:
                        if tail:
                            nested[-1] = nested[-1] + tail
                        work = [(n, via_xargs) for n in nested] + work
                    unwrapped = True
                    break
                if f.startswith("--split-string="):
                    nested = _segments_from_text(f.split("=", 1)[1])
                    tail = seg[i + 1 :]
                    if nested:
                        if tail:
                            nested[-1] = nested[-1] + tail
                        work = [(n, via_xargs) for n in nested] + work
                    unwrapped = True
                    break
                if f.startswith("-S") and len(f) > 2:
                    nested = _segments_from_text(f[2:])
                    tail = seg[i + 1 :]
                    if nested:
                        if tail:
                            nested[-1] = nested[-1] + tail
                        work = [(n, via_xargs) for n in nested] + work
                    unwrapped = True
                    break
                if f in ENV_VAL_FLAGS and i + 1 < len(seg):
                    i += 2
                else:
                    i += 1
            if unwrapped:
                break
        elif tok == "nice":
            i += 1
            while i < len(seg) and seg[i].startswith("-"):
                f = seg[i]
                if f in NICE_VAL_FLAGS and i + 1 < len(seg):
                    i += 2
                else:
                    i += 1
        elif tok == "sudo":
            i += 1
            while i < len(seg) and seg[i].startswith("-"):
                f = seg[i]
                if f in SUDO_VAL_FLAGS and i + 1 < len(seg):
                    i += 2
                else:
                    i += 1
        elif tok == "xargs":
            via_xargs = True
            i += 1
            while i < len(seg) and seg[i].startswith("-"):
                f = seg[i]
                if f == "--":
                    i += 1
                    break
                if f in XARGS_VAL_FLAGS and i + 1 < len(seg):
                    i += 2
                else:
                    i += 1
        elif tok == "eval":
            i += 1
            if i < len(seg):
                nested = _segments_from_text(" ".join(seg[i:]))
                work = [(n, via_xargs) for n in nested] + work
            unwrapped = True
            break
        elif base in SHELL_NAMES:
            j = i + 1
            found_c = False
            while j < len(seg) and seg[j].startswith(("-", "+")):
                f = seg[j]
                if f == "--":
                    break
                if f in ("-o", "+o") and j + 1 < len(seg):
                    j += 2
                    continue
                if f.startswith("-") and not f.startswith("--") and "c" in f[1:]:
                    if j + 1 < len(seg):
                        work = [(n, via_xargs) for n in _segments_from_text(seg[j + 1])] + work
                    found_c = True
                    break
                j += 1
            if found_c:
                unwrapped = True
                break
            break
        elif tok in PREFIX_WORDS:
            i += 1
            while i < len(seg) and seg[i].startswith("-"):
                i += 1
        elif tok == "timeout":
            i += 1
            while i < len(seg) and seg[i].startswith("-"):
                i += 1
            i += 1  # duration
        else:
            break
    if unwrapped or i >= len(seg):
        continue

    rig = ""
    head = seg[i].rsplit("/", 1)[-1]
    if GC_BIN_RE.match(seg[i]):
        head = "gc"
    if head == "gc":
        i += 1
        while i < len(seg) and seg[i].startswith("-"):
            f = seg[i]
            if f in GC_VAL_FLAGS and i + 1 < len(seg):
                if f == "--rig":
                    rig = seg[i + 1]
                i += 2
            elif f.startswith("--rig="):
                rig = f.split("=", 1)[1]
                i += 1
            else:
                i += 1
        if i >= len(seg) or seg[i] != "bd":
            continue
        i += 1
    elif head == "bd":
        i += 1
    else:
        continue

    # Parse bd global flags before subcommand
    while i < len(seg) and seg[i].startswith("-"):
        f = seg[i]
        if f in BD_VAL_FLAGS and i + 1 < len(seg):
            if f == "--rig":
                rig = seg[i + 1]
            i += 2
        elif f.startswith("--rig="):
            rig = f.split("=", 1)[1]
            i += 1
        else:
            i += 1

    if i >= len(seg) or seg[i] not in ("close", "done"):
        continue
    i += 1

    has_reason = False
    targets = []
    end_of_opts = False
    while i < len(seg):
        tok = seg[i]
        if not end_of_opts:
            if tok == "--":
                end_of_opts = True
                i += 1
                continue
            if tok in ("-r", "--reason", "--reason-file", "-m", "--message", "--resolution", "--comment"):
                if i + 1 < len(seg) and seg[i + 1].strip():
                    has_reason = True
                i += 2
                continue
            if tok.startswith(("--reason=", "-r=", "--reason-file=", "-m=", "--message=", "--resolution=", "--comment=")):
                val = tok.split("=", 1)[1]
                if val.strip():
                    has_reason = True
                i += 1
                continue
            if tok == "--rig":
                if i + 1 < len(seg):
                    rig = seg[i + 1]
                i += 2
                continue
            if tok.startswith("--rig="):
                rig = tok.split("=", 1)[1]
                i += 1
                continue
            if tok in BD_VAL_FLAGS:
                i += 2
                continue
            if tok.startswith("-") and not tok.startswith("--") and len(tok) > 1:
                short = tok[1:]
                consumed_next = False
                for idx_c, ch in enumerate(short):
                    if ch in ("r", "m"):
                        rest = short[idx_c + 1 :]
                        if rest.startswith("="):
                            if rest[1:].strip():
                                has_reason = True
                        elif rest:
                            if rest.strip():
                                has_reason = True
                        elif i + 1 < len(seg):
                            if seg[i + 1].strip():
                                has_reason = True
                            consumed_next = True
                        break
                    if ch in ("C", "R"):
                        if not short[idx_c + 1 :] and i + 1 < len(seg):
                            consumed_next = True
                        break
                i += 2 if consumed_next else 1
                continue
            if tok in BD_BOOL_FLAGS or tok.startswith("-"):
                i += 1
                continue
        targets.append(tok)
        i += 1

    if not has_reason:
        print("MISSING_REASON")
        sys.exit(0)
    if via_xargs:
        print("UNINSPECTABLE_TARGET")
        sys.exit(0)
    for t in targets:
        print(f"TARGET|{rig or '-'}|{t}")
PY
); then
  deny_exit "BLOCKED: guard-bd-close parser failed while inspecting command. Verify python3 availability and retry."
fi

[ -n "$PARSED" ] || allow_exit

IDS=$(worker_identities)

while IFS='|' read -r kind rig target; do
  [ -n "$kind" ] || continue
  if [ "$kind" = "MISSING_REASON" ]; then
    deny_exit 'BLOCKED: bd close requires --reason "<summary>". Prefer running: "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass|fail|skipped "<summary (>= 15 chars)>"'
  fi
  if [ "$kind" = "UNINSPECTABLE_TARGET" ]; then
    deny_exit 'BLOCKED: xargs bd close passes uninspectable bead IDs on stdin. Pass literal bead IDs directly or run: "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass|fail|skipped "<summary>"'
  fi
  if [ "$kind" = "TARGET" ] && [ -n "$target" ]; then
    INSPECTION_ERROR="BLOCKED: could not inspect bead '$target'. Use the literal bead ID (not a shell variable), and verify store availability before retrying."
    if [ -n "$rig" ] && [ "$rig" != "-" ]; then
      RESPONSE=$(gc_bd --rig "$rig" show "$target" --json 2>/dev/null) || deny_exit "$INSPECTION_ERROR"
    else
      RESPONSE=$(gc_bd show "$target" --json 2>/dev/null) || deny_exit "$INSPECTION_ERROR"
    fi
    INFO=$(printf '%s' "$RESPONSE" | jq -ces --arg target "$target" '
      def optional_string: type == "null" or type == "string";
      select(length == 1) | .[0]
      | if type == "array" then select(length == 1) | .[0] else . end
      | select(type == "object" and .id == $target)
      | select((.issue_type | optional_string) and (.type | optional_string))
      | select((.issue_type // .type) | type == "string" and test("\\S"))
      | select(.assignee | optional_string)
      | select(.metadata | type == "null" or type == "object")
      | select(.metadata["gc.kind"] | optional_string)
      | select(.metadata["gc.root_bead_id"] | optional_string)
      | select(.metadata["gc.step_ref"] | optional_string)
      | select(.metadata["gc.outcome"] | optional_string)
    ' 2>/dev/null) || deny_exit "$INSPECTION_ERROR"
    KIND=$(printf '%s' "$INFO" | jq -r '.metadata["gc.kind"] // ""')
    TYPE=$(printf '%s' "$INFO" | jq -r '(.issue_type // .type // "") | ascii_downcase')
    OWNER=$(printf '%s' "$INFO" | jq -r '.assignee // ""')
    ROOT_BEAD_ID=$(printf '%s' "$INFO" | jq -r '(.metadata["gc.root_bead_id"] // "") | gsub("^\\s+|\\s+$"; "")')
    STEP_REF=$(printf '%s' "$INFO" | jq -r '(.metadata["gc.step_ref"] // "") | gsub("^\\s+|\\s+$"; "")')
    OUTCOME=$(printf '%s' "$INFO" | jq -r '(.metadata["gc.outcome"] // "") | gsub("^\\s+|\\s+$"; "")')

    if [ "$KIND" = "workflow" ] || [ "$TYPE" = "epic" ] || [ "$TYPE" = "molecule" ]; then
      deny_exit "BLOCKED: $target is a container/workflow root ($TYPE/$KIND). Never close it directly; close your assigned step bead via \"\${GC_RIG_ROOT:-\${GC_DIR:-.}}/.gc-scripts/finish-work\"."
    fi
    if [ "$TYPE" != "convoy" ] && { [ -n "$ROOT_BEAD_ID" ] || [ -n "$STEP_REF" ]; } && [ -z "$OUTCOME" ]; then
      deny_exit "BLOCKED: $target is a formula step bead without gc.outcome. Use \"\${GC_RIG_ROOT:-\${GC_DIR:-.}}/.gc-scripts/finish-work\" --outcome pass|fail|skipped \"<summary>\" instead of raw bd close."
    fi
    if [ -n "$OWNER" ]; then
      MATCH=0
      for my_id in $IDS; do
        if [ "$OWNER" = "$my_id" ]; then
          MATCH=1
          break
        fi
      done
      if [ "$MATCH" -eq 0 ]; then
        deny_exit "BLOCKED: $target is assigned to '$OWNER', not this session. Run \"\${GC_RIG_ROOT:-\${GC_DIR:-.}}/.gc-scripts/finish-work\" to close your own bead."
      fi
    fi
  fi
done <<EOF
$PARSED
EOF

allow_exit
