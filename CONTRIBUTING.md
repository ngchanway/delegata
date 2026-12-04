# Contributing

Setup, commands, and the definition of done are in `AGENTS.md` at the repository root. Start there.

- Run the commands in that file before opening a pull request.
- Add tests for new behaviour. Safety-gate changes need a test that the gate still holds.
- Do not commit secrets, runtime state, machine paths, or employer or client material. Personal state belongs in `$DELEGATA_HOME`.
- Do not loosen `policies/rules.yaml` or `policies/sandbox.yaml` unless the change is the point of the pull request and is tested.
- Adapters stay draft-only.
- How to cut a release is in [RELEASING.md](RELEASING.md).

Contributions are licensed under the Apache License, Version 2.0, the same as the rest of the repository. See `LICENSE`.
