Validate city configuration in an isolated scratch copy, check shell script
syntax (shebang-aware), embedded Python and provider JSON overlays, and run doctor checks.
Full mode (without --fast) also runs shellcheck, ruff (F,E9,B), and the pack's verification suite (tests/run.py, about a minute).

Usage:
  gc <binding> validate [--fast] [--json]

Options:
  --fast  Fast post-edit structural validation:
          scratch config validate + script/Python syntax + overlay JSON + 6 local doctor checks
  --json  Emit structured JSON output

Exit codes:
  0  All checks passed (warnings allowed)
  1  One or more checks failed
  2  Invalid arguments or unexpected crash
