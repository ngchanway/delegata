"""
Secure credential management for Delegata.

Provides a hybrid approach to API key storage:
1. OS Keyring (highest priority) - macOS Keychain, Windows Credential Manager, Linux Secret Service
2. .env file - Project-local environment file
3. Environment variables - Shell environment (backwards compatibility)
"""

import os
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Literal

from dotenv import load_dotenv

from .paths import PATHS

# Lazy import keyring to handle cases where it's unavailable
_keyring_available: bool | None = None
_keyring: ModuleType | None = None


def _get_keyring() -> tuple[ModuleType | None, bool]:
    """Lazy-load keyring module and check availability."""
    global _keyring_available, _keyring
    if _keyring_available is None:
        try:
            import keyring as kr

            _keyring = kr
            # Test if keyring backend is available
            try:
                _keyring.get_password("delegata-test", "test")
                _keyring_available = True
            except Exception:
                _keyring_available = False
        except ImportError:
            _keyring_available = False
    return (_keyring, _keyring_available)


SERVICE_NAME = "delegata"


def env_file() -> Path:
    """Credential file under the personal home, not the git checkout."""
    return PATHS.home / ".env"


def load_env_file() -> None:
    """Load home ``.env`` without overriding variables already set in the shell."""
    path = env_file()
    if path.is_file():
        load_dotenv(path, override=False)


# Known API keys with metadata
KNOWN_KEYS = {
    "GEMINI_API_KEY": {
        "engine": "Gemini/Antigravity",
        "url": "https://aistudio.google.com/apikey",
        "prefix": "AIzaSy",
        "required": False,
    },
    "ANTIGRAVITY_API_KEY": {
        "engine": "Antigravity (legacy, use GEMINI_API_KEY)",
        "url": "https://aistudio.google.com/apikey",
        "prefix": "AIzaSy",
        "required": False,
    },
    "ANTHROPIC_API_KEY": {
        "engine": "Claude",
        "url": "https://console.anthropic.com/settings/keys",
        "prefix": "sk-ant-",
        "required": False,
    },
    "OPENAI_API_KEY": {
        "engine": "Codex (OpenAI)",
        "url": "https://platform.openai.com/api-keys",
        "prefix": "sk-",
        "required": False,
    },
    "AWS_BEARER_TOKEN_BEDROCK": {
        "engine": "Claude (Bedrock)",
        "url": "AWS IAM",
        "required": False,
    },
    "AWS_REGION": {
        "engine": "Claude (Bedrock)",
        "default": "us-west-2",
        "required": False,
    },
    "TELEGRAM_BOT_TOKEN": {
        "engine": "Telegram bot",
        "url": "https://t.me/BotFather",
        "required": False,
    },
}


@dataclass
class CredentialInfo:
    """Information about a credential's storage and validation status."""

    key: str
    source: Literal["keyring", "env_file", "environment", "none"]
    is_set: bool
    format_valid: bool | None = None
    partial_value: str | None = None


def validate_key_format(key: str, value: str) -> bool | None:
    """
    Validate API key format.

    Returns True if format is valid, False if invalid, None if no validation rule exists.
    """
    if key not in KNOWN_KEYS:
        return None

    expected_prefix = KNOWN_KEYS[key].get("prefix")
    if not isinstance(expected_prefix, str):
        return None

    return value.startswith(expected_prefix)


def _mask_value(value: str) -> str:
    """Return masked version of API key for display."""
    if len(value) <= 8:
        return "***"
    return f"{value[:6]}***{value[-3:]}"


def get_credential(
    key: str, required: bool = True, engine_name: str | None = None
) -> str | None:
    """
    Get credential from keyring, .env file, or environment.

    Priority order:
    1. OS Keyring
    2. .env file
    3. Environment variable

    Args:
        key: Environment variable name (e.g., "ANTIGRAVITY_API_KEY")
        required: If True, raise ValueError when key is not found
        engine_name: Name of engine requesting the key (for error messages)

    Returns:
        API key value or None if not found and not required

    Raises:
        ValueError: If required=True and key is not found
    """
    load_env_file()
    keyring_mod, keyring_available = _get_keyring()

    # Try keyring first
    if keyring_mod is not None and keyring_available:
        try:
            value = keyring_mod.get_password(SERVICE_NAME, f"api.{key}")
            if value:
                return value
        except Exception:
            pass

    # Try .env file (already loaded by load_dotenv)
    value = os.environ.get(key)
    if value:
        return value

    # Not found
    if required:
        engine_info = f" for {engine_name}" if engine_name else ""
        setup_cmd = f"delegata config credentials set {key}"
        raise ValueError(
            f"{key} is not set{engine_info}.\n"
            f"Set it with: {setup_cmd}\n"
            f"Or export it in your shell: export {key}=your-key-here"
        )

    return None


def set_credential(
    key: str, value: str, use_keyring: bool = True, skip_validation: bool = False
) -> tuple[bool, str | None]:
    """
    Store credential in keyring or .env file.

    Args:
        key: Environment variable name
        value: API key value
        use_keyring: If True, store in OS keyring; otherwise use .env file
        skip_validation: If True, skip format validation warnings

    Returns:
        Tuple of (success: bool, error_message: Optional[str])
    """
    # Validate format if we have rules for this key
    if not skip_validation:
        format_valid = validate_key_format(key, value)
        if format_valid is False:
            expected_prefix = KNOWN_KEYS[key]["prefix"]
            return (
                False,
                f"Warning: Key does not start with expected prefix '{expected_prefix}'",
            )

    if use_keyring:
        keyring_mod, keyring_available = _get_keyring()
        if keyring_mod is None or not keyring_available:
            return (
                False,
                "Keyring is not available on this system. Use .env file instead.",
            )

        try:
            keyring_mod.set_password(SERVICE_NAME, f"api.{key}", value)
            return (True, None)
        except Exception as e:
            return (False, f"Failed to store in keyring: {e}")
    else:
        # Store in .env file
        try:
            path = env_file()

            # Read existing content
            if path.exists():
                lines = path.read_text().splitlines()
            else:
                lines = []

            # Update or append
            key_found = False
            for i, line in enumerate(lines):
                if line.startswith(f"{key}="):
                    lines[i] = f"{key}={value}"
                    key_found = True
                    break

            if not key_found:
                lines.append(f"{key}={value}")

            # Write back
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(lines) + "\n")

            # Update current environment
            os.environ[key] = value

            return (True, None)
        except Exception as e:
            return (False, f"Failed to write to .env file: {e}")


def delete_credential(key: str) -> dict[str, bool]:
    """
    Remove credential from all sources.

    Returns:
        Dictionary with keys 'keyring', 'env_file' indicating what was deleted
    """
    result = {"keyring": False, "env_file": False}

    # Remove from keyring
    keyring_mod, keyring_available = _get_keyring()
    if keyring_mod is not None and keyring_available:
        try:
            keyring_mod.delete_password(SERVICE_NAME, f"api.{key}")
            result["keyring"] = True
        except Exception:
            pass

    # Remove from .env file
    try:
        path = env_file()
        if path.exists():
            lines = path.read_text().splitlines()
            new_lines = [line for line in lines if not line.startswith(f"{key}=")]
            if len(new_lines) < len(lines):
                path.write_text("\n".join(new_lines) + "\n")
                result["env_file"] = True
    except Exception:
        pass

    # Remove from current environment (can't persist)
    if key in os.environ:
        del os.environ[key]

    return result


def get_credential_info(key: str) -> CredentialInfo:
    """
    Get information about where a credential is stored.

    Returns:
        CredentialInfo with source and validation status
    """
    load_env_file()
    keyring_mod, keyring_available = _get_keyring()

    # Check keyring
    if keyring_mod is not None and keyring_available:
        try:
            value = keyring_mod.get_password(SERVICE_NAME, f"api.{key}")
            if value:
                format_valid = validate_key_format(key, value)
                return CredentialInfo(
                    key=key,
                    source="keyring",
                    is_set=True,
                    format_valid=format_valid,
                    partial_value=_mask_value(value),
                )
        except Exception:
            pass

    # Check environment (includes .env file since it's loaded)
    value = os.environ.get(key)
    if value:
        # Determine if it came from .env file
        path = env_file()
        source = "environment"
        if path.exists():
            content = path.read_text()
            if f"{key}=" in content:
                source = "env_file"

        format_valid = validate_key_format(key, value)
        return CredentialInfo(
            key=key,
            source=source,
            is_set=True,
            format_valid=format_valid,
            partial_value=_mask_value(value),
        )

    # Not found
    return CredentialInfo(key=key, source="none", is_set=False, format_valid=None)


def list_credentials() -> dict[str, CredentialInfo]:
    """
    List all known API keys and their status.

    Returns:
        Dictionary mapping key names to CredentialInfo
    """
    return {key: get_credential_info(key) for key in KNOWN_KEYS.keys()}


def is_keyring_available() -> bool:
    """Check if OS keyring is available."""
    _, available = _get_keyring()
    return available
