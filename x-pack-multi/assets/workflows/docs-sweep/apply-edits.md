Core graph.v2 drain stage: materializes one isolated `docs-sweep-edit` workflow (fresh worker session + dedicated git worktree) per edit bead in `gc.input_convoy_id`.

Each edit bead owns at most 1–2 documentation files, guaranteeing that no worker handles more than 1–2 doc edits at a time. Every worker must load and follow the `repo-docs` skill (`.claude/skills/{{binding_prefix}}repo-docs/SKILL.md` or `.agents/skills/{{binding_prefix}}repo-docs/SKILL.md` and `references/*.md`).
