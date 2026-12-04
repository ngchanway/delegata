# Delegation Policy

Rules for when the orchestrator may run tasks autonomously vs when human approval is required.

## Approval: required

Always set `approval: required` (or block auto-run) for:

- Destructive git operations (`git reset --hard`, force push to main/master)
- Production deploys or infrastructure changes
- Sending email, Slack, or other external messages
- Spending money or changing billing
- Deleting data (files, DB rows, cloud resources)
- Merging to protected branches without explicit task instruction

## Approval: auto

May set `approval: auto` when the task is limited to:

- Read-only research and summarization
- Drafting documents inside `delegata` only
- Local code edits on non-production branches (output still goes to `review` before merge)
- Running tests or linters locally

## Default routing

| Task type   | Default agent      | Default approval |
|-------------|--------------------|------------------|
| `code`      | `code-default`     | `auto`           |
| `knowledge` | `research-default` | `auto`           |
| `ops`       | `ops-default`      | `required`       |

Ops tasks that only produce drafts/checklists in-repo may be overridden to `auto` per task.

## After run

- Successful runs set task `status: review` unless policy marks task as safe for `done`.
- Failed runs set `status: blocked` with error in run log.
- Never store `CURSOR_API_KEY` in this repository.
