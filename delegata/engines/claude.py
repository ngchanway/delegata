import asyncio
import os
from typing import Any

from anthropic import (
    Anthropic,
    AnthropicBedrock,
    APIConnectionError,
    APIError,
    APITimeoutError,
    RateLimitError,
)

from ..config import get_credential
from .base import BaseRetryEngine
from .models import resolve_model_alias
from .retry import is_retryable_http_status


class ClaudeEngine(BaseRetryEngine):
    """Claude engine supporting both the Anthropic API and AWS Bedrock.

    Set CLAUDE_CODE_USE_BEDROCK=1 to use Bedrock (IAM role or bearer token).
    """

    engine_name = "claude"
    display_name = "Claude"

    def __init__(self, max_retries: int = 3, timeout: int = 300):
        super().__init__(max_retries=max_retries, timeout=timeout)
        self.use_bedrock = os.environ.get("CLAUDE_CODE_USE_BEDROCK") == "1"

    def _get_api_key(self) -> str | None:
        if self.use_bedrock:
            # Bedrock can use IAM roles or bearer token, API key optional
            return get_credential("AWS_BEARER_TOKEN_BEDROCK", required=False)
        return get_credential("ANTHROPIC_API_KEY", required=True, engine_name="Claude")

    def _resolve_model(self, model_name: str) -> str:
        model_spec = resolve_model_alias(model_name, engine="claude")
        if not model_spec:
            return model_name
        if self.use_bedrock and model_spec.bedrock_id:
            return model_spec.bedrock_id
        return model_spec.id

    def _is_retryable_error(self, error: Exception) -> bool:
        if isinstance(error, (APIConnectionError, APITimeoutError, RateLimitError)):
            return True
        if isinstance(error, APIError):
            status = getattr(error, "status_code", None)
            if isinstance(status, int) and is_retryable_http_status(status):
                return True
        return False

    def _print_start(self, model: str, run_id: str) -> None:
        print(f"[{self.display_name}] Starting agent...")
        print(f"  Backend: {'Bedrock' if self.use_bedrock else 'Anthropic API'}")
        print(f"  Model: {model}")
        print(f"  Run ID: {run_id}")
        if self.use_bedrock:
            print(f"  Region: {os.environ.get('AWS_REGION', 'us-west-2')}")

    async def _execute(
        self, prompt: str, model: str, api_key: str | None
    ) -> tuple[str, int, int]:
        if self.use_bedrock:
            client = AnthropicBedrock(
                aws_region=os.environ.get("AWS_REGION", "us-west-2"),
                timeout=self.timeout,
            )
        else:
            client = Anthropic(api_key=api_key, timeout=self.timeout)

        output_chunks = []
        with client.messages.stream(
            model=model,
            max_tokens=8192,
            messages=[{"role": "user", "content": prompt}],
        ) as stream:
            for text in stream.text_stream:
                print(text, end="", flush=True)
                output_chunks.append(text)

        message = stream.get_final_message()
        usage = message.usage
        return "".join(output_chunks), usage.input_tokens, usage.output_tokens

    def _client(self, api_key: str | None, *, timeout: float | None = None):
        http_timeout = self.timeout if timeout is None else timeout
        if self.use_bedrock:
            return AnthropicBedrock(
                aws_region=os.environ.get("AWS_REGION", "us-west-2"),
                timeout=http_timeout,
            )
        return Anthropic(api_key=api_key, timeout=http_timeout)

    def _complete_sync(
        self,
        *,
        api_key: str | None,
        model: str,
        system: str | list[dict[str, Any]],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int,
        temperature: float | None,
        request_timeout: float | None,
    ):
        from .tool_loop import AssistantTurn, ToolCall

        client = self._client(api_key, timeout=request_timeout)
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": messages,
        }
        if temperature is not None:
            kwargs["temperature"] = temperature
        if tools:
            kwargs["tools"] = tools

        response = client.messages.create(**kwargs)

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        raw_content: list[dict[str, Any]] = []
        for block in response.content:
            if block.type == "text":
                text_parts.append(block.text or "")
                raw_content.append({"type": "text", "text": block.text or ""})
            elif block.type == "tool_use":
                args = block.input if isinstance(block.input, dict) else {}
                tool_calls.append(
                    ToolCall(id=block.id, name=block.name, arguments=args)
                )
                raw_content.append(
                    {
                        "type": "tool_use",
                        "id": block.id,
                        "name": block.name,
                        "input": args,
                    }
                )

        usage = response.usage
        return AssistantTurn(
            text="".join(text_parts),
            tool_calls=tool_calls,
            tokens_input=getattr(usage, "input_tokens", 0) or 0,
            tokens_output=getattr(usage, "output_tokens", 0) or 0,
            cache_creation_input_tokens=getattr(usage, "cache_creation_input_tokens", 0)
            or 0,
            cache_read_input_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
            stop_reason=response.stop_reason or "end_turn",
            raw_content=raw_content,
        )

    async def complete(
        self,
        *,
        model: str,
        system: str | list[dict[str, Any]],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int = 8192,
        temperature: float | None = None,
        response_json: bool = False,
        request_timeout: float | None = None,
    ):
        """One tool-calling turn for the clone lead agent.

        ``system`` may be a plain string or Anthropic content blocks (so the
        clone can attach ``cache_control`` on stable prefixes). ``response_json``
        is accepted for API symmetry with Gemini; Claude has no separate JSON
        response mode, so the system prompt must request JSON. Blocking SDK I/O
        runs in a worker thread so ``asyncio.wait_for`` can enforce critic
        timeouts.
        """
        _ = response_json  # no native Anthropic JSON mode; prompt requests JSON
        api_key = self.resolve_api_key()
        resolved = self._resolve_model(model)
        return await asyncio.to_thread(
            self._complete_sync,
            api_key=api_key,
            model=resolved,
            system=system,
            messages=messages,
            tools=tools,
            max_tokens=max_tokens,
            temperature=temperature,
            request_timeout=request_timeout,
        )
