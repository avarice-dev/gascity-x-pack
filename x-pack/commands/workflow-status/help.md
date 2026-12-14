Inspect active graph.v2 workflows, ready/in-progress steps, live session
assignments, and open human gates across HQ and registered rigs.

Usage:
  gc <binding> workflow-status [workflow-id] [--rig <name>] [--json]

Options:
  --rig <name>  Restrict output to a single rig (or hq)
  --json        Emit structured JSON output

Exit codes:
  0  Success
  1  Workflow issues / anomalies detected
  2  Invalid arguments or unknown rig
