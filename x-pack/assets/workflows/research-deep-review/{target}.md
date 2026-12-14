Confirm that the `research-deep-review` bounded loop has completed and that `"$ARTIFACT_ROOT/dossier.md"` is ready for `finalize`.

1. Read root metadata via `"${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/workflow-meta" dump` (`gc.research.artifact_root`, `gc.research.depth`, `gc.research.slug`).
2. Confirm `"$ARTIFACT_ROOT/dossier.md"` exists and is non-empty.
3. Close this step:
   ```bash
   "${GC_RIG_ROOT:-${GC_DIR:-.}}/.gc-scripts/finish-work" --outcome pass "Deep research review loop approved for $ARTIFACT_ROOT/dossier.md"
   ```
