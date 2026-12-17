"""Repository defaults and the personal overlay ($DELEGATA_HOME).

Precedence for the home directory:

1. ``DELEGATA_HOME`` environment variable
2. ``home:`` in ``$XDG_CONFIG_HOME/delegata/config.yaml``
   (``XDG_CONFIG_HOME`` defaults to ``~/.config``)
3. ``~/.delegata``

State directories (tasks, memory, logs, drafts) live only under home.
Layered directories (agents, skills, policies, evals, projects) use the
shipped default file unless a same-named file in home exists; extra home
files are added. Tests that replace a ``PATHS`` directory see only that
directory.

Shipped defaults come from the source checkout when present, otherwise from
package data under ``delegata._data`` (wheel / ``uv tool install``).
"""

from __future__ import annotations

import atexit
import os
from contextlib import ExitStack
from importlib import resources
from pathlib import Path

import yaml

_PACKAGE_DIR = Path(__file__).resolve().parent

DEFAULT_HOME = Path.home() / ".delegata"

STATE_DIR_NAMES = (
    "inbox",
    "work",
    "runs",
    "sessions",
    "traces",
    "drafts",
    "memory",
    "improvements",
    "logs",
)

LAYERED_DIR_NAMES = (
    "agents",
    "skills",
    "policies",
    "evals",
    "projects",
)

# Asset trees hatchling force-includes into ``delegata._data`` for wheels.
SHIPPED_DIR_NAMES = LAYERED_DIR_NAMES + ("examples",)

_bundle_stack: ExitStack | None = None
_bundle_root: Path | None = None


def _looks_like_checkout(root: Path) -> bool:
    """True when ``root`` is a Delegata source tree (not a bare site-packages)."""
    return (
        (root / "pyproject.toml").is_file()
        and (root / "delegata").is_dir()
        and (root / "agents").is_dir()
        and (root / "policies").is_dir()
    )


def detect_checkout_root() -> Path | None:
    """Return the git/source checkout root, or ``None`` for a wheel install."""
    candidate = _PACKAGE_DIR.parent
    if _looks_like_checkout(candidate):
        return candidate
    return None


def _bundled_defaults_root() -> Path:
    """Filesystem path to ``delegata._data`` (zip-safe via ``as_file``)."""
    global _bundle_stack, _bundle_root
    if _bundle_root is not None:
        return _bundle_root
    traversable = resources.files("delegata._data")
    stack = ExitStack()
    root = Path(stack.enter_context(resources.as_file(traversable)))
    if not (root / "agents").is_dir() or not (root / "policies").is_dir():
        stack.close()
        raise RuntimeError(
            "Packaged defaults are missing from delegata._data. "
            "Reinstall the wheel, or run from a source checkout."
        )
    atexit.register(stack.close)
    _bundle_stack = stack
    _bundle_root = root
    return root


def defaults_root() -> Path:
    """Root of shipped default assets (checkout or packaged ``_data``)."""
    checkout = detect_checkout_root()
    if checkout is not None:
        return checkout
    return _bundled_defaults_root()


def env_example_path(root: Path | None = None) -> Path:
    """Path to the shipped ``.env.example`` (checkout root or package data)."""
    base = root if root is not None else defaults_root()
    checkout_style = base / ".env.example"
    if checkout_style.is_file():
        return checkout_style
    return base / "dotenv.example"


# Snapshot at import for callers that still read these module attributes.
# Prefer ``detect_checkout_root()`` / ``defaults_root()`` for live resolution.
# Tests that simulate a wheel should patch those functions, not these names.
CHECKOUT_ROOT: Path | None = detect_checkout_root()
DEFAULTS_ROOT: Path = (
    CHECKOUT_ROOT if CHECKOUT_ROOT is not None else _PACKAGE_DIR / "_data"
)

# Historical names. In a checkout these are the repository root; in a wheel
# install they point at packaged defaults (not a git tree).
REPO_ROOT: Path = CHECKOUT_ROOT if CHECKOUT_ROOT is not None else DEFAULTS_ROOT
ROOT: Path = REPO_ROOT


def config_file() -> Path:
    """XDG config file that may set ``home:``."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "delegata" / "config.yaml"


def home_resolution() -> tuple[Path, str]:
    """Return ``(home, source)`` where source is ``env``, ``config``, or ``default``."""
    env = os.environ.get("DELEGATA_HOME", "").strip()
    if env:
        return Path(env).expanduser().resolve(), "env"

    cfg = config_file()
    if cfg.is_file():
        try:
            loaded = yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            loaded = {}
        if isinstance(loaded, dict):
            raw = loaded.get("home")
            if isinstance(raw, str) and raw.strip():
                return Path(raw).expanduser().resolve(), "config"

    return DEFAULT_HOME.expanduser().resolve(), "default"


def home_inside_repo(home: Path | None = None) -> bool:
    """True when home is the checkout/packaged defaults tree or inside it."""
    target = (home if home is not None else home_resolution()[0]).resolve()
    roots: list[Path] = []
    checkout = detect_checkout_root()
    if checkout is not None:
        roots.append(checkout.resolve())
    else:
        try:
            roots.append(defaults_root().resolve())
        except RuntimeError:
            return False
    return any(target == root or root in target.parents for root in roots)


def safe_relative(relative: str) -> str:
    """Normalize a relative path and reject traversal or absolute segments."""
    cleaned = relative.replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.lstrip("/")
    if not cleaned or cleaned == ".":
        raise ValueError(f"Unsafe relative path: {relative!r}")
    path = Path(cleaned)
    if path.is_absolute() or any(part in ("..", "") for part in path.parts):
        raise ValueError(f"Unsafe relative path: {relative!r}")
    return path.as_posix()


def path_under_root(root: Path, relative: str) -> Path:
    """Join ``relative`` under ``root``, resolving and refusing escape."""
    rel = safe_relative(relative)
    root_resolved = root.resolve()
    dest = (root_resolved / rel).resolve()
    if not dest.is_relative_to(root_resolved):
        raise ValueError(f"Path escapes {root}: {relative!r}")
    return dest


class Paths:
    """Active directories. Attributes may be replaced in tests.

    ``rebind()`` reads the current home. Call it after changing
    ``DELEGATA_HOME``. Tests do that from a fixture; library code keeps the
    directories the process was bound with so a test override is left intact.
    """

    # Declared so type checkers know these directories exist. The annotations
    # alone create no attributes; ``rebind()`` assigns them.
    repo: Path
    home: Path
    # State directories (under home).
    inbox: Path
    work: Path
    runs: Path
    sessions: Path
    traces: Path
    drafts: Path
    memory: Path
    improvements: Path
    logs: Path
    # Layered directories (shipped defaults, home overrides).
    agents: Path
    skills: Path
    policies: Path
    evals: Path
    projects: Path
    delegation_policy: Path

    def __init__(self) -> None:
        self.repo = defaults_root()
        self.home = DEFAULT_HOME
        self.rebind()

    def rebind(self) -> None:
        home = home_resolution()[0]
        self.home = home
        # Assigned explicitly (not via ``setattr`` in a loop) so type checkers
        # see that every directory declared above is initialised.
        self.inbox = home / "inbox"
        self.work = home / "work"
        self.runs = home / "runs"
        self.sessions = home / "sessions"
        self.traces = home / "traces"
        self.drafts = home / "drafts"
        self.memory = home / "memory"
        self.improvements = home / "improvements"
        self.logs = home / "logs"
        defaults = defaults_root()
        self.repo = defaults
        self.agents = defaults / "agents"
        self.skills = defaults / "skills"
        self.policies = defaults / "policies"
        self.evals = defaults / "evals"
        self.projects = defaults / "projects"
        self.delegation_policy = defaults / "policies" / "delegation.md"

    def _canonical(self, name: str) -> Path:
        if name in STATE_DIR_NAMES:
            return home_resolution()[0] / name
        if name in LAYERED_DIR_NAMES:
            return defaults_root() / name
        raise KeyError(name)

    def is_redirected(self, name: str) -> bool:
        """True when this directory was replaced (typically by a test)."""
        active = Path(getattr(self, name))
        try:
            return active.resolve() != self._canonical(name).resolve()
        except OSError:
            return True

    def resolve_layered(self, name: str, relative: str) -> Path:
        """File to read: redirected dir, else home override, else shipped default."""
        if name not in LAYERED_DIR_NAMES:
            raise KeyError(name)
        relative = safe_relative(relative)
        if self.is_redirected(name):
            return path_under_root(Path(getattr(self, name)), relative)
        home_root = self.home / name
        home_file = path_under_root(home_root, relative)
        if home_file.exists():
            return home_file
        return path_under_root(defaults_root() / name, relative)

    def iter_layered(self, name: str, pattern: str) -> list[Path]:
        """Files matching ``pattern``. Home entries override same relative paths."""
        if name not in LAYERED_DIR_NAMES:
            raise KeyError(name)
        if self.is_redirected(name):
            root = Path(getattr(self, name))
            if not root.exists():
                return []
            return sorted(p for p in root.glob(pattern) if p.is_file())

        found: dict[str, Path] = {}
        for root in (defaults_root() / name, self.home / name):
            if not root.is_dir():
                continue
            for path in root.glob(pattern):
                if path.is_file():
                    found[path.relative_to(root).as_posix()] = path
        return [found[key] for key in sorted(found)]

    def write_layered(self, name: str, relative: str) -> Path:
        """Where a new layered file is created. Redirected dirs win; else home."""
        if name not in LAYERED_DIR_NAMES:
            raise KeyError(name)
        if self.is_redirected(name):
            dest = path_under_root(Path(getattr(self, name)), relative)
        else:
            dest = path_under_root(self.home / name, relative)
        dest.parent.mkdir(parents=True, exist_ok=True)
        return dest

    def ensure(self, name: str) -> Path:
        path = Path(getattr(self, name))
        path.mkdir(parents=True, exist_ok=True)
        return path


PATHS = Paths()
