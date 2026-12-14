Record an interactive review decision and requeue its approval step.

Usage: gc <binding> approve-review <rig> <approval-step-id> <report-sha256> <approved|declined> [--json]

Use the step ID and digest in the approval mail. The command checks the active
review request and report, then releases the parked step. When the worker
reclaims the step it copies the decision to the workflow root and closes the
gate. Exit codes are 0 for success, 1 for an invalid or stale request or an
operational failure, and 2 for invalid arguments.
