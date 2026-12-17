"""Hybrid evaluation: deterministic checks + isolated critic. Generator never self-grades."""

from __future__ import annotations

import asyncio
import json
import math
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import yaml

from .engines.models import calculate_cost
from .paths import PATHS
from .policy import needs_approval_before_run
from .traces import Span, append_span, new_span_id
from .types import TaskFile

CRITIC_TOOLS = frozenset()  # critic has no tools — text in, JSON out

# Golden-case suites. Regression cases must stay green and gate CI. Capability
# cases are tracked (reported) but never gate.
SUITES = ("regression", "capability")
DEFAULT_SUITE = "regression"
GOLDEN_LAYERS = ("deterministic", "critic")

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


def _is_invalid_max_cost_usd(max_cost_usd: object) -> bool:
    """True for bools, non-numbers, NaN, ±inf, or negatives."""
    if isinstance(max_cost_usd, bool) or not isinstance(max_cost_usd, (int, float)):
        return True
    return not math.isfinite(max_cost_usd) or max_cost_usd < 0


@dataclass
class CostTracker:
    """Hard USD guardrail for live capability grading.

    A new model call is refused once ``spent_usd >= max_cost_usd``. Exact spend
    from completed calls is always recorded, even if the last call lands the
    total slightly over the cap (token usage is only known after the call).
    """

    max_cost_usd: float
    spent_usd: float = 0.0
    tokens_input: int = 0
    tokens_output: int = 0
    budget_hit: bool = False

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

    def record(self, model: str, tokens_input: int, tokens_output: int) -> float:
        cost = calculate_cost(model, tokens_input, tokens_output)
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


def load_rubric(task_type: str) -> str:
    path = PATHS.resolve_layered("evals", f"rubrics/{task_type}.md")
    if path.exists():
        return path.read_text(encoding="utf-8")
    fallback = PATHS.resolve_layered("evals", "rubrics/knowledge.md")
    if fallback.exists():
        return fallback.read_text(encoding="utf-8")
    return "Each acceptance criterion starts FAIL until evidence is cited."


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
    blob = text.strip()
    if "```" in blob:
        start = blob.find("{")
        end = blob.rfind("}")
        if start != -1 and end != -1:
            blob = blob[start : end + 1]
    try:
        data = json.loads(blob)
    except json.JSONDecodeError:
        return EvalVerdict(
            passed=False,
            failures=["Critic did not return JSON"],
            feedback=text[:500],
            error_class="quality_fail",
            layer="critic",
        )
    passed = bool(data.get("pass"))
    failures = [str(f) for f in (data.get("failures") or [])]
    scores = data.get("scores") or {}
    return EvalVerdict(
        passed=passed,
        scores={k: float(v) for k, v in scores.items()},
        failures=failures,
        feedback=str(data.get("feedback") or ""),
        error_class=None if passed else "quality_fail",
        layer="critic",
    )


async def evaluate_with_critic(
    task: TaskFile,
    result: dict[str, Any],
    *,
    complete_fn: Callable[..., Awaitable[Any]] | None = None,
    session_id: str = "eval",
    trace: bool = True,
    model: str = "composer-2",
    reference: str | None = None,
    cost_tracker: CostTracker | None = None,
) -> EvalVerdict:
    """Layer B: isolated critic. complete_fn injected for tests.

    ``trace=False`` skips writing the critic span (used by offline golden replay,
    which must not write into the user's traces directory).

    Default ``model`` stays ``composer-2`` for the production critic path (#21).
    Live capability grading passes an explicit pinned model instead.
    """
    if complete_fn is None:
        return EvalVerdict(
            passed=True,
            scores={"overall": 1.0},
            feedback="critic skipped (no complete_fn)",
            layer="critic",
            model=model,
        )

    if cost_tracker is not None:
        cost_tracker.ensure_can_start()

    summary = result.get("summary") or result.get("message") or ""
    user = (
        f"Task: {task.frontmatter.title}\n\n"
        f"Body:\n{task.body}\n\n"
        f"Worker summary:\n{summary}\n"
    )
    turn = await complete_fn(
        model=model,
        system=critic_system_prompt(task, reference=reference),
        messages=[{"role": "user", "content": user}],
        tools=[],
    )
    verdict = parse_critic_json(getattr(turn, "text", "") or str(turn))
    tokens_input = int(getattr(turn, "tokens_input", 0) or 0)
    tokens_output = int(getattr(turn, "tokens_output", 0) or 0)
    cost_usd = 0.0
    if cost_tracker is not None:
        cost_usd = cost_tracker.record(model, tokens_input, tokens_output)
    else:
        cost_usd = calculate_cost(model, tokens_input, tokens_output)
    verdict.tokens_input = tokens_input
    verdict.tokens_output = tokens_output
    verdict.cost_usd = cost_usd
    verdict.model = model
    if trace:
        append_span(
            Span(
                session_id=session_id,
                span_id=new_span_id(),
                kind="critic",
                name="critic",
                status="ok" if verdict.passed else "error",
                error_class=verdict.error_class,
                detail=verdict.feedback[:500],
                cost_usd=cost_usd,
            )
        )
    return verdict


async def evaluate_run(
    task: TaskFile,
    result: dict[str, Any],
    *,
    complete_fn: Callable[..., Awaitable[Any]] | None = None,
    session_id: str = "eval",
    skip_critic: bool = False,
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
        return det
    # Only call critic when Layer A passed (or is N/A)
    return await evaluate_with_critic(
        task, result, complete_fn=complete_fn, session_id=session_id
    )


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
    if suite == "capability":
        if layer != "critic":
            raise GoldenCaseError(
                f"{source}: capability cases must use layer: critic (live LLM grading)"
            )
        reference = case.get("reference")
        if not isinstance(reference, str) or not reference.strip():
            raise GoldenCaseError(
                f"{source}: capability cases need a non-empty reference string"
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

    return asyncio.run(
        evaluate_with_critic(
            task,
            result,
            complete_fn=replay_complete_fn,
            session_id="golden-replay",
            trace=False,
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
    """Offline deterministic replay. No live API calls.

    Deterministic cases run Layer A on a recorded worker result. Critic cases run
    ``evaluate_with_critic`` with a recorded critic reply in place of a model.

    Capability cases are live-only (hand-labelled ``reference`` + LLM critic) and
    are never executed here. Pass ``suite="capability"`` to
    ``run_capability_suite`` / ``delegata eval run --suite capability`` instead.
    When ``suite`` is None (``--suite golden``), capability cases are excluded so
    the offline path stays $0.
    """
    if suite == "capability":
        raise GoldenCaseError(
            "capability suite requires live grading; "
            "use `delegata eval run --suite capability`"
        )

    rows = []
    for case in load_golden_cases(suite):
        if case["suite"] == "capability":
            continue
        task = _task_from_case(case)
        result = case.get("result") or {}
        if case["layer"] == "critic":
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
    """Aggregate per-case trial outcomes into suite-level pass rates."""
    case_pass_rates = [
        row["pass_rate"] for row in rows if row.get("pass_rate") is not None
    ]
    with_trials = [row for row in rows if row.get("trials_completed")]
    pass_at = sum(1 for row in with_trials if row.get("pass_at_k"))
    pass_all = sum(1 for row in with_trials if row.get("pass_all_k"))
    n = len(with_trials)
    ok_cases = sum(1 for row in rows if row.get("ok"))
    return {
        "requested_suite": "capability",
        "status": status,
        "trials": trials,
        "engine": engine,
        "model": model,
        **cost.snapshot(),
        "total": len(rows),
        "ok": ok_cases,
        "failed": len(rows) - ok_cases,
        "pass_rate": (
            round(sum(case_pass_rates) / len(case_pass_rates), 4)
            if case_pass_rates
            else None
        ),
        "pass_at_k": round(pass_at / n, 4) if n else None,
        "pass_all_k": round(pass_all / n, 4) if n else None,
        "pass^k": round(pass_all / n, 4) if n else None,
        "cases": rows,
    }


async def run_capability_suite_async(
    *,
    trials: int = DEFAULT_CAPABILITY_TRIALS,
    max_cost_usd: float = DEFAULT_MAX_COST_USD,
    engine: str | None = None,
    model: str | None = None,
    complete_fn: Callable[..., Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    """Live capability grading: LLM critic vs hand-labelled references.

    Runs ``trials`` independent critic calls per case (default k=3). Tracks
    spend from actual token usage and refuses new calls once the USD cap is
    reached. Capability results are tracked only — they never gate CI.
    """
    if trials < 1:
        raise GoldenCaseError("trials must be >= 1")
    if _is_invalid_max_cost_usd(max_cost_usd):
        raise GoldenCaseError(
            f"max_cost_usd must be a finite non-negative number (got {max_cost_usd!r})"
        )

    engine_name = engine or resolve_capability_engine()
    model_id = model or resolve_capability_model()
    cost = CostTracker(max_cost_usd=max_cost_usd)

    if complete_fn is None:
        from .engines.index import get_engine

        backend = get_engine(engine_name)
        complete_attr = getattr(backend, "complete", None)
        if not callable(complete_attr):
            raise GoldenCaseError(
                f"engine {engine_name!r} does not support tool-loop complete()"
            )
        complete_fn = cast(Callable[..., Awaitable[Any]], complete_attr)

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
