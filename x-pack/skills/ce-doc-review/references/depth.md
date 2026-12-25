# Document Review Depth Paths

Match review ceremony to document size and risk so small, low-risk plans do not pay full multi-lens overhead.

| Depth | When to Use | Lanes Run |
|---|---|---|
| **`lite`** | Small/well-scoped plans (single component, low risk, no schema/security/interface change) | 1 core reviewer (`whole-doc-reviewer` or `coherence`) |
| **`standard`** | Normal feature or refactor plans | `coherence`, `feasibility`, `scope-guardian` |
| **`deep`** | High-risk, cross-cutting, or data/security-bearing plans | Full selected persona set |

On attempt `>= 2`, always pair with `references/later-round-synthesis.md` (R29/R30) and review only prior blocking fixes plus newly modified sections.
