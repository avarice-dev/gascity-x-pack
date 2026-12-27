## MANDATORY SKILL REQUIREMENT (READ FIRST)

Load the `repo-docs` skill and references (`{{.ConfigDir}}/skills/...`, fallback `.claude/skills/{{binding_prefix}}repo-docs/` or `.agents/skills/`): `SKILL.md`, `references/simplification.md`, `references/terminology.md`, `references/verification.md`.

## Task: Audit docs and write `sweep-plan.md` (`docs-sweep.plan.v1`)

1. Read `gc.docs_sweep.artifact_root`, `gc.docs_sweep.inventory_path`, `gc.docs_sweep.mode`, `gc.docs_sweep.scope`, and `gc.docs_sweep.include_archive` from workflow root. Read `inventory.md`, `pre-scan.json`, and `stale-refs.json`.
2. **HARD EXCLUSIONS:**
   - **NEVER** schedule an `EDIT-NN` unit targeting `docs/REQUIREMENTS.md` or root `REQUIREMENTS.md` (Rank-1 ground truth — read-only input!).
   - **NEVER** list any file flagged with unjustified errors in `pre-scan.json` or `stale-refs.json` under `no_edits_needed`.
   - Never schedule hand-edits to generated files or `docs/archive/` (unless `include_archive=true`; `docs/archive/README.md` is always editable).
   - Only `.md` files inside `scope` and outside `.git/`, `.beads/`, `.gc/`, `node_modules/`, `vendor/`, `.venv/`, `plans/`, `worktrees/`. A new `.md` file that meets this may be listed.
3. Audit scoped docs against the current codebase and `repo-docs` house style, focusing on **partitioning, cross-doc consistency, and starting leads** rather than exhaustive line-by-line patch specs (each worker will perform a deep independent audit of its 1–2 owned files). **Every confirmed factual discrepancy** between a scoped doc and live code (wrong paths, defaults, fallback values, counts, flags, behaviors, or omitted required test/update steps) MUST be scheduled in an `EDIT-NN` unit — never rationalize a confirmed discrepancy under `no_edits_needed` or "considered and left alone". Group planned edits into disjoint `EDIT-01`, `EDIT-02`, ... units (**max 1–2 files per unit**, keeping coupled docs like an index + child doc together).
4. Write `$ARTIFACT_ROOT/sweep-plan.md` with YAML frontmatter (`schema: docs-sweep.plan.v1`, `scope`, `mode`, `edit_units[]`, `no_edits_needed[]`). If 0 edits are needed (AND neither `pre-scan.json` nor `stale-refs.json` has a blocking finding in an editable file), set `edit_units: []` — this step's check (`transition.sh` -> `mint-convoy`) automatically short-circuits downstream steps without creating an empty branch or worktree!
5. Include one `### EDIT-NN: <title>` section per unit (`Files`, `Baseline Words`, `Planned Moves` as lightweight starting leads / focus areas with key `file:line` pointers and any `pre-scan`/`stale-refs` hits, `Do Not Drop`).
6. Record `gc.docs_sweep.plan_path=$ARTIFACT_ROOT/sweep-plan.md` on workflow root. Do NOT edit repo docs here. Close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Audit complete; sweep-plan.md written"`.

Gated by `.gc-scripts/checks/transition.sh` (`pre_checks = "docs-sweep-check.sh"`, `action = "mint-convoy"`, `mode = "docs-sweep"`). On `gc.attempt > 1`, read `gc.attempt_log` and repair in place.
