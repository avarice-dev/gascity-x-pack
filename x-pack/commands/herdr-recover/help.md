Scan startup delivery markers for this city in Gas City's Herdr runtime
directory and compare Herdr panes with live Gas City sessions.

Recovery sends one Enter to stalled markers >= 15s old whose pane currently
reports idle. Confirmed orphaned markers (agent_not_found) older than 1 hour
(GC_HERDR_ORPHAN_AGE_SECONDS) are eligible for cleanup under --apply.

Usage:
  gc <binding> herdr-recover [--apply] [--json]

Options:
  --apply  Send Enter to eligible stalled panes and unlink recovered/orphaned markers
  --json   Emit structured JSON output

Exit codes:
  0  Clean (all markers recovered and no phantom panes/errors)
  1  Unrecovered markers, phantom panes, or errors remain
  2  Invalid arguments or missing city.toml
