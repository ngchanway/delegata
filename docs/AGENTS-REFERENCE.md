# Runtime agents

This page lists Delegata's runtime agent profiles (the markdown files under `agents/`). It is not `AGENTS.md`, which is the instruction file for coding assistants.

Profiles are layered. The files in this repository are the generic defaults. A file with the same name in `$DELEGATA_HOME/agents/` overrides that default, and extra files there are additional agents.

## Shipped profiles

| Profile | Role |
|---|---|
| `clone` | Lead agent. Plans, asks, and spawns specialists. Not a worker. |
| `code-default` | Code changes in a task repo. |
| `code-default-cloud` | Code profile used by the sample `example-org` project override. |
| `research-default` | Knowledge tasks: research, summaries, comparisons. |
| `ops-default` | Operational tasks. Approval is required. |
| `sow-generator` | Statement-of-work drafts. |
| `security-auditor` | Security review of code. |
| `meta-planner` | Breaks a goal into tasks. |
| `critic` | Scores worker output (Layer B). Pinned to Gemini `gemini-3.1-flash-lite`. It has no tools and does not spawn. |
| `cursor` | Notes for the local Cursor runner. |

Routing lives in `policies/routing.yaml`. See [agent-routing-reference.md](agent-routing-reference.md).

## Personal profiles

Put client or employer agents in `$DELEGATA_HOME/agents/`, not in this repository. Give them a `teams:` list and `visibility: team` when only some people should see them, and set `DELEGATA_USER_TEAMS` to match. Public profiles omit `teams`.

`delegata agents` lists the profiles the current team membership can see.
