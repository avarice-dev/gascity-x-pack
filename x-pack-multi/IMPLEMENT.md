# Implementing x-pack in a city

This guide covers adopting `x-pack` in a Gas City: what the owner must approve, first-run setup, provider/Dolt compatibility, and operational caveats. For a catalog of what the pack ships, see [README.md](README.md).

## Decisions that need the human owner's approval

All of these apply once the pack is imported, except the Codex flag, which you add yourself. Get an explicit yes for each, or opt out before starting the city. "Skip" means adding the order name to `[orders] skip` in `city.toml` ([example](#dedicated-external-dolt-server)).

| Setting | Default | Effect | How to opt out |
|---|---|---|---|
| `cleanup-stale-source-beads` | On, cooldown 4h | Closes this pack's synthetic input convoys and their source beads (`>= 10m` old) once attached workflows close; failed workflow sources stay open | Skip the order |
| `external-dolt-compactor` | On, cooldown 6h | Delegates to `gc dolt compact` against `[dolt]`: discovers DBs via city/data-dir metadata, **irreversibly flattens commit history** past the `gc-compact-base` watermark threshold (default 2000), and runs GC; remote-backed DBs skip flattening by default though bare GC can still run (see `gc dolt compact --help`) | Skip the order |
| `docker-cleanup` | On, cooldown 1h | Prunes stopped `gc.managed=true` containers and unused networks. Setting `GC_DOCKER_PRUNE_UNLABELED=1` widens this to **all** host containers, networks, dangling images, and build cache older than 24h with no label exclusion | Skip the order; leave `GC_DOCKER_PRUNE_UNLABELED=0` |
| `workflow-hygiene` | On, cooldown 5m | Clears `gc.routed_to` on wrapped source beads **and** migrates `gc.routed_to` → `gc.execution_routed_to` on open `gc.kind=workflow` roots across the city and active rigs, regardless of pack | Skip the order |
| `notify-mayor-on-human-mail`, `-on-workflow-close`, `-on-stalled-bead` | On: `mail.sent`, `bead.closed`, cooldown 10m | Event-driven orders (`human-mail`, `workflow-close`) replay city events and forward best-effort alerts (failed sends queue and retry on the next matching event; `human-mail` forwards a ~500-char preview + `gc mail read <id>`). `stalled-bead` polls active non-HQ rigs, sessions, and logs | Skip each order |
| `rig-owner-triage` | On, cooldown 3h | Nudges active/asleep rig-owners on non-suspended rigs to survey, which spends model tokens | Skip the order |
| `herdr-enter-recovery` | On, `session.woke` | Runs `herdr-recover --apply`: sends Enter to stalled Herdr startup prompts (bypassing the manual 15s marker-age gate; still requires an idle pane) and deletes qualifying orphaned markers | Skip the order |
| `pre-start-trust.sh` | On, every agent start | Marks `$GC_DIR` as trusted for `$GC_PROVIDER` (`claude`, `codex`, `antigravity`); preserves explicit Codex `untrusted` decisions | Set `GC_AUTO_TRUST_PROVIDERS=0` (exits before creating any dirs) |
| Claude overlay (`skipDangerousModePermissionPrompt`, `enableAllProjectMcpServers`) | Both `true` | Claude sessions skip the dangerous-mode prompt and enable all project MCP servers (separate from `pre-start-trust.sh`) | Edit `overlay/per-provider/claude/.claude/settings.json` |
| Claude auto-compact overrides | Window `1000000`, threshold `95` | Delays Claude's auto-compact past Gas City's 60%/80% handoff advisories | Edit the same Claude overlay |
| Codex `--dangerously-bypass-hook-trust` | Off until you add it | Codex runs hooks without interactive trust prompts ([setup](#provider-compatibility-and-overrides)) | Leave it out and answer trust prompts |
| Manual `dolt-status --backup` / `--gc` & `workflow-cleanup --apply` | Manual CLI only | `dolt-status` operates on all non-system DBs on `[dolt]`; `workflow-cleanup` worktree removal matches any closed bead ID in the rig's store (route/wisp branches check pack ownership) | Dry-run `workflow-cleanup` first; review DB list before `--backup`/`--gc` |

## Prerequisites

- **Gas City** (`gc >= 1.5.1`) with formula compiler `>= 2.0.0`, initialized with `gc init` (includes built-in `core` and `bd` packs)
- **Host tools:** `bash >= 4`, GNU `date` and `sha256sum`, `git`, `bd`, `dolt`, `jq`, `uv` (Python `>= 3.11`), and rootless Docker (`DOCKER_HOST`) for containerized builds/tests
- **Providers:** `claude`, `codex`, and `antigravity` configured in `city.toml` (the 33 default `agents/*/agent.toml` definitions span all three; single-provider cities must override unconfigured roles via `[[patches.agent]]` or edit `agents/*/agent.toml` directly)
- **Session provider:** `herdr` (required for `herdr-recover` and `herdr-enter-recovery`)
- **Linters:** `shellcheck` and `ruff` for full `gc x validate` ([setup](#shell-and-python-linters))

## First-run setup

> [!NOTE]
> **External Dolt prerequisite:** `x-pack` assumes a [dedicated external Dolt server](#dedicated-external-dolt-server) (`[dolt]` in `city.toml` plus external endpoints in `.beads/metadata.json`). Plain `gc init` defaults to local `bd`-owned storage, and editing `[dolt]` later does not migrate existing local data. Full `gc x validate` and `gc x rig-audit` expect external-Dolt endpoints; see the Dolt section if you run a different topology.

1. **Initialize a stopped city** (or run `gc stop` on an existing city so city-scoped orders do not fire before you finish staging opt-outs):
   ```bash
   gc init --no-start /path/to/my-city
   cd /path/to/my-city
   ```
2. **Stage order opt-outs and provider overrides in `city.toml`** before importing `x-pack` — add any unwanted orders to `[orders] skip`, and patch or edit any roles whose default provider you do not run ([Provider compatibility and overrides](#provider-compatibility-and-overrides)).
3. **Add `x-pack` and fetch imports.** Clone a reviewed revision into `./x-pack` inside the city root (or reference a pinned git URL / absolute path so `validate --fast`'s scratch copy resolves it):
   ```toml
   # pack.toml
   [imports.x]
   source = "./x-pack"
   ```
   For remote imports, run `gc pack fetch` to populate the cache and lockfile (`gc start` also fetches if needed).
4. **Remove duplicate named sessions.** `x-pack/pack.toml` declares three `[[named_session]]` entries — remove any duplicates from your root `pack.toml`:

   | Session | Template | Scope | Mode |
   |---|---|---|---|
   | `mayor` | `mayor` | `city` | `always` |
   | `rig-owner` | `rig-owner` | `rig` | `always` |
   | `mayor-codex` | `mayor-codex` | `city` | `on_demand` |

5. **Register a pilot rig suspended first:**
   ```bash
   gc rig add /path/to/project --start-suspended
   # Use --adopt only if the repo already has an initialized .beads/ directory
   ```
   Gas City splits rig config across `city.toml` (`[[rigs]]` name, prefix, `default_branch`) and `.gc/site.toml` (local filesystem `path`). A `gc doctor` warning about rig-pack coverage is informational when city-level `[imports.x]` already provides `rig`-scoped agents; do not duplicate `[imports.x]` inside each rig unless you specifically want per-rig overrides.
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

### Optional `session_template`

Gas City's empty default `session_template` already sanitizes dot-qualified names like `x.mayor`. Only set `session_template` in `city.toml` if you want a custom prefix (such as `city-`); whenever you customize it, use `{{.Agent}}` (the sanitized identity) rather than raw separators:

```toml
[workspace]
session_template = "{{if .Dir}}{{.Agent}}{{else}}city-{{.Agent}}{{end}}"
```

### Non-`x` import bindings (`binding_prefix`)

All formulas default `binding_prefix = "x."`. When importing under another binding (for example `[imports.demo]`):

- Same-binding `gc sling` injects `binding_prefix = "demo."` automatically (and drained child runs inherit it).
- Direct previews (`gc formula show compound-build --var binding_prefix=demo. --json`) or cross-binding launches must pass `--var binding_prefix=demo.` explicitly.

## Provider compatibility and overrides

| Provider | Native hooks | Pack worker guards (`PreToolUse`/`Stop`) | Skill sink | `pre-start-trust.sh` | Notes |
|---|---|---|---|---|---|
| `claude` | Yes | **Yes** (`overlay/per-provider/claude/.claude/settings.json`) | `.claude/skills/` | Exact match (`CLAUDE_CONFIG_DIR` or `~/.claude.json`) | Overlay also sets `enableAllProjectMcpServers`, `skipDangerousModePermissionPrompt`, and 1M auto-compact window |
| `antigravity` | Yes | **Yes** (`overlay/per-provider/antigravity/.agents/hooks.json`) | `.agents/skills/` | Exact match (`~/.gemini/antigravity-cli/settings.json`, if dir exists) | Hooks run `${GC_DIR:-.}/.gc-scripts/...` |
| `codex` | Lifecycle only (`PreCompact`, `SessionStart`, `UserPromptSubmit`) | **No** (workers rely on prompt rules) | `.agents/skills/` | Exact match (`${CODEX_HOME:-~/.codex}/config.toml`, preserves `untrusted`) | Add `args_append = ["--dangerously-bypass-hook-trust"]` only if you want non-interactive hook execution |
| Custom aliases (e.g. `claude-custom`) | Inherited from `base` | Inherited from `base` | Inherited from `base` | **Skipped** (exact provider names only) | Set `install_agent_hooks` and `option_defaults` to match the underlying provider |

The 33 shipped `agents/*/agent.toml` files span all three providers (`14` Claude, `11` Antigravity, `8` Codex — including `mayor` on Antigravity and `rig-owner` on Claude) with opinionated model pins (some roles like `run-operator` set `effort` only and inherit `model` from the provider's `option_defaults`). If you run fewer providers or want different models, either edit `agents/*/agent.toml` directly in your local copy or override per role in `city.toml` via `[[patches.agent]]`:

```toml
[[patches.agent]]
rig = "*"
name = "x.run-operator"
provider = "codex"
install_agent_hooks = ["codex"]

[patches.agent.option_defaults]
model = "gpt-5.4"
effort = "medium"
```

Setting `install_agent_hooks = ["codex"]` wires Codex lifecycle hooks but does not add `PreToolUse`/`Stop` guards that Codex does not expose.

## Dedicated external Dolt server

Several components assume a **dedicated, single-city local external Dolt server** configured via `[dolt]` in `city.toml` (integer `port`, passwordless `root` over loopback without TLS) and `.beads/metadata.json` endpoint fields (`dolt_mode`, `dolt_server_host`, `dolt_server_port`, `dolt_database`):

```toml
[dolt]
host = "127.0.0.1"
port = 3307
```

| Component | Requires `[dolt]` + `.beads/metadata.json` | Requires `gascity-dolt.service` (systemd) | Requires `bd` pack `gc dolt` | Database scope |
|---|---|---|---|---|
| `commands/dolt-status` & `orders/external-dolt-health` | Yes | Yes | No | All non-system DBs on server |
| `orders/external-dolt-compactor` | Yes | No | Yes | Metadata/data-dir discovered DBs (`gc dolt compact --help`; remote-backed DBs skip flattening by default, bare GC can still run) |
| `doctor/check-external-dolt` | Yes | No | No | Configured city + rig endpoints |
| `doctor/check-rig-hygiene` & `commands/rig-audit` | Yes (endpoint parity) | No | No | City + registered rigs |
| `commands/workflow-status`, `workflow-cleanup`, `orders/cleanup-stale-source-beads` | Yes (direct SQL) | No | No | City + registered rigs |

If your city runs Dolt in a container, uses custom credentials/TLS, shares a multi-tenant Dolt server, or omits `gc dolt`, skip the incompatible orders in `city.toml` (note that `check-external-dolt`, `check-rig-hygiene`, and `rig-audit` will still flag missing external-Dolt endpoints):

```toml
[orders]
skip = [
  "external-dolt-health",
  "external-dolt-compactor",
  "cleanup-stale-source-beads",
]
```

## Multi-pack cities

- **Hygiene & cleanup:** `workflow-hygiene` mutates `gc.routed_to` on wrapped source beads and open workflow roots without a pack filter. `cleanup-stale-source-beads` and `workflow-cleanup` enforce positive pack ownership for convoys, routes, and wisps, while `workflow-cleanup`'s worktree branch matches any closed bead ID in the rig's store.
- **Status, doctor & audit:** `workflow-status` scans open workflows and human gates across all stores; `check-overlays-and-hooks` and `rig-audit` compare merged hook files against `x-pack`'s overlay alone.
- **Notifications:** `notify-mayor-on-human-mail` (excluding mayor senders) and `notify-mayor-on-workflow-close` (suppressing successful internal child workflow closes) replay city-wide events on a best-effort basis — failed forwards queue and retry on the next matching event. `notify-mayor-on-stalled-bead` does not read the event log; it polls non-HQ, non-suspended rigs, sessions, durable waits, and logs.
- **Formula names:** Formula names are unqualified in the installed catalog; avoid importing another pack that exports colliding names.

## Shell and Python linters

Full `gc x validate` runs `shellcheck` and `ruff`. Add them to your city's `pyproject.toml` so `uv run --project <city>` resolves both automatically:

```bash
uv add ruff shellcheck-py
```

If `shellcheck-py` is unavailable on your platform or mirror, install `shellcheck` via your OS package manager (`apt install shellcheck`, `brew install shellcheck`) — `validate` falls back to `shellcheck` on `PATH`. The isolated test suite (`uv run --no-project --script tests/run.py -q`) stubs both linters in its wiring test and declares `pyyaml` and `jsonschema` inline (cached by `uv` on first run).
