"""Gated self-improvement: cluster traces, draft patches, never edit policy."""

from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from .paths import PATHS, path_under_root, safe_relative
from .traces import FAILURE_CLASSES, Span, list_spans

FORBIDDEN_WRITE_SUFFIXES = (
    "policies/rules.yaml",
    "policies/sandbox.yaml",
    "policies/delegation.md",
)

AUTO_APPLY_PREFIXES = (
    "memory/",
    "evals/golden/",
)


def improvements_dir() -> Path:
    PATHS.improvements.mkdir(parents=True, exist_ok=True)
    return PATHS.improvements


def _started_dt(span: Span) -> datetime | None:
    if not span.started:
        return None
    try:
        return datetime.fromisoformat(span.started)
    except ValueError:
        return None


def cluster_failures(since_days: int = 7) -> dict[str, list[Span]]:
    cutoff = datetime.now() - timedelta(days=since_days)
    clusters: dict[str, list[Span]] = {name: [] for name in FAILURE_CLASSES}
    for span in list_spans():
        if not span.error_class:
            continue
        started = _started_dt(span)
        if started and started < cutoff:
            continue
        clusters.setdefault(span.error_class, []).append(span)
    return {key: spans for key, spans in clusters.items() if spans}


def draft_proposal(since_days: int = 7) -> Path:
    clusters = cluster_failures(since_days)
    stamp = datetime.now().strftime("%Y-%m-%d")
    top = Counter({k: len(v) for k, v in clusters.items()}).most_common(3)
    cluster_name = top[0][0] if top else "none"
    path = improvements_dir() / f"{stamp}-{cluster_name}.md"
    lines = [
        f"# Improvement proposal — {cluster_name}",
        "",
        f"Window: last {since_days} days",
        "",
        "## Evidence",
        "",
    ]
    if not top:
        lines.append("No failing spans in this window.")
    for name, count in top:
        ids = ", ".join(s.span_id for s in clusters[name][:8])
        lines.append(f"- `{name}` × {count} (spans: {ids})")
    lines += [
        "",
        "## Proposed change",
        "",
        "Describe a skill tweak, routing keyword, or new golden eval case.",
        "Do **not** edit policies/rules.yaml or policies/sandbox.yaml.",
        "",
        "## New golden eval case",
        "",
        "Add a file under evals/golden/ covering this failure.",
        "",
        "## Auto-apply",
        "",
        "Only memory/*.md appends and new evals/golden/* files may auto-apply.",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def is_forbidden_write(path: str) -> bool:
    normalized = path.replace("\\", "/").lstrip("./")
    return any(
        normalized.endswith(suffix) or suffix in normalized
        for suffix in FORBIDDEN_WRITE_SUFFIXES
    )


def may_auto_apply(path: str) -> bool:
    if is_forbidden_write(path):
        return False
    normalized = path.replace("\\", "/").lstrip("./")
    return any(normalized.startswith(prefix) for prefix in AUTO_APPLY_PREFIXES)


def apply_additive_file(rel_path: str, contents: str) -> Path:
    """Write only additive eval/memory files. Raises on policy/sandbox."""
    if is_forbidden_write(rel_path) or not may_auto_apply(rel_path):
        raise PermissionError(
            f"Refusing to write {rel_path}. Policy/sandbox are human-gated; "
            "auto-apply is limited to memory/ and evals/golden/."
        )
    normalized = rel_path.replace("\\", "/").lstrip("./")
    try:
        if normalized.startswith("memory/"):
            dest = path_under_root(PATHS.memory, normalized.removeprefix("memory/"))
            dest.parent.mkdir(parents=True, exist_ok=True)
        elif normalized.startswith("evals/golden/"):
            under_evals = safe_relative(normalized.removeprefix("evals/"))
            if not under_evals.startswith("golden/"):
                raise ValueError(under_evals)
            dest = PATHS.write_layered("evals", under_evals)
            golden_root = (
                Path(PATHS.evals) / "golden"
                if PATHS.is_redirected("evals")
                else PATHS.home / "evals" / "golden"
            )
            if not dest.resolve().is_relative_to(golden_root.resolve()):
                raise ValueError(under_evals)
        else:
            raise PermissionError(
                f"Refusing to write {rel_path}. Auto-apply is limited to memory/ "
                "and evals/golden/."
            )
    except ValueError as exc:
        raise PermissionError(
            f"Refusing to write {rel_path}: path escapes the allowed directory."
        ) from exc
    if dest.exists() and normalized.startswith("memory/"):
        existing = dest.read_text(encoding="utf-8")
        dest.write_text(
            existing.rstrip() + "\n\n" + contents.strip() + "\n", encoding="utf-8"
        )
    else:
        dest.write_text(contents, encoding="utf-8")
    return dest
