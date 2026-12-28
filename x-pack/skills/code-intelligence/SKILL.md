---
name: code-intelligence
description: Optional two-tier code-intelligence guidance (semantic LSP/REPL for planners, implementers, and coordinators; structural AST search for reviewers and other agents), with per-city opt-in recipes.
---

# Code Intelligence (Opt-In)

`x-pack` separates **role-level code-intelligence guidance** (portable, tool-agnostic, opt-in) from **host tool & MCP wiring** (configured per city in `city.toml`). Cities that do not opt in experience zero breakage or extra dependencies.

## Two-Tier Model

| Tier | Fragment | Intended Roles | Tool Class |
|---|---|---|---|
| **Semantic** | `code-intel-semantic` | `mayor`, `rig-owner`, `ce-plan`, `ce-work`, code-reading reviewers (`ce-corr-rev`, `ce-sec-rev`, `ce-perf-rev`, `ce-maint-rev`, `ce-std-rev`, `ce-adv-rev`, `ce-test-rev`, `ce-api-rev`, `ce-rel-rev`, `ce-mig-rev`, `ce-fe-race-rev`, `ce-agent-rev`), `ce-brainstorm`, `researcher` | LSP / symbol-graph tools (e.g., Serena REPL) for outlines, symbol bodies, callers/references, and targeted edits; `ast-grep` as a fast pattern extra |
| **Structural** | `code-intel-structural` | Artifact, ops, and plan-review roles (`run-operator`, `ce-cr-synth`, `ce-pr-synth`, `ce-compound`, `ce-deploy-ver`, `ce-coher-rev`, `ce-feas-rev`, `ce-scope-rev`, `ce-learnings`) | Stateless AST search CLIs (e.g., `ast-grep` on `PATH`) without spinning up an LSP |

Neither fragment is enabled in `x-pack/pack.toml` `[agent_defaults]`. Both degrade cleanly: if no semantic or structural tool is available in a session, agents fall back to standard file read/search tools without failing.

## Worktree & Git Hygiene Rules

- **Explicit project activation per worktree (avoid silent anchoring):** Because worker pools boot in `<rig>` before entering `$WORKTREE`, omit `--project-from-cwd` on shared/worktree MCP servers so Serena starts with **no active project** and no idle LSP. Each semantic worker explicitly activates its target directory (`$WORKTREE` or `<rig>`) before querying or editing symbols, preventing accidental reads/writes against the main checkout and avoiding LSP startup on sessions that never call Serena. Pass `--add-mode no-onboarding --add-mode no-memories --headless` for autonomous workers.
- **Keep tool state out of project repos:** Do not commit `.serena/` or local index caches into project-tracked `.gitignore` or repos; add `/.serena/` to `~/.config/git/ignore` (`core.excludesfile`) if needed.
- **Zero-setup structural search:** Install `ast-grep` as a plain CLI on `PATH` (e.g., `uv tool install ast-grep-cli`). It requires no MCP wiring, starts in milliseconds, and works identically in naked git worktrees across all providers.

## Opt-In Wiring in `city.toml`

### 1. Attach Opt-In Prompt Fragments
Assign `code-intel-semantic` to `mayor`, `rig-owner`, `ce-plan`, and `ce-work`, and `code-intel-structural` to all other roles via `[[patches.agent]]`:

```toml
[[patches.agent]]
name = "x.mayor"
append_fragments = ["code-intel-semantic"]

[[patches.agent]]
rig = "*"
name = "x.rig-owner"
append_fragments = ["code-intel-semantic"]

[[patches.agent]]
rig = "*"
name = "x.ce-plan"
append_fragments = ["code-intel-semantic"]

[[patches.agent]]
rig = "*"
name = "x.ce-work"
append_fragments = ["code-intel-semantic"]

# Attach `code-intel-structural` to reviewer and other worker roles:
[[patches.agent]]
rig = "*"
name = "x.ce-corr-rev"
append_fragments = ["code-intel-structural"]
```

### 2. Semantic MCP Server (`x-pack/overlay/.mcp.json`) & Opt-Out
- **Default (`x-pack/overlay/.mcp.json`):** Because `gc v1.5.1` `mcp/*.toml` stage1 delivery does not write `.mcp.json` on `herdr` (and skips `session = "acp"`), `x-pack` ships `overlay/.mcp.json` directly with Serena v2 REPL (`--agent-interface repl --context claude-code --add-mode no-onboarding --add-mode no-memories --headless`, no `--project-from-cwd`). `gc` overlays `.mcp.json` into the city and rigs on session start/reconcile so both `claude` and `claude-acp` read it (add `/.mcp.json` and `/.serena/` to `~/.config/git/ignore`).
- **Opting out of Serena (Claude / `claude-acp`):** If you do not install `serena` or want to disable it on a host or repo without modifying `x-pack`, add `"disabledMcpjsonServers": ["serena"]` (or `"enableAllProjectMcpServers": false`) to `~/.claude/settings.json` or `<repo>/.claude/settings.local.json`.
- **Other providers (Codex / Antigravity):** Neither reads `.mcp.json`. To wire Serena REPL there, pass `-c mcp_servers.serena...` on Codex or configure `config/mcp_config.json` (optionally scoped via `--gemini-dir`) on Antigravity.

Example Serena v2 REPL MCP server entry (single Python REPL tool, lazy LSP startup, no silent main-checkout anchoring):

```json
{
  "mcpServers": {
    "serena": {
      "command": "serena",
      "args": [
        "start-mcp-server",
        "--agent-interface", "repl",
        "--context", "claude-code",
        "--add-mode", "no-onboarding",
        "--add-mode", "no-memories",
        "--headless"
      ]
    }
  }
}
```

### 3. Language Server Notes (Python, Go, Rust)
- **Idle LSP teardown (recommended):** Set `ls_idle_shutdown_minutes: 5` in `~/.serena/serena_config.yml` (default is `None`). Ephemeral ACP sessions tear down their LSPs when `sleep_after_idle` drains them, but persistent sessions (`x.mayor`, `x.rig-owner`) and reused worktree workers will otherwise keep idle LSPs resident in RAM indefinitely.
- **Python:** Serena manages `pyright` automatically (pre-fetch with `serena download-ls-dependencies python`).
- **Go:** Requires `go` on the host; `GOMODCACHE` is shared across worktrees so `gopls` resolves dependencies immediately.
- **Rust:** Uses host `rustup` (`rustup component add rust-analyzer`); avoid sharing `CARGO_TARGET_DIR` across concurrent `rust-analyzer` worktrees to prevent lock contention.
