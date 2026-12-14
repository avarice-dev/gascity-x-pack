# x-pack-multi

`x-pack-multi` is a Gas City v2 **mono-pack** configured for stock **Claude Code (`builtin:claude`) + Antigravity (`builtin:antigravity`)**: import it, and a city gets a full multi-agent operating setup from one directory. Beyond the built-in `core` and `bd` packs, it needs only the [prerequisites](IMPLEMENT.md#prerequisites). It bundles:

- persistent coordinator and rig-owner sessions
- Compound Engineering build, review, docs, and research formulas
- operational orders, CLI commands, and doctor checks
- dual-provider (`claude` + `antigravity`) hook overlays and skills

> [!NOTE]
> **Provider assignments are swappable:** The 32 shipped `agents/*/agent.toml` roles split across `claude` (21) and `antigravity` (11) as a starting default, **not** because any role is required to stay pinned to a particular provider. You can freely swap any agent between `claude` and `antigravity` (matching `install_agent_hooks` and `option_defaults.model`) by editing `agents/*/agent.toml` or overriding it in `city.toml` via `[[patches.agent]]`. For a pure Claude Code pack, use the sibling `x-pack` directory in this repository instead.
>
> **Installation path:** Copy this directory into `<city>/x-pack` and import `[imports.x] source = "./x-pack"`. The `x-pack-multi/` name only distinguishes the two variants in the repository so city paths stay identical regardless of which variant you pick.

To adopt it in a city, follow [IMPLEMENT.md](IMPLEMENT.md). **Importing the pack turns on background orders that close beads, migrate routing metadata, rewrite Dolt history, and prune containers**, so first get the city owner's approval for the [decisions listed there](IMPLEMENT.md#decisions-that-need-the-human-owners-approval).

## What's Included

### Formulas (`formulas/`)

| Formula | Purpose |
|---|---|
| `compound-build` | End-to-end brainstorm/plan/decompose/drain (`separate` or `same-session`)/review/publish pipeline |
| `compound-work` | Internal drain-only item implementation in an isolated git worktree (launched by `compound-build` when `drain_policy = "separate"`; standalone invocation is unsupported) |
| `compound-work-item` | Internal serialized shared-worktree item lane for `drain_policy = "same-session"` |
| `compound-plan-review` | Multi-reviewer plan review, synthesis, and revision loop |
| `compound-code-review` | Conditional reviewer selection, parallel review lanes, synthesis, and fix loop |
| `compound-resolution` | Post-review verification gate before publish |
| `docs-sweep` | Multi-target repository documentation audit and integration |
| `docs-sweep-edit` | Single-target documentation edit with path-ownership checks |
| `research` | Structured research dossier workflow (`depth = "light"` or `"deep"`) |
| `research-deep-review` | Adversarial review and revision loop for deep research dossiers |

### CLI Commands (`gc x <command>`)

Replace `x` with your chosen `[imports.<binding>]` name if you import under another binding.

| Command | Purpose |
|---|---|
| `validate` | Run fast static lint (`--fast`) or full live city validation |
| `workflow-status` | Summarize active workflows, ready steps, missing sessions, and open gates |
| `workflow-cleanup` | Dry-run or clean up orphaned convoys (default `>= 30m` old), stale routes, closed-bead worktrees, and stale `in_progress` wisps `>= 6h` old without a live assignee |
| `approve-review` | Record human approval/rejection for parked interactive review gates |
| `rig-audit` | Audit rig registration, routes, Dolt endpoints, existing hook files, and broken links (use `gc doctor` / `check-rig-hygiene` for Docker and worktree checks) |
| `dolt-status` | Inspect external Dolt latency, DB counts, disk usage, backups, and GC |
| `herdr-recover` | Detect and recover stalled Herdr startup prompts |

### Doctor Checks (`doctor/`)

`check-agents-and-prompts`, `check-city-wiring`, `check-external-dolt`, `check-formulas`, `check-materialization`, `check-overlays-and-hooks`, `check-rig-hygiene`, `check-secrets-and-paths`, `check-uv-env`.

### Orders (`orders/`)

Cooldown intervals are minimum eligibility windows between runs, not wall-clock schedules.

| Order | Trigger | Purpose | Changes state |
|---|---|---|---|
| `cleanup-stale-source-beads` | cooldown 4h | Close finished source beads and synthetic input convoys (`>= 10m` old) | Yes: closes beads |
| `docker-cleanup` | cooldown 1h | Prune stopped `gc.managed=true` containers and unused networks | Yes: removes Docker resources |
| `external-dolt-compactor` | cooldown 6h | Delegate to `gc dolt compact` to flatten history past `gc-compact-base` and run GC | Yes: rewrites history |
| `external-dolt-health` | cooldown 5m | Probe Dolt reachability, bead counts, and endpoint parity | No |
| `herdr-enter-recovery` | event `session.woke` | Recover a stalled Herdr startup prompt and prune orphaned markers | Yes: sends Enter / deletes markers |
| `notify-mayor-on-human-mail` | event `mail.sent` | Forward a preview of mail addressed to `human` to the mayor | Sends mail |
| `notify-mayor-on-stalled-bead` | cooldown 10m | Report in-progress workflow beads with no worker activity | Sends mail |
| `notify-mayor-on-workflow-close` | event `bead.closed` | Report closed workflows and failed drain or finalize steps | Sends mail |
| `rig-owner-triage` | cooldown 3h | Nudge active/asleep rig-owners on non-suspended rigs to survey | Wakes sessions |
| `workflow-hygiene` | cooldown 5m | Clear stale `gc.routed_to` on wrapped source beads and migrate open workflow roots | Yes: edits bead metadata |

> [!NOTE]
> **Event log rotation:** Never truncate `.gc/events.jsonl` in place — resetting sequence numbers to `1` leaves GC's event-triggered orders (`bead.closed`, `bead.updated`, `session.woke`, `mail.sent`) stuck behind old `seq:<N>` tracking cursors. Always use `gc events rotate` or `[events.rotation]` in `city.toml` so sequence numbers stay monotonic.

### Skills (`skills/`)

11 bundled skills: `ce-brainstorm`, `ce-plan`, `ce-doc-review`, `ce-work`, `ce-code-review`, `ce-compound`, `docker-tools`, `gascity-authoring`, `gascity-ops`, `mayor-ops`, `repo-docs`. Optional upstream mentions in `ce-*` skills (such as `ce-proof` or `ce-worktree`) are not bundled and are not required.

## Common Operations

The examples below assume `[imports.x]` in `pack.toml` (substitute your binding name if different):

```bash
# Read-only inspection
gc skill list
gc formula show compound-build --var binding_prefix=x. --json
gc x workflow-status
gc x workflow-cleanup            # dry-run (pass --apply to mutate)

# Mutating write: approve (or decline) a parked interactive review gate
# (<report-sha256> is the 64-char report digest from the approval mail)
gc x approve-review <rig> <approval-step-id> <report-sha256> approved
```

## Testing and Verification Equipment

The pack ships its own verification suite so broken formulas, hooks, and scripts are caught before agents run them:

| Equipment | What it checks |
|---|---|
| `gc x validate --fast` | City config in a scratch copy; shell, Python, and overlay JSON syntax; six local doctor checks |
| `gc x validate` | Scratch config and syntax checks, plus `shellcheck` (`-S warning`), `ruff` (`F,E9,B` on `.py` files and embedded heredocs), the isolated test suite, and live `gc doctor` (surfaces named warnings even on exit `0`) |
| `tests/run.py` | Isolated suite: runs check scripts, hooks, and commands against mocks in throwaway `/tmp` fixtures — never touches the live city, Dolt, or rig checkouts (first `uv` run caches `pyyaml` and `jsonschema`) |
| `tests/contracts.toml` | Metadata contract: which files write, read, or mention each workflow metadata key |
| Formula-compiler matrix | Part of `tests/run.py`: compiles every formula with the real `gc` binary and walks each graph |

After importing `x-pack` and registering at least one rig (`[[rigs]]` in `city.toml` + `.gc/site.toml`, required for `check-formulas` to resolve rig-scoped targets), run:

```bash
gc config show --validate
gc x validate --fast
gc x validate                    # full live check including gc doctor
gc x rig-audit
```

Expected semantics:
- Full `gc x validate` requires `shellcheck` and `ruff` ([linter setup](IMPLEMENT.md#shell-and-python-linters)) and exits `0` when `gc doctor` reports warnings — inspect the listed warnings before rollout.
- `gc order check` exits `1` when no orders are due (normal).
- `gc prime --strict <rig>/x.<agent>` emits empty output for suspended rigs (normal).

The isolated suite scans every file under the pack directory, so run it on a clean export (in a checkout used as a rig, materialized `.gc-scripts/`, `.claude/`, `.agents/`, and `.beads/` cause false contract failures):

```bash
out=$(mktemp -d) && git archive HEAD | tar -x -C "$out"   # add uncommitted files with cp
(cd "$out" && uv run --no-project --script tests/run.py -q)   # -v per test, -k PATTERN to filter
rm -rf "$out"
```

## License & Attribution

`x-pack` is released under the [MIT License](LICENSE).

- **Gas City reference documentation** (`skills/gascity-authoring/references/upstream/`): MIT License, Copyright Gas City Contributors ([upstream LICENSE](skills/gascity-authoring/references/upstream/LICENSE)).
- **Compound Engineering skills and reviewer personas** (`skills/ce-*`, `agents/ce-*`): adapted from EveryInc's [`compound-engineering-plugin`](https://github.com/EveryInc/compound-engineering-plugin) workflow methodology for Gas City's self-contained pack runtime.
