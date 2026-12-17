"""Round-trip tests for task file I/O (delegata/markdown.py)."""

import datetime

from delegata.markdown import read_task_file, slugify, write_task_file
from delegata.types import TaskFrontmatter


def full_frontmatter() -> TaskFrontmatter:
    return TaskFrontmatter(
        id="2026-01-01-full-task",
        title="Full Task",
        type="code",
        status="queued",
        priority="high",
        agent="code-default",
        approval="required",
        created="2026-01-01",
        gated=True,
        project="example-org",
        repo="/tmp/some-repo",
        org="example-org",
        last_run="2026-01-02T10:00:00",
        last_error="previous failure",
        depends_on=["2026-01-01-dep-a", "2026-01-01-dep-b"],
        investor_visible=True,
        trello_card_id="abc123",
        trello_card_url="https://trello.com/c/abc123",
    )


def test_round_trip_all_fields(tmp_path):
    path = tmp_path / "task.md"
    fm = full_frontmatter()
    write_task_file(path, fm, "Body text\n\nwith paragraphs")

    loaded = read_task_file(path)
    assert loaded.frontmatter == fm
    assert loaded.body == "Body text\n\nwith paragraphs"
    assert loaded.path == str(path)


def test_round_trip_minimal_fields(tmp_path):
    path = tmp_path / "task.md"
    fm = TaskFrontmatter(
        id="2026-01-01-min",
        title="Minimal",
        type="knowledge",
        status="queued",
        priority="normal",
        agent="research-default",
        approval="auto",
        created="2026-01-01",
    )
    write_task_file(path, fm, "body")

    loaded = read_task_file(path)
    assert loaded.frontmatter == fm

    # Optional fields must not appear in the file when unset
    raw = path.read_text()
    for absent in (
        "repo:",
        "org:",
        "investor_visible:",
        "trello_card_id:",
        "depends_on:",
        "gated:",
    ):
        assert absent not in raw


def test_read_defaults_for_missing_metadata(tmp_path):
    path = tmp_path / "sparse.md"
    path.write_text("---\nid: sparse\n---\nJust a body\n", encoding="utf-8")

    task = read_task_file(path)
    assert task.frontmatter.id == "sparse"
    assert task.frontmatter.type == "knowledge"
    assert task.frontmatter.status == "queued"
    assert task.frontmatter.priority == "normal"
    assert task.frontmatter.approval == "auto"
    assert task.frontmatter.gated is False
    assert task.frontmatter.depends_on == []
    assert task.frontmatter.investor_visible is False


def test_depends_on_scalar_normalized_to_list(tmp_path):
    path = tmp_path / "dep.md"
    path.write_text(
        "---\nid: dep\ndepends_on: other-task\n---\nbody\n", encoding="utf-8"
    )

    task = read_task_file(path)
    assert task.frontmatter.depends_on == ["other-task"]


def test_ephemeral_spec_and_acceptance_round_trip(tmp_path):
    path = tmp_path / "eph.md"
    fm = TaskFrontmatter(
        id="2026-01-01-eph",
        title="Eph",
        type="knowledge",
        status="queued",
        priority="normal",
        agent="ephemeral",
        approval="auto",
        created="2026-01-01",
        ephemeral_spec={"role": "temp", "preamble": "hi", "runtime": "advisory"},
        acceptance=["Has summary"],
    )
    write_task_file(path, fm, "body")
    loaded = read_task_file(path)
    spec = loaded.frontmatter.ephemeral_spec
    assert spec is not None
    assert spec["role"] == "temp"
    assert loaded.frontmatter.acceptance == ["Has summary"]


def test_slugify():
    today = datetime.datetime.now().astimezone().date().isoformat()
    assert slugify("Fix Auth Bug!") == f"{today}-fix-auth-bug"
    assert slugify("") == f"{today}-capture"
    # Truncated to 48 chars of slug
    long_slug = slugify("a" * 100)
    assert len(long_slug) == len(today) + 1 + 48


def test_slugify_uses_local_date_not_utc(monkeypatch):
    """Near midnight local time, the id date must follow the local calendar."""
    import delegata.markdown as markdown_mod

    class FixedDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            # Naive local wall clock: 00:30 on 1 Dec. UTC would still be 30 Nov
            # when the machine offset is ahead of UTC (e.g. SGT).
            naive_local = cls(2026, 12, 1, 0, 30)
            if tz is None:
                return naive_local
            return naive_local.replace(tzinfo=tz)

    monkeypatch.setattr(markdown_mod.datetime, "datetime", FixedDateTime)
    assert slugify("late night capture").startswith("2026-12-01-")
    utc_today = (
        datetime.datetime(
            2026, 12, 1, 0, 30, tzinfo=datetime.timezone(datetime.timedelta(hours=8))
        )
        .astimezone(datetime.UTC)
        .date()
        .isoformat()
    )
    assert utc_today == "2026-11-30"
