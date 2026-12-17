#!/usr/bin/env python3
"""Extract a CHANGELOG.md section for a release tag (fail closed).

Validates that the tag is SemVer (`v0.2.0` or `v0.2.0-rc.1`), matches
`[project].version` in pyproject.toml, and that CHANGELOG.md has a non-empty
`## [X.Y.Z]` section for that version. Writes the section body to --output
or stdout.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# SemVer 2.0.0 core + optional pre-release / build metadata, with a required `v`.
_TAG_RE = re.compile(
    r"^v(?P<version>"
    r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
    r"(?:-(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*)?"
    r"(?:\+[0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*)?"
    r")$"
)

_SECTION_HEADER_RE = re.compile(
    r"^## \[([^\]]+)\](?:\s+-\s+\d{4}-\d{2}-\d{2})?\s*$",
    re.MULTILINE,
)

# Keep a Changelog compare-link footer: [Unreleased]: https://...
_LINK_DEFINITION_RE = re.compile(r"^\[[^\]]+\]:\s+", re.MULTILINE)


class ReleaseNotesError(ValueError):
    """Fail-closed validation or extraction error."""


def parse_release_tag(tag: str) -> str:
    """Return the SemVer version from a `v…` tag, or raise ReleaseNotesError."""
    match = _TAG_RE.fullmatch(tag.strip())
    if match is None:
        raise ReleaseNotesError(
            f"tag {tag!r} is not a valid SemVer tag "
            "(expected e.g. v0.2.0 or v0.2.0-rc.1)"
        )
    return match.group("version")


def read_pyproject_version(pyproject: Path) -> str:
    """Read `[project].version` from a pyproject.toml path."""
    if not pyproject.is_file():
        raise ReleaseNotesError(f"pyproject.toml not found: {pyproject}")
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    project = data.get("project")
    if not isinstance(project, dict):
        raise ReleaseNotesError(f"{pyproject}: missing [project] table")
    version = project.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ReleaseNotesError(f"{pyproject}: [project].version is missing or empty")
    return version.strip()


def _section_end(changelog_text: str, start: int, next_header_start: int | None) -> int:
    """End of a section body: next heading, first link definition, or EOF."""
    end = next_header_start if next_header_start is not None else len(changelog_text)
    link = _LINK_DEFINITION_RE.search(changelog_text, start, end)
    if link is not None:
        return link.start()
    return end


def extract_changelog_section(changelog_text: str, version: str) -> str:
    """Return the body under `## [version]`, excluding the heading itself."""
    headers = list(_SECTION_HEADER_RE.finditer(changelog_text))
    for index, match in enumerate(headers):
        if match.group(1) != version:
            continue
        start = match.end()
        next_header = headers[index + 1].start() if index + 1 < len(headers) else None
        end = _section_end(changelog_text, start, next_header)
        body = changelog_text[start:end].strip()
        if not body:
            raise ReleaseNotesError(
                f"CHANGELOG section ## [{version}] is missing or empty"
            )
        return body
    raise ReleaseNotesError(f"CHANGELOG section ## [{version}] is missing or empty")


def build_release_notes(
    *,
    tag: str,
    pyproject: Path,
    changelog: Path,
) -> str:
    """Validate tag vs pyproject and return the matching CHANGELOG section body."""
    version = parse_release_tag(tag)
    project_version = read_pyproject_version(pyproject)
    if version != project_version:
        raise ReleaseNotesError(
            f"tag version {version!r} does not match "
            f"pyproject.toml version {project_version!r}"
        )
    if not changelog.is_file():
        raise ReleaseNotesError(f"CHANGELOG.md not found: {changelog}")
    return extract_changelog_section(
        changelog.read_text(encoding="utf-8"),
        version,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Extract CHANGELOG notes for a release tag after validating "
            "it against pyproject.toml (fail closed)."
        )
    )
    parser.add_argument(
        "--tag",
        required=True,
        help="Release tag (e.g. v0.2.0 or v0.2.0-rc.1)",
    )
    parser.add_argument(
        "--pyproject",
        type=Path,
        default=REPO_ROOT / "pyproject.toml",
        help="Path to pyproject.toml (default: repo root)",
    )
    parser.add_argument(
        "--changelog",
        type=Path,
        default=REPO_ROOT / "CHANGELOG.md",
        help="Path to CHANGELOG.md (default: repo root)",
    )
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=None,
        help="Write notes to this file (default: stdout)",
    )
    args = parser.parse_args(argv)

    try:
        notes = build_release_notes(
            tag=args.tag,
            pyproject=args.pyproject,
            changelog=args.changelog,
        )
    except ReleaseNotesError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.output is not None:
        args.output.write_text(notes + "\n", encoding="utf-8")
    else:
        print(notes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
