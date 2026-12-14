# gascity-x-pack

Gas City v2 **mono-packs** bundling persistent coordinator and rig-owner sessions, Compound Engineering build/review/docs/research formulas, operational orders, CLI commands, doctor checks, hook overlays, and skills.

This repository ships **two** self-contained pack variants — pick one and import its subdirectory into your city:

| Pack | Providers | Agents | Hook overlays | When to pick |
|---|---|---|---|---|
| [`x-pack/`](x-pack/README.md) | `builtin:claude` only | 32 (`claude`) | `.claude/settings.json` | Single-provider Claude Code cities |
| [`x-pack-multi/`](x-pack-multi/README.md) | `builtin:claude` + `builtin:antigravity` | 32 (21 `claude`, 11 `antigravity` — swappable defaults) | `.claude/settings.json` + `.agents/hooks.json` | Dual-provider Claude Code + Antigravity cities |

In `x-pack-multi`, the default split between `claude` and `antigravity` is purely a starting configuration — roles are not required to stay pinned to a specific provider and can be swapped freely via `agents/*/agent.toml` or `[[patches.agent]]` in `city.toml`.

## Getting Started

1. Review the owner-approval checklist and prerequisites in the pack you choose:
   - Claude-only: [`x-pack/README.md`](x-pack/README.md) · [`x-pack/IMPLEMENT.md`](x-pack/IMPLEMENT.md)
   - Claude + Antigravity: [`x-pack-multi/README.md`](x-pack-multi/README.md) · [`x-pack-multi/IMPLEMENT.md`](x-pack-multi/IMPLEMENT.md)
2. Import the chosen subdirectory in your city's `pack.toml` (for example, after cloning into `./gascity-x-pack` or copying the subdirectory into your city):
   ```toml
   [imports.x]
   source = "./x-pack"        # or "./x-pack-multi"
   ```

## License

Released under the [MIT License](LICENSE). See each pack's `README.md` for upstream Gas City docs and Compound Engineering attribution.
