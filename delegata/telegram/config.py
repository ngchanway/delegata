"""Telegram settings. The token and allow-list never live in the repository."""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from ..config import get_credential, set_credential
from ..paths import PATHS

DEFAULT_TIMEZONE = "Asia/Singapore"
DEFAULT_BRIEFING_TIME = "08:00"
DEFAULT_QUIET_START = "23:00"
DEFAULT_QUIET_END = "07:00"
CONFIRM_TTL = timedelta(minutes=15)
# Match the 24 h approval timeout and outlast 23:00–07:00 quiet hours.
CALLBACK_TOKEN_TTL = timedelta(hours=24)
MAX_CALLBACK_TOKENS = 500
_VALID_PENDING_ACTIONS = frozenset({"approve"})


@dataclass
class TelegramSettings:
    allowlist: frozenset[int] = field(default_factory=frozenset)
    timezone: str = DEFAULT_TIMEZONE
    briefing_time: str = DEFAULT_BRIEFING_TIME
    briefing_enabled: bool = True
    quiet_start: str = DEFAULT_QUIET_START
    quiet_end: str = DEFAULT_QUIET_END
    whisper_bin: str = ""
    whisper_model: str = ""
    model_fallback: bool = False
    confidential_projects: tuple[str, ...] = ()
    # Voice notes are English only. This is fixed so a config file cannot
    # switch the bot onto another language or a cloud speech service.
    language: str = "en"


@dataclass
class PendingConfirm:
    action: str
    until: str
    # Empty fingerprint = legacy/invalid. Confirm must refuse these.
    fingerprint: str = ""
    # Owner who started the high-risk Confirm step. None = legacy unscoped.
    user_id: int | None = None


@dataclass
class CallbackToken:
    """Inline-button token scoped to the chat (and user) that minted it."""

    task_id: str
    chat_id: int
    created_at: str
    user_id: int | None = None


@dataclass
class HeldMessage:
    chat_id: int
    text: str
    buttons: list[list[dict[str, str]]] = field(default_factory=list)
    # Identifies the message so a send can be settled even if the list changed.
    id: str = field(default_factory=lambda: secrets.token_hex(4))
    attempts: int = 0


@dataclass
class BotState:
    tokens: dict[str, CallbackToken] = field(default_factory=dict)
    pending: dict[str, PendingConfirm] = field(default_factory=dict)
    chats: dict[str, int] = field(default_factory=dict)
    last_briefing_date: str | None = None
    held: list[HeldMessage] = field(default_factory=list)


def settings_path() -> Path:
    return PATHS.home / "telegram.yaml"


def state_path() -> Path:
    return PATHS.home / "telegram-state.json"


def _blank_settings() -> dict[str, object]:
    return {
        "allowlist": [],
        "timezone": DEFAULT_TIMEZONE,
        "briefing_time": DEFAULT_BRIEFING_TIME,
        "briefing_enabled": True,
        "quiet_start": DEFAULT_QUIET_START,
        "quiet_end": DEFAULT_QUIET_END,
        "whisper_bin": "",
        "whisper_model": "",
        "model_fallback": False,
        "confidential_projects": [],
    }


def read_settings_file() -> dict[str, object]:
    path = settings_path()
    if not path.is_file():
        return _blank_settings()
    loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(loaded, dict):
        raise ValueError(f"{path} must be a YAML mapping")
    data = _blank_settings()
    data.update(loaded)
    return data


def _as_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    return default


def parse_allowlist(raw: object) -> frozenset[int]:
    if raw is None or raw == "":
        return frozenset()
    items: list[object]
    if isinstance(raw, int):
        items = [raw]
    elif isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
    elif isinstance(raw, (list, tuple, set, frozenset)):
        items = list(raw)
    else:
        raise ValueError("Telegram allow-list must be a list of numeric user ids")
    ids: list[int] = []
    for item in items:
        if isinstance(item, bool) or item is None or item == "":
            raise ValueError("Telegram allow-list entries must be numeric user ids")
        try:
            number = int(str(item).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "Telegram allow-list entries must be numeric user ids"
            ) from exc
        if number <= 0:
            raise ValueError("Telegram user ids must be positive integers")
        ids.append(number)
    return frozenset(ids)


def _as_str_tuple(raw: object) -> tuple[str, ...]:
    if raw is None or raw == "":
        return ()
    if isinstance(raw, str):
        parts = [part.strip() for part in raw.split(",") if part.strip()]
        return tuple(parts)
    if isinstance(raw, (list, tuple)):
        return tuple(str(item).strip() for item in raw if str(item).strip())
    raise ValueError("confidential_projects must be a list of project names")


def _env(name: str) -> str | None:
    value = os.environ.get(name)
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def load_settings() -> TelegramSettings:
    """File values, then environment overrides. The token is not part of this."""
    data = read_settings_file()
    allow_raw: object = data.get("allowlist")
    if (env_allow := _env("DELEGATA_TELEGRAM_ALLOWLIST")) is not None:
        allow_raw = env_allow
    confidential_raw: object = data.get("confidential_projects")
    if (env_confidential := _env("DELEGATA_TELEGRAM_CONFIDENTIAL")) is not None:
        confidential_raw = env_confidential

    timezone = _env("DELEGATA_TELEGRAM_TIMEZONE") or str(
        data.get("timezone") or DEFAULT_TIMEZONE
    )
    briefing_time = _env("DELEGATA_TELEGRAM_BRIEFING_TIME") or str(
        data.get("briefing_time") or DEFAULT_BRIEFING_TIME
    )
    quiet_start = _env("DELEGATA_TELEGRAM_QUIET_START") or str(
        data.get("quiet_start") or DEFAULT_QUIET_START
    )
    quiet_end = _env("DELEGATA_TELEGRAM_QUIET_END") or str(
        data.get("quiet_end") or DEFAULT_QUIET_END
    )
    briefing_enabled = _as_bool(data.get("briefing_enabled"), True)
    if (env_briefing := _env("DELEGATA_TELEGRAM_BRIEFING")) is not None:
        briefing_enabled = _as_bool(env_briefing, briefing_enabled)
    model_fallback = _as_bool(data.get("model_fallback"), False)
    if (env_fallback := _env("DELEGATA_TELEGRAM_MODEL_FALLBACK")) is not None:
        model_fallback = _as_bool(env_fallback, model_fallback)

    return TelegramSettings(
        allowlist=parse_allowlist(allow_raw),
        timezone=timezone,
        briefing_time=briefing_time,
        briefing_enabled=briefing_enabled,
        quiet_start=quiet_start,
        quiet_end=quiet_end,
        whisper_bin=_env("DELEGATA_WHISPER_BIN") or str(data.get("whisper_bin") or ""),
        whisper_model=_env("DELEGATA_WHISPER_MODEL")
        or str(data.get("whisper_model") or ""),
        model_fallback=model_fallback,
        confidential_projects=_as_str_tuple(confidential_raw),
        language="en",
    )


def write_settings_file(data: dict[str, object]) -> Path:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = _blank_settings()
    payload.update(data)
    # A token does not belong in this file even if a caller passed one.
    payload.pop("token", None)
    payload.pop("TELEGRAM_BOT_TOKEN", None)
    header = (
        "# Delegata Telegram settings. Personal. Do not commit.\n"
        "# The bot token lives in .env as TELEGRAM_BOT_TOKEN, not here.\n"
    )
    path.write_text(header + yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return path


def bot_token() -> str | None:
    return get_credential("TELEGRAM_BOT_TOKEN", required=False)


def store_token(token: str) -> Path:
    """Write the bot token to the home .env file (launchd can read it)."""
    cleaned = token.strip()
    if not cleaned or any(char.isspace() for char in cleaned):
        raise ValueError("Telegram bot token is empty or contains whitespace")
    ok, error = set_credential(
        "TELEGRAM_BOT_TOKEN",
        cleaned,
        use_keyring=False,
        skip_validation=True,
    )
    if not ok:
        raise ValueError(error or "Could not store TELEGRAM_BOT_TOKEN")
    return PATHS.home / ".env"


def _as_int(value: object) -> int:
    try:
        return int(value) if isinstance(value, (int, str)) else 0
    except ValueError:
        return 0


def _optional_positive_int(value: object) -> int | None:
    if value is None or value == "":
        return None
    try:
        number = int(value) if isinstance(value, (int, str)) else 0
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _parse_iso(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _aware(moment: datetime, fallback: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=fallback.tzinfo or UTC)
    return moment


def _pending_from_raw(value: object) -> PendingConfirm | None:
    """Parse one pending record. Returns None for malformed or legacy entries."""
    if not isinstance(value, dict):
        return None
    action = str(value.get("action") or "").strip()
    until = str(value.get("until") or "").strip()
    fingerprint = str(value.get("fingerprint") or "").strip()
    if action not in _VALID_PENDING_ACTIONS:
        return None
    if not fingerprint:
        return None
    if _parse_iso(until) is None:
        return None
    user_id = _optional_positive_int(value.get("user_id"))
    # Unscoped legacy confirms are invalid after upgrade (fail closed).
    if user_id is None:
        return None
    return PendingConfirm(
        action=action,
        until=until,
        fingerprint=fingerprint,
        user_id=user_id,
    )


def _token_from_raw(value: object) -> CallbackToken | None:
    """Parse one callback token. Legacy string-only values are invalid."""
    if not isinstance(value, dict):
        return None
    task_id = str(value.get("task_id") or "").strip()
    created_at = str(value.get("created_at") or "").strip()
    chat_id = _optional_positive_int(value.get("chat_id"))
    if not task_id or chat_id is None or _parse_iso(created_at) is None:
        return None
    return CallbackToken(
        task_id=task_id,
        chat_id=chat_id,
        created_at=created_at,
        user_id=_optional_positive_int(value.get("user_id")),
    )


def callback_token_expired(entry: CallbackToken, now: datetime) -> bool:
    created = _parse_iso(entry.created_at)
    if created is None:
        return True
    created = _aware(created, now)
    return now - created > CALLBACK_TOKEN_TTL


def callback_token_matches(entry: CallbackToken, *, chat_id: int, user_id: int) -> bool:
    """True when the caller owns this token. Fail closed on chat/user mismatch."""
    if entry.chat_id != chat_id:
        return False
    if entry.user_id is not None and entry.user_id != user_id:
        return False
    return True


def _token_sort_key(item: tuple[str, CallbackToken]) -> str:
    return item[1].created_at


def cap_callback_tokens(state: BotState) -> bool:
    """Keep at most MAX_CALLBACK_TOKENS newest entries. Returns True if trimmed."""
    if len(state.tokens) <= MAX_CALLBACK_TOKENS:
        return False
    ordered = sorted(state.tokens.items(), key=_token_sort_key, reverse=True)
    keep = dict(ordered[:MAX_CALLBACK_TOKENS])
    changed = keep != state.tokens
    state.tokens = keep
    return changed


def prune_expired_tokens(state: BotState, now: datetime) -> bool:
    """Drop expired callback tokens. Returns True if anything changed."""
    expired = [
        key for key, entry in state.tokens.items() if callback_token_expired(entry, now)
    ]
    for key in expired:
        del state.tokens[key]
    capped = cap_callback_tokens(state)
    return bool(expired) or capped


def make_callback_token(
    task_id: str,
    *,
    chat_id: int,
    user_id: int | None = None,
    created_at: datetime | str | None = None,
) -> CallbackToken:
    """Build a scoped callback token (handy for tests and minting)."""
    if isinstance(created_at, datetime):
        stamp = created_at.isoformat()
    elif isinstance(created_at, str) and created_at.strip():
        stamp = created_at.strip()
    else:
        stamp = datetime.now(tz=UTC).isoformat()
    return CallbackToken(
        task_id=task_id,
        chat_id=chat_id,
        created_at=stamp,
        user_id=user_id,
    )


def user_id_for_chat(state: BotState, chat_id: int) -> int | None:
    """Reverse-lookup the allow-listed user remembered for this private chat."""
    for key, value in state.chats.items():
        if value == chat_id:
            try:
                return int(key)
            except (TypeError, ValueError):
                continue
    return None


def load_state() -> BotState:
    """Load bot state. Malformed/legacy pending and tokens are pruned in memory.

    This path never writes to disk; the next ``save_state`` persists the tidy view.
    """
    path = state_path()
    if not path.is_file():
        return BotState()
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return BotState()
    if not isinstance(loaded, dict):
        return BotState()

    now = datetime.now(tz=UTC)
    pending: dict[str, PendingConfirm] = {}
    raw_pending = loaded.get("pending") or {}
    if isinstance(raw_pending, dict):
        for key, value in raw_pending.items():
            # Malformed / legacy only. Time-based expiry is prune_expired_pending.
            parsed = _pending_from_raw(value)
            if parsed is None:
                continue
            pending[str(key)] = parsed

    held: list[HeldMessage] = []
    for item in loaded.get("held") or []:
        if not isinstance(item, dict):
            continue
        buttons = item.get("buttons") or []
        if not isinstance(buttons, list):
            buttons = []
        try:
            chat_id = int(item["chat_id"])
        except (KeyError, TypeError, ValueError):
            continue
        held.append(
            HeldMessage(
                chat_id=chat_id,
                text=str(item.get("text") or ""),
                buttons=buttons,
                id=str(item.get("id") or secrets.token_hex(4)),
                attempts=_as_int(item.get("attempts")),
            )
        )

    tokens: dict[str, CallbackToken] = {}
    raw_tokens = loaded.get("tokens") or {}
    if isinstance(raw_tokens, dict):
        for key, value in raw_tokens.items():
            # Legacy unscoped string-only tokens are invalid after upgrade.
            parsed = _token_from_raw(value)
            if parsed is None:
                continue
            if callback_token_expired(parsed, now):
                continue
            tokens[str(key)] = parsed

    chats: dict[str, int] = {}
    raw_chats = loaded.get("chats") or {}
    if isinstance(raw_chats, dict):
        for key, value in raw_chats.items():
            try:
                chats[str(key)] = int(value)
            except (TypeError, ValueError):
                continue

    last = loaded.get("last_briefing_date")
    state = BotState(
        tokens=tokens,
        pending=pending,
        chats=chats,
        last_briefing_date=str(last) if last else None,
        held=held,
    )
    cap_callback_tokens(state)
    return state


def save_state(state: BotState) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "tokens": {
            key: {
                "task_id": entry.task_id,
                "chat_id": entry.chat_id,
                "created_at": entry.created_at,
                "user_id": entry.user_id,
            }
            for key, entry in state.tokens.items()
        },
        "pending": {
            key: {
                "action": item.action,
                "until": item.until,
                "fingerprint": item.fingerprint,
                "user_id": item.user_id,
            }
            for key, item in state.pending.items()
        },
        "chats": state.chats,
        "last_briefing_date": state.last_briefing_date,
        "held": [
            {
                "chat_id": item.chat_id,
                "text": item.text,
                "buttons": item.buttons,
                "id": item.id,
                "attempts": item.attempts,
            }
            for item in state.held
        ],
    }
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def pending_until_current(item: PendingConfirm, now: datetime) -> bool:
    """True when the deadline has not passed. Ignores fingerprint."""
    until = _parse_iso(item.until)
    if until is None:
        return False
    until = _aware(until, now)
    return now <= until


def pending_is_current(item: PendingConfirm, now: datetime) -> bool:
    """True when the record can still be confirmed.

    Legacy records without a fingerprint are never current.
    """
    if not item.fingerprint:
        return False
    return pending_until_current(item, now)


def pending_owned_by(item: PendingConfirm, user_id: int) -> bool:
    """True when this user may act on the pending Confirm step."""
    if item.user_id is None:
        # Unscoped legacy records are never confirmable after the fingerprint
        # prune; still refuse ownership fail-closed if one slipped through.
        return False
    return item.user_id == user_id


def prune_expired_pending(state: BotState, now: datetime) -> bool:
    """Drop pending records past their deadline. Returns True if anything changed."""
    expired = [
        key
        for key, item in state.pending.items()
        if not pending_until_current(item, now)
    ]
    for key in expired:
        del state.pending[key]
    return bool(expired)


def remember_chat(user_id: int, chat_id: int) -> None:
    state = load_state()
    key = str(user_id)
    if state.chats.get(key) == chat_id:
        return
    state.chats[key] = chat_id
    save_state(state)


def target_chat_ids(settings: TelegramSettings) -> list[int]:
    state = load_state()
    chats: list[int] = []
    for user_id in sorted(settings.allowlist):
        chats.append(int(state.chats.get(str(user_id), user_id)))
    return chats
