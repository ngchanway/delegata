# Releasing

This project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html) for the 0.x line. A minor version is used for new features or breaking changes, and a patch version is used for fixes. The version is the `version` field in `pyproject.toml`.

During 0.x, Delegata distributes via **GitHub Releases only (no PyPI)**. The CLI is meant to run from a git checkout (`REPO_ROOT` in `delegata/paths.py`), so a published wheel is not the supported install path yet.

Pushing an annotated `v*` tag runs `.github/workflows/release.yml`, which checks that the tag matches `pyproject.toml`, extracts the matching `CHANGELOG.md` section, verifies `uv build`, and creates the GitHub Release. It does not publish to PyPI.

## Steps

1. Open a prep pull request that:
   - Bumps `version` in `pyproject.toml`.
   - Rolls `[Unreleased]` in `CHANGELOG.md` into a dated `## [X.Y.Z] - YYYY-MM-DD` section, leaves a fresh empty `## [Unreleased]` heading, and updates the compare links at the bottom of the file.
2. Merge the pull request only when CI is green.
3. On the merge commit, push an annotated tag: `git tag -a vX.Y.Z -m "vX.Y.Z"` then `git push origin vX.Y.Z`.
4. Confirm the Release workflow completes cleanly and the GitHub Release for `vX.Y.Z` has the expected changelog notes (prerelease tags such as `v0.2.0-rc.1` are marked prerelease automatically).
