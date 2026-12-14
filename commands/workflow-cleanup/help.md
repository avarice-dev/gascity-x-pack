Inspect and optionally clean up orphaned synthetic convoys, stale pack
gc.routed_to metadata on closed beads / open workflows, closed-bead worktrees,
and stuck wisps across HQ and registered rigs.

Usage:
  gc <binding> workflow-cleanup [--rig <name>] [--apply] [--json]

Options:
  --rig <name>  Restrict cleanup to a single rig (or hq)
  --apply       Apply cleanup actions (default is dry-run)
  --json        Emit structured JSON output

Exit codes:
  0  Clean (or all cleanup actions applied)
  1  Drift found in dry-run, or one or more --apply actions refused/failed
  2  Invalid arguments or unknown rig
