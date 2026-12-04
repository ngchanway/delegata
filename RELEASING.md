# Releasing

This project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html) for the 0.x line. A minor version is used for new features or breaking changes, and a patch version is used for fixes. The version is the `version` field in `pyproject.toml`.

## Steps

1. Bump the version in `pyproject.toml`.
2. Move the `[Unreleased]` entries in `CHANGELOG.md` into a new dated section for that version, and leave a fresh empty `[Unreleased]` section at the top. Update the compare links at the bottom of the file.
3. Open a pull request and merge it only when CI is green.
4. Tag the merge commit `vX.Y.Z` (for example `v0.1.0`).
5. Create a GitHub Release for that tag, using the matching `CHANGELOG.md` section as the release notes.
