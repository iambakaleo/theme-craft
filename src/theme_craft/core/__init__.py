"""Core logic: validation, persistence and the transactional switcher.

Public names are exported lazily (PEP 562). Eager imports here would
create an import cycle, because :mod:`theme_craft.adapters.runner`
imports the leaf module :mod:`theme_craft.core.constants`, which loads
this package first.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from theme_craft.core.backup import NativeBaselineManager
    from theme_craft.core.gtk4_manager import Gtk4Manager
    from theme_craft.core.paths import AppPaths
    from theme_craft.core.profile_store import ProfileStore
    from theme_craft.core.service import ThemeCraftService
    from theme_craft.core.state_store import StateStore
    from theme_craft.core.store_api import (
        NullStoreProvider,
        StoreItem,
        ThemeStoreProvider,
    )
    from theme_craft.core.switcher import ThemeSwitcher

_EXPORTS: dict[str, str] = {
    "AppPaths": "theme_craft.core.paths",
    "Gtk4Manager": "theme_craft.core.gtk4_manager",
    "NativeBaselineManager": "theme_craft.core.backup",
    "NullStoreProvider": "theme_craft.core.store_api",
    "ProfileStore": "theme_craft.core.profile_store",
    "StateStore": "theme_craft.core.state_store",
    "StoreItem": "theme_craft.core.store_api",
    "ThemeCraftService": "theme_craft.core.service",
    "ThemeStoreProvider": "theme_craft.core.store_api",
    "ThemeSwitcher": "theme_craft.core.switcher",
}

__all__ = [
    "AppPaths",
    "Gtk4Manager",
    "NativeBaselineManager",
    "NullStoreProvider",
    "ProfileStore",
    "StateStore",
    "StoreItem",
    "ThemeCraftService",
    "ThemeStoreProvider",
    "ThemeSwitcher",
]


def __getattr__(name: str) -> object:
    """Import an exported name on first access.

    Args:
        name: Attribute requested from ``theme_craft.core``.

    Returns:
        The exported object.

    Raises:
        AttributeError: If ``name`` is not exported.
    """
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(module_name), name)
