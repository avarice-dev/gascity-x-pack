# Gas City source documents

The linked files are offline snapshots from the Gas City repository at tag `v1.5.1` (commit `4f698fe2a7eefae49e545c5e38189f1b63fb9b39`), the same version as the installed `gc`. The upstream MIT license is in [upstream/LICENSE](upstream/LICENSE). Links inside the unmodified snapshots may point to documents not included here (or use web-style paths for files that are vendored below). This guide records decision points, not a replacement for the complete schemas. When a vendored doc and the live binary (`gc config show --json`, `gc agent list --json`, `gc prime --strict --json`, or `gc formula show --json`) disagree, the live binary and [v1.5.1-evidence.md](v1.5.1-evidence.md) win.

Known divergences within these v1.5.1 documents, verified against the installed binary and Go source:

- **Pack spec `[[named_session]]` omits `name`:** [pack-spec.md §1.2.5](upstream/docs/reference/specs/pack-spec.md#125-named_session) omits `name`, which [config.md](upstream/docs/reference/config.md) documents and the binary (`NamedSession.IdentityName`) honors as the session's public identity (falling back to `template` when unset; for root declarations targeting an imported agent like `template = "x.rig-owner"`, setting `name = "rig-owner"` produces `dir/rig-owner` instead of `dir/x.rig-owner`, while pack-imported named sessions with a `BindingName` still qualify with `binding.`).
- **`Agent.dir` vs `work_dir`:** [config.md](upstream/docs/reference/config.md) describes `Agent.dir` as "the default working directory when WorkDir is not set", while [pack-spec.md](upstream/docs/reference/specs/pack-spec.md) calls `dir` "an identity prefix, not a filesystem path". In v1.5.1, `dir` establishes rig identity (`ConfiguredRigName`), which resolves to the rig root when `work_dir` is unset (and falls back to `ResolveDirPath(cityPath, a.Dir)` when unmatched); `work_dir` overrides `dir`. Treat `dir` as an identity/rig association prefix and use `work_dir` when explicitly configuring the session working directory.
- **`Agent.work_dir` placeholders:** [config.md](upstream/docs/reference/config.md) states that `work_dir` supports the same placeholders as `session_setup`, but in v1.5.1 `work_dir` uses `PathContext` (which has `WorktreesRoot` and omits `Session`, `WorkDir`, and `ConfigDir`). See the context matrix in [variables.md](variables.md).

## [Harness Recipes](upstream/docs/guides/harness-recipes.md)

Choose a provider that matches the installed harness. Direct use commonly needs only the provider and existing login or ambient credentials. For supported harnesses, an abstract upstream maps `base_url`, `api_key`, and `auth_token` to the harness's serving environment; raw upstream `env` is a harness-specific alternative. Keep secrets as environment references such as `api_key = "$MY_API_KEY"`, never literal credentials. Model slugs and short names in the vendored recipe (e.g. `opus · sonnet · haiku`) are fast-moving illustrative examples rather than an exhaustive catalog: built-in `FlagTemplate` model options accept arbitrary nonempty IDs, declared choices take precedence and can rewrite aliases, and custom providers can omit the open template or the option entirely. Always verify both the resolved Gas City provider option schema (`gc config show --json`) and the installed harness's current model catalog.

## [Set Up a Multi-Agent Engineering Environment](upstream/docs/guides/multi-agent-engineering-environment.md)

Place reusable roles, workflows, scripts, commands, checks, and overlays in a portable pack; city deployment and rig choices in `city.toml`; local site bindings and generated runtime state in `.gc/`. Agents define roles, formulas define reusable work graphs, beads hold work, rigs bind projects, and orders trigger workflows. Start with a small useful configuration and grow from observed needs. Do not distribute machine paths or runtime artifacts as portable pack definitions.

## [Pack Specification](upstream/docs/reference/specs/pack-spec.md)

Pack schema 2 defines `pack.toml` and conventional `agents/`, `formulas/`, `orders/`, `commands/`, `doctor/`, `skills/`, `overlay/`, `template-fragments/` and private `assets/`. Key deep links: [agent discovery (§1.2.4)](upstream/docs/reference/specs/pack-spec.md#124-agent-directories), [`[[named_session]]` (§1.2.5)](upstream/docs/reference/specs/pack-spec.md#125-named_session), and [per-directory path rules (§1.3)](upstream/docs/reference/specs/pack-spec.md#13-per-directory-breakdown). Imports use `[imports.<binding>]`; scope and qualified names matter. Pack-local agent paths resolve according to the declaring pack, while formula and asset layers have their own priority rules. `[global].session_live` resolves `{{.ConfigDir}}` at pack load. The specification lists pack command environment variables and scope flags. Inspect collisions, patches, and actual winning layers instead of assuming the source file is effective.

## [Formula Specification v2](upstream/docs/reference/specs/formula-spec-v2.md)

Declare `[requires] formula_compiler = ">=2.0.0"` for graph-v2 constructs. Key deep links: [file naming and layers (§1.1)](upstream/docs/reference/specs/formula-spec-v2.md#11-file-naming-and-layers) and [description files (§1.8)](upstream/docs/reference/specs/formula-spec-v2.md#18-description-files). Formula compilation creates work steps and orchestrator-owned controls; agents execute work steps. Declare inputs with `[vars]`, validate required inputs, and observe reserved `convoy_id` semantics in [variables.md](variables.md). Explicitly model dependencies: v2 parent dependencies do not automatically gate on all children. Use `description_file` for separate instructions (note that descriptions over 4,096 bytes become a file pointer the agent must read at runtime) and check formula-layer asset resolution. `gc converge` remains a v1 surface according to the spec.

### Unknown keys silently ignored & preview limits (authoring footguns)

- **Silent unknown keys:** Unknown top-level keys (except inside `[requires]`, which is a hard error) and unknown step keys are silently ignored by the v1.5.1 TOML parser (`toml.Unmarshal`). A typo like `dependson` produces no error — the dependency silently vanishes.
- **`gc formula show` preview limits:** Use `gc formula show <name> --json` to inspect the compiled graph, step keys, and dependency edges. However, `formula show` deliberately skips required runtime-var validation (`CompileWithoutRuntimeVarValidation`), and `--var` JSON preview only substitutes selected prose fields (ordinary step assignees and metadata such as `gc.run_target` remain unsubstituted in preview, while compiled expansions substitute their routing values). Always run a targeted smoke test in an isolated fixture to validate routing, required inputs, and runtime controls.

### Accepted but inert / incomplete in v1.5.1

Per [formula-spec-v2.md §4](upstream/docs/reference/specs/formula-spec-v2.md#4-accepted-but-inert) and verified in v1.5.1 Go source:

- **`until` loops (`loop.until`)**: Compiles and validates, but runs exactly once (nothing re-evaluates the condition). Use `check` (`RalphSpec`) for re-execution.
- **`waits_for` gate modes (`all-children` vs `any-children`)**: The runtime does not interpret the `all-children` / `any-children` distinction. Additionally, simple modes infer the spawner from `needs[0]`; with neither `needs` nor `children-of(step-id)`, compilation emits only the label with no readiness-blocking edge. For static fanout, enumerate explicit terminal dependencies.
- **`[steps.gate]` `type` vocabulary & materialization**: Any string is accepted for `gate.type`, and `stepToBead` drops `Gate` fields during materialization (never setting `.await_type == "human"` on the resulting bead, so the bundled human-gate notifier does not fire). `[steps.gate]` still creates a real `blocks` edge — only use it when you supply a verified closure path (manual closure or an external watcher).
- **`vars.<name>.type` (`string`/`int`/`bool`)**: Parsed on `VarDef`, but never enforced (only `required`, `enum`, and `pattern` are checked).

### Normative Formulas v2 Rules (Ralph, Failure Class, Teardown & Continuation)

- **Ralph containers (`KindRalph`):** Do not set `gc.run_target` or `description_file` on Ralph container steps — the engine ignores both. Set `gc.run_target` on inner leaf steps only.
- **`validateDrain` separation:** A single step cannot declare both `check` and `drain`. Put shared-worktree setup in a preceding leaf step before `[steps.drain]`.
- **Fail-closed hard stops (`gc.failure_class = "hard"`):** Use exit code `75` (`EX_TEMPFAIL`) for transient infrastructure retries; stamp `gc.outcome=fail` + `gc.failure_class=hard` (and `max_attempts = 1` on mechanical invariant guards) to halt Ralph immediately without burning retry budget.
- **Post-settlement teardown:** Mark cleanup steps with `gc.scope_role = "teardown"` and `gc.kind = "cleanup"` so they execute after workflow settlement.
- **Continuation groups:** Never share `gc.continuation_group` across `separate`-drain items, because ACP pins `cmd.Dir` / `cwd` for process lifetime.
- **Compile-time conditions:** `condition = "{{...}}"` is evaluated only at compile time. Runtime skips must piggyback inside `[steps.check]` using `gc bd close --force` with `gc.outcome=pass` and a `hold:mayor` `trap`.

## Orders (discovery, triggers, and scope)

Orders live in `orders/` (flat or per-order subdirectories) inside a city or pack and are either **formula orders** (dispatching a formula) or **exec orders** (running a shell script/command). Trigger fields (`gate`, `interval`, `schedule`, `event`, etc.) determine when the order fires; same-name orders in higher-precedence layers override lower ones. Keep the order's **target scope** (`GC_STORE_SCOPE`, `GC_RIG`, `GC_STORE_ROOT`) distinct from the declaring pack's **asset directory** (`PACK_DIR` / `GC_PACK_DIR`). Formula orders append their own discovery layer at highest priority, so a plain `gc formula show` can preview a different same-named recipe than the one the order actually dispatches.

## [Identity Separator Contract v1](upstream/docs/reference/specs/identity-separator-contract-v1.md)

> [!NOTE]
> This specification is specialized reference material detailing exact identity encoding rules, alphabet constraints, two-axis round-tripping rules, and beads-internals matcher history (such as historical `issueops.ActorMatches` / `canonicalActor` archaeology and v1.3.0-rc.1 supersession). It is provided for deep protocol understanding and exact parser compliance, rather than core day-to-day pack authoring guidance.

Raw `/` is the rig/agent boundary and `.` is the city/agent boundary. Their session-name encodings are respectively `--` and `__`; single hyphens and underscores are ordinary name characters. Never collapse the two axes into a common normalized separator. Encoded names are not reliably reversible because literal names can contain doubled separators: retain the raw qualified identity wherever exact recovery matters. The document also records version-specific beads comparison behavior; inspect the pinned implementation rather than assuming historical matcher behavior.

## [Gas City Configuration](upstream/docs/reference/config.md)

This is the field-level schema for city deployment configuration. Check each field's type, scope, default, path resolution, lifecycle timing and template context. In particular `pre_start` runs on the target filesystem, while `session_setup` commands run in the `gc` process; a path valid in one environment may not exist in the other. `work_dir` can differ from rig root. `work_query` and `sling_query` have distinct responsibilities. Use `gc config show --validate`, `gc config explain --agent`, and `gc agent list --json` to check the installed configuration and resolved identities, and inspect the relevant local source when version behavior is uncertain.
