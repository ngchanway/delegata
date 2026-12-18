"""Tests for release helpers: --version and extract_release_notes.py."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from click.testing import CliRunner
from delegata.cli.main import main as cli_main
from delegata.paths import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "extract_release_notes.py"


def _load_extract_module():
    spec = importlib.util.spec_from_file_location("extract_release_notes", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


extract = _load_extract_module()


def _pyproject_version() -> str:
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = data["project"]["version"]
    assert isinstance(version, str)
    return version


def test_cli_version_matches_pyproject():
    version = _pyproject_version()
    result = CliRunner().invoke(cli_main, ["--version"])
    assert result.exit_code == 0, result.output
    assert version in result.output


def test_extract_real_changelog_for_current_version(tmp_path: Path):
    version = _pyproject_version()
    out = tmp_path / "notes.md"
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--tag",
            f"v{version}",
            "--pyproject",
            str(REPO_ROOT / "pyproject.toml"),
            "--changelog",
            str(REPO_ROOT / "CHANGELOG.md"),
            "--output",
            str(out),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    notes = out.read_text(encoding="utf-8")
    assert "Local SQLite FTS5 memory search" in notes
    assert "Installable wheel and PyPI Trusted Publishing" in notes
    assert f"## [{version}]" not in notes  # body only, no heading
    assert "## [Unreleased]" not in notes
    assert "## [0.2.0]" not in notes
    assert "## [0.1.0]" not in notes


def test_extract_mismatched_tag_fails_closed(tmp_path: Path):
    pyproject = tmp_path / "pyproject.toml"
    changelog = tmp_path / "CHANGELOG.md"
    pyproject.write_text(
        '[project]\nname = "delegata"\nversion = "0.2.0"\n',
        encoding="utf-8",
    )
    changelog.write_text(
        "# Changelog\n\n## [0.2.0] - 2026-12-17\n\n### Added\n\n- ship it\n",
        encoding="utf-8",
    )
    with pytest.raises(extract.ReleaseNotesError, match="does not match"):
        extract.build_release_notes(
            tag="v0.1.0",
            pyproject=pyproject,
            changelog=changelog,
        )


@pytest.mark.parametrize(
    "tag",
    [
        "0.2.0",
        "v0.2",
        "v0.2.0.1",
        "release-0.2.0",
        "v",
        "vv0.2.0",
    ],
)
def test_extract_malformed_tag_fails_closed(tag: str, tmp_path: Path):
    pyproject = tmp_path / "pyproject.toml"
    changelog = tmp_path / "CHANGELOG.md"
    pyproject.write_text(
        '[project]\nname = "delegata"\nversion = "0.2.0"\n',
        encoding="utf-8",
    )
    changelog.write_text("## [0.2.0]\n\n- ok\n", encoding="utf-8")
    with pytest.raises(extract.ReleaseNotesError, match="not a valid SemVer tag"):
        extract.build_release_notes(
            tag=tag,
            pyproject=pyproject,
            changelog=changelog,
        )


def test_extract_missing_section_fails_closed(tmp_path: Path):
    pyproject = tmp_path / "pyproject.toml"
    changelog = tmp_path / "CHANGELOG.md"
    pyproject.write_text(
        '[project]\nname = "delegata"\nversion = "0.2.0"\n',
        encoding="utf-8",
    )
    changelog.write_text(
        "# Changelog\n\n## [0.1.0] - 2026-12-04\n\n### Added\n\n- old\n",
        encoding="utf-8",
    )
    with pytest.raises(extract.ReleaseNotesError, match="missing or empty"):
        extract.build_release_notes(
            tag="v0.2.0",
            pyproject=pyproject,
            changelog=changelog,
        )


def test_extract_empty_section_fails_closed(tmp_path: Path):
    pyproject = tmp_path / "pyproject.toml"
    changelog = tmp_path / "CHANGELOG.md"
    pyproject.write_text(
        '[project]\nname = "delegata"\nversion = "0.2.0"\n',
        encoding="utf-8",
    )
    changelog.write_text(
        "# Changelog\n\n## [0.2.0] - 2026-12-17\n\n## [0.1.0] - 2026-12-04\n\n- old\n",
        encoding="utf-8",
    )
    with pytest.raises(extract.ReleaseNotesError, match="missing or empty"):
        extract.build_release_notes(
            tag="v0.2.0",
            pyproject=pyproject,
            changelog=changelog,
        )


def test_extract_prerelease_tag(tmp_path: Path):
    pyproject = tmp_path / "pyproject.toml"
    changelog = tmp_path / "CHANGELOG.md"
    pyproject.write_text(
        '[project]\nname = "delegata"\nversion = "0.2.0-rc.1"\n',
        encoding="utf-8",
    )
    changelog.write_text(
        "# Changelog\n\n"
        "## [0.2.0-rc.1] - 2026-12-17\n\n"
        "### Added\n\n"
        "- prerelease notes\n\n"
        "## [0.1.0] - 2026-12-04\n\n"
        "- old\n",
        encoding="utf-8",
    )
    notes = extract.build_release_notes(
        tag="v0.2.0-rc.1",
        pyproject=pyproject,
        changelog=changelog,
    )
    assert "prerelease notes" in notes
    assert "old" not in notes


def test_extract_last_section_excludes_compare_link_definitions():
    """Oldest/last CHANGELOG section must not include trailing [...]: links."""
    notes = extract.extract_changelog_section(
        (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8"),
        "0.1.0",
    )
    assert "Engine rename" in notes or "antigravity" in notes
    assert "[Unreleased]:" not in notes
    assert "[0.2.0]:" not in notes
    assert "[0.1.0]:" not in notes
    assert "https://github.com/ngchanway/delegata/compare/" not in notes
    assert "https://github.com/ngchanway/delegata/releases/tag/" not in notes


def test_extract_last_section_excludes_links_in_fixture(tmp_path: Path):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(
        "# Changelog\n\n"
        "## [0.2.0] - 2026-12-17\n\n"
        "- newer\n\n"
        "## [0.1.0] - 2026-12-04\n\n"
        "- oldest release notes\n\n"
        "[Unreleased]: https://example.com/compare/v0.1.0...HEAD\n"
        "[0.1.0]: https://example.com/compare/v0.0.1...v0.1.0\n",
        encoding="utf-8",
    )
    notes = extract.extract_changelog_section(
        changelog.read_text(encoding="utf-8"),
        "0.1.0",
    )
    assert "oldest release notes" in notes
    assert "[Unreleased]:" not in notes
    assert "[0.1.0]:" not in notes
    assert "https://example.com/" not in notes


def test_main_cli_writes_output_and_exits_nonzero_on_error(tmp_path: Path):
    pyproject = tmp_path / "pyproject.toml"
    changelog = tmp_path / "CHANGELOG.md"
    pyproject.write_text(
        '[project]\nname = "delegata"\nversion = "0.2.0"\n',
        encoding="utf-8",
    )
    changelog.write_text("## [0.2.0]\n\n- body\n", encoding="utf-8")
    out = tmp_path / "out.md"
    assert (
        extract.main(
            [
                "--tag",
                "v0.2.0",
                "--pyproject",
                str(pyproject),
                "--changelog",
                str(changelog),
                "--output",
                str(out),
            ]
        )
        == 0
    )
    assert "body" in out.read_text(encoding="utf-8")
    assert (
        extract.main(
            [
                "--tag",
                "v9.9.9",
                "--pyproject",
                str(pyproject),
                "--changelog",
                str(changelog),
            ]
        )
        == 1
    )
