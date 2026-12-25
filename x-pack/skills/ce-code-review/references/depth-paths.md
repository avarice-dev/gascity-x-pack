# Code Review Depth Paths

Scale active reviewer lanes to diff size and surface sensitivity:

| Depth | Trigger | Active Lanes |
|---|---|---|
| **`lite` / `focused`** | `< 50` executable lines changed and no sensitive surface (no auth, security, migrations, concurrency, public API contract, or persistent data format) | `correctness` (always-on) + `standards` (if repo has applicable standards files) |
| **`standard`** | Normal multi-file executable diff | `correctness` + gated `standards` + concrete diff-triggered conditional lanes |
| **`deep`** | Large or high-risk diff (security, migrations, concurrency, core runtime) | `standard` plus `adversarial` and relevant domain lanes |

On iteration `>= 2`, inspect `delta.diff` and prior blocking fixes only (per `references/finish-merge.md`).
