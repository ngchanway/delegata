---
description: Cluster recent failing traces and draft a gated improvement proposal.
---

# Improve from traces

1. Prefer `delegata improve --since 7d` (or ask the user to run it).
2. The draft lands in `improvements/`. Do not apply it yourself except additive `evals/golden/` or `memory/` notes.
3. Never edit `policies/rules.yaml` or `policies/sandbox.yaml`.
4. After a human applies a skill/routing change, remind them to run `delegata eval run`.
