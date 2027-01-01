---
name: gascity-ops
description: >-
  Portable Gas City operations reference for Mayor and persistent repo-owner
  agents. Use before modifying city.toml, pack.toml, agents, persistent
  repo-owners, orders, formulas, hooks/overlays, commands, doctor checks, rigs,
  Dolt, or troubleshooting stuck workflows/tmux/sessions.
---

# Gas City Operations Reference

Use this skill whenever you administer, debug, or modify a Gas City workspace (`$GC_CITY`) or its rigs. **Never guess — inspect live config (`gc config show --json`, `gc agent list --json`, `gc version`) and files on disk first, then verify every change with the commands below.**

In commands below, `<binding>` denotes the import binding under which this pack is mounted in `pack.toml` (for example `x` when `[imports.x]` is used; discover live with `gc --help`).

## 1. City & Pack Layout

| Path | Owns | Rules |
|---|---|---|
| `city.toml` | Providers (`gc config show --json`), `[storage]`, `[dolt]`, `[orders] skip`, `[[patches.agent]]`, `[[rigs]]` (name/prefix/default_branch) | No secrets; keep rig `path` in `.gc/site.toml`; no duplicate `dolt_host`/`dolt_port` on `[[rigs]]`. |
| `.gc/site.toml` | Local rig paths (`[[rig]] name, path`) and `workspace_name` | Authoritative rig filesystem binding. |
| `pack.toml` | Root pack metadata and `[imports.<binding>]` | Pack imports bind agents, formulas, orders, commands, doctor checks, overlays, and skills. |
| `<pack>/agents/<name>/` | Persistent coordinators, repo-owners, and rig-scoped worker pools | `agent.toml` + `prompt.template.md`; base name `<=18` chars; NO YAML `---` frontmatter in `prompt.template.md`. |
| `<pack>/formulas/` | Self-contained `graph.v2` formulas (`gc formula list`) | Declare `[requires] formula_compiler = ">=2.0.0"`; zero hardcoded city paths; `[steps.drain]` never sets worker-pool `gc.run_target`. |
| `<pack>/overlay/` | Source `.gc-scripts/` and `per-provider/` hook overlays | Tracked in git; `gc` natively stages and JSON-merges them into `city/` and rig workdirs on session start/reconcile. Never manually `cp` into `city/` or rigs. Never place files under `overlay/.gc/` (`gc` unconditionally skips top-level `.gc/`). |
| `<pack>/orders/*.toml` + `assets/scripts/` | Zero-token city exec orders | Use `$PACK_DIR/assets/scripts/<name>.sh`; set explicit `timeout < interval`; reserve `reserved_dispatch = true` for critical health/recovery probes. |
| `<pack>/commands/<name>/` | Pack CLI commands (`gc <binding> --help`) | `command.toml` + `help.md` + executable `run.sh` supporting `--help`, `--json`, exit `0`/`1`/`2`. |
| `<pack>/doctor/<name>/` | Custom `gc doctor` checks | `doctor.toml` + executable `run.sh` with exit `0`=PASS, `1`=WARN, `2`=FAIL (line 1 summary, line 2 hint). |
| `<pack>/template-fragments/` | Reusable Go prompt fragments | Invoked via `{{ template "<name>" . }}`; verify rendering with `gc prime --strict <agent>`. |
| `<pack>/skills/` | Pack-projected skills | Materialized natively by `gc` into `.claude/skills/` for non-ACP Claude sessions on supervisor ticks and worktree `PreStart` *(skipped when `session = "acp"` — keep `{{.ConfigDir}}/skills/<skill>/SKILL.md` fallbacks in prompts)*. Do not manually symlink skills into rigs. |

### Non-Negotiable Invariants
- **Runtime prerequisites & split storage:** `gc >= 1.6.0`, `bd >= 1.4.0, < 1.6.0` (verified on `1.5.1`), `Dolt >= 2.6.0` (one-way `bd migrate schema` before `gc storage split --fleet-stopped`). On split cities, `.gc/store` SQLite holds sessions, mail, workflows, orders, and nudges while Dolt holds work beads; keep **one live city per bead store** and back up `.gc/store` alongside Dolt. Inspect live Dolt health via `gc <binding> dolt-status --json` and `city.toml` `[dolt]`. Rigs inherit `[dolt]` from `city.toml`.
- **Reconciler v2 & MCP catalog:** Do not set `max_session_age` (forbidden by v2); `[session] progress_stall_timeout` is deprecated/ignored under v2; omit `[daemon] nudge_dispatcher = "supervisor"` on new split cities (keep only while draining legacy nudges). Define MCP servers in `<pack>/mcp/*.toml` (e.g. `x-pack/mcp/serena.toml`), not a non-catalog `.mcp.json`.
- **Config & Paths:** Keep rig filesystem paths in `.gc/site.toml`. Inside pack files, never hardcode local city paths or `/run/user/`.
- **Secrets:** Never commit tokens or keys in `city.toml`, `pack.toml`, or pack files. Keep provider auth files mode `0600`.
- **Native Materialization:** Edit source overlays under `<pack>/overlay/` and skills under `<pack>/skills/`; let `gc` materialize/merge them natively. Never place overlay files under `overlay/.gc/`.

## 2. Step-by-Step Runbooks

### A. Adding a Persistent Repo-Owner or Coordinator Agent (`<pack>/agents/<name>/`)
1. Choose a base name matching `^[a-z][a-z0-9_-]{0,17}$` (<= 18 chars). Verify rig paths in `.gc/site.toml`.
2. Create `agent.toml` (inspect live providers via `gc config show --json` and `gc config explain --agent <name>`):
   ```toml
   provider = "<provider>"
   scope = "rig"            # set scope = "city" explicitly for city coordinators like mayor (omitting scope expands into rigs)
   install_agent_hooks = ["<hook-provider>"]
   ```
   (`gc v1.6.0` handles Claude workspace trust dialogs natively; no `pre_start` trust script is needed.)
3. Register a `[[named_session]]` in `pack.toml` with `mode = "on_demand"` or `"always"`:
   - Never pair `[[named_session]]` with `min_active_sessions` on the agent, and never set `sleep_after_idle` on a `mode = "always"` session.
4. Create `prompt.template.md` embedding `{{ template "gc-city-operator" . }}` (`docker-tools` is auto-appended via `pack.toml` `[agent_defaults]`).
5. Verify:
   ```bash
   gc prime --strict <binding>.<name>          # or <rig>/<binding>.<name> if scope = "rig"
   gc <binding> validate --fast
   ```

### B. Adding or Editing a Rig Worker Role (`<pack>/agents/<name>/`)
1. Copy an existing sibling `<pack>/agents/*/agent.toml` so required worker keys are present (`scope`, `auto_reclaim_stale_claims`, `assigned_work_defer_limit`). Do **not** set `max_session_age` (forbidden by Reconciler v2; omit `max_session_age_jitter` too). Omit `work_query` and `scale_check` so workers use `gc 1.6.0`'s native split-safe query (no custom `hold:mayor` dispatch filtering; use `--status=blocked` for manual pauses).
2. Keep `prompt.template.md` free of top-of-file YAML `---` frontmatter; embed `{{ template "gc-role-worker" . }}` (or `ce-skill-worker` / `ce-json-reviewer`).
3. Verify:
   ```bash
   gc prime --strict <rig>/<binding>.<name>
   gc <binding> validate --fast
   ```

### C. Adding or Editing an Order (`<pack>/orders/<name>.toml`)
1. Place the script in `<pack>/assets/scripts/<name>.sh` (`chmod +x`, `bash -n` or `sh -n`).
2. Create `<pack>/orders/<name>.toml` under `[order]` with `scope = "city"`, valid trigger (`trigger = "cooldown"` + `interval` OR `trigger = "event"` + `on`), explicit `timeout` shorter than `interval`, and `exec = "$PACK_DIR/assets/scripts/<name>.sh"`.
   - Use `no_work_gate = true` for fast stateless/idempotent probes; omit `idempotent = true` when `no_work_gate = true` is set.
   - Reserve `reserved_dispatch = true` for critical health/recovery probes only.
3. Verify:
   ```bash
   gc <binding> validate --fast
   gc order list
   gc order check
   ```

### D. Editing Formulas or Workflow Prompts (`<pack>/formulas/`, `<pack>/assets/workflows/`)
1. Every formula declares `[requires]\nformula_compiler = ">=2.0.0"` (never deprecated `contract = "graph.v2"`), following [`formula-spec-v2`](https://docs.gascity.com/reference/specs/formula-spec-v2).
2. Enclose pre-teardown multi-step work in a `body` scope using member `gc.scope_ref` + `gc.scope_role` + `gc.on_fail = "abort_scope"` (or formula-level `[[scope]]` in `gc >= 1.6.0`) so failed steps abort the enclosing scope cleanly instead of leaving orphaned sibling or downstream steps.
3. Use relative `.gc-scripts/checks/<script>` for `[steps.check.check].path` and `../assets/workflows/...` for `description_file` — never `{{.CityRoot}}`, `${GC_CITY}`, or hardcoded absolute paths (formula TOML does not expand city paths).
4. Never set worker-pool `gc.run_target` on `[steps.drain]` container steps; declare `gc.run_target` on the child formula's inner executable steps.
5. Workflow prompts use `.gc-scripts/current-bead`, `.gc-scripts/workflow-meta`, `.gc-scripts/finish-work --outcome ...`, and `.gc-scripts/block-work`.
6. Verify:
   ```bash
   gc formula show <name> --json
   gc <binding> validate --fast
   ```

### E. Editing Hook Overlays (`<pack>/overlay/per-provider/`)
1. Edit source overlays only (never manually `cp` them into `city/` or rigs — `gc` stages and JSON-merges `per-provider/<provider>/` natively on session start/reconcile):
   - Claude: `<pack>/overlay/per-provider/claude/.claude/settings.json` (must use `gc prime --hook --hook-format claude`).
   - Hook scripts live under `<pack>/overlay/.gc-scripts/` and are invoked via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/<script>"` (since `$GC_PACK_DIR` is not exported into agent sessions and `GC_DIR` may be a worktree).
   - Operational scripts/hooks/checks run pure `python3` stdlib (zero `uv`, zero `PyYAML`). Target-repo Python projects remain `uv`-first.
2. Verify:
   ```bash
   gc <binding> validate --fast
   gc <binding> rig-audit
   ```

## 3. Troubleshooting Decision Tree

- **Workflow seems stuck or silent:**
  1. `gc <binding> workflow-status` and `gc <binding> explain <root-id>` (identifies active vs ready steps, failure class, and artifact paths).
  2. `gc session list --state open --json` (never use `--state all` for active lookups — it returns unbounded closed history, forces a local read, and drops `running` and `_cache_age_s`).
  3. **Review-loop exhaustion (max 4 attempts):** Inspect `{artifact_root}/{plan,code}-review/iter-<N>/` and `findings-ledger.json`. Do not blindly raise `max_attempts` — resolve the blocking finding or scope conflict, or escalate to Mayor / Rig Owner via `gc session nudge`.
  4. **ACP stall / `readLoop` cap:** Confirm `[providers.<acp>.option_defaults] permission_mode = "unrestricted"` (v1.6.0 holds `session/request_permission` prompts on `/pending` + `/respond` otherwise), check `[session.acp]` (`handshake_timeout`, `nudge_busy_timeout`, `stop_grace`, `cancel_timeout`; `[session] progress_stall_timeout` is deprecated/ignored under Reconciler v2), confirm `repo-map.md` `<40 KB`, and run `gc session restart <session-id>`.
  5. `gc <binding> workflow-cleanup` (dry-run first to inspect orphaned convoys, stale `gc.routed_to`, or closed-bead worktrees).
- **Opt-in repo verification (`tools/rig-check`):**
  - Repositories may provide an executable `tools/rig-check --fast|--full|--audit` for language-agnostic project verification. `gc <binding> rig-audit` detects its presence automatically.
- **Beads / Dolt / Split Storage errors or slow queries:**
  1. `gc <binding> dolt-status` (checks Dolt work-store SQL latency, DB counts, disk usage, endpoint parity) and `gc storage status`.
  2. Use `gc ready` and `gc beads list --format=json` for workflow/step beads in `.gc/store` (`gc bd ready` is refused on split cities; `gc bd list` only scans the Dolt work store).
  3. `gc status --json | jq .beads` (confirm `NativeDoltStore`).
  4. Online backup: back up `.gc/store` alongside Dolt (`gc <binding> dolt-status --backup <abs-dir>`). Compaction (`--gc`) requires supervisor stopped (or `--force`).
- **Scheduled order didn't fire or failed:**
  1. `gc order check`
  2. `gc order history <order-name>`
  3. `gc order show <order-name>`
- **Rig issues (broken symlinks, missing instructions, Docker down, worktree clutter, nested `rigs/rigs/`):**
  1. `gc <binding> rig-audit`
  2. `gc doctor --verbose`
- **Before committing city changes:**
  1. `gc <binding> validate` (full live check) or `gc <binding> validate --fast`
  2. `git -C "$GC_CITY" status --short` and `git -C "$GC_CITY" diff --stat`
  3. Confirm `git -C "$GC_CITY" ls-files` tracks all source overlay files and zero secrets are staged.
