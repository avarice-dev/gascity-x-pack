Gate one Compound Engineering conditional code-review lane.

Read the claimed bead metadata `ce.review_key`, `ce.review_step_suffix`, and
`ce.review_artifact_name`. Read the reviewer manifest from workflow root
metadata `gc.build.reviewer_selection_path`.

If the manifest selects `ce.review_key`, close only this gate bead via `finish-work`:
`"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass --meta 'code_review.gate_decision=selected' --meta 'code_review.review_key=<ce.review_key>' "Conditional reviewer selected by manifest"`
The paired reviewer bead becomes ready after this gate closes.

If the manifest skips `ce.review_key`, run the deterministic skip helper:
```bash
"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/skip-conditional-review-gate.sh" \
  --reason "<manifest reason>"
```
The helper reads the absolute artifact root from workflow root metadata. It records the no-op artifact and skip metadata on the exact paired reviewer bead with a temporary `hold:mayor`. It closes the gate and attempts to close the reviewer. If the controller scope check is still pending, it clears the hold so the reviewer can claim the bead and complete the recorded no-op when ready.

Do not invoke provider-native subagents.
