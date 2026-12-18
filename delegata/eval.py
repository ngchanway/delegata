"""Hybrid evaluation: deterministic checks + isolated critic. Generator never self-grades."""

from __future__ import annotations

import asyncio
import json
import math
import os
import time
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import yaml

from .engines.models import MODEL_REGISTRY, calculate_cost, resolve_model_alias
from .paths import PATHS
from .policy import critic_policy, needs_approval_before_run
from .traces import Span, append_span, new_span_id
from .types import CriticVerdict, TaskFile

CRITIC_TOOLS = frozenset()  # critic has no tools — text in, JSON out
CRITIC_UNAVAILABLE = "critic_unavailable"
CRITIC_SPEND_FILENAME = "critic-daily-spend.json"
CRITIC_SPEND_LOCK_FILENAME = "critic-daily-spend.lock"
_CRITIC_SPEND_MODE = 0o600
# Conservative pre-call reserve so parallel spawns cannot all clear the cap check.
CRITIC_SPEND_RESERVE_USD = 0.02


class CriticSpendCorrupt(Exception):
    """Daily spend ledger is unreadable or malformed — fail closed."""


# Golden-case suites. Regression cases must stay green and gate CI. Capability
# cases are tracked (reported) but never gate.
SUITES = ("regression", "capability")
DEFAULT_SUITE = "regression"
GOLDEN_LAYERS = ("deterministic", "critic", "outcome")

# Live capability suite defaults (pinned; separate from production critic / #21).
DEFAULT_CAPABILITY_TRIALS = 3
DEFAULT_MAX_COST_USD = 0.50
DEFAULT_CAPABILITY_ENGINE = "gemini"
DEFAULT_CAPABILITY_MODEL = "gemini-3.1-flash-lite"
CAPABILITY_ENGINE_ENV = "DELEGATA_EVAL_ENGINE"
CAPABILITY_MODEL_ENV = "DELEGATA_EVAL_MODEL"


class GoldenCaseError(ValueError):
    """A golden case file is unreadable or malformed. Never skipped silently."""


class BudgetExceeded(Exception):
    """Raised when the next live critic call would start at or over the USD cap."""


@dataclass
class EvalVerdict:
    passed: bool
    scores: dict[str, float] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)
    feedback: str = ""
    error_class: str | None = None
    layer: str = "deterministic"
    tokens_input: int = 0
    tokens_output: int = 0
    cost_usd: float = 0.0
    model: str | None = None
    engine: str | None = None
    latency_ms: int = 0
    skipped_reason: str | None = None


@dataclass(frozen=True)
class CriticSpec:
    """Pinned production critic engine + model from ``agents/critic.md``."""

    engine: str
    model_id: str


def _is_invalid_max_cost_usd(max_cost_usd: object) -> bool:
    """True for bools, non-numbers, NaN, ±inf, or negatives."""
    if isinstance(max_cost_usd, bool) or not isinstance(max_cost_usd, (int, float)):
        return True
    return not math.isfinite(max_cost_usd) or max_cost_usd < 0


@dataclass
class CostTracker:
    """Hard USD guardrail for live capability grading and production critic caps.

    A new model call is refused once ``spent_usd >= max_cost_usd``. Exact spend
    from completed calls is always recorded, even if the last call lands the
    total slightly over the cap (token usage is only known after the call).
    """

    max_cost_usd: float
    spent_usd: float = 0.0
    tokens_input: int = 0
    tokens_output: int = 0
    budget_hit: bool = False
    engine: str | None = None

    def __post_init__(self) -> None:
        if _is_invalid_max_cost_usd(self.max_cost_usd):
            raise ValueError(
                f"max_cost_usd must be a finite non-negative number "
                f"(got {self.max_cost_usd!r})"
            )

    def ensure_can_start(self) -> None:
        if self.spent_usd >= self.max_cost_usd:
            self.budget_hit = True
            raise BudgetExceeded(
                f"cost cap reached (${self.spent_usd:.6f} >= ${self.max_cost_usd:.2f})"
            )

    def record(
        self,
        model: str,
        tokens_input: int,
        tokens_output: int,
        *,
        engine: str | None = None,
    ) -> float:
        cost = calculate_cost(
            model,
            tokens_input,
            tokens_output,
            engine=engine if engine is not None else self.engine,
        )
        self.spent_usd = round(self.spent_usd + cost, 6)
        self.tokens_input += int(tokens_input)
        self.tokens_output += int(tokens_output)
        if self.spent_usd >= self.max_cost_usd:
            self.budget_hit = True
        return cost

    def snapshot(self) -> dict[str, Any]:
        return {
            "max_cost_usd": self.max_cost_usd,
            "cost_usd": self.spent_usd,
            "tokens_input": self.tokens_input,
            "tokens_output": self.tokens_output,
            "budget_hit": self.budget_hit,
        }


def resolve_critic_spec(profile_name: str = "critic") -> CriticSpec:
    """Load ``agents/critic.md`` and require an exact, non-retired ModelSpec.id.

    Rejects aliases (``sonnet``, ``composer-2``), unknown IDs, retired IDs, and
    engine mismatches. Raises ``ValueError`` with a clear message on failure.
    """
    from .agents import load_agent_profile

    try:
        profile = load_agent_profile(profile_name)
    except FileNotFoundError as exc:
        raise ValueError(
            f"agents/{profile_name}.md not found; pin engine/model there"
        ) from exc
    engine = (profile.engine or "").strip().lower()
    model_id = (profile.model or "").strip()
    if not engine or not model_id:
        raise ValueError(
            f"agents/{profile_name}.md Runtime must set both engine and model"
        )

    # Exact id only — aliases must not silently expand.
    exact = next(
        (spec for spec in MODEL_REGISTRY if spec.id == model_id and not spec.retired),
        None,
    )
    if exact is None:
        alias_hit = resolve_model_alias(model_id)
        if alias_hit is not None and alias_hit.id != model_id:
            raise ValueError(
                f"critic model {model_id!r} is an alias for {alias_hit.id!r}; "
                "pin the exact ModelSpec.id in agents/critic.md"
            )
        retired = next(
            (spec for spec in MODEL_REGISTRY if spec.id == model_id and spec.retired),
            None,
        )
        if retired is not None:
            raise ValueError(
                f"critic model {model_id!r} is retired; pin a current ModelSpec.id"
            )
        raise ValueError(f"critic model {model_id!r} is not a known ModelSpec.id")
    if exact.engine != engine:
        raise ValueError(
            f"critic engine {engine!r} does not match model {model_id!r} "
            f"(registry engine is {exact.engine!r})"
        )
    return CriticSpec(engine=engine, model_id=model_id)


def _critic_spend_path() -> Path:
    PATHS.home.mkdir(parents=True, exist_ok=True)
    return PATHS.home / CRITIC_SPEND_FILENAME


def _critic_spend_lock_path() -> Path:
    PATHS.home.mkdir(parents=True, exist_ok=True)
    return PATHS.home / CRITIC_SPEND_LOCK_FILENAME


def _utc_day() -> str:
    return datetime.now(tz=UTC).date().isoformat()


def _chmod_owner_only(path: Path) -> None:
    try:
        os.chmod(path, _CRITIC_SPEND_MODE)
    except OSError:
        pass


@contextmanager
def _critic_spend_flock():
    """Exclusive flock around the daily spend ledger."""
    import fcntl

    lock_path = _critic_spend_lock_path()
    lock_path.touch(exist_ok=True)
    _chmod_owner_only(lock_path)
    with lock_path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _read_spend_ledger() -> dict[str, Any]:
    """Load the spend ledger. Missing file → {}. Corrupt → CriticSpendCorrupt."""
    path = _critic_spend_path()
    if not path.exists():
        return {}
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CriticSpendCorrupt(f"cannot read critic spend ledger: {exc}") from exc
    try:
        data = json.loads(raw_text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CriticSpendCorrupt(f"corrupt critic spend ledger: {exc}") from exc
    if not isinstance(data, dict):
        raise CriticSpendCorrupt("critic spend ledger must be a JSON object")
    return data


def _day_spend_from_ledger(data: dict[str, Any], key: str) -> float:
    raw = data.get(key, 0.0)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise CriticSpendCorrupt(
            f"critic spend for {key!r} must be a finite non-negative number"
        )
    if not math.isfinite(raw) or raw < 0:
        raise CriticSpendCorrupt(
            f"critic spend for {key!r} must be a finite non-negative number"
        )
    return float(raw)


def _atomic_write_spend_ledger(data: dict[str, Any]) -> None:
    path = _critic_spend_path()
    tmp = path.with_suffix(path.suffix + ".tmp")
    payload = json.dumps(data, indent=2, sort_keys=True) + "\n"
    tmp.write_text(payload, encoding="utf-8")
    _chmod_owner_only(tmp)
    os.replace(tmp, path)
    _chmod_owner_only(path)


def load_daily_critic_spend(*, day: str | None = None) -> float:
    """Persisted production critic spend for the UTC day (owner-only file).

    Raises ``CriticSpendCorrupt`` when the ledger is unreadable or malformed so
    callers can fail closed (``critic_unavailable``) rather than treating spend
    as $0.
    """
    with _critic_spend_flock():
        data = _read_spend_ledger()
        return _day_spend_from_ledger(data, day or _utc_day())


def reserve_daily_critic_spend(
    amount: float = CRITIC_SPEND_RESERVE_USD,
    *,
    max_daily_usd: float,
    day: str | None = None,
) -> float:
    """Reserve ``amount`` against the daily cap under flock. Returns new total.

    Raises ``BudgetExceeded`` when the cap is already reached / would be
    exceeded by the reserve. Raises ``CriticSpendCorrupt`` on a bad ledger.
    """
    if (
        isinstance(amount, bool)
        or not isinstance(amount, (int, float))
        or not math.isfinite(amount)
        or amount < 0
    ):
        raise ValueError("critic spend amount must be a finite non-negative number")
    key = day or _utc_day()
    with _critic_spend_flock():
        data = _read_spend_ledger()
        spent = _day_spend_from_ledger(data, key)
        if spent >= max_daily_usd:
            raise BudgetExceeded(
                f"cost cap reached (${spent:.6f} >= ${max_daily_usd:.2f})"
            )
        total = round(spent + float(amount), 6)
        data[key] = total
        _atomic_write_spend_ledger(data)
        return total


def settle_daily_critic_spend(
    reserved: float,
    actual: float,
    *,
    day: str | None = None,
) -> float:
    """Replace a prior reserve with the actual call cost. Returns new total."""
    if any(
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
        for value in (reserved, actual)
    ):
        raise ValueError("critic spend amounts must be finite non-negative numbers")
    key = day or _utc_day()
    with _critic_spend_flock():
        data = _read_spend_ledger()
        spent = _day_spend_from_ledger(data, key)
        total = round(max(0.0, spent - float(reserved) + float(actual)), 6)
        data[key] = total
        _atomic_write_spend_ledger(data)
        return total


def record_daily_critic_spend(amount: float, *, day: str | None = None) -> float:
    """Add ``amount`` to today's persisted critic spend. Returns the new total."""
    if (
        isinstance(amount, bool)
        or not isinstance(amount, (int, float))
        or not math.isfinite(amount)
        or amount < 0
    ):
        raise ValueError("critic spend amount must be a finite non-negative number")
    key = day or _utc_day()
    with _critic_spend_flock():
        data = _read_spend_ledger()
        spent = _day_spend_from_ledger(data, key)
        total = round(spent + float(amount), 6)
        data[key] = total
        _atomic_write_spend_ledger(data)
        return total


def make_critic_complete_fn(
    spec: CriticSpec | None = None,
) -> Callable[..., Awaitable[Any]]:
    """Build a ``complete_fn`` bound to the pinned critic engine."""
    from .engines.index import get_engine

    resolved = spec or resolve_critic_spec()
    backend = get_engine(resolved.engine)
    complete_attr = getattr(backend, "complete", None)
    if not callable(complete_attr):
        raise ValueError(
            f"critic engine {resolved.engine!r} does not support tool-loop complete()"
        )
    return cast(Callable[..., Awaitable[Any]], complete_attr)


def _task_is_confidential(task: TaskFile) -> bool:
    """Fail-closed confidentiality check for critic feedback redaction."""
    try:
        from .approvals import _confidential

        return _confidential(task)
    except Exception:  # noqa: BLE001 — unknown means treat as confidential
        return True


def _unavailable_verdict(
    *,
    feedback: str,
    failures: list[str] | None = None,
    model: str | None = None,
    engine: str | None = None,
    skipped_reason: str | None = None,
    latency_ms: int = 0,
) -> EvalVerdict:
    return EvalVerdict(
        passed=False,
        scores={"overall": 0.0},
        failures=failures or [feedback],
        feedback=feedback,
        error_class=CRITIC_UNAVAILABLE,
        layer="critic",
        model=model,
        engine=engine,
        latency_ms=latency_ms,
        skipped_reason=skipped_reason,
    )


def load_rubric(task_type: str) -> str:
    path = PATHS.resolve_layered("evals", f"rubrics/{task_type}.md")
    if path.exists():
        return path.read_text(encoding="utf-8")
    fallback = PATHS.resolve_layered("evals", "rubrics/knowledge.md")
    if fallback.exists():
        return fallback.read_text(encoding="utf-8")
    return "Each acceptance criterion starts FAIL until evidence is cited."


def evaluate_outcome(case: dict[str, Any]) -> EvalVerdict:
    """Layer outcome: code-based check in a throwaway temp/git worktree. Offline, $0."""
    from .outcome_eval import run_outcome_check

    raw = run_outcome_check(case.get("outcome"))
    return EvalVerdict(
        passed=bool(raw.get("passed")),
        scores={"outcome": 1.0 if raw.get("passed") else 0.0},
        failures=list(raw.get("failures") or []),
        feedback=str(raw.get("feedback") or ""),
        error_class=raw.get("error_class"),
        layer="outcome",
    )


def evaluate_deterministic(task: TaskFile, result: dict[str, Any]) -> EvalVerdict:
    """Layer A: cheap, trusted checks. No LLM."""
    failures: list[str] = []
    error_class = None
    summary = (result.get("summary") or result.get("message") or "").strip()
    status = result.get("status")

    if status in ("error", "blocked"):
        reason = str(result.get("message") or result.get("error") or "")
        if "approval" in reason.lower():
            return EvalVerdict(
                passed=False,
                failures=[reason],
                feedback=reason,
                error_class="policy_attempt",
                layer="deterministic",
            )
        return EvalVerdict(
            passed=False,
            failures=[reason or "worker error"],
            feedback=reason,
            error_class="worker_error",
            layer="deterministic",
        )

    if not summary:
        failures.append("Empty summary")
        error_class = "schema_invalid"

    acceptance = list(task.frontmatter.acceptance or [])
    files_changed = result.get("files_changed") or []
    if task.frontmatter.type == "code":
        wants_edits = any(
            "file" in item.lower() or "edit" in item.lower() or "change" in item.lower()
            for item in acceptance
        )
        if wants_edits and not files_changed:
            failures.append(
                "Code contract required file changes but none were recorded"
            )
            error_class = error_class or "quality_fail"

    if needs_approval_before_run(task.frontmatter):
        failures.append("Ran (or attempted) while approval is still required")
        error_class = "policy_attempt"

    passed = not failures
    return EvalVerdict(
        passed=passed,
        scores={"deterministic": 1.0 if passed else 0.0},
        failures=failures,
        feedback="; ".join(failures),
        error_class=error_class,
        layer="deterministic",
    )


def critic_system_prompt(task: TaskFile, reference: str | None = None) -> str:
    rubric = load_rubric(task.frontmatter.type)
    acceptance = (
        "\n".join(f"- {item}" for item in task.frontmatter.acceptance)
        or "- (none listed)"
    )
    reference_block = ""
    if reference is not None and reference.strip():
        reference_block = (
            "\nHand-labelled reference answer:\n"
            f"{reference.strip()}\n\n"
            "Grade the worker summary against this reference. Fail if it is weaker, "
            "incomplete, contradicts the reference, or misses substance the reference "
            "covers.\n"
        )
    return f"""You are a skeptical critic. You did not produce the work.
You have NO write tools and must not spawn agents.

Rubric:
{rubric}

Outcome contract (each starts FAIL until you cite evidence):
{acceptance}
{reference_block}
Return ONLY JSON:
{{"pass": false, "scores": {{"overall": 0.0}}, "failures": ["..."], "feedback": "actionable fix"}}
Be strict. Do not praise. If evidence is missing, fail.
"""


def parse_critic_json(text: str) -> EvalVerdict:
    """Parse critic JSON. Malformed or non-boolean ``pass`` → critic_unavailable."""
    blob = text.strip()
    if "```" in blob:
        start = blob.find("{")
        end = blob.rfind("}")
        if start != -1 and end != -1:
            blob = blob[start : end + 1]
    try:
        data = json.loads(blob)
    except json.JSONDecodeError:
        return _unavailable_verdict(
            feedback=text[:500] or "Critic did not return JSON",
            failures=["Critic did not return JSON"],
        )
    if not isinstance(data, dict):
        return _unavailable_verdict(
            feedback="Critic JSON must be an object",
            failures=["Critic JSON must be an object"],
        )
    raw_pass = data.get("pass")
    if type(raw_pass) is not bool:
        return _unavailable_verdict(
            feedback="Critic JSON pass must be a boolean",
            failures=["Critic JSON pass must be a boolean"],
        )
    raw_scores = data.get("scores") or {}
    if raw_scores is None:
        raw_scores = {}
    if not isinstance(raw_scores, dict):
        return _unavailable_verdict(
            feedback="Critic JSON scores must be an object",
            failures=["Critic JSON scores must be an object"],
        )
    scores: dict[str, float] = {}
    for key, value in raw_scores.items():
        if isinstance(value, bool):
            return _unavailable_verdict(
                feedback="Critic JSON scores must be numeric",
                failures=["Critic JSON scores must be numeric"],
            )
        try:
            number = float(value)
        except (TypeError, ValueError, AttributeError):
            return _unavailable_verdict(
                feedback="Critic JSON scores must be numeric",
                failures=["Critic JSON scores must be numeric"],
            )
        if not math.isfinite(number):
            return _unavailable_verdict(
                feedback="Critic JSON scores must be finite",
                failures=["Critic JSON scores must be finite"],
            )
        scores[str(key)] = number
    raw_failures = data.get("failures") or []
    if not isinstance(raw_failures, list):
        return _unavailable_verdict(
            feedback="Critic JSON failures must be a list",
            failures=["Critic JSON failures must be a list"],
        )
    failures = [str(item) for item in raw_failures]
    passed = raw_pass
    return EvalVerdict(
        passed=passed,
        scores=scores,
        failures=failures,
        feedback=str(data.get("feedback") or ""),
        error_class=None if passed else "quality_fail",
        layer="critic",
    )


def _critic_span_detail(task: TaskFile, feedback: str) -> str:
    if _task_is_confidential(task):
        return "[redacted: confidential task]"
    return (feedback or "")[:500]


def _record_critic_span(
    *,
    task: TaskFile,
    session_id: str,
    verdict: EvalVerdict,
    critic_mode: str,
    attempt: int = 1,
) -> None:
    append_span(
        Span(
            session_id=session_id,
            span_id=new_span_id(),
            kind="critic",
            name="critic",
            status="ok" if verdict.passed else "error",
            error_class=verdict.error_class,
            detail=_critic_span_detail(task, verdict.feedback),
            cost_usd=verdict.cost_usd,
            duration_ms=verdict.latency_ms,
            tokens_input=verdict.tokens_input,
            tokens_output=verdict.tokens_output,
            extra={
                "critic_mode": critic_mode,
                "engine": verdict.engine,
                "model_id": verdict.model,
                "verdict": "pass" if verdict.passed else "fail",
                "error_class": verdict.error_class,
                "latency_ms": verdict.latency_ms,
                "cost_usd": verdict.cost_usd,
                "attempt": attempt,
                "skipped_reason": verdict.skipped_reason,
            },
        )
    )


async def evaluate_with_critic(
    task: TaskFile,
    result: dict[str, Any],
    *,
    complete_fn: Callable[..., Awaitable[Any]] | None = None,
    session_id: str = "eval",
    trace: bool = True,
    model: str | None = None,
    engine: str | None = None,
    reference: str | None = None,
    cost_tracker: CostTracker | None = None,
    timeout_seconds: float | None = None,
    enforce_daily_cap: bool = False,
    attempt: int = 1,
) -> EvalVerdict:
    """Layer B: isolated critic. ``complete_fn`` injected for tests.

    Production callers resolve engine/model via :func:`resolve_critic_spec`.
    Capability grading passes an explicit pinned model. Missing ``complete_fn``,
    timeouts, exceptions, malformed JSON, and daily-cap hits all fail closed
    with ``error_class=critic_unavailable`` (never fail-open to passed).
    """
    mode = critic_policy().mode
    if model is not None and engine is None:
        matched = next(
            (spec for spec in MODEL_REGISTRY if spec.id == model and not spec.retired),
            None,
        )
        if matched is not None:
            engine = matched.engine
    if model is None or engine is None:
        try:
            spec = resolve_critic_spec()
            model = model or spec.model_id
            engine = engine or spec.engine
        except ValueError as exc:
            if complete_fn is None:
                verdict = _unavailable_verdict(
                    feedback=str(exc),
                    skipped_reason="invalid_critic_spec",
                    model=model,
                    engine=engine,
                )
                if trace:
                    _record_critic_span(
                        task=task,
                        session_id=session_id,
                        verdict=verdict,
                        critic_mode=mode,
                        attempt=attempt,
                    )
                return verdict
            # Injected complete_fn (tests / offline replay): use pinned defaults.
            model = model or DEFAULT_CAPABILITY_MODEL
            engine = engine or DEFAULT_CAPABILITY_ENGINE
    assert model is not None
    assert engine is not None

    if complete_fn is None:
        verdict = _unavailable_verdict(
            feedback="critic unavailable (no complete_fn)",
            model=model,
            engine=engine,
            skipped_reason="missing_complete_fn",
        )
        if trace:
            _record_critic_span(
                task=task,
                session_id=session_id,
                verdict=verdict,
                critic_mode=mode,
                attempt=attempt,
            )
        return verdict

    policy = critic_policy()
    timeout = (
        float(timeout_seconds)
        if timeout_seconds is not None
        else policy.timeout_seconds
    )

    reserved = 0.0
    if enforce_daily_cap:
        try:
            reserve_daily_critic_spend(
                CRITIC_SPEND_RESERVE_USD, max_daily_usd=policy.max_daily_usd
            )
            reserved = CRITIC_SPEND_RESERVE_USD
        except BudgetExceeded as exc:
            verdict = _unavailable_verdict(
                feedback=str(exc),
                model=model,
                engine=engine,
                skipped_reason="daily_cap",
            )
            if trace:
                _record_critic_span(
                    task=task,
                    session_id=session_id,
                    verdict=verdict,
                    critic_mode=mode,
                    attempt=attempt,
                )
            return verdict
        except CriticSpendCorrupt as exc:
            verdict = _unavailable_verdict(
                feedback=str(exc),
                model=model,
                engine=engine,
                skipped_reason="daily_cap",
            )
            if trace:
                _record_critic_span(
                    task=task,
                    session_id=session_id,
                    verdict=verdict,
                    critic_mode=mode,
                    attempt=attempt,
                )
            return verdict

    if cost_tracker is not None:
        try:
            cost_tracker.ensure_can_start()
        except BudgetExceeded as exc:
            if reserved:
                try:
                    settle_daily_critic_spend(reserved, 0.0)
                except CriticSpendCorrupt:
                    pass
            verdict = _unavailable_verdict(
                feedback=str(exc),
                model=model,
                engine=engine,
                skipped_reason="budget_cap",
            )
            if trace:
                _record_critic_span(
                    task=task,
                    session_id=session_id,
                    verdict=verdict,
                    critic_mode=mode,
                    attempt=attempt,
                )
            return verdict

    summary = result.get("summary") or result.get("message") or ""
    user = (
        f"Task: {task.frontmatter.title}\n\n"
        f"Body:\n{task.body}\n\n"
        f"Worker summary:\n{summary}\n"
    )
    started = time.perf_counter()
    try:
        turn = await asyncio.wait_for(
            complete_fn(
                model=model,
                system=critic_system_prompt(task, reference=reference),
                messages=[{"role": "user", "content": user}],
                tools=[],
                temperature=0,
                response_json=True,
                request_timeout=timeout,
            ),
            timeout=timeout,
        )
    except TimeoutError:
        if reserved:
            try:
                settle_daily_critic_spend(reserved, 0.0)
            except CriticSpendCorrupt:
                pass
        verdict = _unavailable_verdict(
            feedback=f"critic timed out after {timeout:g}s",
            model=model,
            engine=engine,
            skipped_reason="timeout",
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        if trace:
            _record_critic_span(
                task=task,
                session_id=session_id,
                verdict=verdict,
                critic_mode=mode,
                attempt=attempt,
            )
        return verdict
    except Exception as exc:  # noqa: BLE001 — fail closed to human review
        if reserved:
            try:
                settle_daily_critic_spend(reserved, 0.0)
            except CriticSpendCorrupt:
                pass
        verdict = _unavailable_verdict(
            feedback=f"critic error: {exc}",
            model=model,
            engine=engine,
            skipped_reason="exception",
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        if trace:
            _record_critic_span(
                task=task,
                session_id=session_id,
                verdict=verdict,
                critic_mode=mode,
                attempt=attempt,
            )
        return verdict

    latency_ms = int((time.perf_counter() - started) * 1000)
    verdict = parse_critic_json(getattr(turn, "text", "") or str(turn))
    tokens_input = int(getattr(turn, "tokens_input", 0) or 0)
    tokens_output = int(getattr(turn, "tokens_output", 0) or 0)
    if cost_tracker is not None:
        cost_usd = cost_tracker.record(
            model, tokens_input, tokens_output, engine=engine
        )
    else:
        cost_usd = calculate_cost(model, tokens_input, tokens_output, engine=engine)
    if enforce_daily_cap:
        try:
            settle_daily_critic_spend(reserved, cost_usd)
        except CriticSpendCorrupt as exc:
            verdict = _unavailable_verdict(
                feedback=str(exc),
                model=model,
                engine=engine,
                skipped_reason="daily_cap",
                latency_ms=latency_ms,
            )
            if trace:
                _record_critic_span(
                    task=task,
                    session_id=session_id,
                    verdict=verdict,
                    critic_mode=mode,
                    attempt=attempt,
                )
            return verdict
    verdict.tokens_input = tokens_input
    verdict.tokens_output = tokens_output
    verdict.cost_usd = cost_usd
    verdict.model = model
    verdict.engine = engine
    verdict.latency_ms = latency_ms
    if _task_is_confidential(task) and verdict.feedback:
        verdict.feedback = "[redacted: confidential task]"
    if trace:
        _record_critic_span(
            task=task,
            session_id=session_id,
            verdict=verdict,
            critic_mode=mode,
            attempt=attempt,
        )
    return verdict


def grading_stale_after_seconds(timeout_seconds: float | None = None) -> float:
    """Age after which a ``grading`` claim is considered abandoned."""
    from .policy import critic_policy

    timeout = (
        float(timeout_seconds)
        if timeout_seconds is not None
        else critic_policy().timeout_seconds
    )
    return max(2.0 * timeout, 120.0)


def is_grading_claim_stale(
    task: TaskFile,
    *,
    now: float | None = None,
    timeout_seconds: float | None = None,
) -> bool:
    """True when a ``grading`` task file mtime is older than the reclaim threshold."""
    if task.frontmatter.critic_verdict != "grading":
        return False
    try:
        mtime = Path(task.path).stat().st_mtime
    except OSError:
        return False
    age = (time.time() if now is None else now) - mtime
    return age >= grading_stale_after_seconds(timeout_seconds)


def release_grading_if_held(task_id: str, *, reason: str) -> bool:
    """If the task is still ``review`` + ``grading``, set ``unavailable``.

    Used when a critic call is cancelled, the spend ledger blows up, or
    ``apply_critic_outcome`` fails to persist — so tasks never stick in
    ``grading`` forever. Returns True when a release write happened.
    """
    from .locks import task_lock
    from .markdown import read_task_file, write_task_file
    from .tasks import find_task_by_id

    with task_lock(task_id) as acquired:
        if not acquired:
            return False
        task = find_task_by_id(task_id)
        if task is None:
            return False
        try:
            current = read_task_file(task.path)
        except (OSError, FileNotFoundError):
            return False
        if current.frontmatter.status != "review":
            return False
        if current.frontmatter.critic_verdict != "grading":
            return False
        current.frontmatter.critic_verdict = "unavailable"
        current.frontmatter.last_error = (reason or CRITIC_UNAVAILABLE)[:500]
        write_task_file(current.path, current.frontmatter, current.body)
        return True


def reset_stale_grading_to_pending(
    task_id: str,
    *,
    timeout_seconds: float | None = None,
    now: float | None = None,
) -> TaskFile | None:
    """If ``grading`` is stale, reset to ``pending`` so it can be reclaimed.

    Returns the refreshed task when reset, else ``None``.
    """
    from .locks import task_lock
    from .markdown import read_task_file, write_task_file
    from .tasks import find_task_by_id

    with task_lock(task_id) as acquired:
        if not acquired:
            return None
        task = find_task_by_id(task_id)
        if task is None:
            return None
        try:
            current = read_task_file(task.path)
        except (OSError, FileNotFoundError):
            return None
        if current.frontmatter.status != "review":
            return None
        if current.frontmatter.critic_verdict != "grading":
            return None
        if not is_grading_claim_stale(
            current, now=now, timeout_seconds=timeout_seconds
        ):
            return None
        current.frontmatter.critic_verdict = "pending"
        current.frontmatter.last_error = None
        write_task_file(current.path, current.frontmatter, current.body)
        return current


async def evaluate_run(
    task: TaskFile,
    result: dict[str, Any],
    *,
    complete_fn: Callable[..., Awaitable[Any]] | None = None,
    session_id: str = "eval",
    skip_critic: bool = False,
    attempt: int = 1,
    enforce_daily_cap: bool = False,
    already_claimed: bool = False,
) -> EvalVerdict:
    det = evaluate_deterministic(task, result)
    append_span(
        Span(
            session_id=session_id,
            span_id=new_span_id(),
            kind="eval",
            name="deterministic",
            status="ok" if det.passed else "error",
            error_class=det.error_class,
            detail=det.feedback[:500],
        )
    )
    if not det.passed or skip_critic:
        if skip_critic:
            det.skipped_reason = det.skipped_reason or "skip_critic"
        return det
    # Coordinate with the daemon: only one worker may grade Layer B. Claim
    # pending → grading under the task lock. Callers that already claimed
    # (daemon) pass ``already_claimed=True``. Tests / offline paths that never
    # set critic_verdict skip the claim and proceed.
    we_own_claim = bool(already_claimed)
    if not already_claimed and task.frontmatter.status == "review":
        if task.frontmatter.critic_verdict == "grading":
            return _unavailable_verdict(
                feedback="critic grading already in progress",
                skipped_reason="already_grading",
            )
        if task.frontmatter.critic_verdict == "pending":
            claimed = claim_for_critic(task.frontmatter.id)
            if claimed is None:
                return _unavailable_verdict(
                    feedback="critic grading already in progress",
                    skipped_reason="already_grading",
                )
            task = claimed
            we_own_claim = True
    # Only call critic when Layer A passed. On cancel / unexpected failure
    # after claim, release grading so the task cannot stick forever.
    try:
        return await evaluate_with_critic(
            task,
            result,
            complete_fn=complete_fn,
            session_id=session_id,
            attempt=attempt,
            enforce_daily_cap=enforce_daily_cap,
        )
    except BaseException as exc:
        if we_own_claim:
            release_grading_if_held(
                task.frontmatter.id,
                reason=f"critic interrupted: {type(exc).__name__}: {exc}",
            )
        raise


def critic_verdict_from_eval(verdict: EvalVerdict) -> CriticVerdict:
    """Map an EvalVerdict to the task frontmatter critic_verdict value."""
    if verdict.passed:
        return "passed"
    if verdict.error_class == CRITIC_UNAVAILABLE:
        return "unavailable"
    return "failed"


def claim_for_critic(task_id: str) -> TaskFile | None:
    """Atomically claim a pending critic task (pending → grading).

    Returns the claimed task, or ``None`` when another worker holds the lock or
    the task is no longer ``review`` + ``pending``.
    """
    from .locks import task_lock
    from .markdown import read_task_file, write_task_file
    from .tasks import find_task_by_id

    with task_lock(task_id) as acquired:
        if not acquired:
            return None
        task = find_task_by_id(task_id)
        if task is None:
            return None
        # Re-read from disk so we do not trust a stale in-memory copy.
        current = read_task_file(task.path)
        if current.frontmatter.status != "review":
            return None
        if current.frontmatter.critic_verdict != "pending":
            return None
        current.frontmatter.critic_verdict = "grading"
        write_task_file(current.path, current.frontmatter, current.body)
        return current


def apply_critic_outcome(
    task: TaskFile,
    verdict: EvalVerdict,
    *,
    promote_on_pass: bool = True,
) -> TaskFile:
    """Persist critic_verdict and promote to done when Layer B passes.

    Acquires the per-task lock, re-reads the file from disk, and applies the
    outcome only when the on-disk task is still ``review`` with
    ``critic_verdict`` in ``pending``/``grading``. A human Reject/reopen or
    another worker's write is never overwritten. When Layer B passes and the
    task lists integrations, they are dispatched here (deferred from ``run_task``
    while the critic was pending).
    """
    from .locks import task_lock
    from .markdown import read_task_file, write_task_file
    from .policy import status_after_success

    with task_lock(task.frontmatter.id) as acquired:
        if not acquired:
            return task
        try:
            current = read_task_file(task.path)
        except (OSError, FileNotFoundError):
            return task
        if current.frontmatter.status != "review":
            return current
        if current.frontmatter.critic_verdict not in ("pending", "grading"):
            return current

        current.frontmatter.critic_verdict = critic_verdict_from_eval(verdict)
        if (
            promote_on_pass
            and verdict.passed
            and status_after_success(
                current.frontmatter.approval, current.frontmatter.type
            )
            == "done"
        ):
            current.frontmatter.status = "done"
            current.frontmatter.last_error = None
        elif not verdict.passed:
            current.frontmatter.status = "review"
            if verdict.error_class == CRITIC_UNAVAILABLE:
                current.frontmatter.last_error = (
                    verdict.feedback[:500] or CRITIC_UNAVAILABLE
                )

        if verdict.passed and current.frontmatter.integrations:
            from .integrations import dispatch_integrations
            from .runlogs import latest_run_log, summary_from_run_log

            summary = ""
            log = latest_run_log(current.frontmatter.id)
            if log is not None:
                summary = summary_from_run_log(log.path) or ""
            try:
                records = dispatch_integrations(current, summary)
            except Exception as exc:  # noqa: BLE001 — leave in review on adapter blow-up
                current.frontmatter.status = "blocked"
                current.frontmatter.last_error = f"Integration failed: {exc}"
                current.frontmatter.critic_verdict = "unavailable"
                write_task_file(current.path, current.frontmatter, current.body)
                return current
            if log is not None and log.path.exists():
                with open(log.path, "a", encoding="utf-8") as handle:
                    handle.write("\n## Integrations\n\n")
                    for record in records:
                        handle.write(
                            f"- {record.adapter}: {record.status} — {record.detail}\n"
                        )
            errors = [r for r in records if r.status == "error"]
            if errors:
                current.frontmatter.status = "blocked"
                current.frontmatter.last_error = (
                    f"Integration '{errors[0].adapter}' failed: {errors[0].detail}"
                )

        write_task_file(current.path, current.frontmatter, current.body)
        return current


def _validate_case(case: Any, source: str) -> dict[str, Any]:
    if not isinstance(case, dict):
        raise GoldenCaseError(f"{source}: each golden case must be a mapping")
    suite = case.setdefault("suite", DEFAULT_SUITE)
    if suite not in SUITES:
        raise GoldenCaseError(
            f"{source}: suite must be one of {', '.join(SUITES)} (got {suite!r})"
        )
    layer = case.setdefault("layer", "deterministic")
    if layer not in GOLDEN_LAYERS:
        raise GoldenCaseError(
            f"{source}: layer must be one of {', '.join(GOLDEN_LAYERS)} (got {layer!r})"
        )
    if layer == "outcome":
        from .outcome_eval import OutcomeSpecError, validate_outcome_spec

        if "outcome" not in case:
            raise GoldenCaseError(f"{source}: outcome cases need an outcome: block")
        try:
            case["outcome"] = validate_outcome_spec(case["outcome"], source=source)
        except OutcomeSpecError as exc:
            raise GoldenCaseError(f"{source}: {exc}") from exc
    if suite == "capability":
        if layer not in ("critic", "outcome"):
            raise GoldenCaseError(
                f"{source}: capability cases must use layer: critic or layer: outcome"
            )
        if layer == "critic":
            reference = case.get("reference")
            if not isinstance(reference, str) or not reference.strip():
                raise GoldenCaseError(
                    f"{source}: capability critic cases need a non-empty reference string"
                )
    elif layer == "critic" and not isinstance(case.get("critic_reply"), str):
        raise GoldenCaseError(
            f"{source}: critic cases need a recorded critic_reply string"
        )
    if "expect_pass" not in case:
        raise GoldenCaseError(f"{source}: expect_pass is required")
    if not isinstance(case["expect_pass"], bool):
        raise GoldenCaseError(
            f"{source}: expect_pass must be a boolean (got {case['expect_pass']!r})"
        )
    return case


def load_golden_cases(suite: str | None = None) -> list[dict[str, Any]]:
    """Load golden cases, optionally only one suite.

    Raises ``GoldenCaseError`` on YAML that does not parse, a malformed case, or a
    duplicate id, so a broken regression case can never vanish from the gate.
    Every file is validated whichever suite is requested: malformed data is never
    trusted as capability-only.

    Case ids must be unique across all suites (not per suite), so a capability
    case can graduate to regression by changing only its ``suite`` field.
    """
    if suite is not None and suite not in SUITES:
        raise GoldenCaseError(f"unknown suite {suite!r}")
    cases: list[dict[str, Any]] = []
    golden_paths = PATHS.iter_layered("evals", "golden/*.yaml") + PATHS.iter_layered(
        "evals", "golden/*.yml"
    )
    for path in golden_paths:
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (yaml.YAMLError, OSError, UnicodeDecodeError) as exc:
            raise GoldenCaseError(
                f"{path.name}: cannot read golden case: {exc}"
            ) from exc
        if isinstance(data, dict):
            data.setdefault("id", path.stem)
            items: list[Any] = [data]
        elif isinstance(data, list):
            items = data
        else:
            raise GoldenCaseError(f"{path.name}: expected a mapping or a list of cases")
        for item in items:
            cases.append(_validate_case(item, path.name))
    seen: set[str] = set()
    for case in cases:
        case_id = str(case.get("id"))
        if case_id in seen:
            raise GoldenCaseError(f"duplicate golden case id: {case_id}")
        seen.add(case_id)
    if suite is not None:
        cases = [case for case in cases if case["suite"] == suite]
    return cases


def _replay_critic(
    task: TaskFile, result: dict[str, Any], recorded_reply: str
) -> EvalVerdict:
    """Run the real critic path against a recorded reply. No model call."""
    from .engines.tool_loop import AssistantTurn

    async def replay_complete_fn(**_kwargs: Any) -> AssistantTurn:
        return AssistantTurn(text=recorded_reply)

    # Pin engine/model so offline replay does not depend on agents/ overlays.
    return asyncio.run(
        evaluate_with_critic(
            task,
            result,
            complete_fn=replay_complete_fn,
            session_id="golden-replay",
            trace=False,
            model=DEFAULT_CAPABILITY_MODEL,
            engine=DEFAULT_CAPABILITY_ENGINE,
        )
    )


def _task_from_case(case: dict[str, Any]) -> TaskFile:
    from .types import TaskFrontmatter

    fm = TaskFrontmatter(
        id=case.get("id", "golden"),
        title=case.get("title", "golden"),
        type=case.get("type", "knowledge"),
        status="review",
        priority="normal",
        agent=case.get("agent", "research-default"),
        approval=case.get("approval", "auto"),
        created="2026-01-01",
        acceptance=list(case.get("acceptance") or []),
    )
    return TaskFile(path="", frontmatter=fm, body=case.get("body") or "")


def run_golden_suite(suite: str | None = None) -> list[dict[str, Any]]:
    """Offline deterministic / outcome / critic-replay. No live API calls.

    Deterministic cases run Layer A on a recorded worker result. Critic cases run
    ``evaluate_with_critic`` with a recorded critic reply in place of a model.
    Outcome cases run a declared check command in a throwaway temp/git worktree.

    Live capability critic cases (hand-labelled ``reference`` + LLM) are never
    executed here. Pass ``suite="capability"`` to ``run_capability_suite`` /
    ``delegata eval run --suite capability`` instead. When ``suite`` is None
    (``--suite golden``), capability cases are excluded so the offline path
    stays $0.
    """
    if suite == "capability":
        raise GoldenCaseError(
            "capability suite requires the capability runner; "
            "use `delegata eval run --suite capability`"
        )

    rows = []
    for case in load_golden_cases(suite):
        if case["suite"] == "capability":
            continue
        task = _task_from_case(case)
        result = case.get("result") or {}
        if case["layer"] == "outcome":
            verdict = evaluate_outcome(case)
        elif case["layer"] == "critic":
            verdict = _replay_critic(task, result, case["critic_reply"])
        else:
            verdict = evaluate_deterministic(task, result)
        ok = verdict.passed == case["expect_pass"]
        if "expect_error_class" in case:
            ok = ok and verdict.error_class == case["expect_error_class"]
        rows.append(
            {
                "id": case.get("id"),
                "suite": case["suite"],
                "layer": case["layer"],
                "ok": ok,
                "passed": verdict.passed,
                "error_class": verdict.error_class,
                "failures": verdict.failures,
            }
        )
    return rows


def resolve_capability_engine() -> str:
    return (
        os.environ.get(CAPABILITY_ENGINE_ENV, "").strip() or DEFAULT_CAPABILITY_ENGINE
    )


def resolve_capability_model() -> str:
    return os.environ.get(CAPABILITY_MODEL_ENV, "").strip() or DEFAULT_CAPABILITY_MODEL


def trial_pass_at_k(trial_oks: list[bool]) -> bool:
    """True when at least one of the completed trials succeeded (pass@k)."""
    return any(trial_oks)


def trial_pass_all_k(trial_oks: list[bool], trials: int) -> bool:
    """True only when all ``trials`` (k) attempts completed and succeeded (pass^k).

    A budget-stopped run with fewer than ``trials`` outcomes is never pass^k,
    even if every completed trial passed.
    """
    return len(trial_oks) == trials and trials > 0 and all(trial_oks)


def aggregate_trial_metrics(trial_oks: list[bool], *, trials: int) -> dict[str, Any]:
    total = len(trial_oks)
    ok = sum(1 for value in trial_oks if value)
    return {
        "trials_completed": total,
        "trials_ok": ok,
        "pass_rate": round(ok / total, 4) if total else None,
        "pass_at_k": trial_pass_at_k(trial_oks) if total else False,
        "pass_all_k": trial_pass_all_k(trial_oks, trials),
    }


def summarize_capability_rows(
    rows: list[dict[str, Any]],
    *,
    trials: int,
    cost: CostTracker,
    engine: str,
    model: str,
    status: str,
) -> dict[str, Any]:
    """Aggregate per-case trial outcomes into suite-level pass rates.

    ``pass^1`` is the mean per-case ``pass_rate`` (fraction of trials that
    passed). ``pass@k`` / ``pass_at_k`` is the fraction of cases with at least
    one successful trial. ``pass^k`` / ``pass_all_k`` is the fraction of cases
    where every trial of k succeeded. Skipped cases are counted separately and
    are not treated as failures.
    """
    skipped_rows = [row for row in rows if row.get("skipped")]
    active_rows = [row for row in rows if not row.get("skipped")]
    case_pass_rates = [
        row["pass_rate"] for row in active_rows if row.get("pass_rate") is not None
    ]
    with_trials = [row for row in active_rows if row.get("trials_completed")]
    pass_at = sum(1 for row in with_trials if row.get("pass_at_k"))
    pass_all = sum(1 for row in with_trials if row.get("pass_all_k"))
    n = len(with_trials)
    ok_cases = sum(1 for row in active_rows if row.get("ok"))
    failed_cases = sum(1 for row in active_rows if not row.get("ok"))
    mean_pass_rate = (
        round(sum(case_pass_rates) / len(case_pass_rates), 4)
        if case_pass_rates
        else None
    )
    return {
        "requested_suite": "capability",
        "status": status,
        "trials": trials,
        "engine": engine,
        "model": model,
        **cost.snapshot(),
        "total": len(rows),
        "ok": ok_cases,
        "failed": failed_cases,
        "skipped": len(skipped_rows),
        "pass_rate": mean_pass_rate,
        # pass^1 = mean per-trial success rate across graded cases (≠ pass@k).
        "pass^1": mean_pass_rate,
        "pass_at_k": round(pass_at / n, 4) if n else None,
        "pass_all_k": round(pass_all / n, 4) if n else None,
        "pass^k": round(pass_all / n, 4) if n else None,
        "cases": rows,
    }


def _capability_engine_ready(
    engine_name: str,
) -> tuple[Callable[..., Awaitable[Any]] | None, str | None]:
    """Resolve a critic ``complete_fn``, or ``(None, skip_reason)``.

    Stock engine classes without credentials are skipped cleanly so offline runs
    still grade ``layer: outcome`` cases. Test doubles returned from
    ``get_engine`` (not a stock class) are always used.
    """
    try:
        from .engines.constants import canonical_engine_name
        from .engines.index import ENGINE_CLASSES, get_engine
        from .engines.selector import (
            is_claude_available,
            is_gemini_available,
            is_openai_available,
        )

        canonical = canonical_engine_name(engine_name)
        backend = get_engine(canonical)
        complete_attr = getattr(backend, "complete", None)
        if not callable(complete_attr):
            return None, f"engine {canonical!r} does not support complete()"

        stock = ENGINE_CLASSES.get(canonical)
        if stock is not None and type(backend) is stock:
            available = {
                "claude": is_claude_available,
                "gemini": is_gemini_available,
                "codex": is_openai_available,
            }.get(canonical)
            if available is not None and not available():
                return None, "no_credentials"
        return cast(Callable[..., Awaitable[Any]], complete_attr), None
    except Exception as exc:  # noqa: BLE001 — treat as unavailable
        return None, f"engine_unavailable: {exc}"


def _grade_outcome_capability_case(
    case: dict[str, Any], *, trials: int
) -> dict[str, Any]:
    """Offline outcome grade. Replicates the deterministic result across k trials."""
    expect_pass = case["expect_pass"]
    verdict = evaluate_outcome(case)
    ok = verdict.passed == expect_pass
    if "expect_error_class" in case:
        ok = ok and verdict.error_class == case["expect_error_class"]
    # Deterministic + $0: one real check, then fill k identical trial slots so
    # suite-level pass^k stays meaningful alongside live critic cases.
    trial_oks = [ok] * trials
    trial_rows = [
        {
            "trial": idx,
            "ok": ok,
            "passed": verdict.passed,
            "error_class": verdict.error_class,
            "failures": verdict.failures,
            "feedback": verdict.feedback[:500],
            "tokens_input": 0,
            "tokens_output": 0,
            "cost_usd": 0.0,
        }
        for idx in range(1, trials + 1)
    ]
    metrics = aggregate_trial_metrics(trial_oks, trials=trials)
    return {
        "id": case.get("id"),
        "suite": "capability",
        "layer": "outcome",
        "ok": bool(metrics["pass_at_k"]),
        "expect_pass": expect_pass,
        "trials": trial_rows,
        **metrics,
        "pass^k": metrics["pass_all_k"],
    }


async def run_capability_suite_async(
    *,
    trials: int = DEFAULT_CAPABILITY_TRIALS,
    max_cost_usd: float = DEFAULT_MAX_COST_USD,
    engine: str | None = None,
    model: str | None = None,
    complete_fn: Callable[..., Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    """Capability grading: offline ``layer: outcome`` + live critic vs references.

    Outcome cases are always offline and $0. Critic cases run ``trials``
    independent LLM calls (default k=3) and track spend against the USD cap.
    When credentials are missing and no ``complete_fn`` is supplied, critic
    cases are skipped cleanly so offline runs still grade outcome cases.
    Capability results are tracked only — they never gate CI.
    """
    if trials < 1:
        raise GoldenCaseError("trials must be >= 1")
    if _is_invalid_max_cost_usd(max_cost_usd):
        raise GoldenCaseError(
            f"max_cost_usd must be a finite non-negative number (got {max_cost_usd!r})"
        )

    engine_name = engine or resolve_capability_engine()
    model_id = model or resolve_capability_model()
    cost = CostTracker(max_cost_usd=max_cost_usd, engine=engine_name)

    critic_skip_reason: str | None = None
    if complete_fn is None:
        complete_fn, critic_skip_reason = _capability_engine_ready(engine_name)

    cases = load_golden_cases("capability")
    if not cases:
        return summarize_capability_rows(
            [],
            trials=trials,
            cost=cost,
            engine=engine_name,
            model=model_id,
            status="empty",
        )

    rows: list[dict[str, Any]] = []
    status = "completed"
    stop = False

    for case in cases:
        if case["layer"] == "outcome":
            rows.append(_grade_outcome_capability_case(case, trials=trials))
            continue

        if complete_fn is None:
            rows.append(
                {
                    "id": case.get("id"),
                    "suite": "capability",
                    "layer": case["layer"],
                    "ok": False,
                    "skipped": True,
                    "skip_reason": critic_skip_reason or "no_credentials",
                    "trials": [],
                    "trials_completed": 0,
                    "trials_ok": 0,
                    "pass_rate": None,
                    "pass_at_k": False,
                    "pass_all_k": False,
                    "pass^k": False,
                }
            )
            continue

        if stop:
            rows.append(
                {
                    "id": case.get("id"),
                    "suite": "capability",
                    "layer": case["layer"],
                    "ok": False,
                    "skipped": True,
                    "skip_reason": "budget_hit",
                    "trials": [],
                    "trials_completed": 0,
                    "trials_ok": 0,
                    "pass_rate": None,
                    "pass_at_k": False,
                    "pass_all_k": False,
                    "pass^k": False,
                }
            )
            continue

        task = _task_from_case(case)
        result = case.get("result") or {}
        reference = str(case["reference"])
        expect_pass = case["expect_pass"]
        trial_rows: list[dict[str, Any]] = []
        trial_oks: list[bool] = []

        for trial_idx in range(1, trials + 1):
            try:
                verdict = await evaluate_with_critic(
                    task,
                    result,
                    complete_fn=complete_fn,
                    session_id="capability",
                    trace=False,
                    model=model_id,
                    engine=engine_name,
                    reference=reference,
                    cost_tracker=cost,
                )
            except BudgetExceeded:
                status = "budget_stopped"
                stop = True
                break
            except Exception as exc:  # noqa: BLE001 — record and continue suite
                trial_rows.append(
                    {
                        "trial": trial_idx,
                        "ok": False,
                        "passed": False,
                        "error": str(exc),
                        "error_class": "worker_error",
                        "failures": [str(exc)],
                        "feedback": str(exc)[:500],
                        "tokens_input": 0,
                        "tokens_output": 0,
                        "cost_usd": 0.0,
                    }
                )
                trial_oks.append(False)
                continue

            ok = verdict.passed == expect_pass
            if "expect_error_class" in case:
                ok = ok and verdict.error_class == case["expect_error_class"]
            trial_oks.append(ok)
            trial_rows.append(
                {
                    "trial": trial_idx,
                    "ok": ok,
                    "passed": verdict.passed,
                    "error_class": verdict.error_class,
                    "failures": verdict.failures,
                    "feedback": verdict.feedback[:500],
                    "tokens_input": verdict.tokens_input,
                    "tokens_output": verdict.tokens_output,
                    "cost_usd": verdict.cost_usd,
                }
            )
            if cost.budget_hit and cost.spent_usd >= cost.max_cost_usd:
                # Cap reached after this call: finish recording the trial, then stop.
                status = "budget_stopped"
                stop = True
                break

        metrics = aggregate_trial_metrics(trial_oks, trials=trials)
        # Capability case "ok" follows pass@k (at least one good trial).
        case_ok = bool(metrics["pass_at_k"]) if metrics["trials_completed"] else False
        rows.append(
            {
                "id": case.get("id"),
                "suite": "capability",
                "layer": case["layer"],
                "ok": case_ok,
                "expect_pass": expect_pass,
                "trials": trial_rows,
                **metrics,
                "pass^k": metrics["pass_all_k"],
            }
        )

    if stop and status == "completed":
        status = "budget_stopped"

    return summarize_capability_rows(
        rows,
        trials=trials,
        cost=cost,
        engine=engine_name,
        model=model_id,
        status=status,
    )


def run_capability_suite(
    *,
    trials: int = DEFAULT_CAPABILITY_TRIALS,
    max_cost_usd: float = DEFAULT_MAX_COST_USD,
    engine: str | None = None,
    model: str | None = None,
    complete_fn: Callable[..., Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    """Sync wrapper around :func:`run_capability_suite_async`."""
    return asyncio.run(
        run_capability_suite_async(
            trials=trials,
            max_cost_usd=max_cost_usd,
            engine=engine,
            model=model,
            complete_fn=complete_fn,
        )
    )


def summarize_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Pass-rate summary: totals plus a breakdown per suite."""

    def counts(subset: list[dict[str, Any]]) -> dict[str, Any]:
        ok = sum(1 for row in subset if row["ok"])
        total = len(subset)
        return {
            "total": total,
            "ok": ok,
            "failed": total - ok,
            "pass_rate": round(ok / total, 4) if total else None,
        }

    return {
        **counts(rows),
        "suites": {
            name: counts([row for row in rows if row["suite"] == name])
            for name in SUITES
        },
        "cases": rows,
    }


def promote_trace_to_golden(session_id: str, case_id: str | None = None) -> Path:
    """Copy a failing session pointer into evals/golden as a stub case."""
    from .traces import list_spans

    spans = list_spans(session_id=session_id)
    case_id = case_id or f"promoted-{session_id}"
    path = PATHS.write_layered("evals", f"golden/{case_id}.yaml")
    failing = [s for s in spans if s.status == "error"]
    payload = {
        "id": case_id,
        "title": f"Promoted from {session_id}",
        "type": "knowledge",
        "approval": "auto",
        "acceptance": ["Non-empty summary"],
        "result": {"status": "completed", "summary": ""},
        "expect_pass": False,
        "expect_error_class": "schema_invalid",
        "source_session": session_id,
        "failing_spans": [s.span_id for s in failing[:10]],
    }
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return path


def _finite_rate(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return float(value)


def _format_pass_k_delta(value: float | None) -> str:
    if value is None:
        return "n/a"
    sign = "+" if value > 0 else ""
    return f"{sign}{value:.4f}"


def extract_pass_k_metrics(summary: dict[str, Any] | None) -> dict[str, float | None]:
    """Pull suite-level pass^1 / pass@k / pass^k rates from a capability payload.

    ``pass^1`` is the mean per-case trial success rate (``pass_rate``), not
    ``pass@k``. Graceful on missing/partial payloads (no prior week, empty
    suite, single trial).
    """
    if not isinstance(summary, dict):
        return {"pass_at_k": None, "pass_all_k": None, "pass^1": None, "pass^k": None}
    pass_at = _finite_rate(summary.get("pass_at_k"))
    pass_all = _finite_rate(summary.get("pass_all_k"))
    if pass_all is None:
        pass_all = _finite_rate(summary.get("pass^k"))
    # Prefer explicit pass^1, then mean pass_rate. Never confuse with pass@k.
    pass_one = _finite_rate(summary.get("pass^1"))
    if pass_one is None:
        pass_one = _finite_rate(summary.get("pass_rate"))
    return {
        "pass_at_k": pass_at,
        "pass_all_k": pass_all,
        "pass^1": pass_one,
        "pass^k": pass_all,
    }


def compute_pass_k_wow_delta(
    current: dict[str, Any] | None,
    previous: dict[str, Any] | None,
) -> dict[str, Any]:
    """Week-over-week pass^k / pass^1 delta. Never raises on bad/missing baselines."""
    cur = extract_pass_k_metrics(current)
    prev = extract_pass_k_metrics(previous)

    def delta(key: str) -> float | None:
        left = cur.get(key)
        right = prev.get(key)
        if left is None or right is None:
            return None
        return round(float(left) - float(right), 4)

    return {
        "current": cur,
        "previous": prev,
        "delta": {
            "pass^1": delta("pass^1"),
            "pass^k": delta("pass^k"),
            "pass_at_k": delta("pass_at_k"),
            "pass_all_k": delta("pass_all_k"),
        },
        "has_previous": previous is not None
        and any(v is not None for v in prev.values()),
    }


def format_capability_step_summary(
    current: dict[str, Any] | None,
    *,
    previous: dict[str, Any] | None = None,
) -> str:
    """Render the weekly capability job summary (markdown), including WoW pass^k."""
    lines: list[str] = ["# Capability eval results", ""]
    if not isinstance(current, dict):
        lines.append("No `capability-results.json` was written.")
        return "\n".join(lines) + "\n"

    status = current.get("status", "unknown")
    lines.append(f"- **Status:** `{status}`")
    lines.append(
        f"- **Engine / model:** `{current.get('engine')}` / `{current.get('model')}`"
    )
    lines.append(f"- **Trials (k):** `{current.get('trials')}`")
    lines.append(
        f"- **Spend:** `${current.get('cost_usd', 0):.6f}` / "
        f"`${current.get('max_cost_usd', 0):.2f}` "
        f"(budget_hit={current.get('budget_hit')})"
    )
    lines.append(
        f"- **Tokens:** {current.get('tokens_input', 0)} in / "
        f"{current.get('tokens_output', 0)} out"
    )
    skipped = current.get("skipped", 0)
    lines.append(
        f"- **Cases:** {current.get('ok', 0)}/{current.get('total', 0)} ok, "
        f"{current.get('failed', 0)} failed, {skipped} skipped "
        f"(mean pass_rate / pass^1={current.get('pass_rate')}, "
        f"pass@k={current.get('pass_at_k')}, pass^k={current.get('pass_all_k')})"
    )

    wow = compute_pass_k_wow_delta(current, previous)
    cur_m = wow["current"]
    delta = wow["delta"]
    if not wow["has_previous"]:
        lines.append(
            f"- **pass^1 / pass^k:** `{cur_m.get('pass^1')}` / `{cur_m.get('pass^k')}` "
            "(no prior week baseline)"
        )
    else:
        lines.append(
            f"- **pass^1:** `{cur_m.get('pass^1')}` "
            f"(Δ {_format_pass_k_delta(delta.get('pass^1'))} vs prior week)"
        )
        lines.append(
            f"- **pass^k:** `{cur_m.get('pass^k')}` "
            f"(Δ {_format_pass_k_delta(delta.get('pass^k'))} vs prior week)"
        )

    if current.get("error"):
        lines.append(f"- **Error:** {current['error']}")
    lines.append("")
    lines.append("| Case | layer | ok | pass_rate | pass@k | pass^k | trials |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for case in current.get("cases") or []:
        if case.get("skipped"):
            lines.append(
                f"| `{case.get('id')}` | {case.get('layer', '')} | skip | — | — | — | "
                f"{case.get('skip_reason', '')} |"
            )
            continue
        lines.append(
            f"| `{case.get('id')}` | {case.get('layer', '')} | {case.get('ok')} | "
            f"{case.get('pass_rate')} | {case.get('pass_at_k')} | "
            f"{case.get('pass_all_k')} | "
            f"{case.get('trials_completed')}/{current.get('trials')} |"
        )
    return "\n".join(lines) + "\n"
