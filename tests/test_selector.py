"""Tests for engine/model selection (delegata/engines/selector.py)."""

from delegata.engine_config import EnginePreferenceConfig
from delegata.engines.selector import (
    assess_task_complexity,
    get_available_engines,
    get_selection_summary,
    is_claude_available,
    is_gemini_available,
    is_openai_available,
    select_engine,
    select_model_for_engine,
    smart_select_engine_and_model,
)
from tests.conftest import make_task


def prefs(order, exclude=None):
    return EnginePreferenceConfig(
        engine_preference=order,
        engine_exclude=exclude or [],
        ordering_strategy="explicit",
        cost_optimization={},
        source="project",
    )


# --- availability ---


def test_no_engines_available_without_keys():
    assert is_claude_available() is False
    assert is_gemini_available() is False
    assert is_openai_available() is False
    assert get_available_engines() == []


def test_claude_available_with_api_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    assert is_claude_available() is True
    assert "claude" in get_available_engines()


def test_claude_available_via_bedrock(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    assert is_claude_available() is True


def test_gemini_available_with_either_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSy-test")
    assert is_gemini_available() is True

    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.setenv("ANTIGRAVITY_API_KEY", "AIzaSy-test")
    assert is_gemini_available() is True


def test_openai_available_with_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert is_openai_available() is True
    assert "codex" in get_available_engines()


# --- engine selection ---


def test_select_preferred_engine_when_available(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    assert (
        select_engine(preferred_engine="claude", config=prefs(["gemini"])) == "claude"
    )


def test_claude_code_alias_maps_to_claude(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    assert (
        select_engine(preferred_engine="claude-code", config=prefs(["gemini"]))
        == "claude"
    )


def test_preferred_engine_ignored_when_unavailable(monkeypatch):
    # Only Gemini configured; preferred claude has no key
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSy-test")
    selected = select_engine(
        preferred_engine="claude",
        config=prefs(["gemini", "claude", "codex"]),
    )
    assert selected == "gemini"


def test_preference_order_respected(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSy-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert select_engine(config=prefs(["codex", "gemini"])) == "codex"
    assert select_engine(config=prefs(["gemini", "codex"])) == "gemini"


def test_excluded_engine_skipped(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSy-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    selected = select_engine(config=prefs(["gemini", "codex"], exclude=["gemini"]))
    assert selected == "codex"


def test_fallback_when_nothing_available():
    assert select_engine(config=prefs(["claude"])) == "gemini"


# --- complexity assessment ---


def test_flagship_complexity():
    task = make_task(
        title="Design distributed architecture", body="security audit needed"
    )
    assert assess_task_complexity(task) == "flagship"


def test_fast_complexity():
    task = make_task(
        title="Fix typo in README",
        body="There is a small typo in the second paragraph of the intro section.",
    )
    assert assess_task_complexity(task) == "fast"


def test_ultra_fast_complexity_for_trivial_tasks():
    task = make_task(title="Fix typo in README", body="quick")
    assert assess_task_complexity(task) == "ultra-fast"


def test_balanced_complexity_for_knowledge():
    task = make_task(title="Look into caching", body="x" * 200)
    assert assess_task_complexity(task) == "balanced"


def test_short_code_task_is_fast():
    task = make_task(task_type="code", title="Add flag", body="tiny")
    assert assess_task_complexity(task) == "fast"


# --- model selection ---


def test_model_preference_respected():
    assert (
        select_model_for_engine("claude", "balanced", preferred_model="opus")
        == "claude-opus-5-5"
    )


def test_model_from_tier_when_no_preference():
    assert select_model_for_engine("claude", "flagship") == "claude-opus-5-5"
    assert select_model_for_engine("gemini", "ultra-fast") == "gemini-3.1-flash-lite"


def test_model_preference_ignored_when_disabled():
    model = select_model_for_engine(
        "claude", "fast", preferred_model="opus", respect_preference=False
    )
    assert model == "claude-haiku-5-5"


def test_composer_2_resolves_to_gemini_id_for_gemini():
    assert (
        select_model_for_engine("gemini", "balanced", preferred_model="composer-2")
        == "gemini-3.8-flash"
    )


def test_smart_select_end_to_end(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSy-test")
    task = make_task(title="Fix typo in doc", body="quick")
    engine, model = smart_select_engine_and_model(
        task,
        preferred_engine="claude",  # unavailable → fall through to gemini
        preferred_model=None,
        config=prefs(["gemini", "claude"]),
    )
    assert engine == "gemini"
    assert model  # fast-tier gemini model


def test_selection_summary_readable():
    summary = get_selection_summary("claude", "opus", "flagship", ["claude"])
    assert "claude/opus" in summary
    assert "claude" in summary


def test_availability_survives_credential_errors(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("keyring exploded")

    monkeypatch.setattr("delegata.engines.selector.get_credential", boom)
    assert is_claude_available() is False
    assert is_gemini_available() is False
    assert is_openai_available() is False


def test_invalid_preferred_engine_ignored(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSy-test")
    selected = select_engine(preferred_engine="not-an-engine", config=prefs(["gemini"]))
    assert selected == "gemini"


def test_removed_antigravity_alias_ignored(monkeypatch):
    """The deprecated 'antigravity' alias is gone; unknown names are skipped."""
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSy-test")
    selected = select_engine(config=prefs(["antigravity", "gemini"]))
    assert selected == "gemini"


def test_ops_and_long_body_are_balanced():
    ops_task = make_task(task_type="ops", title="Rotate keys", body="x" * 120)
    assert assess_task_complexity(ops_task) == "balanced"

    long_task = make_task(task_type="code", title="Add feature", body="y" * 600)
    assert assess_task_complexity(long_task) == "balanced"

    mid_task = make_task(task_type="code", title="Add feature", body="z" * 200)
    assert assess_task_complexity(mid_task) == "balanced"


def test_model_fallback_for_missing_tier():
    # Codex has no ultra-fast tier → falls back to balanced
    assert select_model_for_engine("codex", "ultra-fast") == "gpt-6.1-terra"
    # Unknown engine falls all the way back to the generic alias
    assert select_model_for_engine("unknown-engine", "balanced") == "composer-2"
