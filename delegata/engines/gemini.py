import asyncio
import base64
import logging
from typing import Any

from google import genai
from google.genai import types

from ..config import get_credential
from .base import BaseRetryEngine

logger = logging.getLogger(__name__)


class GeminiEngine(BaseRetryEngine):
    """Gemini engine using the Google Gemini API.

    Expects GEMINI_API_KEY (or ANTIGRAVITY_API_KEY for backward compatibility).
    Formerly named AntigravityEngine.
    """

    engine_name = "gemini"
    display_name = "Gemini"

    def _get_api_key(self) -> str:
        # Prefer GEMINI_API_KEY; accept legacy ANTIGRAVITY_API_KEY.
        gemini_key = get_credential("GEMINI_API_KEY", required=False)
        if gemini_key:
            return gemini_key
        fallback = get_credential("ANTIGRAVITY_API_KEY", required=False)
        if fallback:
            return fallback
        # Raise naming the preferred key and the real setup command.
        missing = get_credential("GEMINI_API_KEY", required=True, engine_name="Gemini")
        assert missing is not None  # required=True always raises or returns
        return missing

    def _resolve_model(self, model_name: str) -> str:
        resolved = super()._resolve_model(model_name)
        if resolved != model_name:
            return resolved
        # Passthrough for raw Gemini / legacy antigravity-preview model IDs
        if model_name.startswith(("gemini-", "antigravity-")):
            return model_name
        return "gemini-3.8-flash"

    async def _execute(
        self, prompt: str, model: str, api_key: str | None
    ) -> tuple[str, int, int]:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=model,
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0.7,
                max_output_tokens=8192,
            ),
        )

        output = response.text or ""
        print(output)

        input_tokens = 0
        output_tokens = 0
        if hasattr(response, "usage_metadata") and response.usage_metadata:
            input_tokens = int(
                getattr(response.usage_metadata, "prompt_token_count", 0) or 0
            )
            output_tokens = int(
                getattr(response.usage_metadata, "candidates_token_count", 0) or 0
            )

        return output, input_tokens, output_tokens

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
        response_json: bool,
        request_timeout: float | None,
    ):
        from .tool_loop import (
            AssistantTurn,
            ToolCall,
            anthropic_tools_to_gemini,
            flatten_system_prompt,
        )

        http_kwargs: dict[str, Any] = {}
        if request_timeout is not None:
            # google-genai HttpOptions.timeout is milliseconds.
            http_kwargs["http_options"] = types.HttpOptions(
                timeout=int(max(request_timeout, 0.001) * 1000)
            )
        client = genai.Client(api_key=api_key, **http_kwargs)

        contents = _gemini_contents_from_messages(messages)
        config_kwargs: dict[str, Any] = {
            "temperature": 0.7 if temperature is None else temperature,
            "max_output_tokens": max_tokens,
            # Flatten Anthropic cache blocks; Gemini has no cache_control.
            "system_instruction": flatten_system_prompt(system),
        }
        if response_json and not tools:
            config_kwargs["response_mime_type"] = "application/json"
        if tools:
            decls = anthropic_tools_to_gemini(tools)
            config_kwargs["tools"] = [
                types.Tool(
                    function_declarations=[
                        types.FunctionDeclaration(**decl) for decl in decls
                    ]
                )
            ]

        response = client.models.generate_content(
            model=model,
            contents=contents,
            config=types.GenerateContentConfig(**config_kwargs),
        )

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        raw_content: list[dict[str, object]] = []
        candidates = getattr(response, "candidates", None) or []
        if candidates:
            parts = (
                getattr(getattr(candidates[0], "content", None), "parts", None) or []
            )
            for i, part in enumerate(parts):
                signature = _encode_thought_signature(
                    getattr(part, "thought_signature", None)
                )
                fn = getattr(part, "function_call", None)
                if fn:
                    args = dict(getattr(fn, "args", None) or {})
                    call_id = f"gemini-{i}-{getattr(fn, 'name', 'tool')}"
                    tool_calls.append(
                        ToolCall(id=call_id, name=fn.name, arguments=args)
                    )
                    block: dict[str, object] = {
                        "type": "tool_use",
                        "id": call_id,
                        "name": fn.name,
                        "input": args,
                    }
                    if signature is not None:
                        block["thought_signature"] = signature
                    raw_content.append(block)
                elif getattr(part, "text", None) is not None:
                    text_parts.append(part.text)
                    block = {"type": "text", "text": part.text}
                    if signature is not None:
                        block["thought_signature"] = signature
                    raw_content.append(block)
        elif getattr(response, "text", None):
            text = response.text or ""
            text_parts.append(text)
            raw_content.append({"type": "text", "text": text})

        input_tokens = 0
        output_tokens = 0
        if hasattr(response, "usage_metadata") and response.usage_metadata:
            input_tokens = (
                getattr(response.usage_metadata, "prompt_token_count", 0) or 0
            )
            output_tokens = (
                getattr(response.usage_metadata, "candidates_token_count", 0) or 0
            )

        stop = "tool_use" if tool_calls else "end_turn"
        return AssistantTurn(
            text="".join(text_parts),
            tool_calls=tool_calls,
            tokens_input=input_tokens,
            tokens_output=output_tokens,
            stop_reason=stop,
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
        """One tool-calling turn for the clone lead agent (Gemini function calling).

        ``system`` may be a plain string or Anthropic-shaped content blocks
        (flattened; ``cache_control`` is ignored). Blocking SDK I/O runs in a
        worker thread so ``asyncio.wait_for`` can enforce critic timeouts.
        ``request_timeout`` sets the HTTP timeout.
        """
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
            response_json=response_json,
            request_timeout=request_timeout,
        )


def _encode_thought_signature(value: object) -> str | None:
    """Store Part.thought_signature (bytes) as a JSON-safe base64 string."""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        if not raw:
            return None
        return base64.b64encode(raw).decode("ascii")
    if isinstance(value, str):
        # Already encoded (e.g. reloaded from a session) — keep opaque.
        return value or None
    return None


def _thought_signature_for_part(block: dict[str, object]) -> bytes | None:
    """Restore an opaque thought_signature onto a Gemini Part dict.

    Missing signatures are omitted so old sessions do not crash locally
    (the API may still return 400 without a required signature).

    When a signature is present but malformed (invalid base64 or unexpected
    type), log a warning (no signature bytes) and omit it deterministically.
    """
    value = block.get("thought_signature")
    if value is None or value == "":
        return None
    block_type = block.get("type") or "unknown"
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        return raw or None
    if isinstance(value, str):
        try:
            return base64.b64decode(value, validate=True)
        except (ValueError, TypeError):
            logger.warning(
                "Dropping malformed thought_signature on %s block "
                "(invalid base64); omitting signature for this part",
                block_type,
            )
            return None
    logger.warning(
        "Dropping malformed thought_signature on %s block "
        "(unexpected type %s); omitting signature for this part",
        block_type,
        type(value).__name__,
    )
    return None


def _attach_thought_signature(
    part: dict[str, object], block: dict[str, object]
) -> dict[str, object]:
    signature = _thought_signature_for_part(block)
    if signature is not None:
        part["thought_signature"] = signature
    return part


def _tool_use_id_to_name(messages: list[dict[str, Any]]) -> dict[str, str]:
    """Map tool_use block ids to function names from earlier assistant turns."""
    mapping: dict[str, str] = {}
    for msg in messages:
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") != "tool_use":
                continue
            call_id = block.get("id")
            name = block.get("name")
            if isinstance(call_id, str) and isinstance(name, str) and name:
                mapping[call_id] = name
    return mapping


def _resolve_function_response_name(
    block: dict[str, object], id_to_name: dict[str, str]
) -> str:
    """Resolve Gemini function_response.name from tool_result metadata.

    The clone tool loop always sets ``name`` on tool_result blocks. When it is
    missing (legacy sessions), look up the matching tool_use id.
    """
    name = block.get("name")
    if isinstance(name, str) and name:
        return name
    tool_use_id = block.get("tool_use_id")
    if isinstance(tool_use_id, str) and tool_use_id in id_to_name:
        return id_to_name[tool_use_id]
    return "tool"


def _gemini_contents_from_messages(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Flatten Anthropic-shaped messages into Gemini contents.

    Thought signatures are returned on the same Part that carried them.
    Parts are never truncated or merged (required for Gemini 3+ function calling).

    Per Gemini function-calling docs, a user turn that carries functionResponse
    parts must not also carry trailing ordinary text in the same Content
    (that shape is rejected). Mixed tool_result + text is therefore split into
    separate user Contents. Model turns may keep text + functionCall together.
    """
    id_to_name = _tool_use_id_to_name(messages)
    contents = []
    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")
        if isinstance(content, str):
            gemini_role = "user" if role == "user" else "model"
            contents.append({"role": gemini_role, "parts": [{"text": content}]})
            continue
        if not isinstance(content, list):
            continue

        text_parts: list[dict[str, object]] = []
        has_tool_result = False
        has_tool_use = False

        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                part: dict[str, object] = {"text": block.get("text") or ""}
                text_parts.append(_attach_thought_signature(part, block))
            elif btype == "tool_result":
                has_tool_result = True
            elif btype == "tool_use":
                has_tool_use = True

        if has_tool_result:
            # Split text and functionResponse into separate user Contents.
            # Gemini rejects a user Content that ends with text after
            # functionResponse parts; keep parallel functionResponses together.
            group_kind: str | None = None
            group_parts: list[dict[str, object]] = []

            def flush_group() -> None:
                nonlocal group_kind, group_parts
                if not group_parts:
                    group_kind = None
                    return
                contents.append({"role": "user", "parts": group_parts})
                group_parts = []
                group_kind = None

            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "tool_result":
                    kind = "fn_response"
                    part = {
                        "function_response": {
                            "name": _resolve_function_response_name(block, id_to_name),
                            "response": {"result": block.get("content", "")},
                        }
                    }
                elif btype == "text":
                    kind = "text"
                    part = {"text": block.get("text") or ""}
                    _attach_thought_signature(part, block)
                else:
                    continue
                if group_kind is not None and group_kind != kind:
                    flush_group()
                group_kind = kind
                group_parts.append(part)
            flush_group()
        elif has_tool_use:
            # text + functionCall in one model Content is valid.
            ordered: list[dict[str, object]] = []
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "text":
                    part = {"text": block.get("text") or ""}
                    ordered.append(_attach_thought_signature(part, block))
                elif btype == "tool_use":
                    part = {
                        "function_call": {
                            "name": block.get("name"),
                            "args": block.get("input") or {},
                        }
                    }
                    ordered.append(_attach_thought_signature(part, block))
            if ordered:
                contents.append({"role": "model", "parts": ordered})
        elif text_parts:
            gemini_role = "user" if role == "user" else "model"
            contents.append({"role": gemini_role, "parts": text_parts})
    return contents
