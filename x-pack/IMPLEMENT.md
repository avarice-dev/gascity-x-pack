# Implementing x-pack in a city

This guide covers adopting `x-pack` in a Gas City: prerequisites, first-run setup, agnostic role bindings, Claude+ACP configuration, external Dolt topology, and operational caveats. For a catalog of what the pack ships, see [README.md](README.md).

## Prerequisites

- **Gas City** (`gc >= 1.6.0`) with formula compiler `>= 2.0.0`, initialized with `gc init` (includes built-in `core` and `bd` packs)
- **Beads & Dolt:** `bd >= 1.4.0, < 1.6.0` (verified on `1.5.1`) and `Dolt >= 2.6.0` (one-way upgrade). Keep **one live city per bead store** and back up `.gc/store` alongside Dolt.
- **Upgrade order (existing cities):** Upgrade `Dolt >= 2.6.0` -> `gc >= 1.6.0` -> `bd >= 1.4.0, < 1.6.0`, run single-migrator one-way `bd migrate schema`, then run `gc storage split --fleet-stopped` (sessions, mail, workflows, orders, and nudges move to `.gc/store` SQLite; work beads stay in Dolt).
- **Host tools:** `bash >= 4`, GNU `date` and `sha256sum`, `git`, `bd`, `dolt`, `jq`, `python3` (`>= 3.11` with `PyYAML` for GC operational scripts)
- **Rig/test Python tooling:** `uv` for target-repo Python projects and running `tests/run.py`
- **Container runtime (optional):** rootless Docker with portable `DOCKER_HOST` (e.g. `unix://${XDG_RUNTIME_DIR}/docker.sock`) — never hardcode a UID socket path
- **Provider:** configured in `city.toml` (for example `builtin:claude` with optional ACP adapter); all 27 `agents/*/agent.toml` roles (25 workers + mayor + rig-owner) are provider-, model-, and session-agnostic
- **Session provider:** `tmux` for persistent interactive sessions (`x.mayor`, `x.rig-owner`), and/or `acp` for ephemeral worker/reviewer seats
- **Linters:** `shellcheck` and `ruff` for full `gc x validate` ([setup](#shell-and-python-linters))

## `python3` vs `uv` split

Gas City `v1.6.0` `conditionPATH()` strips `uv` from `[steps.check]` subprocess environments. To prevent silent failures:

- **Gas City operations (`python3` stdlib + `PyYAML`, zero `uv`):** `overlay/.gc-scripts/gc_ops.py`, all `overlay/.gc-scripts/checks/*`, hooks (`guard-hook.sh`, `guard-bd-close.sh`), `orders/` scripts, `doctor/` checks, and `commands/*/run.sh` (except `validate` invoking repo linters/tests).
- **Target-repo Python work (`uv`-first):** project tests, linters, `gc_ops.py discover-gates` commands emitted for Python rigs, and running `tests/run.py`.

## First-run setup

> [!NOTE]
> **External Dolt prerequisite:** `x-pack` assumes a [dedicated external Dolt server](#dedicated-external-dolt-server) (`[dolt]` in `city.toml` plus external endpoints in `.beads/metadata.json`). Plain `gc init` defaults to local `bd`-owned storage, and editing `[dolt]` later does not migrate existing local data.

1. **Initialize a stopped city** so orders do not fire before configuration is staged:
   ```bash
   gc init --no-start /path/to/my-city
   cd /path/to/my-city
   ```
2. **Stage `city.toml` bindings and any order opt-outs.** Copy [`city.toml.example`](../city.toml.example) from the repository root into `<city>/city.toml`, customize provider/Dolt settings, and add unwanted orders to `[orders] skip`. Keep `rig = "*"` patches commented out until after step 5 (`gc v1.6.0` rejects `rig = "*"` on a rigless city).
3. **Import `x-pack` in `<city>/pack.toml`:**
   ```toml
   [imports.x]
   source = "./x-pack"
   ```
   For remote imports, run `gc pack fetch` to populate the cache and lockfile.
4. **Remove duplicate named sessions.** `x-pack/pack.toml` declares two `[[named_session]]` entries — remove any duplicates from your root `pack.toml`:

   | Session | Template | Scope | Mode |
   |---|---|---|---|
   | `mayor` | `mayor` | `city` | `always` |
   | `rig-owner` | `rig-owner` | `rig` | `always` |

5. **Register a pilot rig suspended first:**
   ```bash
   gc rig add /path/to/project --start-suspended
   # Use --adopt only if the repo already has an initialized .beads/ directory
   ```
   Gas City splits rig config across `city.toml` (`[[rigs]]` name, prefix, `default_branch`) and `.gc/site.toml` (local filesystem `path`).
6. **Validate while stopped, then start and resume the pilot rig:**
   ```bash
   gc config show --validate
   gc x validate --fast
   gc start
   gc rig resume <rig-name>
   gc x validate
   gc x rig-audit
   ```
7. **Rollback:** remove `[imports.x]` from `pack.toml` and any `x.*` entries from `city.toml` (`[[patches.agent]]`, `[orders] skip`). Prior bead/Dolt/git mutations already executed by orders persist.

## Agnostic roles and `city.toml` patches

All 27 `agents/*/agent.toml` files (25 workers + mayor + rig-owner) omit `provider`, `model`, `max_active_sessions`, `install_agent_hooks`, and `sleep_after_idle` (and omit `max_session_age` / `max_session_age_jitter`, forbidden by Reconciler v2). Split interactive coordinators (`tmux`, `supports_acp = false`) from ephemeral ACP workers/reviewers (`session = "acp"`, `supports_acp = true`) in `city.toml`:

```toml
[workspace.env]
CLAUDE_CODE_DISABLE_AUTO_MEMORY = "1"
# Commented out so `os.Expand` does not turn an unset `XDG_RUNTIME_DIR` into unix:///docker.sock;
# rely on lib-check-helpers.sh's rootless socket fallback or uncomment only when guaranteed.
# DOCKER_HOST = "unix://${XDG_RUNTIME_DIR}/docker.sock"

[storage.classes]
work = "work"
graph = "infra"
sessions = "infra"
messaging = "infra"
orders = "infra"
nudges = "infra"

[storage.bindings.infra]
provider = "sqlite-beads"
path = ".gc/store"

[events.rotation]
enabled = true

[session]
provider = "tmux"

[session.acp]
handshake_timeout = "60s"
nudge_busy_timeout = "60s"
stop_grace = "10s"
cancel_timeout = "10s"

[daemon]
session_reconciler = "v2"
# Omit `nudge_dispatcher = "supervisor"` on new split cities; keep it temporarily
# only on existing cities until queued legacy nudges drain.

# Interactive coordinator provider (tmux)
[providers.claude]
base = "builtin:claude"
supports_acp = false

[providers.claude.option_defaults]
effort = "medium"
permission_mode = "unrestricted"

# Ephemeral worker/reviewer provider (ACP)
[providers.claude-acp]
base = "builtin:claude"
supports_acp = true
acp_command = "<path-to-claude-agent-acp>"

[providers.claude-acp.option_defaults]
effort = "medium"
permission_mode = "unrestricted"

# Ephemeral worker/reviewer seats on ACP with idle draining
# (add at least one [[rigs]] entry first — gc v1.6.0 rejects rig = "*" on rigless cities)
[[patches.agent]]
rig = "*"
name = "x.ce-work"
provider = "claude-acp"
session = "acp"
sleep_after_idle = "5m"

# Persistent coordinator roles stay interactive on tmux
[[patches.agent]]
name = "x.mayor"
sleep_after_idle = "off"
```

`gc start` manages `tmux` sessions directly (no separate session server is required).

### Non-`x` import bindings (`binding_prefix`)

All formulas default `binding_prefix = "x."`. When importing under another binding (for example `[imports.demo]`):

- Same-binding `gc sling` injects `binding_prefix = "demo."` automatically (drained child runs inherit it).
- Direct previews (`gc formula show compound-build --var binding_prefix=demo. --json`) or cross-binding launches must pass `--var binding_prefix=demo.` explicitly.

### Optional code intelligence (`code-intel-semantic` / `code-intel-structural`)

`x-pack` ships two opt-in prompt fragments (not enabled in `pack.toml` `[agent_defaults]`) and a portable guide in [`skills/code-intelligence/SKILL.md`](skills/code-intelligence/SKILL.md):

- **Semantic tier (`append_fragments = ["code-intel-semantic"]`):** Attach to `x.mayor`, `x.rig-owner`, `x.ce-plan`, `x.ce-work`, code-reading reviewers (`ce-corr-rev`, `ce-sec-rev`, `ce-perf-rev`, `ce-maint-rev`, `ce-std-rev`, `ce-adv-rev`, `ce-test-rev`, `ce-api-rev`, `ce-rel-rev`, `ce-mig-rev`, `ce-fe-race-rev`, `ce-agent-rev`), `x.ce-brainstorm`, and `x.researcher` via `[[patches.agent]]` in `city.toml`. `x-pack/mcp/serena.toml` registers the Serena v2 REPL via the GC MCP catalog (without `--project-from-cwd` so worktree workers explicitly activate `$WORKTREE`); add `/.mcp.json` and `/.serena/` to `~/.config/git/ignore`, and set `ls_idle_shutdown_minutes: 5` in `~/.serena/serena_config.yml` so persistent sessions (`x.mayor`, `x.rig-owner`) and reused worktree workers release idle LSP RAM automatically. To **opt out** of Serena on Claude cities, add `"disabledMcpjsonServers": ["serena"]` to `~/.claude/settings.json` (or `<repo>/.claude/settings.local.json`).
- **Structural tier (`append_fragments = ["code-intel-structural"]`):** Attach to artifact, ops, and plan-review roles (`x.run-operator`, `x.ce-cr-synth`, `x.ce-pr-synth`, `x.ce-compound`, `x.ce-deploy-ver`, `x.ce-coher-rev`, `x.ce-feas-rev`, `x.ce-scope-rev`, `x.ce-learnings`) and install a stateless AST search CLI (such as `ast-grep`) on `PATH`.
- Both fragments degrade gracefully to standard file read/search tools when no LSP or AST tool is present.

## Claude + ACP & Reconciler v2 operational caveats (`gc v1.6.0`)

| Constraint | Workaround / Requirement |
|---|---|
| `builtin:claude` sets `SupportsACP: true` with empty `ACPCommand` | Set `supports_acp = false` on `[providers.claude]` (`tmux` coordinators) and pin `acp_command` on `[providers.claude-acp]`; verified by `doctor/check-acp-and-ralph`. |
| Reconciler v2 forbids `max_session_age` & ignores `progress_stall_timeout` | Remove `max_session_age` / `max_session_age_jitter` from all agents and omit `[session] progress_stall_timeout` (replaced by the v2 work ladder). |
| Native split-safe worker `work_query` | All 25 workers omit `work_query` and `scale_check` to use `gc 1.6.0`'s native split-safe query (no custom `hold:mayor` dispatch filtering; use `--status=blocked` for manual pauses). |
| `[daemon] nudge_dispatcher = "supervisor"` triggers `legacy-delivery` on split cities | Omit on new split cities; keep only temporarily on existing cities while queued legacy nudges drain. |
| `acp/conn.go` 1 MiB `bufio.Scanner` cap kills `readLoop` | Keep `repo-map.md` `<40KB` and context bundles `<500KB`. |
| ACP holds `session/request_permission` prompts on `/pending` + `/respond` | Set `permission_mode = "unrestricted"` under `[providers.claude-acp.option_defaults]` (without conflicting sandbox/restriction keys) and `[session.acp]` timeouts (`60s`). |
| Allowlisted step-check env strips `DOCKER_HOST` and `XDG_RUNTIME_DIR` | Keep `DOCKER_HOST` commented out in `city.toml` (`os.Expand` turns unset `XDG_RUNTIME_DIR` into `unix:///docker.sock`); `lib-check-helpers.sh` and `docker-cleanup.sh` auto-detect `/run/user/$(id -u)/docker.sock` when unset and the socket exists. |
| `rig = "*"` patches fail before the first rig is registered | Keep `rig = "*"` entries commented out until after `gc rig add` (as staged in [`city.toml.example`](../city.toml.example)). |
| Single-predicate formula `condition` | Multi-step runtime skipping piggybacks on `transition.sh --action skip-on-verdict` with `gc.transition.pre_checks` (for example `compound-build` `tier = "tiny"` using `implement-tiny`, with `tier != tiny` guards on `compound-plan-review` and `needs = ["prepare", "decompose"]` on drain steps). |
| Pre-teardown publish ordering & internal sub-formulas | `compound-build`, `docs-sweep`, `simplify-sweep`, and `research` place a terminal `body` scope latch (`gc.kind = "scope"`, `gc.scope_role = "body"`) before `teardown` (after `publish`/`finalize`, or `light-verify`/`deep-review` for `research`). Coordinator prompts and skills use `gc formula catalog` so internal sub-formulas remain hidden. |
| `skill_integration.go` skips `.claude/skills/` materialization when `session = "acp"` | `doctor/check-materialization` warns (`exit 1`) on missing `.claude/skills/` under ACP; `ce-skill-worker` prompts specify `{{.ConfigDir}}/skills/<skill>/SKILL.md` fallback. |
| Non-catalog `.mcp.json` files block `gc` MCP projection (`mcp-adoption`) | `x-pack/mcp/serena.toml` defines Serena in the GC MCP catalog (replacing the removed overlay `.mcp.json`). Opt out per host/repo with `"disabledMcpjsonServers": ["serena"]` in `~/.claude/settings.json` or `.claude/settings.local.json`. |
| Split storage read routing (`gc ready` / `gc beads list` vs `gc bd`) | `gc bd ready` is refused on split cities, and `gc bd list` only scans the Dolt work store. Use `gc ready` and `gc beads list --format=json` for workflow/step beads in `.gc/store`; avoid reserved rig prefixes (`gcg`, `gcm`, `gcs`, `gco`, `gcn`, `gcnq`). |
| Auto-memory leaks stale state across headless seats | Set `CLAUDE_CODE_DISABLE_AUTO_MEMORY = "1"` in both `city.toml` `[workspace.env]` and `overlay/per-provider/claude/.claude/settings.json`. |
| Claude workspace trust | Handled natively by `gc v1.6.0` (Claude 2.1.358+); no `pre_start` trust script is required. |
| ACP adapter `python3` shebang contract | Any custom ACP shim script executed by `gc` must declare `#!/usr/bin/env python3` (or an executable POSIX `sh` wrapper) and avoid depending on `uv` or interactive TTY prompts. |

## Publishing and autonomous escalation

- **Direct landing (no PR workflows):** `compound-build`, `docs-sweep`, `simplify-sweep`, and `compound-bugfix` accept `publish_mode = "branch" | "ff_local" | "push"` (default `"ff_local"`, or `"branch"` for `simplify-sweep`). Use `gc x land <branch> --target main [--ff-only|--merge] [--push]` for manual landing. (`research` leaves output at `<artifact_root>/dossier.md` without committing or publishing in git.)
- **No mail / no human gates:** Alerts from `notify-mayor-on-stalled-bead` and `notify-mayor-on-workflow-close` use `gc session nudge` directly. Escalations go to `x.mayor` or `x.rig-owner` via bead state and nudges.
- **Protected `REQUIREMENTS.md`:** `guard-hook.sh` (`gc_ops.py hook-pre`) enforces a segment-aware Bash guard and commit-message parser to block direct edits to `REQUIREMENTS.md` via `PreToolUse` (`exit 2`); `repo-guard-check.sh` enforces approved SHA matching (`gc_ops.py diff-guard`) against an approved proposal YAML in `<launcher>/plans/requirements-proposals/` (with `status: approved` and matching `approved_sha256`) or `GC_REQUIREMENTS_APPROVAL_SHA`.
- **Formula step-bead close safety:** `guard-bd-close.sh` blocks raw `bd close` without `gc.outcome` on formula step beads (directing callers to `finish-work --outcome pass|fail|skipped`), blocks container/cross-session closes, and unwraps shell wrappers (`sh -c`, `bash -c`, `eval`, `xargs`, `env -S`, `nice`, `sudo`, `$GC`).
- **Step completion order:** `finish-work` records `gc.outcome` before closing the step bead, because `gc` v1.6.0 reads the outcome as soon as a step is closed: an empty outcome counts as failed on `on_fail=abort_scope` steps, and an unstamped `fail` counts as not failed on others. A crash between the two calls leaves an open step that already carries its outcome. Anchor completion (`complete-anchor`) is different: it closes first and stamps `pass` afterwards.
- **Verification & review tooling:** `gc_ops.py discover-gates` locks each category at the highest matching tier (`.gc-verify.toml` > docs > `Makefile`/`Justfile` > build manifests > linter/CI configs), while `REQUIREMENTS.md` `verify` commands remain additive and mandatory (never suppressed by locks); Go's default `format` gate is `command -v gofmt >/dev/null 2>&1 && out="$(gofmt -l .)" && test -z "$out"`. `verify-project.sh` is a thin wrapper over `gc_ops.py run-gates`, which runs the gates discovered in the candidate checkout, rejects any tree or `HEAD` mutation, treats exits `124|125|126|127|130|137|143` as infrastructure (75), and records `gc.evidence.verify.v1` results.
- **Split `ce-work` verification & pre-mint validation:** On decomposed workflow items, workers run focused checks while `transition.sh` owns full `verify-project.sh` verification on the committed SHA (`implement-tiny` and `integrate-implementation` defer full suites to `transition.sh --action integrate`, `max_attempts = 2`); standalone/non-transitioned runs own full gates. For `compound-build`, `gc_ops.py mint-convoy` validates structured YAML `work_items` atomically (non-empty list, non-empty repo-relative `files`, matching `metadata.plan_unit`, valid acyclic `depends_on`, minimum 40-char body omitting truncating YAML `description`) before creating any convoy or child bead.
- **Reviewer identity, context, & publish gates:** Shared reviewer agents emit the logical lane key (`ce.review_key` or filename stem) as `"reviewer"` (optional `"agent"`), resolved against one canonical lane table; `select-lanes` writes `evidence/review/<kind>/attempt-<N>/lanes-manifest.json`, and `findings-mechanics` (`--mode code|plan`) and `review-ledger` (`--prior-ledger` after attempt 1) bind every lane file to its `workflow_id`, `attempt`, and `reviewed_sha`. `gc_ops.py resolve-context` resolves execution context and loop attempt for checks and review prompts. `review-approved.sh` wraps `gc_ops.py evaluate-approval`, the single approval authority (`design|implementation|docs-sweep|simplify-sweep|research|bugfix|report`): it needs the current attempt's closed owner step (exact `gc.step_ref`), the matching ledger or review artifacts, and for code reviews the passing verification evidence; report mode records the report's own verdict. `compound-resolution` runs `gc_ops.py receipt --ledger ... --verify-mode integration --strict`. `docs-sweep` `finalize` requires an approved `latest-approval.json` matching `gc.context.head_sha` and frozen `gc.context.base_branch` in `ff_local` mode; `research` validates review `dossier_sha256` against live `<artifact_root>/dossier.md` and records `approved_blob_sha256` in `latest-approval.json` (no git commit or publish step).

## Dedicated external Dolt server

Several components assume a dedicated, single-city local external Dolt server configured via `[dolt]` in `city.toml` and `.beads/metadata.json` endpoint fields (`dolt_mode`, `dolt_server_host`, `dolt_server_port`, `dolt_database`):

```toml
[dolt]
host = "127.0.0.1"
port = 3307
```

| Component | Requires `[dolt]` + `.beads/metadata.json` | Requires systemd unit | Requires `bd` pack `gc dolt` | Database scope |
|---|---|---|---|---|
| `commands/dolt-status` & `orders/external-dolt-health` | Yes | Yes | No | All non-system DBs on server |
| `orders/external-dolt-compactor` | Yes | No | Yes | Metadata/data-dir discovered DBs |
| `doctor/check-external-dolt` | Yes | No | No | Configured city + rig endpoints |
| `doctor/check-rig-hygiene` & `commands/rig-audit` | Yes (endpoint parity) | No | No | City + registered rigs |
| `commands/workflow-status`, `workflow-cleanup`, `orders/workflow-hygiene` | Yes (Dolt work store + `.gc/store` / `gc` CLI) | No | No | City + registered rigs |

To disable incompatible orders in `city.toml`:

```toml
[orders]
skip = [
  "external-dolt-health",
  "external-dolt-compactor",
]
```

## Multi-city and multi-pack hazards

- **`~/.beads/formulas/` multi-city collision:** `bd` and `gc` resolve unqualified formula names globally across `~/.beads/formulas/` when present. Running multiple cities with different `x-pack` revisions under the same `$HOME` can cause formula version collisions — keep separate `HOME`/`GC_HOME` or ensure only one authoritative version exists.
- **Order budget overrides:** In busy cities with concurrent formulas, tune core order intervals in `city.toml` (`beads-health = "10m"`, `gate-sweep = "10m"`, `order-tracking-sweep = "15m"`) alongside `x-pack`'s `15m` cooldowns to avoid `per-tick budget 4 spent` starvation.
- **Hygiene & cleanup:** `workflow-hygiene` mutates `gc.routed_to` on wrapped source beads and open workflow roots without a pack filter; its 4h stale-source-bead sweep and `workflow-cleanup` enforce positive pack ownership for convoys, routes, and wisps.
- **Status, doctor & audit:** `workflow-status` scans open workflows and gates across all stores; `check-overlays-and-hooks` and `rig-audit` compare merged hook files against `x-pack`'s overlay.

## Shell and Python linters

Full `gc x validate` runs `shellcheck` and `ruff`. Declare both in your city's `pyproject.toml`:

```toml
[project]
name = "my-city"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = ["ruff", "shellcheck-py"]

[tool.uv]
package = false
```

```bash
uv add ruff shellcheck-py
```

If `shellcheck-py` is unavailable on your platform, install `shellcheck` via your OS package manager (`apt install shellcheck`, `brew install shellcheck`) — `validate` falls back to `shellcheck` on `PATH`. The isolated test suite (`uv run --no-project --script tests/run.py -q`) declares `pyyaml` inline via PEP 723 metadata (cached by `uv` on first run).
