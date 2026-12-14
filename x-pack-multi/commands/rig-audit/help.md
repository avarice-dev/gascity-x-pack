Audit registered rigs for city.toml / .gc/site.toml parity, routes.jsonl
consistency, external Dolt endpoint parity, materialized provider hook overlays
(Claude and Antigravity), and broken symlinks.

Usage:
  gc <binding> rig-audit [--rig <name>] [--json]

Options:
  --rig <name>  Audit a single registered rig
  --json        Emit structured JSON output

Exit codes:
  0  All audited rigs clean
  1  One or more rig drift issues detected
  2  Invalid arguments or fatal error
