---
name: docker-tools
description: Guidance on using host toolchains vs. rootless Docker when isolation helps (e2e tests, services, missing toolchains), with rootless recipes and cleanup rules
---

# Using Rootless Docker When Isolation Helps

Agents in this Gas City workspace can run installed host toolchains directly, and reach for **rootless Docker** whenever isolation is genuinely useful:
- **Gas City operational scripts, hooks, doctor checks, and orders** run pure **`python3` stdlib** directly (zero `uv`, zero `PyYAML`, because `v1.5.1` `conditionPATH()` strips `uv`).
- **Rig/repository Python projects** should prefer **`uv`** (`uv run`), so project dependencies stay reproducible and self-contained.
- **Host toolchains** (`go`, `cargo`/`rustc`, `node`, compilers, etc.) can run directly on the host when installed and appropriate for the rig's `AGENTS.md`.
- **Rootless Docker** is recommended whenever isolation avoids host clutter or process sprawl (e2e test suites, multi-service stacks, databases/browsers, untrusted experiments, or toolchains not installed on the host).

## Host vs. Container Guidance

### Running Directly on the Host
- Standard orchestration, utilities, and installed language toolchains: `git`, `gc`, `bd`, `docker`, `jq`, `uv`, `go`, `cargo`/`rustc`, POSIX utilities, and `herdr` *(when used for coordinator sessions)*.
- **Gas City ops:** `python3` stdlib directly (never `uv run`).
- **Rig/repo Python via `uv run`:** `uv` manages the interpreter and environment itself, so avoid bare `pip install` or hand-rolled `.venv*`.
  - *uv projects* (`pyproject.toml` with `uv.lock` or `[tool.uv]`): `uv run python …` (pass `--project <repo-root>` when the current directory isn't the repo).
  - *Other repos*, including ones whose `pyproject.toml` only configures linters or another package manager: follow the repo's `AGENTS.md`. Do not add `uv.lock` or `[tool.uv]` unasked.
  - *Standalone rig scripts with inline (PEP 723) metadata:* `uv run --no-project --script <script>`.

### When Rootless Docker Is a Good Idea
Prefer rootless Docker when isolation makes the job cleaner or safer:
- **E2E tests & multi-process stacks:** Avoid spinning up and leaking background daemons on the host.
- **Stateful services & browsers:** Postgres, Redis, Kafka, Playwright/Chromium, etc.
- **Missing or pinned toolchains:** Compilers/runtimes not installed on the host, or when a repo needs an exact pinned OS/compiler version.
- **Untrusted or messy experiments:** One-off spikes, benchmarks, or third-party packages you don't want polluting the host.

## Environment

- Rootless Docker runs under the current user via `systemctl --user status docker.service`.
- Inspect active context and socket with `docker context show` and `echo "$DOCKER_HOST"`.

## Standard Usage Pattern

Always pass `--rm` and standard Gas City labels so containers are automatically removed on exit and traceable if interrupted:

```bash
docker run --rm \
  --label gc.managed=true \
  --label "gc.agent=${GC_AGENT:-unknown}" \
  -v "$PWD:/workspace" \
  -w /workspace \
  node:22-alpine npm test
```

### Python dependencies are uv-managed, not Docker

Do not build a Python toolchain image or `pip install` inside a container. In a uv project, add the dependency with `uv add <pkg>` and run it with `uv run`, which provisions the interpreter and environment from the committed `uv.lock`. For a one-off need elsewhere, use `uv run --no-project --with <pkg> …`.

When you need a compiler or runtime that isn't installed on the host (or want a pinned version), build a small reusable image once and run its checks inside it:

```bash
# Build once (idempotent if the image already exists)
docker image inspect toolchain >/dev/null 2>&1 || \
docker build -t toolchain - <<'EOF'
FROM golang:1.22
RUN apt-get update && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /workspace
EOF

# Run the project's checks inside the container
docker run --rm \
  --label gc.managed=true \
  --label "gc.agent=${GC_AGENT:-unknown}" \
  -v "$PWD:/workspace" \
  -w /workspace \
  toolchain go test ./...
```

### Rootless UID/GID Mapping Note
In rootless Docker, UID `0` (`root`) inside the container maps to your host user (`id -un` / `id -u`).
- Files written by container UID `0` into a bind-mounted workspace are owned by your host user — you usually do **not** need `--user $(id -u):$(id -g)` (in fact, passing your host UID inside a rootless container maps to a subordinate UID on the host and can cause permission errors).
- If an image defaults to a non-root user (e.g. `node` UID 1000) and hits permission issues on a bind mount, pass `-u 0` so files map cleanly to your host user.

### Shared Build Caches & C/C++/asm Parity
- For Go containers, keep `GOCACHE` (build cache, per-toolchain) distinct from `GOMODCACHE` (downloaded modules, safe to share read-mostly).
- For Rust/C/C++/asm toolchains (`gcc`, `clang`, `nasm`, `rustc`), mount a persistent `ccache` volume capped at 5 GB LRU (`CCACHE_MAXSIZE=5G`). If using `sccache`, avoid sharing one local server socket across concurrent containers (use a single server or local disk cache per project).

### Multi-step or Persistent Services (Compose / Sidecars)
- Name projects uniquely per agent/bead (e.g., `docker compose -p "gc-${GC_AGENT:-agent}-${GC_BEAD_ID:-task}" ...`) and label services with `gc.managed=true`.
- Always tear down with `docker compose -p "<project>" down -v --remove-orphans` before finishing or handing off.

## Required Cleanup Checklist

Before closing a bead or exiting a session:
1. Stop and remove any background containers you started (`docker rm -f <name>` or `docker compose down -v --remove-orphans`).
2. Remove temporary images you built specifically for one-off tasks (`docker rmi <tag>`), while keeping intentionally cached reusable toolchain images.
3. Remove temporary named volumes or networks you created (`docker volume rm ...`, `docker network rm ...`).
4. Verify nothing you started is still lingering:
   ```bash
   docker ps -a --filter "label=gc.agent=${GC_AGENT:-unknown}"
   ```
