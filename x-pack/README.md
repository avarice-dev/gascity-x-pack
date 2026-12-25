# x-pack

`x-pack` is a Gas City v2 **mono-pack** with provider-, model-, and session-agnostic agent roles: import it, and bind runtime settings (`provider`, `model`, `session = "acp"` or `"herdr"`, `sleep_after_idle`) in `city.toml` via `[[patches.agent]]`. Beyond the built-in `core` and `bd` packs, it needs only the [prerequisites](IMPLEMENT.md#prerequisites). It bundles:

- 28 agnostic agent roles (coordinator, rig-owner, operator, researchers, skill workers, and structured JSON reviewers)
- 11 Compound Engineering build, bugfix, review, docs, and research formulas
- 8 city-scoped operational orders, 8 CLI commands, and 10 doctor checks
- Pure-stdlib `python3` operational CLI (`overlay/.gc-scripts/gc_ops.py`) and POSIX `sh` hook/check wrappers
- Claude Code hook overlay and 11 bundled skills

All autonomous workflows operate **without mail, human approval gates, or PR workflows**. Escalation uses bead state and `gc session nudge` (Mayor / Rig Owner only). Publishing lands directly via `publish_mode = "branch" | "ff_local" | "push"` (default `"ff_local"`).

To adopt `x-pack` in a city, follow [IMPLEMENT.md](IMPLEMENT.md).

## What's Included

### Formulas (`formulas/`)

| Formula | Purpose |
|---|---|
| `compound-build` | Tiered (`tiny`, `standard`, `deep`) brainstorm, plan, plan-review, decompose, drain (`separate` or `same-session`), integrate, summarize, code-review, finalize, direct publish (`branch`/`ff_local`/`push`), and teardown pipeline |
| `compound-work` | Drain-only isolated-worktree item implementation (launched by `compound-build` when `drain_policy = "separate"`) |
| `compound-work-item` | Serialized shared-worktree item lane for `drain_policy = "same-session"` |
| `compound-plan-review` | Bounded (`max_attempts = 4`) 3-lane JSON plan review (`ce-coher-rev`, `ce-feas-rev`, `ce-scope-rev`), synthesis, and revision loop with clean-approval short-circuit |
| `compound-code-review` | Bounded (`max_attempts = 4`) deterministic lane selection (`gc_ops.py select-lanes`), parallel JSON review lanes, mechanics/ledger synthesis, and fix loop |
| `compound-resolution` | Read-only post-review verification routed to `run-operator` (`gc_ops.py receipt --ledger ... --verify-json ... --strict`) |
| `compound-bugfix` | Reproducer-first 3-step Red → Green Ralph workflow (`reproduce` → `fix` → `review-and-receipt`) |
| `docs-sweep` | Documentation pre-scan, zero-edit short-circuit, edit convoy, bounded review loop (`max_attempts = 3`), direct publish, and teardown |
| `docs-sweep-edit` | Single-target documentation edit with path-ownership checks and anchor-close piggyback |
| `research` | Structured research dossier workflow (`depth = "light"` or `"deep"`), direct publish, and teardown |
| `research-deep-review` | Adversarial review and revision loop for deep research dossiers |

### Consolidated Tooling (`overlay/.gc-scripts/`)

All Gas City operational scripts, formula `[steps.check]` gates, hooks, orders, and doctor checks run **`python3` directly (pure stdlib, zero `PyYAML`, zero `uv`)** because `gc v1.5.1` `conditionPATH()` strips `uv`. Target-repo Python work (project tests, linters, `discover-gates` output for Python rigs, and `tests/run.py`) stays **`uv`-first**.

- **`gc_ops.py`** — 33 unique pure-stdlib subcommands (34 parsers including the `tier` alias) covering requirements (`resolve`, `validate`, `query`, `diff-guard`, `approve`, `apply-proposal`, `migrate`), hygiene (`provenance`, `doc-bloat`, `comments`, `stale-refs`, `commits`, `gate`, `audit`), language-agnostic verification (`discover-gates`), hooks (`hook-pre`, `hook-post`), review/docs tooling (`select-lanes`, `review-ledger`, `doc-prescan`, `validate-context`, `validate-verdict`, `findings-mechanics`, `validate-doc-claims`, `verify-anchors`), workflow utilities (`classify-tier`/`tier`, `repo-map`, `receipt`, `profile`, `repair`, `rollback`, `mint-convoy`, `resolve-context`).
- **`guard-hook.sh`** — POSIX `sh` `PreToolUse`/`PostToolUse` wrapper with a `<5ms` `case` fast-path (zero `python3` spawn on unrelated tool calls) invoking segment-aware `hook-pre`/`hook-post` (`REQUIREMENTS.md` Bash guard and commit-message parser).
- **`guard-bd-close.sh`** — POSIX `sh` `PreToolUse` guard enforcing `--reason`, blocking container/cross-session closes and raw `bd close` without `gc.outcome` on formula step beads, and unwrapping shell wrappers (`sh -c`, `bash -c`, `eval`, `xargs`, `env -S`, `nice`, `sudo`, `$GC`).
- **`checks/lib-check-helpers.sh`** — shared POSIX helpers (`resolve_rig_root()` with depth-aware `.gc-scripts/` handling and `GC_STORE_PATH` fallback, `resolve_anchor_work_dir()`, automatic rootless `DOCKER_HOST` fallback when unset, `run_py()`, 4-leg `gmol_ready()`, `batch_skip_beads()` stamping `gc.outcome` before close, stderr digest cap, `fail_hard()`).
- **`checks/review-approved.sh`** — unified fail-closed verdict reducer (`--kind design|implementation|research|generic`) supporting custom step-metadata keys, root-bead verdict fallback for `generic`, and `ledger-summary.json` validation (`gc.review_ledger.v1`, matching `reviewed_sha`, zero `coverage_errors`/`open_blocking`, approving verdict) when `gc.build.code_review_iter_dir` is set.
- **`checks/verify-project.sh`** — language-agnostic gate runner consuming `gc_ops.py discover-gates` (priority locking across `.gc-verify.toml` > docs > `Makefile`/`Justfile` > build manifests > linter/CI configs; `REQUIREMENTS.md` `verify` commands always additive), `UNCOVERED` reporting, FD 3 tab-delimited execution with `< /dev/null 3<&-` stdin isolation, mutation check before infra-exit routing (`124|125|126|127|130|137|143`; crash signals fail as real failures), `--mode item|integration|repro-red|fix-green`, and `gc.bugfix.artifact_root` support.
- **`checks/worktree-commit-hygiene.sh`** — clean tree, `HEAD > base_sha`, `gc.work_dir == work_dir`, checkpoints, and `gc_ops.py gate --bundle work` via `resolve-context`.
- **`checks/repo-guard-check.sh`** — thin `[steps.check]` wrapper over `resolve-context` and `gc_ops.py diff-guard` / `gate` (`EX_TEMPFAIL = 75`), also catching uncommitted working-tree `REQUIREMENTS.md` mutations under a bead.
- **`checks/transition.sh`** — idempotent piggyback transition runner (`--action mint-convoy|close-anchor|integrate|setup-review|skip-on-verdict|teardown`, supporting `gc.transition.pre_checks`), with mode-specific `decomposition_path`/`plan_path` precedence, `docs-sweep` short-circuiting excluding lifecycle/scope beads, `close-anchor` stamping `gc.outcome=pass`, and separate-drain child worktree cleanup in `teardown`.
- **`publish-research.sh`** — research publisher honoring `publish_mode = "branch" | "ff_local" | "push"`, recording `gc.research.publish_error` and preserving a recovery branch on failed `push` or `ff_local` rather than silently succeeding.

Key operational behaviors:
- **Workflow discovery & scope latch:** Coordinator prompts and skills use `gc formula catalog` so internal sub-formulas remain hidden. `compound-build`, `docs-sweep`, and `research` wrap pre-teardown work in a terminal `body` scope latch (`gc.kind = "scope"`, `gc.scope_role = "body"`) so finalization waits on publish/finalize and `teardown` runs only after settlement.
- **`compound-build` `tier = "tiny"` & DAG safety:** Uses a dedicated `implement-tiny` leaf step (`max_attempts = 2`), `prepare` `skip-on-verdict` short-circuiting, `tier != tiny` guards on `compound-plan-review`, and `needs = ["prepare", "decompose"]` on `prepare-shared-worktree` and `implement`.
- **Split `ce-work` verification ownership:** On decomposed workflow items, workers run focused regression/behavior checks plus formatting on edited files while `transition.sh` owns full `verify-project.sh` verification on the committed SHA (`implement-tiny` and `integrate-implementation` defer full suites to `transition.sh --action integrate`, `max_attempts = 2`). Standalone and non-transitioned runs own full repo-discovered gates. Go's default `format` gate uses `test -z "$(gofmt -l .)"`.
- **Structured YAML pre-mint validation:** `gc_ops.py mint-convoy` validates `compound-build` `work_items` atomically before creating any convoy or child bead — requiring a non-empty list, non-empty repo-relative `files`, matching `metadata.plan_unit` (when plan unit IDs exist), a valid acyclic `depends_on` graph, and a minimum 40-char rendered body (omitting YAML `description` when `### <ID>` carries the full section).
- **Review lane identity & strict gates:** Multi-lane shared reviewer agents emit the logical lane key (`ce.review_key` metadata or lane filename stem) as `"reviewer"` (optionally recording `"agent"`), resolved first by `findings-mechanics` and `review-ledger`. `gc_ops.py resolve-context` supplies canonical context and loop attempt to checks and review prompts. `compound-resolution` runs `gc_ops.py receipt --ledger ... --verify-json ... --strict`.
- **Publish & requirements guards:** `docs-sweep` `finalize` fails closed unless `gc.docs_sweep.review_verdict == "pass"` and the launcher checkout matches frozen `gc.docs_sweep.base_branch` in `ff_local` mode; `research` `light-verify` persists `gc.research.approved_dossier_sha256` on the root bead. `gc_ops.py apply-proposal` validates, merges/appends, and stamps `approved_sha256` in `REQUIREMENTS.md` in one step.
- `gc_ops.py findings-mechanics` accepts `--mode auto|code|plan|generic`; `review-ledger --ledger` persists cross-iteration state with line-shift-tolerant finding keys (`sha256(reviewer|loc|normalized_title)[:16]`).
- `docker-cleanup.sh` falls back to `/run/user/$(id -u)/docker.sock` when `DOCKER_HOST` and `XDG_RUNTIME_DIR` are unset.

### CLI Commands (`gc x <command>`)

Replace `x` with your chosen `[imports.<binding>]` name if you import under another binding.

| Command | Purpose |
|---|---|
| `validate` | Run fast static lint (`--fast`) or full live city validation (syntax, `shellcheck`, `ruff`, pack test suite, `gc doctor`) |
| `explain` | Inspect a workflow or step bead (formula-agnostic state, outcome, failure class, work dir, artifact root) |
| `land` | Directly land a workflow branch onto a target branch (`--ff-only`, `--merge`, optional `--push`; zero PR flags) |
| `workflow-status` | Summarize active workflows, ready steps, missing sessions, and open gates |
| `workflow-cleanup` | Dry-run or clean up orphaned convoys, stale routes, closed-bead worktrees, and stale `in_progress` wisps |
| `rig-audit` | Audit rig registration, routes, Dolt endpoints, hook overlays, `gc_ops.py audit --summary`, `doc-prescan`, and unmerged branches |
| `dolt-status` | Inspect external Dolt latency, DB counts, disk usage, backups, and GC |
| `herdr-recover` | Detect and recover stalled Herdr startup prompts |

### Doctor Checks (`doctor/`)

10 checks: `check-acp-and-ralph`, `check-agents-and-prompts`, `check-city-wiring`, `check-external-dolt`, `check-formulas`, `check-materialization`, `check-overlays-and-hooks`, `check-rig-hygiene`, `check-secrets-and-paths`, `check-uv-env`.

### Orders (`orders/`)

Cooldown intervals are minimum eligibility windows between runs, not wall-clock schedules.

| Order | Trigger | Purpose | Changes state |
|---|---|---|---|
| `docker-cleanup` | cooldown 4h | Prune stopped `gc.managed=true` containers and unused networks | Yes: removes Docker resources |
| `external-dolt-compactor` | cooldown 6h | Delegate to `gc dolt compact` to flatten history past `gc-compact-base` and run GC | Yes: rewrites history |
| `external-dolt-health` | cooldown 15m | Probe Dolt reachability, bead counts, and endpoint parity (`reserved_dispatch = false`) | No |
| `herdr-enter-recovery` | event `session.woke` | Recover a stalled Herdr startup prompt (fast-exits `0` if no Herdr markers exist) | Yes: sends Enter / deletes markers |
| `notify-mayor-on-stalled-bead` | cooldown 15m | Detect stalled workflow beads (including ACP sessions without transcripts), ACP silence, and claim contention; wake mayor via `gc session nudge` | Nudges mayor |
| `notify-mayor-on-workflow-close` | event `bead.closed` | Notify mayor on closed workflows and failed drain/finalize steps via `gc session nudge` (bounded retries) | Nudges mayor |
| `rig-owner-triage` | cooldown 3h | Nudge active/asleep rig-owners on non-suspended rigs to survey (`timeout = "120s"`) | Wakes sessions |
| `workflow-hygiene` | cooldown 15m | Clear stale `gc.routed_to`, migrate open workflow roots, run 4h stale-source-bead cleanup, and audit orphaned worktrees | Yes: edits/closes beads |

> [!NOTE]
> **Event log rotation:** Never truncate `.gc/events.jsonl` in place — resetting sequence numbers to `1` leaves GC's event-triggered orders (`bead.closed`, `session.woke`) stuck behind old `seq:<N>` tracking cursors. Always use `gc events rotate` or `[events.rotation]` in `city.toml` so sequence numbers stay monotonic.

### Agents (`agents/`)

28 provider-, model-, and session-agnostic roles:

- **Reviewers (17):** `ce-adv-rev`, `ce-agent-rev`, `ce-api-rev`, `ce-coher-rev`, `ce-corr-rev`, `ce-deploy-ver`, `ce-fe-race-rev`, `ce-feas-rev`, `ce-learnings`, `ce-maint-rev`, `ce-mig-rev`, `ce-perf-rev`, `ce-rel-rev`, `ce-scope-rev`, `ce-sec-rev`, `ce-std-rev`, `ce-test-rev`.
- **Skill workers (6):** `ce-brainstorm`, `ce-compound`, `ce-cr-synth`, `ce-plan`, `ce-pr-synth` (plan-review synthesizer), `ce-work`.
- **Core / Ops (5):** `ce-cr-selector`, `mayor`, `researcher`, `rig-owner`, `run-operator`.

### Skills (`skills/`)

11 bundled skills: `ce-brainstorm`, `ce-plan`, `ce-doc-review`, `ce-work`, `ce-code-review`, `ce-compound`, `docker-tools`, `gascity-authoring`, `gascity-ops`, `mayor-ops`, `repo-docs`.

## Common Operations

The examples below assume `[imports.x]` in `pack.toml` (substitute your binding name if different):

```bash
# Read-only inspection
gc skill list
gc formula catalog
gc formula show compound-build --var binding_prefix=x. --json
gc x explain <bead-id>
gc x workflow-status
gc x workflow-cleanup            # dry-run (pass --apply to mutate)
gc x rig-audit

# Direct branch landing (zero PR flags)
gc x land <branch> --target main --ff-only
gc x land <branch> --target main --merge --push
```

## Testing and Verification

| Equipment | What it checks |
|---|---|
| `gc x validate --fast` | City config in a scratch copy; shell, Python, and overlay JSON syntax; six local doctor checks |
| `gc x validate` | Scratch config and syntax checks, plus `shellcheck` (`-S warning`), `ruff` (`F,E9,B`), the isolated test suite, and live `gc doctor` |
| `tests/run.py` | Isolated offline suite against mocks in `/tmp` — formula DAGs, metadata contracts, static portability/policy guards, `gc_ops.py` unit tests, check scripts, hooks, commands, and schemas |
| `tests/contracts.toml` | Metadata contract registry verified against all pack files and compiled graphs |

```bash
gc config show --validate
gc x validate --fast
gc x validate                    # full live check including gc doctor
gc x rig-audit

# Run the isolated test suite directly (uv-first for repo Python tooling)
uv run --no-project --script tests/run.py -q
```

Expected semantics:
- Full `gc x validate` requires `shellcheck` and `ruff` ([linter setup](IMPLEMENT.md#shell-and-python-linters)) and exits `0` when `gc doctor` reports warnings — inspect the listed warnings before rollout.
- `gc order check` exits `1` when no orders are due (normal).
- `gc prime --strict <rig>/x.<agent>` emits empty output for suspended rigs (normal).

## License & Attribution

`x-pack` is released under the [MIT License](LICENSE).

- **Gas City reference documentation** (`skills/gascity-authoring/references/upstream/`): MIT License, Copyright Gas City Contributors ([upstream LICENSE](skills/gascity-authoring/references/upstream/LICENSE)).
- **Compound Engineering skills and reviewer personas** (`skills/ce-*`, `agents/ce-*`): adapted from EveryInc's [`compound-engineering-plugin`](https://github.com/EveryInc/compound-engineering-plugin) workflow methodology for Gas City's self-contained pack runtime.
