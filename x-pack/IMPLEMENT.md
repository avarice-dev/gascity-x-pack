# Implementing x-pack in a city

This guide covers adopting `x-pack` in a Gas City: prerequisites, first-run setup, agnostic role bindings, Claude+ACP configuration, external Dolt topology, and operational caveats. For a catalog of what the pack ships, see [README.md](README.md).

## Prerequisites

- **Gas City** (`gc >= 1.5.1`) with formula compiler `>= 2.0.0`, initialized with `gc init` (includes built-in `core` and `bd` packs)
- **Host tools:** `bash >= 4`, GNU `date` and `sha256sum`, `git`, `bd`, `dolt`, `jq`, `python3` (`>= 3.11`, pure stdlib for GC operational scripts)
- **Rig/test Python tooling:** `uv` for target-repo Python projects and running `tests/run.py`
- **Container runtime (optional):** rootless Docker with portable `DOCKER_HOST` (e.g. `unix://${XDG_RUNTIME_DIR}/docker.sock`) — never hardcode a UID socket path
- **Provider:** configured in `city.toml` (for example `builtin:claude` with optional ACP adapter); all 28 `agents/*/agent.toml` roles are provider-, model-, and session-agnostic
- **Session provider:** `herdr` for persistent interactive sessions (`x.mayor`, `x.rig-owner`, started via `herdr --session <city> server`), and/or `acp` for ephemeral worker/reviewer seats
- **Linters:** `shellcheck` and `ruff` for full `gc x validate` ([setup](#shell-and-python-linters))

## `python3` vs `uv` split

Gas City `v1.5.1` `conditionPATH()` strips `uv` from `[steps.check]` subprocess environments. To prevent silent failures:

- **Gas City operations (`python3` stdlib only, zero `uv`, zero `PyYAML`):** `overlay/.gc-scripts/gc_ops.py` (33 subcommands), all `overlay/.gc-scripts/checks/*`, hooks (`guard-hook.sh`, `guard-bd-close.sh`), `orders/` scripts, `doctor/` checks, and `commands/*/run.sh` (except `validate` invoking repo linters/tests).
- **Target-repo Python work (`uv`-first):** project tests, linters, `gc_ops.py discover-gates` commands emitted for Python rigs, and running `tests/run.py`.

## First-run setup

> [!NOTE]
> **External Dolt prerequisite:** `x-pack` assumes a [dedicated external Dolt server](#dedicated-external-dolt-server) (`[dolt]` in `city.toml` plus external endpoints in `.beads/metadata.json`). Plain `gc init` defaults to local `bd`-owned storage, and editing `[dolt]` later does not migrate existing local data.

1. **Initialize a stopped city** so orders do not fire before configuration is staged:
   ```bash
   gc init --no-start /path/to/my-city
   cd /path/to/my-city
   ```
2. **Stage `city.toml` bindings and any order opt-outs** (add unwanted orders to `[orders] skip`).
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

All 28 `agents/*/agent.toml` files omit `provider`, `model`, `max_active_sessions`, `install_agent_hooks`, and `sleep_after_idle`. Split interactive coordinators (`herdr`, `supports_acp = false`) from ephemeral ACP workers/reviewers (`session = "acp"`, `supports_acp = true`) in `city.toml`:

```toml
[workspace]
session_template = "{{if .Dir}}{{.Agent}}{{else}}city-{{.Agent}}{{end}}"

[workspace.env]
CLAUDE_CODE_DISABLE_AUTO_MEMORY = "1"
DOCKER_HOST = "unix://${XDG_RUNTIME_DIR}/docker.sock"

[events.rotation]
enabled = true

[session]
provider = "herdr"
progress_stall_timeout = "10m"

[session.acp]
handshake_timeout = "60s"
nudge_busy_timeout = "60s"

# Interactive coordinator provider (herdr)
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
[[patches.agent]]
rig = "*"
name = "x.ce-work"
provider = "claude-acp"
session = "acp"
sleep_after_idle = "5m"

# Persistent coordinator roles stay interactive on Herdr
[[patches.agent]]
name = "x.mayor"
sleep_after_idle = "off"
```

Start a dedicated Herdr server matching your city session namespace before `gc start`:

```bash
herdr --session <city> server
```

### Non-`x` import bindings (`binding_prefix`)

All formulas default `binding_prefix = "x."`. When importing under another binding (for example `[imports.demo]`):

- Same-binding `gc sling` injects `binding_prefix = "demo."` automatically (drained child runs inherit it).
- Direct previews (`gc formula show compound-build --var binding_prefix=demo. --json`) or cross-binding launches must pass `--var binding_prefix=demo.` explicitly.

## Claude + ACP operational caveats (`gc v1.5.1`)

| Constraint | Workaround / Requirement |
|---|---|
| `builtin:claude` sets `SupportsACP: true` with empty `ACPCommand` | Set `supports_acp = false` on `[providers.claude]` (Herdr coordinators) and pin `acp_command` on `[providers.claude-acp]`; verified by `doctor/check-acp-and-ralph`. |
| `acp/conn.go` 1 MiB `bufio.Scanner` cap kills `readLoop` | Set `progress_stall_timeout = "10m"` under `[session]`; keep `repo-map.md` `<40KB` and context bundles `<500KB`. |
| ACP drops `session/request_permission` and swallows nudge errors | Set `permission_mode = "unrestricted"` under `[providers.claude-acp.option_defaults]` and `[session.acp]` timeouts (`60s`). |
| Allowlisted step-check env strips `DOCKER_HOST` and `XDG_RUNTIME_DIR` | `lib-check-helpers.sh` and `docker-cleanup.sh` auto-detect `/run/user/$(id -u)/docker.sock` when `DOCKER_HOST` is unset and the socket exists. |
| Single-predicate formula `condition` | Multi-step runtime skipping piggybacks on `transition.sh --action skip-on-verdict` with `gc.transition.pre_checks` (for example `compound-build` `tier = "tiny"` using `implement-tiny`). |
| `skill_integration.go` skips `.claude/skills/` materialization when `session = "acp"` | `doctor/check-materialization` warns (`exit 1`) on missing `.claude/skills/` under ACP; `ce-skill-worker` prompts specify `{{.ConfigDir}}/skills/<skill>/SKILL.md` fallback. |
| Auto-memory leaks stale state across headless seats | Set `CLAUDE_CODE_DISABLE_AUTO_MEMORY = "1"` in both `city.toml` `[workspace.env]` and `overlay/per-provider/claude/.claude/settings.json`. |
| `PreStart` trust provisioning | `pre-start-trust.sh` matches `claude\|claude-*` and `GC_PROVIDER_KIND`. Set `GC_AUTO_TRUST_PROVIDERS=0` to disable. |
| ACP adapter `python3` shebang contract | Any custom ACP shim script executed by `gc` must declare `#!/usr/bin/env python3` (or an executable POSIX `sh` wrapper) and avoid depending on `uv` or interactive TTY prompts. |

## Publishing and autonomous escalation

- **Direct landing (no PR workflows):** `compound-build`, `docs-sweep`, `research`, and `compound-bugfix` accept `publish_mode = "branch" | "ff_local" | "push"` (default `"ff_local"`). Use `gc x land <branch> --target main [--ff-only|--merge] [--push]` for manual landing.
- **No mail / no human gates:** Alerts from `notify-mayor-on-stalled-bead` and `notify-mayor-on-workflow-close` use `gc session nudge` directly. Escalations go to `x.mayor` or `x.rig-owner` via bead state and nudges.
- **Protected `REQUIREMENTS.md`:** `guard-hook.sh` (`gc_ops.py hook-pre`) enforces a segment-aware Bash guard and commit-message parser to block direct edits to `REQUIREMENTS.md` via `PreToolUse` (`exit 2`); `repo-guard-check.sh` enforces approved SHA matching (`gc_ops.py diff-guard`). Apply approved proposals in one step with `gc_ops.py apply-proposal <proposal.yaml>`.
- **Formula step-bead close safety:** `guard-bd-close.sh` blocks raw `bd close` without `gc.outcome` on formula step beads (directing callers to `finish-work --outcome pass|fail|skipped`), blocks container/cross-session closes, and unwraps shell wrappers (`sh -c`, `bash -c`, `eval`, `xargs`, `env -S`, `nice`, `sudo`, `$GC`).
- **Verification & review tooling:** `gc_ops.py discover-gates` locks each category at the highest matching tier (`.gc-verify.toml` > `REQUIREMENTS.md` > docs > `Makefile`/`Justfile` > build manifests > linter/CI configs). `findings-mechanics` accepts `--mode auto|code|plan|generic`, `review-ledger --ledger` persists cross-iteration state with line-shift-tolerant keys, and `review-approved.sh --kind generic` falls back to the root bead verdict when step beads omit it.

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
| `commands/workflow-status`, `workflow-cleanup`, `orders/workflow-hygiene` | Yes (direct SQL) | No | No | City + registered rigs |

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

Full `gc x validate` runs `shellcheck` and `ruff`. Declare both in your city's `pyproject.toml` (no `pyyaml` needed — runtime GC scripts are pure stdlib):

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

If `shellcheck-py` is unavailable on your platform, install `shellcheck` via your OS package manager (`apt install shellcheck`, `brew install shellcheck`) — `validate` falls back to `shellcheck` on `PATH`. The isolated test suite (`uv run --no-project --script tests/run.py -q`) stubs both linters in its wiring test and declares `pyyaml` and `jsonschema` inline (cached by `uv` on first run).
