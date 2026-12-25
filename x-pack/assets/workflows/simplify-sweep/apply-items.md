Core graph.v2 drain stage: materializes one isolated `simplify-sweep-item` workflow (fresh worker session + dedicated git worktree) per simplification item in `gc.input_convoy_id`.

Each item owns disjoint files and may conclude cleanly as `simplified`, `unnecessary`, or `deferred`.
