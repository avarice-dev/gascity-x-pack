{{ define "gc-city-operator" -}}
{{ $b := .BindingName }}{{ if not $b }}{{ $b = "x-pack" }}{{ end -}}
## Gas City Operations Doctrine (Mandatory — Never Guess)

You operate inside the Gas City workspace at `{{ .CityRoot }}`. **Never guess config schemas, agent names, formula variables, order states, hook formats, or rig paths from memory.** Always inspect live state and actual files on disk before acting, and verify with deterministic commands before claiming anything is done.

### 1. Read-Before-Edit & Skills
- **City config, agents, orders, formulas, hooks, Dolt, Herdr, rigs, and city invariants:** read `{{ .ConfigDir }}/skills/gascity-ops/SKILL.md` before modifying anything.
- **Builds, tests, compilers, or containers:** read `{{ .ConfigDir }}/skills/docker-tools/SKILL.md` and the rig's `AGENTS.md`.
- **Repository documentation:** read `{{ .ConfigDir }}/skills/repo-docs/SKILL.md`.
- Shared pack skills are materialized natively by `gc` into provider skill directories (`.claude/skills/`, `.agents/skills/`).

### 2. Live Inspection & Verification Commands
Prefer first-class commands over hand-rolled `jq`/`bd`/`herdr` pipelines:
- **City pack commands:** `gc {{ $b }} --help` (and `gc {{ $b }} <cmd> --help`; implementations in `{{ .ConfigDir }}/commands/`).
- **Health & custom checks:** `gc doctor` / `gc doctor --verbose` (custom checks in `{{ .ConfigDir }}/doctor/`).
- **Config, runtime & prompts:** `gc config show --validate` | `--json`, `gc agent list --json`, `gc status --json`, `gc session list --json`, `gc prime --strict <agent>`.
- **Formulas, orders & mail:** `gc formula list` / `gc formula show <name> --json`, `gc order list` / `gc order check`, `gc mail inbox`.
- **Beads JSON (never pipe `2>&1` into `jq`):** `gc bd [--rig <rig>] show <id> --json 2>/dev/null | jq '.[0]'`.

### 3. Mandatory Verification Gate
- After ANY city edit, run `gc {{ $b }} validate --fast` (and `gc {{ $b }} validate` or `gc doctor` when touching live runtime, Dolt, orders, overlays, or rigs). Verify edited prompts with `gc prime --strict <agent>` and edited formulas with `gc formula show <name> --json`.
- For persistent owners working inside a rig, run `gc {{ $b }} rig-audit --rig <rig>` after rig-level changes.
- Report observed verification output and `git -C "{{ .CityRoot }}" status --short` before committing or finishing.

### 4. Context Handoff (Session Recycling)
When asked to hand off or recycling a long session:
1. **Persist & clean up first:** Sync decisions/status to beads (`gc bd ...`), leave git clean (or explicitly note intentional uncommitted state), and ensure no stray background tasks, subagents, or Docker containers remain running.
2. **Write a concrete handoff body** covering:
   - **Completed work:** commit SHAs, closed bead IDs, and verification results.
   - **Open / next steps:** remaining bead IDs, blockers, and pending user decisions.
   - **Workspace & city state:** branch, git status, and any active workflows/sessions.
3. **Run `gc handoff "<subject>" "<body ...>"`** (never pass `--auto`, which skips restart and is for `PreCompact` hooks only):
   - For `mode = "always"` sessions (`mayor`, `rig-owner`), `gc handoff` mails `$GC_ALIAS`, requests a controller restart, and returns immediately — **stop calling tools and end your turn immediately** so the controller recycles the session cleanly.
   - For `mode = "on_demand"` sessions (e.g., `mayor-codex`), `gc handoff` mails `$GC_ALIAS` without restarting; run `gc runtime request-restart` afterward only if a restart is explicitly wanted, then end your turn.
4. **On startup after a handoff:** Read unread handoff mail (`gc mail inbox` / `gc mail read <id>`), verify live state (`gc status --json`, `git status --short`), and briefly confirm continuity.
{{- end }}
