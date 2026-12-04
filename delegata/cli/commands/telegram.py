"""CLI for the private Telegram bot."""

from __future__ import annotations

import click

from delegata.telegram.config import (
    DEFAULT_BRIEFING_TIME,
    DEFAULT_QUIET_END,
    DEFAULT_QUIET_START,
    DEFAULT_TIMEZONE,
    TelegramSettings,
    bot_token,
    load_settings,
    read_settings_file,
    store_token,
    write_settings_file,
)
from delegata.telegram.quiet import parse_hhmm, zone


def apply_setup(
    *,
    token: str | None = None,
    allow: tuple[int, ...] = (),
    briefing_time: str | None = None,
    quiet_start: str | None = None,
    quiet_end: str | None = None,
    timezone_name: str | None = None,
    whisper_bin: str | None = None,
    whisper_model: str | None = None,
    model_fallback: bool | None = None,
    briefing_enabled: bool | None = None,
    confidential: tuple[str, ...] = (),
) -> str:
    """Write Telegram settings under the home directory. Returns a summary."""
    data = read_settings_file()
    if allow:
        data["allowlist"] = [int(item) for item in allow]
    if briefing_time is not None:
        parse_hhmm(briefing_time)
        data["briefing_time"] = briefing_time
    if quiet_start is not None:
        parse_hhmm(quiet_start)
        data["quiet_start"] = quiet_start
    if quiet_end is not None:
        parse_hhmm(quiet_end)
        data["quiet_end"] = quiet_end
    if timezone_name is not None:
        zone(TelegramSettings(timezone=timezone_name))
        data["timezone"] = timezone_name
    if whisper_bin is not None:
        data["whisper_bin"] = whisper_bin
    if whisper_model is not None:
        data["whisper_model"] = whisper_model
    if model_fallback is not None:
        data["model_fallback"] = model_fallback
    if briefing_enabled is not None:
        data["briefing_enabled"] = briefing_enabled
    if confidential:
        existing = data.get("confidential_projects") or []
        if not isinstance(existing, list):
            existing = []
        merged = list(existing)
        for name in confidential:
            if name not in merged:
                merged.append(name)
        data["confidential_projects"] = merged

    path = write_settings_file(data)
    if token is not None:
        store_token(token)

    settings = load_settings()
    active = ", ".join(str(item) for item in sorted(settings.allowlist)) or "(empty)"
    lines = [
        f"Telegram settings saved in {path}.",
        f"Allow-list: {active}",
        f"Briefing: {settings.briefing_time} {settings.timezone}"
        + ("" if settings.briefing_enabled else " (disabled)"),
        f"Quiet hours: {settings.quiet_start}–{settings.quiet_end} {settings.timezone}",
        "Voice notes: local whisper.cpp, English only.",
        f"Model fallback: {'on' if settings.model_fallback else 'off'}",
    ]
    if token is not None or bot_token():
        lines.append(
            "The bot token is stored in the home .env file as TELEGRAM_BOT_TOKEN."
        )
    else:
        lines.append(
            "No token stored yet. Re-run with --token from BotFather. "
            "Do not commit the token."
        )
    if not settings.allowlist:
        lines.append(
            "Start will refuse until the allow-list has at least one Telegram user id."
        )
    return "\n".join(lines)


@click.group()
def telegram():
    """Private Telegram bot (long polling, no public webhook)."""


@telegram.command()
@click.option(
    "--token", default=None, help="Bot token from BotFather. Stored in the home .env."
)
@click.option(
    "--allow",
    "allows",
    multiple=True,
    type=int,
    help="Telegram user id to allow. Repeat for more than one.",
)
@click.option(
    "--briefing-time",
    default=None,
    help=f"Daily briefing, HH:MM. Default {DEFAULT_BRIEFING_TIME}.",
)
@click.option(
    "--quiet-start",
    default=None,
    help=f"Quiet hours start, HH:MM. Default {DEFAULT_QUIET_START}.",
)
@click.option(
    "--quiet-end",
    default=None,
    help=f"Quiet hours end, HH:MM. Default {DEFAULT_QUIET_END}.",
)
@click.option(
    "--timezone",
    "timezone_name",
    default=None,
    help=f"IANA timezone. Default {DEFAULT_TIMEZONE}.",
)
@click.option(
    "--whisper-bin", default=None, help="Path to the whisper.cpp whisper-cli binary."
)
@click.option(
    "--whisper-model",
    default=None,
    help="Path to an English ggml model, such as ggml-base.en.bin.",
)
@click.option("--model-fallback", "model_fallback", flag_value=True, default=None)
@click.option("--no-model-fallback", "model_fallback", flag_value=False)
@click.option("--briefing/--no-briefing", "briefing_enabled", default=None)
@click.option(
    "--confidential",
    multiple=True,
    help="Project name to summarise generically in Telegram. Repeat to add more.",
)
def setup(
    token,
    allows,
    briefing_time,
    quiet_start,
    quiet_end,
    timezone_name,
    whisper_bin,
    whisper_model,
    model_fallback,
    briefing_enabled,
    confidential,
):
    """Write the token and allow-list into $DELEGATA_HOME."""
    try:
        summary = apply_setup(
            token=token,
            allow=tuple(allows),
            briefing_time=briefing_time,
            quiet_start=quiet_start,
            quiet_end=quiet_end,
            timezone_name=timezone_name,
            whisper_bin=whisper_bin,
            whisper_model=whisper_model,
            model_fallback=model_fallback,
            briefing_enabled=briefing_enabled,
            confidential=tuple(confidential),
        )
    except ValueError as exc:
        click.echo(f"Error: {exc}", err=True)
        raise SystemExit(1) from exc
    click.echo(summary)


@telegram.command()
def start():
    """Run long polling until interrupted. No public webhook."""
    from delegata.telegram.bot import run_bot

    run_bot()
