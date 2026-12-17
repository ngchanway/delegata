"""Shipped default assets for wheel installs.

In a source or editable checkout, layered defaults live next to the package
(``agents/``, ``policies/``, …). Hatchling copies those trees into this
package as wheel data (see ``[tool.hatch.build.targets.wheel.force-include]``
in ``pyproject.toml``). ``delegata.paths`` resolves them via
``importlib.resources`` when no checkout is present.
"""
