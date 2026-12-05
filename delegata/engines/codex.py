import sys

from openai import APIError, APITimeoutError, OpenAI, RateLimitError

from ..config import get_credential
from .base import BaseRetryEngine
from .retry import is_retryable_http_status


class CodexEngine(BaseRetryEngine):
    """Codex engine using the OpenAI API."""

    engine_name = "codex"
    display_name = "Codex"

    def _get_api_key(self) -> str | None:
        return get_credential("OPENAI_API_KEY", required=True, engine_name="OpenAI")

    def _is_retryable_error(self, error: Exception) -> bool:
        if isinstance(error, (RateLimitError, APITimeoutError)):
            return True
        if isinstance(error, APIError):
            status = getattr(error, "status_code", None)
            if isinstance(status, int) and is_retryable_http_status(status):
                return True
        return False

    async def _execute(
        self, prompt: str, model: str, api_key: str | None
    ) -> tuple[str, int, int]:
        client = OpenAI(api_key=api_key, timeout=self.timeout)

        output_chunks = []
        usage_data = None

        # stream_options requests usage data with streaming (OpenAI SDK 1.20+)
        stream = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.7,
            max_tokens=8192,
            stream=True,
            stream_options={"include_usage": True},
        )

        for chunk in stream:
            if chunk.choices and len(chunk.choices) > 0:
                delta = chunk.choices[0].delta
                if delta.content:
                    print(delta.content, end="", flush=True)
                    output_chunks.append(delta.content)
            if hasattr(chunk, "usage") and chunk.usage:
                usage_data = chunk.usage

        if usage_data:
            input_tokens = usage_data.prompt_tokens
            output_tokens = usage_data.completion_tokens
        else:
            print("  Warning: Token usage data not available from API", file=sys.stderr)
            input_tokens = 0
            output_tokens = 0

        return "".join(output_chunks), input_tokens, output_tokens
