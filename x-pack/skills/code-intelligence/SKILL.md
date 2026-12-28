---
name: code-intelligence
description: Optional two-tier code-intelligence guidance (semantic LSP/REPL for planners, implementers, and coordinators; structural AST search for reviewers and other agents), with per-city opt-in recipes.
---

# Code Intelligence (Opt-In)

`x-pack` separates **role-level code-intelligence guidance** (portable, tool-agnostic, opt-in) from **host tool & MCP wiring** (configured per city in `city.toml`). Cities that do not opt in experience zero breakage or extra dependencies.

## Two-Tier Model

| Tier | Fragment | Intended Roles | Tool Class |
|---|---|---|---|
| **Semantic** | `code-intel-semantic` | `mayor`, `rig-owner`, `ce-plan`, `ce-work` | LSP / symbol-graph tools (e.g., Serena REPL `--agent-interface REPL --project-from-cwd`, or any equivalent LSP MCP/CLI) |
| **Structural** | `code-intel-structural` | All other agents (reviewers, `ce-brainstorm`, `ce-compound`, `researcher`, synthesizers, etc.) | Stateless AST search CLIs (e.g., `ast-grep` on `PATH`, or any equivalent structural search tool) |

Neither fragment is enabled in `x-pack/pack.toml` `[agent_defaults]`. Both degrade cleanly: if no semantic or structural tool is available in a session, agents fall back to standard file read/search tools without failing.

## Worktree & Git Hygiene Rules

- **Scope per worktree (`stdio` + `--project-from-cwd`):** For parallel `ce-work` worktrees, run semantic LSP servers as per-session `stdio` processes anchored to the current working directory. Never point multiple concurrent worktrees at a single shared HTTP LSP instance (risk of stale branch reads or cross-worktree edits).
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

### 2. Scope Semantic MCP Server to Semantic Roles Only (Optional)
Gas City `v1.5.1` does not support per-agent `mcp = [...]` filtering in `pack.toml`, so scope a semantic MCP server (such as Serena REPL) to only the 4 semantic roles using a dedicated provider alias in `city.toml`:

- **Claude (`claude` / `claude-acp`):** Create a provider alias (e.g., `[providers.claude-semantic]`) passing `--mcp-config <path-to-serena-repl.json>`, and assign it on `x.mayor`, `x.rig-owner`, `x.ce-plan`, `x.ce-work`.
- **Codex (`codex`):** Create a provider alias passing `-c mcp_servers.serena...`.
- **Antigravity (`agy` / `agy acp`):** Create a provider alias passing `--gemini-dir <dir>` whose `config/mcp_config.json` defines the semantic MCP server (leaving the default `~/.gemini/config/mcp_config.json` free of heavy LSP servers for reviewer fan-outs).

Example Serena v2 REPL MCP server entry (single Python REPL tool instead of 20+ discrete MCP tools):

```json
{
  "mcpServers": {
    "serena": {
      "command": "uvx",
      "args": [
        "--from", "git+https://github.com/oraios/serena",
        "serena", "start-mcp-server",
        "--agent-interface", "REPL",
        "--project-from-cwd"
      ]
    }
  }
}
```

### 3. Language Server Notes (Python, Go, Rust)
- **Python:** Serena manages `pyright` automatically (pre-fetch with `serena download-ls-dependencies python`).
- **Go:** Requires `go` on the host; `GOMODCACHE` is shared across worktrees so `gopls` resolves dependencies immediately.
- **Rust:** Uses host `rustup` (`rustup component add rust-analyzer`); avoid sharing `CARGO_TARGET_DIR` across concurrent `rust-analyzer` worktrees to prevent lock contention.
