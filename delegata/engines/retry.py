"""Shared retry classification for engine implementations.

Engines with typed SDK exceptions (Anthropic, OpenAI) layer their own
isinstance checks on top; message-based matching is the fallback for SDKs
that surface plain exceptions (Gemini).
"""

_RETRYABLE_MESSAGE_FRAGMENTS = (
    "rate limit",
    "timeout",
    "server error",
    "429",
    "500",
    "502",
    "503",
    "504",
)


def is_retryable_http_status(status: int) -> bool:
    """429 and 5xx responses are transient."""
    return status == 429 or 500 <= status < 600


def is_retryable_by_message(error: Exception) -> bool:
    """Best-effort transient-error detection from the error message/status."""
    error_str = str(error).lower()
    if any(fragment in error_str for fragment in _RETRYABLE_MESSAGE_FRAGMENTS):
        return True

    status = getattr(error, "status_code", None)
    if isinstance(status, int):
        return is_retryable_http_status(status)

    return False
