# gascity-x-pack

Provider-agnostic Gas City v2 **mono-pack** bundling persistent coordinator and rig-owner sessions, Compound Engineering build/bugfix/review/docs/research formulas, operational orders, CLI commands, doctor checks, hook overlays, and skills.

## Repository Layout

| Path | Purpose |
|---|---|
| [`x-pack/`](x-pack/README.md) | The self-contained Gas City v2 pack (27 provider-agnostic agents: 25 workers + mayor + rig-owner, 13 formulas, 7 orders, 7 commands, 10 doctor checks, hooks, and 14 skills). |
| [`city.toml.example`](city.toml.example) | Portable starter `city.toml` covering the critical city-level settings not captured in a pack (providers, ACP/tmux split, split storage, external Dolt, event rotation, order skips/overrides, and `[[patches.agent]]` bindings). |
| [`REQUIREMENTS.md.example`](REQUIREMENTS.md.example) | Sanitized starter `docs/REQUIREMENTS.md` (`requirements.v1` schema) showing the canonical frontmatter, component globs/verify commands, and `SYS-*` / `NG-*` / `<COMP>-*` contract validated by `gc_ops.py`. |
| [`AGENTS.md.example`](AGENTS.md.example) | Generalized starter `AGENTS.md` for target rigs covering commands/gates, comment and prose conciseness, zero-provenance rules, `docs/REQUIREMENTS.md` discipline, and git-ignore hygiene. |

Provider, model, session mode (`tmux` vs `acp`), and idle-drain settings are intentionally managed at the city level via `[[patches.agent]]` in `city.toml`, so a single pack works for single-provider and multi-provider cities alike.

## Branches & Gas City Compatibility

| Branch | Purpose |
|---|---|
| `main` | Active development. |
| `release/1.5` | Compatibility line for Gas City `1.5.x`. |
| `release/1.6` | Compatibility line for Gas City `1.6.x` (current). |

## Getting Started

1. Review the pack catalog and adoption guide:
   - [`x-pack/README.md`](x-pack/README.md)
   - [`x-pack/IMPLEMENT.md`](x-pack/IMPLEMENT.md)
2. Import `x-pack` in `<city>/pack.toml` (either as a local copy at `./x-pack` or pinned to a release branch):
   ```toml
   [imports.x]
   source = "./x-pack"
   ```
3. Copy [`city.toml.example`](city.toml.example) into `<city>/city.toml` and customize your providers, models, external Dolt port, and rigs.

## License

Released under the [MIT License](LICENSE). See [`x-pack/README.md`](x-pack/README.md) for upstream Gas City docs and Compound Engineering attribution.
