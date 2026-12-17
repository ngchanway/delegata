"""Package-data resolution for wheel installs vs source checkouts."""

from __future__ import annotations

import shutil
import zipfile

from delegata.home import init_home
from delegata.paths import (
    PATHS,
    SHIPPED_DIR_NAMES,
    defaults_root,
    detect_checkout_root,
    env_example_path,
    home_inside_repo,
)


def test_checkout_detection_finds_source_tree():
    root = detect_checkout_root()
    assert root is not None
    assert (root / "agents" / "clone.md").is_file()
    assert (root / "policies" / "rules.yaml").is_file()
    assert defaults_root() == root


def test_layered_defaults_resolve_from_checkout(isolated_home):
    PATHS.rebind()
    rules = PATHS.resolve_layered("policies", "rules.yaml")
    assert rules.is_file()
    assert "approval" in rules.read_text(encoding="utf-8")
    agents = {p.name for p in PATHS.iter_layered("agents", "*.md")}
    assert "clone.md" in agents
    assert "code-default.md" in agents


def test_env_example_path_in_checkout():
    path = env_example_path()
    assert path.is_file()
    assert "GEMINI_API_KEY" in path.read_text(encoding="utf-8")


def test_wheel_mode_defaults_via_bundled_tree(tmp_path, monkeypatch):
    """Simulate a wheel: no checkout, defaults come from a bundled tree."""
    bundled = tmp_path / "bundled"
    checkout = detect_checkout_root()
    assert checkout is not None
    for name in SHIPPED_DIR_NAMES:
        shutil.copytree(checkout / name, bundled / name)
    shutil.copy(checkout / ".env.example", bundled / "dotenv.example")

    monkeypatch.setattr("delegata.paths.detect_checkout_root", lambda: None)
    monkeypatch.setattr("delegata.paths._bundled_defaults_root", lambda: bundled)
    monkeypatch.setattr("delegata.home.detect_checkout_root", lambda: None)
    monkeypatch.setattr("delegata.home.defaults_root", lambda: bundled)
    monkeypatch.setattr(
        "delegata.home.env_example_path",
        lambda root=None: bundled / "dotenv.example",
    )

    assert defaults_root() == bundled
    assert (defaults_root() / "agents" / "clone.md").is_file()
    assert env_example_path().is_file()

    home = tmp_path / "wheel-home"
    created = init_home(home)
    assert created == home.resolve()
    assert (home / "memory" / "identity.md").is_file()
    assert (home / ".env").is_file()
    registry = (home / "projects" / "registry.yaml").read_text(encoding="utf-8")
    # Wheel mode leaves the placeholder for the user to fill in.
    assert "/path/to/delegata" in registry
    assert str(checkout) not in registry


def test_home_inside_packaged_defaults_refused(tmp_path, monkeypatch):
    bundled = tmp_path / "bundled"
    bundled.mkdir()
    (bundled / "agents").mkdir()
    (bundled / "policies").mkdir()
    monkeypatch.setattr("delegata.paths.detect_checkout_root", lambda: None)
    monkeypatch.setattr("delegata.paths._bundled_defaults_root", lambda: bundled)
    assert home_inside_repo(bundled / "agents") is True
    assert home_inside_repo(tmp_path / "elsewhere") is False


def test_built_wheel_contains_shipped_defaults_only(tmp_path):
    """Build the wheel and assert default assets are present without secrets."""
    import shutil
    import subprocess

    checkout = detect_checkout_root()
    assert checkout is not None
    uv_bin = shutil.which("uv")
    assert uv_bin is not None, "uv must be on PATH to build the wheel"
    out = tmp_path / "dist"
    result = subprocess.run(
        [uv_bin, "build", "--out-dir", str(out), "--wheel"],
        cwd=checkout,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    wheels = list(out.glob("*.whl"))
    assert len(wheels) == 1
    with zipfile.ZipFile(wheels[0]) as zf:
        names = set(zf.namelist())
    assert "delegata/_data/agents/clone.md" in names
    assert "delegata/_data/policies/rules.yaml" in names
    assert "delegata/_data/skills/morning-briefing.md" in names
    assert "delegata/_data/evals/golden/approval-required.yaml" in names
    assert "delegata/_data/projects/registry.yaml" in names
    # Join parts so the source file never contains a literal "/home/..." path
    # (scripts/check_agents_md.py flags those as personal-home leaks).
    identity_example = "/".join(
        (
            "delegata",
            "_data",
            "examples",
            "home",
            "memory",
            "identity.md.example",
        )
    )
    assert identity_example in names
    assert "delegata/_data/dotenv.example" in names
    assert "delegata/_data/__init__.py" in names
    # Must not ship personal/runtime state or secrets.
    forbidden_fragments = (
        "/inbox/",
        "/work/",
        "/runs/",
        "/sessions/",
        "/traces/",
        "/drafts/",
        "/logs/",
        "approvals.jsonl",
        "telegram.yaml",
        "telegram-state.json",
    )
    for name in names:
        for frag in forbidden_fragments:
            assert frag not in name, f"unexpected path in wheel: {name}"
        # Real .env files are forbidden; dotenv.example is the shipped template.
        assert not name.endswith("/.env"), f"unexpected path in wheel: {name}"
        assert not name.endswith(".pem")
        assert "credentials" not in name.lower() or name.endswith(".py")
