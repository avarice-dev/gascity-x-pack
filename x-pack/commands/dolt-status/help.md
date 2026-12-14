Inspect external Dolt SQL server health, databases, row counts, disk usage,
and city/rig endpoint parity.

Usage:
  gc <binding> dolt-status [--json] [--backup <dir>] [--gc [--force]]

Options:
  --json          Emit structured JSON output
  --backup <dir>  Run online SQL backup of all discovered non-system databases to <dir>
  --gc            Run CALL dolt_gc() across all discovered non-system databases (requires supervisor stopped unless --force)
  --force         Allow --gc while the Gas City supervisor is running

Environment:
  GC_DOLT_DATA_DIR  Override Dolt data directory (default: ${XDG_DATA_HOME:-~/.local/share}/gascity-dolt)

Exit codes:
  0  Healthy (or backup/gc succeeded)
  1  Warning / endpoint drift / non-fatal issue
  2  Unreachable SQL server, database enumeration error, or fatal failure
