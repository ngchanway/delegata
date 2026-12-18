"""Eval, traces, and improve CLI."""

import json
import os
from pathlib import Path
from typing import Any

import click

from delegata.eval import (
    CAPABILITY_ENGINE_ENV,
    CAPABILITY_MODEL_ENV,
    DEFAULT_CAPABILITY_ENGINE,
    DEFAULT_CAPABILITY_MODEL,
    DEFAULT_CAPABILITY_TRIALS,
    DEFAULT_MAX_COST_USD,
    DEFAULT_SUITE,
    GoldenCaseError,
    promote_trace_to_golden,
    run_capability_suite,
    run_golden_suite,
    summarize_rows,
)
from delegata.improve import draft_proposal
from delegata.traces import export_otlp_json, list_spans


@click.group()
def traces():
    """Inspect clone/subagent traces"""
    pass


@traces.command(name="list")
@click.option("--session", "session_id", help="Filter by session id")
@click.option("--status", "status_filter", help="ok or error")
@click.option("--limit", default=30, show_default=True)
def traces_list(session_id, status_filter, limit):
    """List spans, newest sessions first"""
    spans = list_spans(session_id=session_id, status=status_filter)
    if not spans:
        click.echo("No traces found.")
        return
    header = f"{'SESSION':28s} {'KIND':12s} {'NAME':20s} {'STATUS':7s} CLASS"
    click.echo(header)
    click.echo("-" * 90)
    for span in spans[:limit]:
        click.echo(
            f"{span.session_id[:28]:28s} {span.kind[:12]:12s} {span.name[:20]:20s} "
            f"{span.status:7s} {span.error_class or ''}"
        )
    if len(spans) > limit:
        click.echo(f"... and {len(spans) - limit} more")


@traces.command(name="show")
@click.argument("session_id")
def traces_show(session_id):
    """Show all spans for a session"""
    spans = list_spans(session_id=session_id)
    if not spans:
        click.echo(f"No traces for session {session_id}.")
        return
    for span in spans:
        click.echo(
            f"- {span.kind}/{span.name} [{span.status}] "
            f"{span.error_class or ''} {span.detail[:80]}"
        )


@traces.command(name="export")
@click.option(
    "--otlp-json",
    "otlp_json",
    is_flag=True,
    help="Export OTLP JSON (resourceSpans) using GenAI semantic conventions",
)
@click.option("--session", "session_id", help="Filter by session id")
@click.option("--status", "status_filter", help="ok or error")
@click.option(
    "--since",
    help="Only spans at/after this ISO timestamp, or N (days ago)",
)
@click.option("--task", "task_id", help="Filter by task id substring in span metadata")
@click.option(
    "--output",
    "output_path",
    type=click.Path(path_type=Path, dir_okay=False),
    help="Write JSON to this path (default: stdout)",
)
def traces_export(otlp_json, session_id, status_filter, since, task_id, output_path):
    """Export traces (currently --otlp-json only; no collector/SDK dependency)"""
    if not otlp_json:
        raise click.UsageError("Specify --otlp-json (only export format today).")
    try:
        payload = export_otlp_json(
            session_id=session_id,
            status=status_filter,
            since=since,
            task_id=task_id,
        )
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    text = json.dumps(payload, indent=2) + "\n"
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(text, encoding="utf-8")
        click.echo(f"Wrote {output_path}", err=True)
    else:
        click.echo(text, nl=False)


@click.group()
def eval():
    """Offline regression gate and live capability eval suite"""
    pass


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _default_capability_engine() -> str:
    return (
        os.environ.get(CAPABILITY_ENGINE_ENV, "").strip() or DEFAULT_CAPABILITY_ENGINE
    )


def _default_capability_model() -> str:
    return os.environ.get(CAPABILITY_MODEL_ENV, "").strip() or DEFAULT_CAPABILITY_MODEL


@eval.command(name="run")
@click.option(
    "--suite",
    type=click.Choice(["regression", "capability", "golden"]),
    default=DEFAULT_SUITE,
    show_default=True,
    help="regression gates offline; capability is live + tracked only; golden is offline both",
)
@click.option(
    "--json",
    "json_path",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Write per-case results and the pass rate to this file",
)
@click.option(
    "--trials",
    type=int,
    default=None,
    help=f"Capability only: trials per case (default {DEFAULT_CAPABILITY_TRIALS})",
)
@click.option(
    "--max-cost-usd",
    type=float,
    default=None,
    help=f"Capability only: hard USD spend cap (default {DEFAULT_MAX_COST_USD})",
)
@click.option(
    "--engine",
    "engine_name",
    default=None,
    help=(
        f"Capability only: critic engine (default {DEFAULT_CAPABILITY_ENGINE}; "
        f"override with {CAPABILITY_ENGINE_ENV})"
    ),
)
@click.option(
    "--model",
    "model_id",
    default=None,
    help=(
        f"Capability only: pinned critic model (default {DEFAULT_CAPABILITY_MODEL}; "
        f"override with {CAPABILITY_MODEL_ENV})"
    ),
)
def eval_run(suite, json_path, trials, max_cost_usd, engine_name, model_id):
    """Run a golden eval suite

    ``--suite regression`` (default) and ``golden`` are fully offline replays
    ($0, no API), including ``layer: outcome`` check commands. ``--suite
    capability`` runs offline outcome cases plus live LLM critic grading of
    hand-labelled references (default Gemini ``gemini-3.1-flash-lite``, k=3,
    $0.50 cap). Missing critic credentials skips critic cases only.

    Exits 1 if any regression case fails, or a golden file is malformed.
    Capability cases are reported but never change the exit code (except
    malformed cases / invalid flags).
    """
    if suite != "capability" and (
        trials is not None
        or max_cost_usd is not None
        or engine_name is not None
        or model_id is not None
    ):
        click.echo(
            "--trials / --max-cost-usd / --engine / --model apply only to "
            "--suite capability.",
            err=True,
        )
        raise SystemExit(2)

    if suite == "capability":
        _run_capability(
            json_path=json_path,
            trials=DEFAULT_CAPABILITY_TRIALS if trials is None else trials,
            max_cost_usd=(
                DEFAULT_MAX_COST_USD if max_cost_usd is None else max_cost_usd
            ),
            engine_name=engine_name or _default_capability_engine(),
            model_id=model_id or _default_capability_model(),
        )
        return

    try:
        rows = run_golden_suite(None if suite == "golden" else suite)
    except GoldenCaseError as exc:
        click.echo(f"Invalid golden case: {exc}", err=True)
        if json_path is not None:
            # Keep the failure reason in the CI artefact (uploaded with if: always()).
            _write_json(
                json_path,
                {"requested_suite": suite, "status": "invalid", "error": str(exc)},
            )
        raise SystemExit(1) from exc
    summary = summarize_rows(rows)
    if json_path is not None:
        _write_json(json_path, {"requested_suite": suite, **summary})
    if not rows:
        click.echo(f"No {suite} cases in evals/golden/.")
        return
    for row in rows:
        mark = "OK" if row["ok"] else "FAIL"
        click.echo(
            f"  [{mark}] {row['suite']}/{row['id']} passed={row['passed']} "
            f"class={row['error_class']}"
        )
    for name, counts in summary["suites"].items():
        if counts["total"]:
            click.echo(
                f"\n{name}: {counts['ok']}/{counts['total']} ok "
                f"(pass rate {counts['pass_rate']:.0%})"
            )
    failed_regression = summary["suites"]["regression"]["failed"]
    if failed_regression:
        click.echo(f"\n{failed_regression} regression case(s) failed.", err=True)
        raise SystemExit(1)
    click.echo("\nNo regression failures.")


def _run_capability(
    *,
    json_path: Path | None,
    trials: int,
    max_cost_usd: float,
    engine_name: str,
    model_id: str,
) -> None:
    try:
        summary = run_capability_suite(
            trials=trials,
            max_cost_usd=max_cost_usd,
            engine=engine_name,
            model=model_id,
        )
    except GoldenCaseError as exc:
        click.echo(f"Invalid golden case: {exc}", err=True)
        if json_path is not None:
            _write_json(
                json_path,
                {
                    "requested_suite": "capability",
                    "status": "invalid",
                    "error": str(exc),
                },
            )
        raise SystemExit(1) from exc
    except Exception as exc:
        click.echo(f"Capability eval failed: {exc}", err=True)
        if json_path is not None:
            _write_json(
                json_path,
                {
                    "requested_suite": "capability",
                    "status": "error",
                    "error": str(exc),
                    "engine": engine_name,
                    "model": model_id,
                    "trials": trials,
                    "max_cost_usd": max_cost_usd,
                },
            )
        raise SystemExit(1) from exc

    if json_path is not None:
        _write_json(json_path, summary)

    if summary.get("status") == "empty" or not summary.get("cases"):
        click.echo("No capability cases in evals/golden/.")
        return

    for row in summary["cases"]:
        if row.get("skipped"):
            click.echo(
                f"  [SKIP] capability/{row['id']} reason={row.get('skip_reason')}"
            )
            continue
        mark = "OK" if row["ok"] else "FAIL"
        click.echo(
            f"  [{mark}] capability/{row['id']} "
            f"pass_rate={row.get('pass_rate')} "
            f"pass@k={row.get('pass_at_k')} pass^k={row.get('pass_all_k')} "
            f"trials={row.get('trials_completed')}/{trials}"
        )
        for trial in row.get("trials") or []:
            tmark = "ok" if trial.get("ok") else "fail"
            err = trial.get("error")
            extra = f" error={err}" if err else ""
            click.echo(
                f"      trial {trial.get('trial')}: {tmark} "
                f"cost=${float(trial.get('cost_usd') or 0):.6f}{extra}"
            )

    pass_rate = summary.get("pass_rate")
    pass_at = summary.get("pass_at_k")
    pass_all = summary.get("pass_all_k")
    skipped = summary.get("skipped", 0)
    click.echo(
        f"\ncapability: {summary['ok']}/{summary['total']} cases ok, "
        f"{summary.get('failed', 0)} failed, {skipped} skipped "
        f"(mean pass_rate / pass^1 {pass_rate if pass_rate is not None else 'n/a'}, "
        f"pass@k {pass_at if pass_at is not None else 'n/a'}, "
        f"pass^k {pass_all if pass_all is not None else 'n/a'})"
    )
    click.echo(
        f"spend ${summary.get('cost_usd', 0):.6f} / ${summary.get('max_cost_usd', 0):.2f} "
        f"({summary.get('tokens_input', 0)} in / {summary.get('tokens_output', 0)} out) "
        f"engine={summary.get('engine')} model={summary.get('model')} "
        f"status={summary.get('status')} budget_hit={summary.get('budget_hit')}"
    )
    if summary.get("status") == "budget_stopped":
        click.echo("Stopped early: cost cap reached (results are partial).", err=True)
    click.echo("Capability suite is tracked only (does not gate).")


@eval.command(name="promote")
@click.argument("trace_id")
def eval_promote(trace_id):
    """Copy a session into evals/golden/ as a regression stub"""
    path = promote_trace_to_golden(trace_id)
    click.echo(f"Promoted → {path}")


@click.command()
@click.option("--since", "since_days", default=7, show_default=True, type=int)
def improve(since_days):
    """Draft an improvement proposal from recent failing traces (does not apply it)"""
    path = draft_proposal(since_days=since_days)
    click.echo(f"Drafted → {path}")
