import datetime

import click
import yaml

from delegata.agents import load_agent_profile
from delegata.daemon import read_daemon_status
from delegata.engines.selector import get_available_engines
from delegata.home import config_source_label, home_is_initialized
from delegata.locks import lock_held
from delegata.markdown import read_task_file
from delegata.paths import PATHS, home_inside_repo, home_resolution
from delegata.policy import validate_policy_rules
from delegata.projects import validate_project_registry
from delegata.sandbox import (
    SandboxConfigError,
    load_sandbox_policy,
    os_sandbox_wrapper_info,
    validate_sandbox_policy,
)
from delegata.tasks import list_task_files, list_work_tasks


@click.command()
def doctor():
    """Check engines, registry, policy, and task consistency"""
    problems = 0

    def report(ok: bool, label: str, detail: str = "") -> int:
        mark = "✓" if ok else "✗"
        click.echo(f"  {mark} {label}" + (f" — {detail}" if detail else ""))
        return 0 if ok else 1

    click.echo("Delegata doctor\n")

    home, _source = home_resolution()
    inside = home_inside_repo(home)
    click.echo("Home:")
    detail = str(home)
    if inside:
        detail += " — this path is inside the repository; move it outside the checkout"
    problems += report(not inside, f"Active home ({config_source_label()})", detail)
    ready = home_is_initialized(home)
    problems += report(
        ready,
        "Home initialised",
        "" if ready else "run: delegata init",
    )
    status = read_daemon_status()
    if status and status.get("last_cycle"):
        failed_runs = int(status.get("failed") or 0)
        if status.get("ok") is False or failed_runs:
            # Like blocked tasks below, a failed run is operational state: warn,
            # but do not fail doctor. The alert itself is in Notifications.
            click.echo(
                f"  ⚠ Last daemon cycle had {failed_runs} failed run(s) — "
                f"{status['last_cycle']}"
            )
        else:
            problems += report(
                True,
                "Last successful daemon cycle",
                f"{status['last_cycle']} (ran {status.get('ran', 0)})",
            )
    else:
        click.echo("  - Last successful daemon cycle — none yet")

    # Engines
    click.echo("Engines:")
    available = get_available_engines()
    problems += report(
        bool(available),
        "At least one engine configured",
        ", ".join(available)
        if available
        else "run: delegata config credentials set GEMINI_API_KEY",
    )

    # Policy rules
    click.echo("\nPolicy:")
    policy_problems = validate_policy_rules()
    problems += report(
        not policy_problems,
        "policies/rules.yaml loads and is valid",
        "; ".join(policy_problems) if policy_problems else "",
    )
    sandbox_problems = validate_sandbox_policy()
    problems += report(
        not sandbox_problems,
        "policies/sandbox.yaml loads and is valid",
        "; ".join(sandbox_problems) if sandbox_problems else "",
    )

    # Project registry
    click.echo("\nProjects:")
    registry_problems = validate_project_registry()
    problems += report(
        not registry_problems,
        "projects/registry.yaml valid, repo paths exist",
        "; ".join(registry_problems) if registry_problems else "",
    )

    # Directories
    click.echo("\nData directories:")
    if ready:
        for name in ("inbox", "work", "runs", "memory", "logs"):
            path = getattr(PATHS, name)
            problems += report(path.is_dir(), f"{name}/ exists", str(path))
    else:
        click.echo("  - created by delegata init")

    # Task consistency
    click.echo("\nTasks:")
    tasks = list_work_tasks()
    task_ids = {t.frontmatter.id for t in tasks}

    missing_agents = set()
    missing_deps = set()
    missing_repos = []
    for t in tasks:
        if t.frontmatter.ephemeral_spec:
            continue
        try:
            load_agent_profile(t.frontmatter.agent)
        except FileNotFoundError:
            missing_agents.add(t.frontmatter.agent)
        for dep in t.frontmatter.depends_on:
            if dep not in task_ids:
                missing_deps.add(dep)
        if (
            t.frontmatter.type == "code"
            and t.frontmatter.status == "queued"
            and not t.frontmatter.repo
        ):
            missing_repos.append(t.frontmatter.id)

    problems += report(
        not missing_agents,
        "All task agents have profiles",
        ", ".join(sorted(missing_agents)),
    )
    problems += report(
        not missing_deps,
        "All depends_on references resolve",
        ", ".join(sorted(missing_deps)),
    )
    problems += report(
        not missing_repos,
        "Queued code tasks have repo set",
        ", ".join(missing_repos[:5]),
    )

    stuck_running = [
        t.frontmatter.id
        for t in tasks
        if t.frontmatter.status == "running" and not lock_held(t.frontmatter.id)
    ]
    problems += report(
        not stuck_running,
        "No tasks stuck in running without an active lock",
        ", ".join(stuck_running[:5]),
    )

    # Blocked tasks are expected operational state (reject / engine failure), so
    # warn with id+reason but do not count toward the exit-code problem total.
    # Stuck-running above already fails doctor; there is no separate "failed"
    # status — failures land as blocked with last_error.
    blocked = [t for t in tasks if t.frontmatter.status == "blocked"]
    if blocked:
        details = "; ".join(
            f"{t.frontmatter.id}: {t.frontmatter.last_error or '(no reason recorded)'}"
            for t in blocked[:5]
        )
        more = f" (+{len(blocked) - 5} more)" if len(blocked) > 5 else ""
        click.echo(f"  ⚠ Blocked tasks — {details}{more}")
    else:
        click.echo("  ✓ No blocked tasks")

    problems += _sandbox_section(report)
    problems += _notifications_section(report)

    # Inbox parses
    inbox_bad = []
    for path in list_task_files(PATHS.inbox):
        try:
            read_task_file(path)
        except (OSError, UnicodeError, yaml.YAMLError):
            inbox_bad.append(path.name)
    problems += report(not inbox_bad, "Inbox items parse cleanly", ", ".join(inbox_bad))

    click.echo()
    if problems:
        click.echo(f"{problems} problem(s) found.", err=True)
        raise SystemExit(1)
    click.echo("All checks passed.")


def _local(stamp: str) -> str:
    """An outbox UTC timestamp in the machine's local time."""
    try:
        return (
            datetime.datetime.fromisoformat(stamp)
            .astimezone()
            .strftime("%Y-%m-%d %H:%M %Z")
        )
    except ValueError:
        return stamp


def _sandbox_section(report) -> int:
    """OS sandbox mode and wrapper availability. Returns problem count."""
    click.echo("\nSandbox:")
    try:
        policy = load_sandbox_policy()
    except SandboxConfigError as e:
        return report(False, "sandbox.mode", str(e))

    info = os_sandbox_wrapper_info()
    detail = str(info["detail"])
    problems = 0
    problems += report(
        True,
        f"sandbox.mode = {policy.mode}",
        (
            f"allow_network={policy.allow_network}"
            if policy.mode == "os"
            else "allowlist/denylist only"
        ),
    )
    if policy.mode == "os":
        problems += report(
            bool(info["available"]),
            f"OS sandbox wrapper ({info['wrapper'] or 'unsupported'})",
            (
                detail
                if info["available"]
                else f"{detail} — mode is os; local runners will be blocked"
            ),
        )
    else:
        click.echo(
            f"  ✓ OS sandbox wrapper — {detail} (not required when mode is none)"
        )
    return problems


def _notifications_section(report) -> int:
    """Alert delivery: configured, waiting, undelivered. Returns problem count."""
    from delegata.notify import summarize
    from delegata.telegram.service import readiness_error

    problems = 0
    summary = summarize()
    click.echo("\nNotifications:")
    not_ready = readiness_error()
    if not_ready:
        stuck = summary.pending > 0
        if stuck:
            problems += report(
                False,
                "Telegram alerts configured",
                f"{not_ready} ({summary.pending} alert(s) waiting)",
            )
        else:
            click.echo(
                f"  ⚠ Telegram alerts not configured — failures and approvals "
                f"will not reach you ({not_ready})"
            )
    else:
        problems += report(True, "Telegram alerts configured")
    detail = ""
    if summary.pending:
        detail = f"{summary.pending} pending"
        if summary.oldest_pending:
            detail += f", oldest {_local(summary.oldest_pending)}"
        if summary.stale_pending:
            detail += "; the bot may not be running or cannot send"
    problems += report(not summary.stale_pending, "Alerts waiting to send", detail)
    if summary.outbox_corrupt:
        problems += report(
            False,
            "Alert outbox readable",
            "notifications/outbox.json cannot be read, and no alert has been "
            "recorded since (check disk space and permissions)"
            + (
                f" (a copy is in notifications/{summary.corrupt_backup})"
                if summary.corrupt_backup
                else ""
            ),
        )
    elif summary.corrupt_backup:
        click.echo(
            "  ⚠ A corrupt alert outbox was found and backed up as "
            f"notifications/{summary.corrupt_backup}; alerts recorded before then "
            "may be lost"
        )
    cause = (
        f" (last error type: {summary.last_error_type})"
        if summary.last_error_type
        else ""
    )
    problems += report(
        not summary.dead,
        "No undelivered alerts",
        f"{summary.dead} could not be delivered{cause}" if summary.dead else "",
    )
    return problems
