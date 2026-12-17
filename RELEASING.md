# Releasing

This project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html) for the 0.x line. A minor version is used for new features or breaking changes, and a patch version is used for fixes. The version is the `version` field in `pyproject.toml`.

Pushing an annotated `v*` tag runs `.github/workflows/release.yml`, which:

1. Checks that the tag matches `pyproject.toml` and is an ancestor of `main`.
2. Extracts the matching `CHANGELOG.md` section.
3. Builds sdist + wheel once (`uv build`), smoke-tests the wheel outside the checkout, and uploads those artefacts.
4. Creates the GitHub Release (prerelease tags such as `v0.2.0-rc.1` are marked prerelease automatically).
5. Publishes the same artefacts to PyPI via [Trusted Publishing](https://docs.pypi.org/trusted-publishers/) (OIDC; no stored PyPI token), **except** for prerelease tags.

Prerelease tags whose name contains `-` (for example `v0.3.0-rc.1`) still create a GitHub prerelease, but the `publish-pypi` job is skipped. Only final tags such as `v0.3.0` upload to PyPI.

The first PyPI upload is expected with the `v0.3.0` tag (this packaging work lands before that version bump). Until a release is on PyPI, install from git: `uv tool install git+https://github.com/ngchanway/delegata.git`.

## One-time: PyPI Trusted Publisher

Do this once on [pypi.org](https://pypi.org) before the first `v*` tag that should publish:

1. Create the PyPI project `delegata` (or open Publishing for it if it already exists).
2. Add a Trusted Publisher (GitHub):
   - Owner: `ngchanway`
   - Repository: `delegata`
   - Workflow name: `release.yml`
   - Environment name: `pypi`
3. In the GitHub repo, create an Environment named `pypi` (Settings → Environments). No secrets are required; the publish job only needs `id-token: write` for OIDC.

Do not store a PyPI API token in GitHub Actions secrets for this workflow.

## Steps

1. Open a prep pull request that:
   - Bumps `version` in `pyproject.toml`.
   - Rolls `[Unreleased]` in `CHANGELOG.md` into a dated `## [X.Y.Z] - YYYY-MM-DD` section, leaves a fresh empty `## [Unreleased]` heading, and updates the compare links at the bottom of the file.
2. Merge the pull request only when CI is green (including the `wheel-smoke` job).
3. On the merge commit, push an annotated tag: `git tag -a vX.Y.Z -m "vX.Y.Z"` then `git push origin vX.Y.Z`.
4. Confirm the Release workflow completes cleanly:
   - GitHub Release for `vX.Y.Z` has the expected changelog notes.
   - The `publish-pypi` job succeeded and https://pypi.org/project/delegata/ shows the new version.
5. Spot-check install: `uv tool install delegata==X.Y.Z` then `delegata --version` and `delegata init` with a fresh `DELEGATA_HOME`.
