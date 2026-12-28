## MANDATORY SKILL REQUIREMENT (READ FIRST)

Load BOTH `code-simplification/SKILL.md` AND `boring-engineering/SKILL.md` (`{{.ConfigDir}}/skills/...`, fallback `.claude/skills/{{binding_prefix}}...` or `.agents/skills/...`). Follow them strictly.

## Task: Audit code and write `sweep-plan.md` (`simplify-sweep.plan.v1`)

1. Read `gc.context.{artifact_root,base_sha}`, `gc.var.mode` (default `"sweep"`), `gc.var.scope` (default `"all"`), `gc.var.compare_ref` (default `""`), and `gc.var.max_items` (default `"5"`) from workflow root, plus `$ARTIFACT_ROOT/repo-map.md`, `gates.yaml`, `scope-diff.txt` (if present), and any `REQUIREMENTS.md` / `docs/REQUIREMENTS.md` as **read-only** context.
2. **HARD EXCLUSIONS:**
   - **NEVER** include `REQUIREMENTS.md` or `docs/REQUIREMENTS.md` in any item's `files` (read-only ground truth).
   - **NEVER** target `.git/`, `.beads/`, `.gc/`, `.gc-scripts/`, `plans/`, `node_modules/`, `vendor/`, or `.venv/`.
   - Every item's `files` list must be **disjoint** across all items, and total items must not exceed `max_items`.
3. Audit code within `scope` (or `compare_ref..base_sha` when `mode == diff`) for high-leverage simplifications that make control flow, state, or ownership easier to follow without changing observable behavior. Avoid cosmetic churn or speculative abstractions.
4. Write `$ARTIFACT_ROOT/sweep-plan.md` with YAML frontmatter:
   ```yaml
   schema: simplify-sweep.plan.v1
   mode: sweep # audit | sweep | diff
   scope: all
   items:
     - id: SIMP-01
       title: "<concise imperative title>"
       files: ["path/to/file.py"]
   ```
   - If `mode == audit` or nothing merits changing, set `items: []` and document findings/recommendations in the body — `transition.sh` (`mint-convoy`) will short-circuit downstream steps cleanly.
   - For each item in `items`, include a `### SIMP-NN: <title>` section with `Files`, `Complexity Problem`, `Planned Simplification`, `Invariants to Preserve`, and `Verification`. Workers may return `simplified`, `unnecessary`, or `deferred`.
5. Do **NOT** edit repo code here.
6. Close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Audit complete; sweep-plan.md written"`.

Gated by `.gc-scripts/checks/transition.sh` (`action = "mint-convoy"`, `mode = "simplify-sweep"`). On `gc.attempt > 1`, read `gc.attempt_log` and repair in place.
