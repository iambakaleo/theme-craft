"""GTK 4 / Libadwaita 1 user interface package for Theme Craft.

``gi`` is never imported at package import time so that headless
environments without PyGObject can safely import :mod:`theme_craft.ui`
and :mod:`theme_craft.ui.presenters`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from theme_craft.core.service import ThemeCraftService
from theme_craft.ui.presenters import (
    EmptyStateViewModel,
    ImportSecurityViewModel,
    MyProfilesViewModel,
    ProfileRowViewModel,
    StorePageViewModel,
    build_import_security_view,
    build_my_profiles_view,
    build_profile_rows,
    build_store_view,
)

__all__ = [
    "EmptyStateViewModel",
    "ImportSecurityViewModel",
    "MyProfilesViewModel",
    "ProfileRowViewModel",
    "StorePageViewModel",
    "build_import_security_view",
    "build_my_profiles_view",
    "build_profile_rows",
    "build_store_view",
    "run_gui",
]


def run_gui(
    argv: Sequence[str] | None = None,
    service_factory: Callable[
        [], ThemeCraftService
    ] = ThemeCraftService.create_default,
) -> int:
    """Import the GTK application lazily and run the main loop.

    Args:
        argv: Optional GTK argument vector.
        service_factory: Factory constructing :class:`ThemeCraftService`.

    Returns:
        GTK application exit status.
    """
    from theme_craft.ui.app import run_gui as _run_gui  # noqa: PLC0415

    return _run_gui(argv=argv, service_factory=service_factory)
