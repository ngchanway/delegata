import asyncio
import sys
import uuid
from abc import ABC, abstractmethod
from typing import TypedDict

from ..types import AgentProfile, TaskFile
from .models import calculate_cost, resolve_model_alias
from .retry import is_retryable_by_message


class EngineResult(TypedDict):
    status: str
    summary: str
    error: str | None
    runId: str
    agentId: str
    engine: str | None
    tokens_input: int
    tokens_output: int
    tokens_total: int
    cost_usd: float
    model: str
    files_changed: list[str]


def make_success_result(
    *,
    summary: str,
    run_id: str,
    agent_id: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    engine: str | None = None,
) -> EngineResult:
    total = input_tokens + output_tokens
    return {
        "status": "completed",
        "summary": summary,
        "error": None,
        "runId": run_id,
        "agentId": agent_id,
        "engine": engine,
        "tokens_input": input_tokens,
        "tokens_output": output_tokens,
        "tokens_total": total,
        "cost_usd": calculate_cost(model, input_tokens, output_tokens),
        "model": model,
        "files_changed": [],
    }


def make_error_result(
    *,
    error: str,
    run_id: str,
    agent_id: str,
    model: str,
    engine: str | None = None,
) -> EngineResult:
    return {
        "status": "error",
        "summary": "",
        "error": error,
        "runId": run_id,
        "agentId": agent_id,
        "engine": engine,
        "tokens_input": 0,
        "tokens_output": 0,
        "tokens_total": 0,
        "cost_usd": 0.0,
        "model": model,
        "files_changed": [],
    }


class BaseEngine(ABC):
    @abstractmethod
    async def run(
        self,
        task: TaskFile,
        profile: AgentProfile,
        prompt: str,
    ) -> EngineResult:
        pass


class BaseRetryEngine(BaseEngine, ABC):
    """Template-method base for LLM engines: retry loop, backoff, result shaping.

    Subclasses set the class attributes and implement `_execute` (and usually
    `_get_api_key`); everything else — retries, banners, token/cost accounting,
    error results — is shared.
    """

    # Canonical engine key (matches the model registry), e.g. "claude"
    engine_name: str = "engine"
    # Human-readable log prefix, e.g. "Claude"
    display_name: str = "Engine"

    def __init__(self, max_retries: int = 3, timeout: int = 300):
        self.max_retries = max_retries
        self.timeout = timeout
        self._cached_api_key: str | None = None
        self._api_key_resolved: bool = False

    def _get_api_key(self) -> str | None:
        """Fetch credentials; raise ValueError with setup hint when required and missing."""
        return None

    def resolve_api_key(self) -> str | None:
        """Return the API key, calling `_get_api_key` at most once on this instance."""
        if not self._api_key_resolved:
            self._cached_api_key = self._get_api_key()
            self._api_key_resolved = True
        return self._cached_api_key

    def _resolve_model(self, model_name: str) -> str:
        """Resolve aliases to full model IDs via the central registry."""
        model_spec = resolve_model_alias(model_name, engine=self.engine_name)
        if model_spec:
            return model_spec.id
        return model_name

    def _is_retryable_error(self, error: Exception) -> bool:
        return is_retryable_by_message(error)

    async def _exponential_backoff(self, attempt: int) -> None:
        wait_time = min(2**attempt, 60)  # Cap at 60 seconds
        print(f"  Retrying in {wait_time}s...", file=sys.stderr)
        await asyncio.sleep(wait_time)

    def _print_start(self, model: str, run_id: str) -> None:
        print(f"[{self.display_name}] Starting agent...")
        print(f"  Model: {model}")
        print(f"  Run ID: {run_id}")

    @abstractmethod
    async def _execute(
        self, prompt: str, model: str, api_key: str | None
    ) -> tuple[str, int, int]:
        """Perform one provider call. Returns (output, input_tokens, output_tokens)."""

    async def run(
        self,
        task: TaskFile,
        profile: AgentProfile,
        prompt: str,
    ) -> EngineResult:
        api_key = self.resolve_api_key()
        model = self._resolve_model(profile.model)
        run_id = f"{self.engine_name}-{uuid.uuid4().hex[:8]}"
        agent_id = f"{self.engine_name}-agent-{profile.name}"

        self._print_start(model, run_id)

        last_error: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                print(f"\n{'=' * 80}")
                print("AGENT OUTPUT:")
                print(f"{'=' * 80}\n")

                output, input_tokens, output_tokens = await self._execute(
                    prompt, model, api_key
                )

                print(f"\n\n{'=' * 80}\n")

                result = make_success_result(
                    summary=output,
                    run_id=run_id,
                    agent_id=agent_id,
                    model=model,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    engine=self.engine_name,
                )

                print(f"[{self.display_name}] Completed successfully")
                total = result["tokens_total"]
                if total:
                    print(
                        f"  Tokens: {input_tokens:,} input + {output_tokens:,} output"
                        f" = {total:,} total"
                    )
                    print(f"  Cost: ${result['cost_usd']:.4f}")
                return result

            # Provider SDKs raise many Exception subclasses; map them to EngineResult.
            except Exception as error:  # noqa: BLE001
                last_error = error

                if self._is_retryable_error(error) and attempt < self.max_retries - 1:
                    print(
                        f"\n[{self.display_name}] Transient error: {error}",
                        file=sys.stderr,
                    )
                    await self._exponential_backoff(attempt)
                    continue

                error_msg = str(error)
                print(f"\n[{self.display_name}] Error: {error_msg}", file=sys.stderr)
                return make_error_result(
                    error=error_msg,
                    run_id=run_id,
                    agent_id=agent_id,
                    model=model,
                    engine=self.engine_name,
                )

        return make_error_result(
            error=f"Max retries ({self.max_retries}) exceeded. Last error: {last_error}",
            run_id=run_id,
            agent_id=agent_id,
            model=model,
            engine=self.engine_name,
        )
