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

### Exception: notices to the owner

A notice to the owner's own allow-listed private Telegram chat is not an "external message" and needs no approval. It is the same channel as the daily briefing. The exception covers alerts about run failures, approvals waiting (including reminders and timeouts), and failed alert delivery, and nothing else. Anything sent to another person, group, channel or service still needs approval, and integration adapters stay draft-only.

Pending approvals have a reminder and timeout policy in `policies/rules.yaml` (defaults: remind after 4 hours, time out after 24 hours, fallback `stay_blocked`). Timeout never auto-approves: the task becomes `status: blocked` with `approval: required` (and sticky `gated`) until a human approves after reopen/retry.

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
- Failed runs set `status: blocked` with error in run log, and queue an alert to the owner (see `docs/notifications.md`).
- Never store `CURSOR_API_KEY` in this repository.
