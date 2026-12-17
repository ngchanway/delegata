# Security policy

## Supported versions

Security fixes are applied to the latest 0.x release only.

## Reporting a vulnerability

Please use GitHub private vulnerability reporting rather than a public issue.

Report:

- leaked secrets or credentials
- a way to make an integration adapter send a message, email, or pull request
- a way to bypass an approval gate or to auto-complete an ops task or a local-runtime code task
- a sandbox bypass (denied command patterns, disallowed runners, runtime limits,
  or `sandbox.mode: os` confinement / fail-closed behaviour)

Do not include personal, employer, or client material in the report.

This is a personal project. A response is best-effort and not a committed service level.
