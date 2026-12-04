---
description: How the clone should delegate a code change to a local specialist.
---

# Delegate code

1. Resolve `project` and therefore `repo` from the registry.
2. Pick `code-default`, or a personal code agent under `$DELEGATA_HOME/agents`, unless an ephemeral specialist is clearly better.
3. `spawn_subagent` with:
   - objective (what to change)
   - output_format (summary + files + tests)
   - boundaries (no force-push, no production deploy, stay on topic)
   - project
   - acceptance (tests/lint, files changed, no extras)
4. If the tool returns `needs_approval`, `ask_user` then `approve_task` only if yes.
5. Return the structured summary, not a transcript.
