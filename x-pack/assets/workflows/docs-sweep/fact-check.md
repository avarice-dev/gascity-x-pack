## MANDATORY SKILL REQUIREMENT (READ FIRST)

Load `repo-docs` (`SKILL.md`, `references/verification.md`, `references/simplification.md`) from `{{.ConfigDir}}/skills/`, `.claude/skills/{{binding_prefix}}repo-docs/`, or `.agents/skills/`.

## Task: Fact-check ALL concrete claims on touched docs + mechanical verification

1. Read `gc.docs_sweep.artifact_root`, `gc.docs_sweep.base_sha`, `gc.docs_sweep.worktree`, and `gc.docs_sweep.inventory_path` from workflow root. Operate read-only inside `$SWEEP_WT`.
2. **Scope (H3):** Check **ALL concrete claims on every touched doc file** (not just added/modified diff lines!) — file/directory paths, CLI commands/flags, config keys, env vars, numeric constants, required test/update lists — alongside `stale-refs.json` findings and authoritative `docs/REQUIREMENTS.md` (if present). Also spot-check concrete claims (paths, commands, symbols, test lists) in untouched in-scope docs listed in `$INVENTORY_PATH` so factual errors missed by the initial audit are not left behind. Do not run application test suites.
3. Run mechanical link/anchor/fence checks (`references/verification.md`): relative links + `#anchor` (fence-aware), JSON/TOML/YAML/Mermaid fence validity, heading hierarchy, orphan docs from parent index.
4. Bind the review to this attempt and commit; the frontmatter must carry `workflow_id` (workflow root ID), `attempt`, and `reviewed_sha` with these values:
   ```bash
   S="${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts"
   ATTEMPT="$(python3 "$S/gc_ops.py" resolve-context --bead-id "$("$S/current-bead" --id)" | jq -er .attempt)" &&
   REVIEWED_SHA="$(git -C "$SWEEP_WT" rev-parse HEAD)" &&
   REVIEW_DIR="$ARTIFACT_ROOT/evidence/review/docs-sweep/attempt-$ATTEMPT" && mkdir -p "$REVIEW_DIR"
   ```
5. Write `$REVIEW_DIR/fact-check.md` with exact `docs-sweep.review.v1` YAML frontmatter (`schema`, `stage: fact-check`, `verdict: pass|findings`, `blocking_count`, `non_blocking_count`, `findings[]`). Every finding needs `id`, `file`, `severity` (`blocking`|`non-blocking`), and `summary`; counts must match. **Severity rule:** every confirmed factual inaccuracy (wrong path, symbol, flag, exit code, constant, behavior, or omitted required test/step) MUST be `blocking`; reserve `non-blocking` strictly for minor style or phrasing nits.
6. Record `gc.docs_sweep.fact_check_path=$REVIEW_DIR/fact-check.md` on workflow root and close via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Fact-check complete"`.

Gated by `.gc-scripts/checks/docs-sweep-check.sh` (`schema: docs-sweep.review.v1`, `stage: fact-check`).
