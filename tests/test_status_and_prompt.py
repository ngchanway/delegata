"""Tests for status formatting and prompt building."""

from delegata.prompt import build_prompt, load_project_context
from delegata.status import format_status_table, summarize_by_status
from tests.conftest import make_profile, make_task


def test_format_status_table_empty():
    assert format_status_table([]) == "No tasks in work/."


def test_format_status_table_rows_and_counts():
    tasks = [
        make_task(task_id="task-a", status="queued"),
        make_task(task_id="task-b", status="review"),
        make_task(task_id="task-c", status="queued"),
    ]
    table = format_status_table(tasks)
    assert "task-a" in table
    assert "queued=2" in table
    assert "review=1" in table
    assert "ERROR" in table.splitlines()[0]


def test_format_status_table_shows_last_error_for_blocked_and_queued():
    long_reason = "Rejected: " + ("x" * 80)
    tasks = [
        make_task(
            task_id="task-blocked",
            status="blocked",
            last_error="API key not valid for engine",
        ),
        make_task(
            task_id="task-queued",
            status="queued",
            last_error="Set GEMINI_API_KEY via credentials",
        ),
        make_task(
            task_id="task-review",
            status="review",
            last_error="should not appear for review",
        ),
        make_task(
            task_id="task-long",
            status="blocked",
            last_error=long_reason,
        ),
    ]
    table = format_status_table(tasks)
    assert "API key not valid for engine" in table
    assert "Set GEMINI_API_KEY via credentials" in table
    assert "should not appear for review" not in table
    # Short display truncates long reasons with an ellipsis
    assert "…" in table
    assert long_reason not in table


def test_summarize_by_status():
    tasks = [make_task(status="queued"), make_task(status="done")]
    assert summarize_by_status(tasks) == {"queued": 1, "done": 1}


def test_load_project_context(tmp_paths):
    (tmp_paths / "projects" / "demo.md").write_text("Demo context", encoding="utf-8")
    context = load_project_context("demo")
    assert "Demo context" in context
    assert "Project context (demo)" in context


def test_load_project_context_missing(tmp_paths):
    assert load_project_context("nope") == ""
    assert load_project_context(None) == ""


def test_build_prompt_structure():
    profile = make_profile()
    task = make_task(title="My Task", body="Do the thing")
    prompt = build_prompt(profile, task, "\n\n## Project context (demo)\n\nctx")

    assert "# Agent instructions" in prompt
    assert profile.preamble in prompt
    assert "## Output contract" in prompt
    assert "Project context (demo)" in prompt
    assert "**Title:** My Task" in prompt
    assert "Do the thing" in prompt
