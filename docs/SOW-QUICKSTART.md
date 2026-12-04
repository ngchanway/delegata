# Statement of work

`sow-generator` drafts a statement of work from the task body. It does not send the document.

```bash
uv run delegata capture "Generate a SOW for a small website redesign. Client: Example Co. Budget and exclusions are in the notes below."
uv run delegata triage
uv run delegata run --dry-run
```

Triage routes tasks that mention `sow`, `statement of work`, `client proposal`, or `project scoping` to `sow-generator`. See `policies/routing.yaml`.

The draft stays in the task and in `$DELEGATA_HOME/drafts/` when an integration is enabled. You send it.

To specialise the structure for one client, add an agent under `$DELEGATA_HOME/agents/` and a routing rule in `$DELEGATA_HOME/policies/routing.yaml`. Keep that file out of the repository.

The playbook the lead agent follows is `skills/write-sow.md`.
