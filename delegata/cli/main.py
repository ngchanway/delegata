import click

from .commands.agents import agents
from .commands.chat import chat
from .commands.config import config
from .commands.daemon import daemon
from .commands.doctor import doctor
from .commands.engines import engines
from .commands.evalcmd import eval, improve, traces
from .commands.initcmd import init_cmd
from .commands.memory import memory
from .commands.observe import audit, briefing, runs, stats
from .commands.policy import policy
from .commands.projects import projects
from .commands.run import plan, run
from .commands.tasks import approve, capture, status, task, triage
from .commands.telegram import telegram


@click.group(invoke_without_command=True)
@click.version_option(package_name="delegata")
@click.pass_context
def main(ctx):
    """Delegata — talk to your clone, or use the task commands."""
    if ctx.invoked_subcommand is None:
        ctx.invoke(chat)


main.add_command(init_cmd)
main.add_command(capture)
main.add_command(triage)
main.add_command(status)
main.add_command(approve)
main.add_command(task)
main.add_command(run)
main.add_command(plan)
main.add_command(agents)
main.add_command(engines)
main.add_command(config)
main.add_command(policy)
main.add_command(projects)
main.add_command(doctor)
main.add_command(stats)
main.add_command(runs)
main.add_command(briefing)
main.add_command(audit)
main.add_command(memory)
main.add_command(daemon)
main.add_command(telegram)
main.add_command(chat)
main.add_command(traces)
main.add_command(eval)
main.add_command(improve)


if __name__ == "__main__":
    main()
