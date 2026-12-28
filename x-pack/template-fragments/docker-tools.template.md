{{ define "docker-tools" -}}
## Toolchains & Rootless Docker (Advisory)

- **Host toolchains are fine:** Use installed host tools (`git`, `gc`, `bd`, `docker`, `jq`, `uv`, `go`, `cargo`/`rustc`, POSIX utilities, etc.) and follow the rig's `AGENTS.md`. For Python repos, prefer **`uv run`** (in uv projects use the project env; standalone scripts use `uv run --no-project --script`; avoid bare `pip install` or hand-rolled `.venv*`). Gas City operational scripts/hooks use pure `python3` stdlib.
- **Use rootless Docker when isolation helps:** Prefer containers for e2e test suites, multi-service stacks (databases, Redis, browsers/Playwright), untrusted/experimental spikes, or toolchains not installed on the host:
  - When you use Docker, pass `docker run --rm --label gc.managed=true --label "gc.agent=${GC_AGENT:-unknown}" -v "$PWD:/workspace" -w /workspace ...` and clean up any background containers, temporary images, networks, and volumes before finishing.
- Load the `docker-tools` skill (`{{ .ConfigDir }}/skills/docker-tools/SKILL.md`, fallback `.claude/skills/*docker-tools/SKILL.md` or `.agents/skills/*docker-tools/SKILL.md`) and the rig's `AGENTS.md` for rootless UID/GID details, container recipes, compose patterns, and cleanup checks.
{{- end }}
