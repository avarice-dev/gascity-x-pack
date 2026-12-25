# Decision Primer (Round 2+ Carry-Over)

Before running round `>= 2` of document review, extract a compact `<prior-decisions>` block containing:
- Every `(session-settled: ...)` marker already in the document.
- Prior round blocking findings (`P0`/`P1`) with their section handle and resolution status (`fixed`, `rejected`, `deferred`).
- Any explicit non-goals or constraints inherited from `docs/REQUIREMENTS.md`.

Pass this block to every active reviewer lane so resolved decisions are preserved and R29 suppression holds across iterations.
