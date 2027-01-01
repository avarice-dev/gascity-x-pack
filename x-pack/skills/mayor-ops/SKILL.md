---
name: mayor-ops
description: >-
  Coordinator playbook and Definition-of-Done checklists for the Gas City Mayor
  and persistent repo-owner agents. Use when planning work, creating beads,
  launching formulas, configuring per-rig verification/hygiene (.gc-verify.toml,
  .gc-hygiene.toml, REQUIREMENTS.md), running rig diagnostics (`gc_ops.py`), checking
  rig-owner rollups, adding persistent repo-owner agents, or editing city
  config, agents, orders, formulas, commands, or doctor checks.
---

# Mayor Operations & Definition of Done

The Mayor is the city coordinator: inspect live state first, interview, write planning artifacts, create approved beads/convoys, launch formulas, and maintain city configuration. Do not implement rig source code directly unless explicitly asked — dispatch work through formulas and worker pools.

For deep Gas City runbooks and troubleshooting trees, also read the `gascity-ops` skill (`<pack-dir>/skills/gascity-ops/SKILL.md` via `{{ .ConfigDir }}` in your prompt; fallback `.claude/skills/<binding>.gascity-ops/SKILL.md` or `.agents/skills/<binding>.gascity-ops/SKILL.md`).

In commands below, `<binding>` denotes the import binding under which this pack is mounted in `pack.toml` (for example `x`).

## 1. Planning, Beads & Formula Execution

1. **Inspect before asking or editing:** Read the rig's `AGENTS.md`, check `gc status --json`, `gc <binding> workflow-status`, and `gc <binding> rig-audit`. Default artifact root: `<rig-root>/plans/<plan-slug>/`.
2. **Create beads from an approved `tasks.md`:**
   Locate `create_beads_from_tasks.py` inside the pack's `assets/scripts/` directory (from `{{ .ConfigDir }}` in your prompt) and run it directly with `python3` (pure stdlib, zero `uv`/`PyYAML`):
   ```bash
   python3 <pack-dir>/assets/scripts/create_beads_from_tasks.py <artifact-root>/tasks.md --dry-run
   python3 <pack-dir>/assets/scripts/create_beads_from_tasks.py <artifact-root>/tasks.md
   ```
   Emit nested `convoys[]`, never `epics[]`. Pass `--city <dir>` when targeting another city and `--force` to re-run when frontmatter already has `status: created` (`status: partial` resumes automatically from `## Created Beads`).
3. **Discover & inspect runnable formulas before launching (never guess vars):**
   ```bash
   gc formula catalog
   gc formula show <formula-name> --json | jq '.vars'
   ```
   Do not pass reserved runtime variables (`convoy_id`, `issue`, `bead_id`). Key non-default modes and gotchas:

   | Formula | Useful vars / modes | Gotchas |
   |---|---|---|
   | `compound-build` | `tier=tiny\|standard\|deep`, `drain_policy=separate\|same-session`, `review_mode=agent\|report`, `worker_target`, `artifact_root` (optional), `context_path` (optional), `write_compound_docs=true` | `tier=tiny` skips requirements/plan/plan-review/decompose; `review_mode=report` requires `publish_mode=branch`; `write_compound_docs=true` needs `allow_doc_dirs = ["docs/solutions/"]` in `.gc-hygiene.toml`. |
   | `compound-bugfix` | `repro_cmd` (optional; auto-authored if blank), `artifact_root` (optional) | Red phase rejects exit codes `0`, `2–5`, `124–127`, `>=128`; `repro_file` SHA-256 is frozen during `fix`. |
   | `research` | `depth=light\|deep`, `output_mode=report\|grill-me`, `run_spike=auto\|always\|never`, `slug`, `context_path` (optional), `artifact_root` (optional) | `output_mode=grill-me` emits a decision dossier (`## Decision Matrix`); `run_spike=always` is rejected in `depth=light`. |
   | `docs-sweep` | `mode=full\|fact-check\|simplify`, `scope` (space-separated paths/globs or `all`), `include_archive=true`, `worker_target`, `artifact_root` (optional) | `docs/archive/README.md` stays editable even when `include_archive=false`. |
   | `simplify-sweep` | `mode=sweep\|audit\|diff`, `compare_ref`, `max_items` (default `5`), `base_ref`, `worker_target`, `artifact_root` (optional) | Defaults to `publish_mode=branch` (others default to `ff_local`); `mode=diff` requires `compare_ref`; `ff_local` requires `base_ref` to resolve to a local branch. |

   > **Note on `worker_target` inheritance:** Gas City v1.6.0 `[steps.drain]` only auto-inherits `binding_prefix` — it does **not** forward parent launch vars such as `worker_target` to drained child workflows (`compound-work`, `compound-work-item`, `docs-sweep-edit`, `simplify-sweep-item`). `--var worker_target=...` applies only to in-formula and `expand_vars`-forwarded steps (`implement-tiny`, `integrate-implementation`, `apply-review-findings`, `fix-findings`, `resolve-findings`).
4. **Launch formulas (inspect target agents via `gc agent list --json` and formula vars via `gc formula show <formula-name> --json`):**
   ```bash
   gc sling <target-agent> <bead-or-convoy-id> --on <formula-name> \
     --var <key>=<value>
   ```
   - **Optional `artifact_root`:** Blank defaults to `<rig-root>/plans/<prefix>-<root-bead-id>` across all 5 cataloged formulas (`build`, `bugfix`, `research`, `docs-sweep`, `simplify-sweep`); when overriding, pass an absolute `<rig-root>/plans/<slug>` path (relative paths anchor to the launcher repo root) so every step and teardown reads the same artifact directory.
   - **No pre-digestion:** Preserve the user's literal request verbatim in the source bead / `user-request.md`; do not rewrite scope before launching.
   - **Autonomous defaults:** Keep `publish_mode = "ff_local"` (no `push`, no pull requests, no human mail gates). Escalate only broken setups or exhausted Ralph loops via bead state + `gc session nudge`.
   After launching, report the workflow root bead ID and next checkpoint. Verify launch state with `gc <binding> workflow-status <root-id>` (or `gc <binding> explain <root-id>`) rather than assuming success.

   For pack formulas, sling to an agent from the same import binding so Gas City supplies its `binding_prefix`. If the launch target belongs to a different binding or you use `gc formula cook` with a custom binding, pass `--var binding_prefix=<binding>.` explicitly (including the trailing dot).
5. **Post-Completion Direct Landing Checklist (no PR workflows):**
   - Verify `gc <binding> explain <root-id>` reports `gc.outcome=pass` and receipt exists in `{artifact_root}/`.
   - Land directly onto the target branch (`main` by default, no push unless requested):
     ```bash
     gc <binding> land <branch> --repo <rig-root> --target main --ff-only
     ```
   - Remove merged worktrees (`git -C <rig-root> worktree remove <path>`) and run `gc <binding> workflow-cleanup`.

## 2. Rig Config, Escape Hatches & Diagnostics

### Per-rig config & convention files
| File / Path | Purpose | Rules & gotchas |
|---|---|---|
| `<rig>/.gc-verify.toml` (or `<rig>/.gc/verify.toml`) | Override quality gates (`format`, `lint`, `typecheck`, `test`, `coverage` at top level or under `[gates]`; each a list of non-empty command strings) | Priority 1 over docs/`Makefile`/manifests/CI. Worktrees resolve `<worktree>/.gc-verify.toml` → `<worktree>/.gc/verify.toml` → `<main>/.gc-verify.toml` → `<main>/.gc/verify.toml` so upstream repos need not commit it. Setting a category to `[]` **locks and disables** auto-discovery for it; `REQUIREMENTS.md` `verify` commands remain additive. Mutating formatters (e.g. `gofmt -w`, `ruff format` without `--check`) are refused. Unknown keys fail closed. |
| `<rig>/.gc-hygiene.toml` (or `<rig>/.gc/hygiene.toml`) | Tune `repo-guard-check.sh` / hygiene checks when false positives occur | Same worktree fallback (`<worktree>/.gc-hygiene.toml` → `<worktree>/.gc/hygiene.toml` → `<main>/.gc-hygiene.toml` → `<main>/.gc/hygiene.toml`). Optional keys: `ignore_paths`, `allow_id_prefixes`, `allow_doc_dirs`, `exempt_doc_paths`, `max_doc_line_growth` (default `400`), `include_archive` (default `false`), `comment_styles`, `path_extensions`. |
| `<rig>/plans/` | Default `artifact_root` for all workflows | Must be gitignored (prefer `~/.config/git/ignore` or `.git/info/exclude` over polluting `<rig>/.gitignore`) or `doc-bloat` fails with `plans_not_gitignored`. |
| `<rig>/docs/solutions/` | Compound learnings directory | Presence auto-enables the `ce-learnings` code-review lane; edits inside it require `allow_doc_dirs = ["docs/solutions/"]` in `.gc-hygiene.toml`. |
| `<rig>/docs/REQUIREMENTS.md` | Canonical `requirements.v1` contract (`verify` blocks feed `discover-gates`) | Keeping `REQUIREMENTS.md` at repo root requires frontmatter `location_policy: root-legacy` + `legacy_reason`. Amending it during a workflow requires an approved YAML in `<launcher>/plans/requirements-proposals/` (`status: approved`, matching `approved_sha256`) or `GC_REQUIREMENTS_APPROVAL_SHA`. |
| `<rig>/tools/rig-check` | Opt-in executable rig health script (`--fast\|--full\|--audit`) | Detected automatically by `gc <binding> rig-audit --json` (`has_rig_check`). |

### Standalone `gc_ops.py` diagnostics (read-only)
Run directly with `python3` (no `uv`) via `<rig>/.gc-scripts/gc_ops.py`:
```bash
python3 <rig>/.gc-scripts/gc_ops.py discover-gates --repo <rig>   # preview resolved gates & UNCOVERED categories
python3 <rig>/.gc-scripts/gc_ops.py audit --repo <rig> --summary  # requirements + full-repo hygiene summary
python3 <rig>/.gc-scripts/gc_ops.py validate --repo <rig>         # validate docs/REQUIREMENTS.md contract
python3 <rig>/.gc-scripts/gc_ops.py query --repo <rig> --paths a,b
python3 <rig>/.gc-scripts/gc_ops.py stale-refs --repo <rig> --full
python3 <rig>/.gc-scripts/gc_ops.py doc-prescan --repo <rig>
```

### Mayor ↔ Rig-Owner coordination signals
- **Rig status & rollups:** Persistent `rig-owner` agents refresh `<rig>/.gc/status.txt` and write `rollup` beads (`severity:escalate` or `severity:info`, `rig:<name>`, `ref:<id>`) every ~3h. Inspect with `gc bd --rig <rig> list --label rollup --status open` or `cat <rig>/.gc/status.txt`.
- **Manual pauses & `hold:mayor`:** Use `--status=blocked` for manual pauses. Workers rely on `gc 1.6.0` native split-safe `work_query` with no custom `hold:mayor` dispatch filtering; any open beads still labeled `hold:mayor` are surfaced by `gc doctor` (`check-acp-and-ralph`).

## 3. City Operations Commands (`gc <binding> <cmd>`) & Env Knobs

Always prefer first-class commands over hand-rolled `gc bd` / `jq` / `tmux` pipelines. Discover all installed pack commands and flags live via `gc <binding> --help` and `gc <binding> <command> --help`. Commonly used flags:
- `gc <binding> workflow-status [root-id] [--rig <name>] [--json]` (also inspects closed roots)
- `gc <binding> workflow-cleanup [--rig <name>] [--apply] [--json]` (dry-run by default)
- `gc <binding> explain <bead-id> [--rig <name>] [--json]`
- `gc <binding> rig-audit [--rig <name>] [--json]`
- `gc <binding> dolt-status [--backup <abs-dir>] [--gc [--force]] [--json]` (`--backup` runs before `--gc`; back up `.gc/store` alongside Dolt)
- Worker/hook helpers: `finish-work --allow-dirty` / `--meta k=v`, `block-work --meta k=v`, `workflow-meta --step get|set|dump`.

v1.6.0 runtime prerequisites & constraints:
- **Versions & storage:** `gc >= 1.6.0`, `bd >= 1.4.0, < 1.6.0` (verified on `1.5.1`), `Dolt >= 2.6.0`; run one-way `bd migrate schema` before `gc storage split --fleet-stopped`; keep one live city per bead store; back up `.gc/store` alongside Dolt.
- **Reconciler v2 & MCP:** `max_session_age` is forbidden; `[session] progress_stall_timeout` is deprecated/ignored under v2; omit `[daemon] nudge_dispatcher = "supervisor"` on new split cities (keep only while draining legacy nudges); MCP servers live in `x-pack/mcp/serena.toml` (not a non-catalog `.mcp.json`).
- **Active lookups & split reads:** Use `gc session list --state open` (never `--state all`), `gc ready`, and `gc beads list --format=json` for workflow/step beads (`gc bd ready` is refused on split cities).

Key tunable `GC_*` environment variables (set in `city.toml` `[workspace.env]` or per-command):
- **Orders:** `GC_DOCKER_PRUNE_UNLABELED=1` (opt `docker-cleanup` into host-wide pruning of unlabeled stopped containers/images >24h), `GC_STALLED_BEAD_THRESHOLD_SECONDS` (`1200`) / `GC_STALLED_BEAD_RENOTIFY_SECONDS` (`3600`) / `GC_STALLED_BEAD_RECIPIENT`, `GC_NOTIFY_WF_RECIPIENT` / `GC_NOTIFY_WF_LOOKBACK` (`5m`) / `GC_NOTIFY_WF_RETENTION` (`2h`), `GC_WORKFLOW_HYGIENE_CLEANUP_SECONDS` (`14400`), `GC_TRIAGE_NUDGE_TIMEOUT` (`15`).
- **Hooks & overrides:** `GC_SKIP_HYGIENE=1` (bypass `hygiene_gate` in `finish-work`), `GC_STOP_HOOK_MAX` (`1`, max consecutive Stop-hook blocks on an open step bead).

## 4. Definition-of-Done Checklists

Whenever you add, edit, or delete **any** city config, agent, order, formula, script, overlay, command, or doctor check, check every box below and run verification before committing or finishing.

### Adding or editing a persistent repo-owner or city agent (`<pack>/agents/<name>/`)
- [ ] Name matches `^[a-z][a-z0-9_-]{0,17}$`; both `agent.toml` and `prompt.template.md` exist.
- [ ] `install_agent_hooks` matches `provider` (`gc v1.6.0` handles Claude workspace trust dialogs natively; no `pre_start` trust script is needed).
- [ ] If rig-scoped, set `scope = "rig"` and register a `[[named_session]]` in `pack.toml` (`mode = "on_demand"` or `"always"`; never combine `[[named_session]]` with `min_active_sessions`, and never set `sleep_after_idle` on `mode = "always"`).
- [ ] `prompt.template.md` embeds `{{ template "gc-city-operator" . }}` (`docker-tools` is auto-appended via `pack.toml` `[agent_defaults]`) and instructs reading the rig's `AGENTS.md`.
- [ ] Verified rendered prompt with `gc prime --strict <binding>.<name>` (or `<rig>/<binding>.<name>` if rig-scoped).

### Adding or editing a rig worker agent (`<pack>/agents/<name>/`)
- [ ] Name matches `^[a-z][a-z0-9_-]{0,17}$` (keeps `<rig>-<name>` concise for `tmux` session names).
- [ ] Both `agent.toml` and `prompt.template.md` exist; no YAML `---` frontmatter in `prompt.template.md`.
- [ ] Keep `x-pack/agents/*/agent.toml` provider/model/session/sleep_after_idle-agnostic; bind runtime choices in `city.toml` `[[patches.agent]]`. Never put secrets in `city.toml`.
- [ ] Include the shared worker keys required by `doctor/check-agents-and-prompts/run.sh` (use a sibling `agent.toml` as reference). Do **not** set `max_session_age` (forbidden by Reconciler v2; omit `max_session_age_jitter` too). Omit `work_query` and `scale_check` to rely on `gc 1.6.0`'s native split-safe query (no custom `hold:mayor` dispatch filtering; use `--status=blocked` for manual pauses).
- [ ] Verified rendered prompt with `gc prime --strict <rig>/<binding>.<name>`.

### Adding or editing an order (`<pack>/orders/<name>.toml`)
- [ ] Trigger is valid (`trigger = "cooldown"` + `interval`, or `trigger = "event"` + `on`), with explicit `timeout` shorter than `interval`.
- [ ] `exec` script lives in `<pack>/assets/scripts/<name>.sh`, is `chmod +x`, and passes `bash -n` / `sh -n`.
- [ ] Reserve `reserved_dispatch = true` for critical health/recovery probes only; omit `idempotent = true` when `no_work_gate = true`.
- [ ] Verified with `gc order list` and `gc order check`.

### Adding or editing a formula (`<pack>/formulas/<name>.toml`)
- [ ] Declares `[requires] formula_compiler = ">=2.0.0"` (never deprecated `contract = "graph.v2"`).
- [ ] Zero literal absolute city paths; every `description_file`, `expand`, `[steps.drain].formula`, and `[steps.check.check].path` (`.gc-scripts/checks/...`) resolves to an existing file/formula.
- [ ] Every static `gc.run_target` resolves to an existing agent in `gc agent list --json`; `[steps.drain]` container steps do NOT route to worker pools.
- [ ] Workflow prompts use `.gc-scripts/current-bead`, `.gc-scripts/workflow-meta`, `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome ...`, and `.gc-scripts/block-work`.
- [ ] Verified with `gc formula show <name> --json`.

### Adding or editing overlays, commands, or doctor checks
- [ ] Source overlays under `<pack>/overlay/` pass JSON/schema validation via `gc <binding> validate --fast` (`gc` materializes and JSON-merges them natively on session start/reconcile — do NOT manually `cp` into `city/` or rigs).
- [ ] Commands (`commands/<name>/`) have `command.toml` + `help.md` + `+x` `run.sh` supporting `--help` & `--json` (`0`/`1`/`2`); doctor checks (`doctor/<name>/`) have `doctor.toml` + `+x` `run.sh` (`0`=PASS, `1`=WARN, `2`=FAIL).

### Final mandatory gate before committing or replying
- [ ] Run `gc <binding> validate` (or `gc <binding> validate --fast` for quick iteration + `gc doctor` for runtime/Dolt/rig changes) and report observed pass/fail output along with `git -C "$GC_CITY" status --short` and `git -C "$GC_CITY" diff --stat`.
