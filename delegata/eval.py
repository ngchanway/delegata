"""Hybrid evaluation: deterministic checks + isolated critic. Generator never self-grades."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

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


class GoldenCaseError(ValueError):
    """A golden case file is unreadable or malformed. Never skipped silently."""


@dataclass
class EvalVerdict:
    passed: bool
    scores: dict[str, float] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)
    feedback: str = ""
    error_class: str | None = None
    layer: str = "deterministic"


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


def critic_system_prompt(task: TaskFile) -> str:
    rubric = load_rubric(task.frontmatter.type)
    acceptance = (
        "\n".join(f"- {item}" for item in task.frontmatter.acceptance)
        or "- (none listed)"
    )
    return f"""You are a skeptical critic. You did not produce the work.
You have NO write tools and must not spawn agents.

Rubric:
{rubric}

Outcome contract (each starts FAIL until you cite evidence):
{acceptance}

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
) -> EvalVerdict:
    """Layer B: isolated critic. complete_fn injected for tests.

    ``trace=False`` skips writing the critic span (used by offline golden replay,
    which must not write into the user's traces directory).
    """
    if complete_fn is None:
        return EvalVerdict(
            passed=True,
            scores={"overall": 1.0},
            feedback="critic skipped (no complete_fn)",
            layer="critic",
        )

    summary = result.get("summary") or result.get("message") or ""
    user = (
        f"Task: {task.frontmatter.title}\n\n"
        f"Body:\n{task.body}\n\n"
        f"Worker summary:\n{summary}\n"
    )
    turn = await complete_fn(
        model="composer-2",
        system=critic_system_prompt(task),
        messages=[{"role": "user", "content": user}],
        tools=[],
    )
    verdict = parse_critic_json(getattr(turn, "text", "") or str(turn))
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
    if layer == "critic" and not isinstance(case.get("critic_reply"), str):
        raise GoldenCaseError(
            f"{source}: critic cases need a recorded critic_reply string"
        )
    if "expect_pass" not in case:
        raise GoldenCaseError(f"{source}: expect_pass is required")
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


def run_golden_suite(suite: str | None = None) -> list[dict[str, Any]]:
    """Offline deterministic replay. No live API calls.

    Deterministic cases run Layer A on a recorded worker result. Critic cases run
    ``evaluate_with_critic`` with a recorded critic reply in place of a model.
    """
    from .types import TaskFrontmatter

    rows = []
    for case in load_golden_cases(suite):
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
        task = TaskFile(path="", frontmatter=fm, body=case.get("body") or "")
        result = case.get("result") or {}
        if case["layer"] == "critic":
            verdict = _replay_critic(task, result, case["critic_reply"])
        else:
            verdict = evaluate_deterministic(task, result)
        ok = verdict.passed == bool(case["expect_pass"])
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
