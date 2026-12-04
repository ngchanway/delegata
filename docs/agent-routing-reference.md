# Routing reference

Routing is data in `policies/routing.yaml`. `delegata/agents.py` loads it at triage. A same-named file in `$DELEGATA_HOME/policies/routing.yaml` replaces the whole file.

## Shipped defaults

| Type | Agent | Runtime |
|---|---|---|
| `code` | `code-default` | `local` when the profile says so |
| `knowledge` | `research-default` | `advisory` |
| `ops` | `ops-default` | `advisory`, approval required |

`example-org` is a sample project key in the shipped file. Its code tasks use `code-default-cloud`. Replace that block with your own projects in the home overlay. Do not add employer or client names to the repository copy.

## Keyword rules

Rules run top to bottom. The first rule whose project (if any) and keywords match wins.

The shipped file routes statement-of-work wording to `sow-generator`, and security-audit wording to `security-auditor`. Add further rules in the home copy, pointing at agents that exist either in `agents/` or in `$DELEGATA_HOME/agents/`.

## Adding a personal agent

1. Write `$DELEGATA_HOME/agents/my-agent.md` using [AGENT_TEMPLATE.md](AGENT_TEMPLATE.md).
2. Add a rule or a `project_overrides` entry in `$DELEGATA_HOME/policies/routing.yaml`.
3. Run `uv run delegata policy validate` if you also keep a rules file in the home.

Workers are never spawned by other workers. The lead agent is `agents/clone.md`.
