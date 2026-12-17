"""Delegata package."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("delegata")
except PackageNotFoundError:  # pragma: no cover - editable/dev edge case
    __version__ = "0.0.0"

__all__ = ["__version__"]
