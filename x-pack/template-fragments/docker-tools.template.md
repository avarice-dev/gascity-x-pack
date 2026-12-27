{{ define "docker-tools" -}}
## Host vs. Containerized Execution Policy (Rootless Docker)

- **Allowed on the host:** `git`, `gc`, `bd`, `docker`, `jq`, `uv`, POSIX utilities. Run all Python through **`uv run`**. In uv projects (`uv.lock` or `[tool.uv]`) use the project environment; elsewhere follow the repo's `AGENTS.md`, and run standalone scripts with `uv run --no-project --script`. Do not add uv files to a repo that uses another tool. **Do not** run `pip install` or hand-create `.venv*` on the host.
- **Mandatory rootless Docker:** Any external packages, compilers, non-stdlib toolchains, databases, or browsers MUST run inside rootless Docker:
  - Always use `docker run --rm --label gc.managed=true --label "gc.agent=${GC_AGENT:-unknown}" -v "$PWD:/workspace" -w /workspace ...` and clean up any background containers, temporary images, networks, and volumes before finishing.
- Load the `docker-tools` skill (`{{ .ConfigDir }}/skills/docker-tools/SKILL.md`, fallback `.claude/skills/*docker-tools/SKILL.md` or `.agents/skills/*docker-tools/SKILL.md`) and the rig's `AGENTS.md` for rootless UID/GID details, rig-specific container recipes, compose patterns, and cleanup checks.
{{- end }}
