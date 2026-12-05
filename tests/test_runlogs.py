"""Tests for run-log frontmatter parsing (typed coercion of loose YAML values)."""

from pathlib import Path

import frontmatter
import pytest
from delegata.runlogs import _parse_run_log, _to_float, _to_int


def _write(path: Path, frontmatter: str) -> Path:
    path.write_text(f"---\n{frontmatter}\n---\nbody\n")
    return path


def test_parse_run_log_full_metadata(tmp_path):
    log = _parse_run_log(
        _write(
            tmp_path / "t-1.md",
            "task_id: t\nrun_id: r1\nstatus: completed\nengine: gemini\n"
            "model: m\nruntime: local\nduration_ms: 1200\ntokens_input: 10\n"
            "tokens_output: 5\ntokens_total: 15\ncost_usd: 0.25",
        )
    )
    assert log is not None
    assert (log.runtime, log.duration_ms) == ("local", 1200)
    assert (log.tokens_input, log.tokens_output, log.tokens_total) == (10, 5, 15)
    assert log.cost_usd == 0.25


def test_parse_run_log_defaults_when_fields_missing(tmp_path):
    log = _parse_run_log(_write(tmp_path / "t-2.md", "task_id: t"))
    assert log is not None
    assert log.runtime is None and log.duration_ms is None
    assert (log.tokens_input, log.tokens_output, log.tokens_total) == (0, 0, 0)
    assert log.cost_usd == 0.0
    assert log.status == "unknown"


def test_parse_run_log_coerces_numeric_strings_and_null_counts(tmp_path):
    log = _parse_run_log(
        _write(
            tmp_path / "t-3.md",
            'task_id: t\nduration_ms: "250"\ntokens_input: "7"\n'
            "tokens_output: null\ncost_usd: '1.5'",
        )
    )
    assert log is not None
    assert log.duration_ms == 250
    assert log.tokens_input == 7
    assert log.tokens_output == 0
    assert log.cost_usd == 1.5


def test_parse_run_log_non_numeric_value_raises(tmp_path):
    path = _write(tmp_path / "t-4.md", "task_id: t\ntokens_input: [1, 2]")
    with pytest.raises(TypeError):
        _parse_run_log(path)


def test_parse_run_log_unreadable_file_returns_none(tmp_path):
    assert _parse_run_log(tmp_path / "missing.md") is None


def _old_int(value):
    return int(value or 0)


def _old_float(value):
    return float(value or 0.0)


@pytest.mark.parametrize(
    ("helper", "old"), [(_to_int, _old_int), (_to_float, _old_float)]
)
@pytest.mark.parametrize("yaml_value", ["true", "false", "2026-12-05"])
def test_helpers_match_previous_conversion_for_yaml_scalars(helper, old, yaml_value):
    """YAML bool and date (as SafeLoader produces them) behave as int()/float() did."""
    value = frontmatter.loads(f"---\nv: {yaml_value}\n---\n").metadata["v"]
    try:
        expected = old(value)
    except TypeError:
        with pytest.raises(TypeError):
            helper(value)
    else:
        assert helper(value) == expected
        assert type(helper(value)) is type(expected)


def test_yaml_scalar_types_and_results():
    """Pin the concrete outcomes: true -> 1, false -> 0, a date raises TypeError."""
    meta = frontmatter.loads("---\nt: true\nf: false\nd: 2026-12-05\n---\n").metadata
    assert _to_int(meta["t"]) == 1
    assert _to_int(meta["f"]) == 0
    with pytest.raises(TypeError):
        _to_int(meta["d"])
