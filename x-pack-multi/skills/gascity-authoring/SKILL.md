---
name: gascity-authoring
description: Author portable Gas City packs, agents, formulas, configuration, and harness setups using the correct variable expansion and identity contracts.
---

# Gas City authoring

Use this skill when choosing Gas City variables, paths, templates, pack boundaries, formulas, identity handling, or harness configuration. Inspect the target installation, `gc version`, effective configuration, and relevant existing files. When a vendored doc and the live binary (`gc config show --json`, `gc agent list --json`, `gc prime --strict --json`, or `gc formula show --json`) disagree, the live binary and [references/v1.5.1-evidence.md](references/v1.5.1-evidence.md) win. Behavior depends on field, execution context, and version; do not assume every variable exists in every process or that TOML expands shell variables.

- Read [references/variables.md](references/variables.md) for expansion stages, template contexts, portable path selection, and the verification command-to-guarantee table.
- Read [references/gascity-documents.md](references/gascity-documents.md) for the six locally vendored source documents, known v1.5.1 divergences/errata, and decision points.
- Follow local Gas City operations guidance for city-specific invariants and verification. Verify the actual rendered prompt (with clean or target-representative `GC_*` env), compiled formula (plus an isolated fixture smoke test for routing/required vars), or config, and run applicable city checks after edits.
- For packs shipping a deterministic verification suite (`tests/run.py` + `tests/contracts.toml`) and `validate` command: run `gc <binding> validate --fast` during iteration and full `gc <binding> validate` (which runs `shellcheck -S warning`, `ruff check --select F,E9,B` on `.py` files and embedded heredocs, `tests/run.py`, and `gc doctor`) before finishing. When adding a new formula, pack command, check script, or metadata key, register it in the suite (`LAUNCH_MATRIX`, `COMMANDS`, `contracts.toml`) and add behavioral tests for new runtime scripts or commands.

Separate portable pack definitions from deployment choices and machine-local bindings. Choose a declaring-pack path for pack assets, city root for city assets, rig root for rig assets, and actual work directory for worktree-local files. Use a relative path where the field defines relative resolution. Quote shell expansions; escape untrusted data before inserting it into executable shell commands. Verify filesystem locality across containers.

## Prohibited Script & Prompt Anti-Patterns (Never Ship These)

These recurring defects have repeatedly caused silent failures, broken JSON parsing, and data corruption in pack scripts and workflow prompts. Do not introduce them:

1. **No error-hiding `|| true`:** Never tack `|| true` onto commands whose failure matters (`gc`, `bd`, `jq`, `git`, `docker`, `uv`, `python`, state updates, label removals). Check exit codes explicitly (`if ! out="$(...)"; then ...`), log diagnostics to stderr, and fail closed or retry with bounded attempts. Reserve `|| true` strictly for genuinely optional cleanup where failure is harmless and documented.
2. **No `2>&1` into JSON or error-masking `>/dev/null 2>&1` on mutations:** Never merge stderr into stdout (`2>&1`) when capturing output for `jq` or Python JSON parsing — a single CLI warning on stderr breaks JSON parsing. Never redirect stderr to `/dev/null` (`>/dev/null 2>&1`) on mutating or delivery commands (`gc mail send`, `gc session nudge`, `gc bd update`, `docker prune`) where losing the error hides why the operation failed; capture stderr to a temp file or let stderr flow to logs. (Boolean existence probes like `command -v foo >/dev/null 2>&1` are the only acceptable exception.)
3. **No uncaptured `cmd | jq` pipelines in POSIX `sh`:** POSIX `sh` has no `pipefail`; if `cmd` fails and prints nothing, `jq` exits `0` with empty stdout. Always capture `RAW="$(cmd)"` first, verify non-empty output and exit status, and validate JSON structure (`jq -e` / `type == "array"`).
4. **No fail-open boolean parsing on status JSON:** Never write `bool(payload.get("running"))` or default `running = False` when a status probe fails or omits fields. Require `ok is True`, explicit `running is False` (or `running is True`), and matching city identity before authorizing destructive maintenance or stopped-city exemptions.
5. **No raw `{{var}}` interpolation into executable shell strings:** Never write `'{{base_ref}}'` or `"{{topic}}"` directly inside shell commands in prompts. Read launch values as data from `workflow-meta` (`gc.var.*`) or a single-quoted heredoc, quote the resulting shell variable, and chain dependent commands with `&&`.
6. **No non-atomic multi-call metadata updates:** Batch `--set-metadata` flags into a single `gc bd update` call instead of looping one call per key (and never write `gc.outcome=pass` before the rest of the step's evidence metadata).
7. **No hardcoded host provider aliases or city paths:** Resolve custom provider aliases dynamically via `city.toml` `base` (never hardcode local aliases like `claude-ollama-*` or `claude-custom`), and honor `GC_CITY_PATH` alongside `GC_CITY` in all pack commands.
8. **No `git branch -f` or unnormalized lexical path checks:** Use compare-and-swap `git update-ref` (never `branch -f`), always verify detached HEAD and canonical `realpath`/symlink containment before copying files into a publish worktree, and normalize relative paths before checking exclusions or duplicates.
