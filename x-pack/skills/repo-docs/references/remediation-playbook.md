# Generalized Repo Remediation Playbook

A standalone, non-formula, tool-agnostic **6-stage owner runbook** for bringing an existing repository back to a verified, bloat-free baseline grounded in `docs/REQUIREMENTS.md`.

> **Owner-run guide:** This is **not** a Gas City formula and uses **no** mail, **no** human approval gates, **no** `CODEOWNERS`, and **no** PR templates.

## Stage 1 — Non-Destructive Forensics & Baseline Freeze

1. Record the current commit SHA and branch (`git status --short`, `git rev-parse HEAD`).
2. Discover executable quality gates with `gc_ops.py discover-gates --repo .` (language-agnostic across `Makefile`, `Justfile`, `CMakeLists.txt`, `meson.build`, `build.zig`, `pyproject.toml` via `uv run`, `Cargo.toml`, `go.mod`, `package.json`, `.pre-commit-config.yaml`, CI configs).
3. Run every discovered `format`, `lint`, `typecheck`, `test`, and `coverage` gate and record exact pass/fail outcomes plus any `UNCOVERED` gaps. Do **not** skip gates based on language.
4. Run `gc_ops.py audit --summary --repo .` to snapshot `REQUIREMENTS.md` status, provenance litter, doc bloat, comment hygiene, and stale references.

## Stage 2 — Claim Extraction & Four-Bucket Sort

Extract concrete behavioral, interface, and constraint claims from existing docs and sort every claim into one of four buckets:
1. **Verified Core Truth** — confirmed by live source code and tests.
2. **Stale / Contradicted** — references deleted symbols, removed flags/configs, or behavior the code no longer implements.
3. **Drift / Unapproved Proposal** — speculative features, unsolicited roadmaps, or behavior absent from core intent.
4. **Open Ambiguity** — genuinely unresolved decisions requiring owner judgment.

## Stage 3 — Direct Owner Ratification

As the repository owner, resolve Bucket 3 and Bucket 4 directly via git edits/commits (no Gas City mail loop or human approval gate). Delete contradicted claims outright rather than hedging them as "legacy" or "deprecated".

## Stage 4 — Author & Validate `docs/REQUIREMENTS.md`

1. Write canonical `docs/REQUIREMENTS.md` using `requirements.v1` YAML frontmatter plus a single fenced ````yaml```` contract block (`SYS-*`, `NG-*`, `<COMP>-*`; zero JSON, zero ephemeral workflow/bead IDs).
2. Validate locally with `gc_ops.py validate --repo .`.
3. Commit `docs/REQUIREMENTS.md` to git so the baseline is tracked and SHA-verifiable.

## Stage 5 — Incremental Safe Cleanup Slices

Execute small, independent cleanup commits (e.g., **A:** dead docs/archives, **B:** stale refs/links, **C:** provenance/comment litter, **D:** dead code/unused helpers, **E:** test/coverage gaps). Re-run the Stage 1 repo-discovered baseline gates after every slice.

## Stage 6 — Lock In Baseline

1. Set `enforce_mode: strict` in `docs/REQUIREMENTS.md` once the baseline is clean.
2. Verify `gc_ops.py audit --summary --repo .` and `gc_ops.py gate --repo .` pass cleanly.
3. Land directly to the target branch (`ff_local` / `push` / manual tag as desired — no PR templates or `CODEOWNERS` required).
