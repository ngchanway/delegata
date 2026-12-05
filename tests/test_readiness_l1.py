"""Phase 5a (L1 Advisory) acceptance tests: policy-as-data, review CLI, registry."""

import shutil
from pathlib import Path

from click.testing import CliRunner
from delegata.cli.main import main as cli_main
from delegata.markdown import read_task_file, write_task_file
from delegata.paths import PATHS
from delegata.policy import (
    infer_approval,
    infer_type_from_text,
    matches_auto_done,
    validate_policy_rules,
)
from delegata.projects import (
    project_repo,
    resolve_project_tag,
    validate_project_registry,
)
from delegata.tasks import (
    capture_to_inbox,
    complete_task,
    find_next_queued_task,
    list_work_tasks,
    reject_task,
    reopen_task,
    triage_inbox,
)
from tests.conftest import make_task, require

FIXTURES = Path(__file__).parent / "fixtures" / "policy"


def write_work_task(task):
    path = PATHS.work / f"{task.frontmatter.id}.md"
    write_task_file(path, task.frontmatter, task.body)
    return path


# --- 5a.1 policy-as-data ---


def test_rules_yaml_changes_triage_without_code_edits(tmp_paths):
    """Changing a keyword in rules.yaml changes inference output."""
    shutil.copy(FIXTURES / "rules.yaml", tmp_paths / "policies" / "rules.yaml")

    # Fixture keywords drive inference
    assert infer_type_from_text("please flurble the widget") == "code"
    assert infer_type_from_text("zibbet analysis") == "knowledge"
    assert infer_type_from_text("wumpus rotation") == "ops"
    assert infer_approval("knowledge", "detonate the archive") == "required"

    # Default keywords no longer apply with the fixture in place
    assert infer_type_from_text("fix bug in repo") == "knowledge"


def test_policy_validate_passes_on_shipped_rules():
    """The shipped policies/rules.yaml must validate (uses real PATHS)."""
    assert validate_policy_rules() == []


def test_policy_validate_rejects_malformed(tmp_paths):
    (tmp_paths / "policies" / "rules.yaml").write_text(
        "::: not yaml :::[", encoding="utf-8"
    )
    problems = validate_policy_rules()
    assert problems


def test_policy_validate_rejects_ops_auto_done(tmp_paths):
    (tmp_paths / "policies" / "rules.yaml").write_text(
        """
type_inference:
  code: [bug]
default_type: knowledge
approval:
  required_types: [ops]
  external_action_keywords: [send]
status_after_success:
  done:
    - type: ops
      approval: auto
auto_done:
  - type: ops
    approval: auto
""",
        encoding="utf-8",
    )
    problems = validate_policy_rules()
    assert any("ops" in p for p in problems)


def test_matches_auto_done_safety_invariants():
    knowledge = make_task(task_type="knowledge", approval="auto").frontmatter
    assert matches_auto_done(knowledge, complexity="fast") is True
    assert matches_auto_done(knowledge, complexity="flagship") is False

    ops = make_task(task_type="ops", approval="auto").frontmatter
    assert matches_auto_done(ops, complexity="fast") is False

    code = make_task(task_type="code", approval="auto").frontmatter
    assert matches_auto_done(code, complexity="fast", runtime="local") is False


# --- 5a.2 review workflow ---


def test_complete_task_with_note(tmp_paths):
    task_path = write_work_task(make_task(task_id="task-r", status="review"))
    run_log = PATHS.runs / "task-r-2026-01-01T00-00-00.md"
    run_log.write_text(
        "---\ntask_id: task-r\nrun_id: r1\nstatus: completed\n---\n\n# Run\n",
        encoding="utf-8",
    )

    task = require(complete_task("task-r", note="Looks good, shipped."))
    assert task.frontmatter.status == "done"

    updated = read_task_file(task_path)
    assert "Looks good, shipped." in updated.body
    assert "Looks good, shipped." in run_log.read_text()


def test_reject_task_records_reason_and_run_ref(tmp_paths):
    task_path = write_work_task(make_task(task_id="task-j", status="review"))
    run_log = PATHS.runs / "task-j-2026-01-01T00-00-00.md"
    run_log.write_text(
        "---\ntask_id: task-j\nrun_id: r2\nstatus: completed\n---\n\n# Run\n",
        encoding="utf-8",
    )

    task = require(reject_task("task-j", reason="Output missed the requirements"))
    assert task.frontmatter.status == "blocked"
    assert task.frontmatter.last_error is not None
    assert "Output missed the requirements" in task.frontmatter.last_error

    updated = read_task_file(task_path)
    assert "Output missed the requirements" in updated.body
    assert run_log.name in updated.body


def test_reopen_task(tmp_paths):
    write_work_task(make_task(task_id="task-o", status="blocked"))
    task, error = reopen_task("task-o")
    assert error is None
    assert task is not None
    assert task.frontmatter.status == "queued"


def test_reopen_blocked_by_dependencies(tmp_paths):
    write_work_task(make_task(task_id="task-dep", status="queued"))
    write_work_task(
        make_task(task_id="task-d", status="blocked", depends_on=["task-dep"])
    )
    task, error = reopen_task("task-d")
    assert error is not None
    assert read_task_file(PATHS.work / "task-d.md").frontmatter.status == "blocked"


def test_queue_skips_review_and_blocked(tmp_paths):
    write_work_task(make_task(task_id="task-rev", status="review"))
    write_work_task(make_task(task_id="task-blk", status="blocked"))
    assert find_next_queued_task() is None


# --- 5a.3 project registry ---

REGISTRY = """\
projects:
  demo:
    repo: {repo}
    default_agent: code-default
    aliases: [dm]
"""


def test_registry_tag_resolution(tmp_paths, tmp_path):
    repo = tmp_path / "demo-repo"
    repo.mkdir()
    (tmp_paths / "projects" / "registry.yaml").write_text(
        REGISTRY.format(repo=repo), encoding="utf-8"
    )

    assert resolve_project_tag("demo") == "demo"
    assert resolve_project_tag("dm") == "demo"
    assert resolve_project_tag("unknown") is None
    assert project_repo("demo") == str(repo)


def test_capture_triage_fills_repo_end_to_end(tmp_paths, tmp_path):
    repo = tmp_path / "demo-repo"
    repo.mkdir()
    (tmp_paths / "projects" / "registry.yaml").write_text(
        REGISTRY.format(repo=repo), encoding="utf-8"
    )

    capture_to_inbox("[demo] Fix typo in README")
    triage_inbox()

    task = list_work_tasks()[0]
    assert task.frontmatter.project == "demo"
    assert task.frontmatter.repo == str(repo)


def test_registry_validation_missing_path(tmp_paths):
    (tmp_paths / "projects" / "registry.yaml").write_text(
        REGISTRY.format(repo="/nonexistent/path"), encoding="utf-8"
    )
    problems = validate_project_registry()
    assert any("does not exist" in p for p in problems)


def test_shipped_registry_has_valid_structure():
    """The shipped projects/registry.yaml must be structurally valid.

    Repo paths are machine-specific, so their existence is not checked here
    (that is covered by `delegata projects validate` and the tmp_paths test
    above). This only guards structure: valid YAML, non-empty projects
    mapping, and absolute repo paths.
    """
    import yaml

    registry_path = Path(__file__).parent.parent / "projects" / "registry.yaml"
    assert registry_path.exists(), f"Registry not found: {registry_path}"

    loaded = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    projects = (loaded or {}).get("projects")
    assert isinstance(projects, dict) and projects, (
        "Registry must contain a non-empty 'projects' mapping"
    )

    for name, entry in projects.items():
        entry = entry or {}
        repo = entry.get("repo")
        assert repo, f"{name}: missing 'repo'"
        assert Path(repo).is_absolute(), (
            f"{name}: repo must be an absolute path ({repo})"
        )


# --- 5a full lifecycle via CLI only ---


def test_cli_lifecycle_capture_to_done(tmp_paths, sample_agent, monkeypatch):
    """capture → triage → run → task done, all through the CLI."""
    from unittest.mock import AsyncMock, MagicMock, patch

    from delegata import run as run_mod

    runner = CliRunner()

    result = runner.invoke(
        cli_main, ["capture", "Summarize best practices for testing"]
    )
    assert result.exit_code == 0, result.output

    result = runner.invoke(cli_main, ["triage"])
    assert result.exit_code == 0, result.output
    task_id = list_work_tasks()[0].frontmatter.id

    engine = MagicMock()
    engine.run = AsyncMock(
        return_value={
            "status": "completed",
            "summary": "Summary text",
            "error": None,
            "runId": "cli-run",
            "agentId": "cli-agent",
            "tokens_input": 1,
            "tokens_output": 1,
            "tokens_total": 2,
            "cost_usd": 0.0,
            "model": "test",
        }
    )
    with patch.object(run_mod, "get_engine", return_value=engine):
        result = runner.invoke(cli_main, ["run", "--task", task_id])
    assert result.exit_code == 0, result.output

    # Knowledge + auto goes straight to done; exercise review CLI via reopen path
    result = runner.invoke(cli_main, ["task", "reopen", task_id])
    assert result.exit_code == 0, result.output

    result = runner.invoke(cli_main, ["task", "done", task_id, "--note", "ok"])
    assert result.exit_code == 0, result.output

    final = list_work_tasks()[0]
    assert final.frontmatter.status == "done"
    assert "ok" in final.body


def test_cli_policy_validate(tmp_paths):
    shutil.copy(FIXTURES / "rules.yaml", tmp_paths / "policies" / "rules.yaml")
    runner = CliRunner()
    result = runner.invoke(cli_main, ["policy", "validate"])
    assert result.exit_code == 0, result.output


def test_cli_doctor_reports_problems(tmp_paths):
    """Doctor exits non-zero when a queued code task lacks a repo."""
    write_work_task(
        make_task(task_id="task-c", task_type="code", agent="missing-agent")
    )
    runner = CliRunner()
    result = runner.invoke(cli_main, ["doctor"])
    assert result.exit_code == 1
    assert "problem" in result.output
