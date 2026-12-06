"""Long-polling Telegram bot. There is no webhook and no public port."""

from __future__ import annotations

import asyncio
import shutil
import sys
import tempfile
from pathlib import Path

from .. import notify
from ..config import get_credential
from .alerts import ChatThrottle, deliver_outbox
from .fallback import classify_message
from .log import log_event
from .service import (
    Button,
    Outgoing,
    gate,
    handle_callback,
    handle_text,
    hold_outgoing,
    readiness_error,
    scheduled_messages,
    settle_scheduled,
    should_classify,
)
from .transcribe import TranscribeError, transcribe_file

_CLOCK_SECONDS = 60
_MAX_VOICE_SECONDS = 300


def build_application(token: str):
    """Build a python-telegram-bot Application that only polls."""
    from telegram.ext import (
        Application,
        CallbackQueryHandler,
        MessageHandler,
        filters,
    )

    application = (
        Application.builder()
        .token(token)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )
    application.add_handler(CallbackQueryHandler(on_callback))
    application.add_handler(MessageHandler(filters.ALL, on_message))
    application.add_error_handler(on_error)
    return application


def run_bot() -> None:
    """Poll Telegram until interrupted. Does not open a webhook."""
    problem = readiness_error()
    if problem:
        print(problem, file=sys.stderr)
        raise SystemExit(1)
    token = get_credential("TELEGRAM_BOT_TOKEN", required=True)
    if token is None:
        print("TELEGRAM_BOT_TOKEN is not set.", file=sys.stderr)
        raise SystemExit(1)
    log_event("starting long polling")
    application = build_application(token)
    # Long polling only. run_webhook is intentionally not used.
    application.run_polling(
        allowed_updates=["message", "callback_query"],
        drop_pending_updates=False,
    )


async def model_output_for(user_id: int, chat_type: str, text: str) -> str | None:
    if not should_classify(user_id, chat_type, text):
        return None
    return await classify_message(text)


async def _post_init(application) -> None:
    task = asyncio.create_task(_clock(application), name="delegata-telegram-clock")
    application.bot_data["delegata_clock"] = task


async def _post_shutdown(application) -> None:
    task = application.bot_data.get("delegata_clock")
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def _clock(application) -> None:
    throttle = ChatThrottle()
    while True:
        try:
            await _flush_scheduled(application.bot, throttle)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_event(f"scheduler error {type(exc).__name__}")
        try:
            await deliver_outbox(application.bot, throttle=throttle, markup=_markup)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_event(f"alert delivery error {type(exc).__name__}")
            notify.note_failure(type(exc).__name__)
        await asyncio.sleep(_CLOCK_SECONDS)


async def _flush_scheduled(bot, throttle: ChatThrottle | None = None) -> None:
    throttle = throttle or ChatThrottle()
    results = []
    for item in scheduled_messages():
        await throttle.wait(item.chat_id)
        try:
            await bot.send_message(
                chat_id=item.chat_id,
                text=item.text,
                reply_markup=_markup_from_held(item.buttons),
            )
        except Exception as exc:
            log_event(
                f"{item.kind} send failed chat_id={item.chat_id} "
                f"error={type(exc).__name__}"
            )
            results.append((item, False))
        else:
            results.append((item, True))
    settle_scheduled(results)


def _markup_from_held(buttons: list[list[dict[str, str]]]):
    if not buttons:
        return None
    rows: list[list[Button]] = []
    for row in buttons:
        built: list[Button] = []
        for entry in row:
            text = str(entry.get("text") or "")
            data = str(entry.get("callback_data") or "")
            if text and data:
                built.append(Button(text, data))
        if built:
            rows.append(built)
    return _markup(rows)


async def on_error(update, context) -> None:
    error = getattr(context, "error", None)
    name = type(error).__name__ if error else "Error"
    log_event(f"handler error {name}")


async def on_callback(update, context) -> None:
    query = update.callback_query
    user = update.effective_user
    if query is None or user is None:
        return
    chat = update.effective_chat
    chat_id = chat.id if chat is not None else user.id
    chat_type = chat.type if chat is not None else "private"
    replies = handle_callback(
        user_id=user.id,
        chat_id=chat_id,
        chat_type=chat_type,
        data=query.data or "",
    )
    if not replies:
        return
    await query.answer()
    if query.message is not None:
        await _send_replies(query.message, replies, chat_id)


async def on_message(update, context) -> None:
    message = update.message
    user = update.effective_user
    chat = update.effective_chat
    if message is None or user is None or chat is None:
        return
    chat_type = chat.type or ""
    if message.voice or message.audio:
        # Refuse strangers before spending CPU on transcription.
        if not gate(user.id, chat.id, chat_type, "voice"):
            return
        try:
            text = await _transcribe_message(message)
        except TranscribeError as exc:
            await message.reply_text(str(exc)[:4000])
            return
    else:
        text = message.text or ""
        if not text:
            gate(user.id, chat.id, chat_type, "other")
            return

    model_output = await model_output_for(user.id, chat_type, text)
    replies = handle_text(
        user_id=user.id,
        chat_id=chat.id,
        text=text,
        chat_type=chat_type,
        model_output=model_output,
    )
    await _send_replies(message, replies, chat.id)


async def _transcribe_message(message) -> str:
    voice = message.voice or message.audio
    if voice is None:
        raise TranscribeError("Send an English voice note.")
    duration = getattr(voice, "duration", 0) or 0
    if duration > _MAX_VOICE_SECONDS:
        raise TranscribeError("Voice notes must be 5 minutes or shorter.")
    telegram_file = await voice.get_file()
    temporary = Path(tempfile.mkdtemp(prefix="delegata-voice-"))
    dest = temporary / "note.ogg"
    try:
        await telegram_file.download_to_drive(custom_path=dest)
        return transcribe_file(dest)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


async def _send_replies(message, replies: list[Outgoing], chat_id: int) -> None:
    for item in replies:
        if hold_outgoing(chat_id, item):
            continue
        await message.reply_text(item.text, reply_markup=_markup(item.buttons))


def _markup(buttons: list[list[Button]]):
    if not buttons:
        return None
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup

    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(button.text, callback_data=button.callback_data)
                for button in row
            ]
            for row in buttons
        ]
    )
