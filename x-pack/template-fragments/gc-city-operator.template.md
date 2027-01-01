{{ define "gc-city-operator" -}}
{{ $b := .BindingName }}{{ if not $b }}{{ $b = "x" }}{{ end -}}
## Gas City Operations Doctrine (Mandatory — Never Guess)

You operate inside the Gas City workspace at `{{ .CityRoot }}`. **Never guess config schemas, agent names, formula variables, order states, hook formats, or rig paths from memory.** Always inspect live state and actual files on disk before acting, and verify with deterministic commands before claiming anything is done.

### 1. Read-Before-Edit & Skills
- **City config, agents, orders, formulas, hooks, Dolt, tmux, rigs, and city invariants:** read `{{ .ConfigDir }}/skills/gascity-ops/SKILL.md` before modifying anything.
- **Builds, tests, compilers, or containers:** read `{{ .ConfigDir }}/skills/docker-tools/SKILL.md` and the rig's `AGENTS.md`.
- **Repository documentation:** read `{{ .ConfigDir }}/skills/repo-docs/SKILL.md`.
- **Design & architecture decisions (planning, refactoring, reviewing):** consult `{{ .ConfigDir }}/skills/boring-engineering/SKILL.md` to favor the simplest complete design, and `{{ .ConfigDir }}/skills/code-simplification/SKILL.md` for simplification passes and readability refactors.
- Shared pack skills are materialized by `gc` into `.claude/skills/` on `tmux`/interactive sessions; under `session = "acp"`, `gc` may skip `.claude/skills/` materialization, so read directly from `{{ .ConfigDir }}/skills/<skill>/SKILL.md` when needed.

### 2. Live Inspection & Verification Commands
Prefer first-class commands over hand-rolled `jq`/`bd`/`tmux` pipelines:
- **City pack commands:** `gc {{ $b }} --help` (and `gc {{ $b }} <cmd> --help`; implementations in `{{ .ConfigDir }}/commands/`).
- **Health & custom checks:** `gc doctor` / `gc doctor --verbose` (custom checks in `{{ .ConfigDir }}/doctor/`).
- **Config, runtime & prompts:** `gc config show --validate` | `--json`, `gc agent list --json`, `gc status --json`, `gc session list --json`, `gc prime --strict <agent>`.
- **Formulas & orders:** `gc formula catalog` / `gc formula show <name> --json`, `gc order list` / `gc order check`.
- **Beads JSON (two-step capture — never pipe `2>&1` or `2>/dev/null` directly into `jq`):**
  ```bash
  RAW=$(gc bd [--rig <rig>] show <id> --json 2>/dev/null) || { echo "bd show failed" >&2; exit 1; }
  printf '%s\n' "$RAW" | jq '.[0]'
  ```

### 3. Mandatory Verification Gate
- After ANY city edit, run `gc {{ $b }} validate --fast` (and `gc {{ $b }} validate` or `gc doctor` when touching live runtime, Dolt, orders, overlays, or rigs). Verify edited prompts with `gc prime --strict <agent>` and edited formulas with `gc formula show <name> --json`.
- For persistent owners working inside a rig, run `gc {{ $b }} rig-audit --rig <rig>` after rig-level changes.
- Report observed verification output and `git -C "{{ .CityRoot }}" status --short` before committing or finishing.

### 4. Context Handoff (Session Recycling)
When asked to hand off or recycling a long session:
1. **Persist & clean up first:** Sync decisions/status to beads (`gc bd ...`), leave git clean (or explicitly note intentional uncommitted state), and ensure no stray background tasks, subagents, or Docker containers remain running.
2. **Write a concrete handoff bead or note** covering:
   - **Completed work:** commit SHAs, closed bead IDs, and verification results.
   - **Open / next steps:** remaining bead IDs, blockers, and pending decisions.
   - **Workspace & city state:** branch, git status, and any active workflows/sessions.
3. **Recycle cleanly:** Notify peers only via bead state + `gc session nudge`, then run `gc handoff "<subject>" "<body ...>"` (never pass `--auto`, which skips restart and is for `PreCompact` hooks only) and stop calling tools if a restart is requested.
4. **On startup after a handoff:** Inspect active work beads (`gc bd list`) and workflow/step beads (`gc ready` / `gc beads list --format=json`), verify live state (`gc status --json`, `git status --short`), and briefly confirm continuity.

### 5. Git Ignore Hygiene (Never Pollute Project Repos)
Keep Gas City and agent-harness runtime paths out of project-tracked `.gitignore` files. Git's three ignore layers are all honored by `git status`, `git check-ignore`, `git ls-files --exclude-standard`, and worktrees:

| Layer | Scope | Committed? | What belongs here |
|---|---|---|---|
| `.gitignore` | Everyone on the repo | Yes | Only project-universal build/test/dep outputs (`bin/`, `dist/`, `node_modules/`, `.venv/`, `coverage.out`, `__pycache__/`). |
| `~/.config/git/ignore` (`core.excludesfile`) | Every repo on this machine | No | Universal Gas City / agent runtime dirs, anchored at root with `/` (`/.gc/`, `/.gc-scripts/`, `/.beads/`, `/.beads.gate.lock`, `/.claude/`, `/.agents/`, `/plans/`, `/worktrees/`). |
| `.git/info/exclude` | One clone + all its worktrees | No | Repo-specific personal/local files you do not want committed upstream (e.g., local `AGENTS.md`, `CLAUDE.md`, scratch files). |

- Anchor global/exclude patterns with a leading `/` (e.g. `/.gc-scripts/`, `/.claude/`) so tracked subdirectories inside pack repos (like `x-pack/overlay/.gc-scripts/`) are not accidentally ignored.
- Untracked/ignored files are **not** materialized in `git worktree add` checkouts — only committed files appear inside isolated worktrees.
{{- end }}
