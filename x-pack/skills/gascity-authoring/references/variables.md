# Gas City expansion and portable paths

This document covers path and identity expansion surfaces checked on 2026-12-12 against the vendored `v1.5.1` snapshot (`4f698fe2a7eefae49e545c5e38189f1b63fb9b39`); runtime now targets `gc >= 1.6.0`. It is not an inventory of every `GC_*` variable or a promise that every process receives every variable. Confirm field semantics against the live `gc >= 1.6.0` binary where they matter. Sources: [configuration](upstream/docs/reference/config.md), [pack spec](upstream/docs/reference/specs/pack-spec.md), [formula v2 spec](upstream/docs/reference/specs/formula-spec-v2.md), [harness recipes](upstream/docs/guides/harness-recipes.md), and [historical v1.5.1 implementation evidence](v1.5.1-evidence.md).

## Expansion stages

| Surface | Syntax and expander | Use and limitation |
| --- | --- | --- |
| Agent path and command templates | `{{.Field}}`, Go template evaluated by Gas City | Documented fields include `work_dir`, `pre_start`, `session_setup`, `session_live`, `work_query`, `scale_check`, `on_boot`, `on_death`, `sling_query`, and `tmux_alias`. Contexts and error handling differ: see the matrix below. |
| Pack load | `{{.ConfigDir}}` | Declaring pack root where supported. Pack `[global].session_live` resolves it at load time and leaves other variables for runtime. Local agent `pre_start` also uses it. |
| Controller-side environment maps | `$VAR` / `${VAR}` expanded by Gas City | Expanded in workspace, provider, agent, and raw/abstract upstream `env` maps when building the session environment (unset variables become empty). Distinct from shell execution and from prompt rendering: prompts receive the raw `Agent.Env` map, so `"$MY_VAR"` renders literally in a prompt while expanding in the session env. |
| Formula values | `{{name}}` substituted by formula compiler/instantiation | Declared `[vars]` and invocation values; distinct from Go `{{.Field}}`. Only documented fields are substituted. |
| Shell | `$NAME` or `${NAME}` by shell | Only when a shell actually runs and the variable is supplied or inherited. Quote paths, e.g. `"${GC_CITY}/file"`. TOML parsing does not expand shell variables. |
| Relative paths | Field-specific resolution | Prefer documented declaring-pack, declaring-file, formula-file, or city-relative paths. Note: relative `work_dir` is city-root-relative; `session_setup_script` has a legacy fallback to city-relative if source-relative is absent. |
| Sling query | `{}` | Replaced by bead ID after Go template expansion in `sling_query`; not a general placeholder. |

## Prompt template context

Prompt rendering (`renderPrompt` / `buildTemplateData` in `cmd/gc/prompt.go`) uses a dedicated context (`PromptContext`) providing agent metadata, branch info, query templates, and provider settings. Custom `Agent.Env` keys are merged at lower priority than the built-in fields below (as raw unexpanded strings).

> [!NOTE]
> - **`.template.md` required:** Plain `.md` prompt files skip Go template execution. A rendering error can log a diagnostic to stderr and return the raw body even under `--strict`.
> - **Fields absent from prompts:** `{{.Agent}}`, `{{.Session}}`, `{{.CityName}}`, `{{.AgentBase}}`, and `{{.WorktreesRoot}}` are **NOT** in the prompt template context (they render empty or `<no value>`). Use `{{.AgentName}}` for the qualified agent name.
> - **`gc prime` ambient env caveat:** `gc prime` reads ambient `GC_ALIAS` / `GC_AGENT` (for `.AgentName`), `GC_DIR` (for `.WorkDir`), and `GC_BRANCH` (for `.Branch`) before falling back to target config (startup rendering supplies a resolved `WorkDir` and leaves `Branch` empty in that constructor). When testing another agent from an active session, clear or set representative `GC_*` vars, use `gc prime --strict --json`, and inspect both `content` and stderr.

| Template Field | Meaning | Portable use / caveat |
| --- | --- | --- |
| `{{.CityRoot}}` | City root directory path | City-owned files; not the root of an independently imported pack. |
| `{{.AgentName}}` | Qualified agent name (e.g. `rig/polecat-1` or `mayor`) | Agent identification in prompt templates. |
| `{{.TemplateName}}` | Config template name (e.g. `polecat` or `mayor`) | Unqualified backing template name for self-identification and template lineage. |
| `{{.BindingName}}` | Active import binding name (e.g. `x`, `gastown`) | Empty when unbound; identifies the pack import binding without a trailing dot. |
| `{{.BindingPrefix}}` | Import binding prefix with trailing dot (`BindingName + "."`) | Empty `""` when unbound; e.g. `"x."` when imported under `[imports.x]`. Use `{{.BindingPrefix}}` instead of hardcoding `x.` when referencing binding-prefixed skills, agents, or routes in portable pack prompts. |
| `{{.RigName}}` / `{{.Rig}}` | Rig name (`{{.Rig}}` is an alias for `{{.RigName}}`) | Rig-scoped operations; do not construct a filesystem path from the name. |
| `{{.RigRoot}}` | Absolute path to the rig root | Rig-owned files; city-scoped agents have no rig root. |
| `{{.WorkDir}}` | Session working directory | Working directory for the session. `Agent.dir` establishes rig identity and defaults the working directory to the rig root when `work_dir` is unset (or `ResolveDirPath(cityPath, dir)` if unmatched); relative `work_dir` is city-root-relative and overrides `dir`. |
| `{{.IssuePrefix}}` | Issue prefix | Issue tracking prefix. |
| `{{.Branch}}` | Current Git branch | Populated from `GC_BRANCH` in `gc prime`; unset in startup prompt constructor. |
| `{{.DefaultBranch}}` | Default mainline branch | Falls back to live `origin/HEAD` probe in prompt templates. |
| `{{.WorkQuery}}` | Command to find available work | From `Agent.EffectiveWorkQuery`. |
| `{{.AssignedInProgressQuery}}` | Command to find assigned in-progress work | From `Agent.EffectiveAssignedInProgressQuery`. |
| `{{.AssignedReadyQuery}}` | Command to find pre-assigned ready work | From `Agent.EffectiveAssignedReadyQuery`. |
| `{{.RoutedPoolQuery}}` | Command to find unassigned routed pool work | From `Agent.EffectiveRoutedPoolQuery`. |
| `{{.SlingQuery}}` | Command template to route work to this agent | From `Agent.EffectiveSlingQuery`. |
| `{{.ProviderKey}}` | Resolved provider name (e.g. `claude`) | Branching on provider in prompts or template selection. |
| `{{.ProviderDisplayName}}` | Human-readable provider name (e.g. `Claude Code`) | Display representation. |
| `{{.InstructionsFile}}` | Project instructions filename (e.g. `CLAUDE.md`, `AGENTS.md`) | Provider-aware instruction fallback. |
| `{{.ConfigDir}}` | `Agent.SourceDir` if set, else city root | For imported-pack agents this is the declaring pack root (not `agents/<name>/`); for included city fragments it is the fragment's directory (`fragDir`). Use for declaring-pack assets (e.g. `{{.ConfigDir}}/skills/...`). |

## Field-to-context matrix (setup, work_dir, and query/hook templates)

Non-prompt Go templates use either `PathContext` (`internal/workdir/workdir.go`) or `SessionSetupContext` (`cmd/gc/pool.go`). Note that vendored `config.md` inaccurately implies `work_dir` shares `session_setup` placeholders; in v1.5.1 they use different structs and different failure modes:

| Fields | Context struct | Available fields | Template error behavior |
| --- | --- | --- | --- |
| `work_dir` | `PathContext` | `Agent`, `AgentBase`, `Rig`, `RigRoot`, `CityRoot`, `CityName`, `WorktreesRoot`, `DefaultBranch` | Fails closed (returns error in `ResolveWorkDirPathStrict`). Relative results resolve against city root. |
| `work_query`, `scale_check`, `on_boot`, `on_death`, `sling_query` | `PathContext` | Same `PathContext` fields (`WorktreesRoot` included; no `Session`, `WorkDir`, or `ConfigDir`) | Logs error and falls back to raw template string. |
| `tmux_alias` | `PathContext` | Same `PathContext` fields | Field-specific alias sanitization; no `Session`, `WorkDir`, or `ConfigDir`. |
| `session_setup`, `pre_start`, `session_live` | `SessionSetupContext` | `Session`, `Agent`, `AgentBase`, `Rig`, `RigRoot`, `CityRoot`, `CityName`, `WorkDir`, `ConfigDir`, `DefaultBranch` (no `WorktreesRoot`) | Bad template can survive as raw command text and fail only at shell execution. |

- `DefaultBranch` in both `PathContext` and `SessionSetupContext` is the **configured value only** (no live `origin/HEAD` git probe, unlike prompts).
- `ConfigDir` in `SessionSetupContext` follows the same `Agent.SourceDir` (declaring pack root or included city fragment dir) else city root rule.

## Named-session identity vs agent identity

- **Backing agent qualified name (`dir/binding.name` / template qualified name):** The canonical configuration identifier of the backing agent template (e.g. `myrig/x.rig-owner` or `myrig/rig-owner`). Inspect via `gc agent list --json` (`qualified_name`) — do **not** rely on `gc config show --json` for this, because the serialized config struct excludes `BindingName`. Use `gc config show` / `gc config explain --agent` for configuration and provenance.
- **Named session addressable identity (alias / `dir/name`):** The runtime addressable identity of a `[[named_session]]` (e.g. `myrig/rig-owner` for root `[[named_session]]` declarations with `name`, without the binding prefix; pack-imported named sessions with `BindingName` still include `binding.`). Inspect via `gc session list --state open --json` (never `--state all` for active lookups).
- **Command targeting:** Commands like `gc session nudge <id-or-alias>` target the session ID or session alias (`dir/name`), not the backing agent config name (`dir/binding.name`).

## Process environment

| Variable | Scope supported by evidence | Meaning and use |
| --- | --- | --- |
| `GC_BIN` | Pack command | Invoking `gc` executable; use `"$GC_BIN"` for recursive calls. |
| `GC_CITY`, `GC_CITY_PATH` | Pack command; pack doctor | City root; equivalent in these contexts. Do not assume identical availability elsewhere. |
| `GC_CITY_NAME` | Pack command | City name; supervisor route construction where applicable. |
| `GC_CITY_RUNTIME_DIR` | Pack command | City runtime state root; avoid hardcoded runtime paths. |
| `GC_PACK_DIR` | Pack command and doctor; exec order when a formula layer exists | Defining pack root; reliably set for pack-discovered orders (which always have a formula layer). Availability elsewhere is context-dependent. |
| `GC_PACK_NAME` | Pack command | Defining pack name. |
| `GC_PACK_STATE_DIR` | Pack command | Per-city state directory for that pack; use for mutable pack state. |
| `GC_SUPERVISOR_URL` | Pack command, conditional | Loopback HTTP supervisor base URL only when available; can be unset and inherited values are not forwarded. |
| `PACK_DIR` | v1.5.1 exec order with a formula layer | Reliably resolves to the pack root for orders discovered from a pack (which always receive a formula layer); absent only for the rare order with no formula layer. Use `"$PACK_DIR/assets/scripts/..."` for pack assets. |
| `ORDER_DIR` | v1.5.1 exec order with a source path | Directory containing the order definition; absent when the order has no source. Use for order-local files when appropriate. |
| `GC_STORE_ROOT`, `GC_STORE_SCOPE` | v1.5.1 exec order | Target store root and scope (`city` or `rig`); use for store-scoped operations instead of inferring from the current directory. |
| `GC_RIG`, `GC_RIG_ROOT` | v1.5.1 exec order | Rig identity and root for a rig target; root is empty for a city target. A rig-qualified order may still supply `GC_RIG` for a city target. |
| `GC_DIR` | Agent session, context-dependent | The v1.5.1 session setup uses the session working directory, which can be a worktree. Confirm process and scope; it is not necessarily the rig root. |
| `GC_SESSION` | `session_setup_script` | Session context supplied alongside existing `GC_*` variables. |
| `GC_ALIAS`, `GC_AGENT` | Custom work query | For assigned-work queries prefer `GC_ALIAS` as documented; `GC_AGENT` retains the runtime value in the named-session case. |

> [!NOTE]
> **Order env precedence:** `gc order show --json` inspects discovery and static config (`source`, `formula_layer`, configured `[order.env]`). At runtime, the runner derives `PACK_DIR`/`GC_PACK_DIR` from `formula_layer`, sets store/rig vars, and overlays dispatch-time vars **last** (the static `[order.env]` reserved-key guard does not cover dynamic dispatch vars — avoid naming invocation arguments after `GC_*`, `PACK_DIR`, or `ORDER_DIR` keys).

## Formula variables and file paths

| Form | Semantics |
| --- | --- |
| `[vars] name = "default"`, `{{name}}` | Default or caller-supplied value in documented fields including descriptions, titles, notes, assignee and metadata; specific controls also support variables, e.g. `check.max_attempts`. Defaults may refer to other vars; supplied values are not re-expanded. Table declarations support `required`, `enum`, `pattern` and `default`; required and default cannot coexist. |
| `{{binding_prefix}}` | Portable pack-authoring `[vars]` convention (not a built-in compiler variable; formula materialization takes an independent vars map). Have callers pass `binding_prefix` explicitly (including `""` for unbound use) and forward it via `expand_vars` in composed formulas. A default like `"x."` is a deployment default and will still route to `x` under a renamed import unless overridden. |
| `{{convoy_id}}` | Reserved targeted-v2 input convoy; do not declare or supply it. Use exact spelling with a targeted invocation. |
| `{{bead_id}}` | Forbidden in v2; use convoy-based derivation. `{{issue}}` is a deprecated compatibility alias. |
| `description_file = "../assets/..."`, `check.path = "../assets/..."` | Asset lookup uses formula-layer precedence; higher layers can shadow the asset. Descriptions larger than **4,096 bytes** become a file pointer the agent must read at runtime (raw `{name}` / `{{var}}` placeholders are **not** rewritten in externalized files — keep variable-bearing descriptions ≤ 4,096 bytes or avoid placeholders). Non-asset relative `check.path` values resolve against the runtime work or store context, not the formula file. |
| `[session.acp]` & `[[patches.provider]]` | In `city.toml`, `[session]` sets `provider = "tmux"` (`progress_stall_timeout` is deprecated/ignored under Reconciler v2), `[session.acp]` holds `handshake_timeout`, `nudge_busy_timeout`, and `output_buffer_lines`, and `[providers.<name>.option_defaults]` holds `permission_mode = "unrestricted"` (required in v1.6.0 because ACP holds `session/request_permission` prompts on `/pending` + `/respond`). Environment vars in `[workspace.env]` (e.g. `CLAUDE_CODE_DISABLE_AUTO_MEMORY = "1"`) are inherited by spawned sessions via `cmd.Env`. |
| `conditionPATH()` (`[steps.check]`) | `[steps.check]` unsets `GC_RIG_ROOT`/`GC_DIR`, sets `GC_STORE_PATH`, and strips `uv` from `PATH`. Check scripts and `gc_ops.py` must run pure `python3` stdlib (zero `PyYAML`, zero `uv`). |
| `prompt_template`, `session_setup_script`, `overlay_dir` | Relative agent paths resolve from the declaring config/pack (`//` is city-root-relative for prompt and setup-script paths, not universal). `session_setup_script` also has a legacy fallback to a city-relative file when the source-relative file is absent — verify the file actually exists inside your pack. |

## Verification command-to-guarantee table

| Command | What it proves | What it does **not** prove |
| --- | --- | --- |
| `gc lint <pack>` | Pack structure, schema, and static references | Live city binding resolution or runtime shell execution |
| `gc config show --validate` | City TOML parse and config validation | Backing agent `qualified_name` (`BindingName` is excluded from `config show --json`) |
| `gc config explain --agent <name>` | Effective agent config and field provenance | Runtime session alias or rendered prompt |
| `gc agent list --json` | Resolved backing agent `qualified_name` (`dir/binding.name`) | Active session IDs or aliases |
| `gc session list --state open --json` | Active session IDs, aliases (`dir/name`), and backing templates (never pass `--state all` for active lookups: in v1.6.0 it returns unbounded closed history, forces a local read, and drops `running` and `_cache_age_s`) | Prompt rendering |
| `gc ready` / `gc beads list --format=json` | Split-safe ready work and workflow/step beads across `.gc/store` and Dolt (`gc bd ready` is refused on split cities; `gc bd list` only scans the Dolt work store) | Cross-city locking or Dolt health |
| `gc prime --strict --json <agent>` | Rendered prompt `content` and stderr diagnostics (requires `.template.md`) | Ambient-env independence (reads `GC_ALIAS`/`GC_AGENT`/`GC_DIR`/`GC_BRANCH` if set in caller env) |
| `gc formula show <name> --json` | Compiled graph, dependencies, silently dropped unknown keys, and selected prose preview (scope: `--rig` → `--city` → `GC_RIG` → cwd → city) | Required runtime-var validation or ordinary step `assignee`/`metadata` (`gc.run_target`) substitution — validate those with an isolated fixture smoke test |
| `gc order show <name> --json` | Order discovery (`source`, `formula_layer`) and static `[order.env]` | Runtime dispatch-var precedence or formula-order layer override behavior |
| `uv run --no-project --script <pack>/tests/run.py` | Offline 4-layer verification in `/tmp`: real `gc` formula matrix + `gc prime --strict`, `contracts.toml` metadata/enum/ordering/prose invariants, check scripts & hooks under fault injection, and pack commands + SQLite `dolt` vs. `result.schema.json` | Live LLM prompt compliance, live controller/tmux/Dolt concurrency, or untested order/doctor scripts |
| `gc <binding> validate --fast` | Sub-3s structural gate: scratch `gc config show --validate`, shebang-aware `bash -n`/`sh -n`, Python `compile()` (including embedded heredocs), overlay JSON, and 6 local doctor checks | Linting (`shellcheck`/`ruff`), offline behavioral tests (`pack-tests`), or live `gc doctor` |
| `gc <binding> validate` | Full gate: everything in `--fast` plus `shellcheck -S warning` (`shell-lint`), `ruff check --select F,E9,B` on `.py` files and embedded heredocs (`python-lint`), `pack-tests`, and full `gc doctor` | Live end-to-end LLM workflow execution |
