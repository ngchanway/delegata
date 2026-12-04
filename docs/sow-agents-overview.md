# SOW agent

Delegata ships one statement-of-work agent, `agents/sow-generator.md`.

| | |
|---|---|
| Agent | `sow-generator` |
| Use for | A generic consulting, delivery, or professional-services scope |
| Routes when | The task text matches the SOW keywords in `policies/routing.yaml` |
| Sends the document? | No. Draft only |

Keywords: `sow`, `statement of work`, `generate sow`, `create sow`, `project scoping`, `client proposal`.

A client-specific variant belongs in `$DELEGATA_HOME/agents/` with a project-scoped rule in `$DELEGATA_HOME/policies/routing.yaml`. The repository copy stays generic. Use names like `example-org` in examples, not real client names.

See [SOW-QUICKSTART.md](SOW-QUICKSTART.md) for the commands.
