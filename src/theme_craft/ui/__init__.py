"""GTK 4 / Libadwaita 1 user interface package for Theme Craft.

``gi`` is never imported at package import time so that headless
environments without PyGObject can safely import :mod:`theme_craft.ui`,
:mod:`theme_craft.ui.countdown`, and :mod:`theme_craft.ui.presenters`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from theme_craft.core.service import ThemeCraftService
from theme_craft.ui.countdown import (
    DEFAULT_ROLLBACK_SECONDS,
    CountdownPhase,
    CountdownSnapshot,
    RollbackCountdownController,
    should_prompt_rollback,
)
from theme_craft.ui.presenters import (
    COMPONENT_CHOICES,
    ComponentChoiceViewModel,
    DeleteConfirmationViewModel,
    EmptyStateViewModel,
    ErrorFeedback,
    ImportSecurityViewModel,
    MyProfilesViewModel,
    ProfileRowViewModel,
    SaveProfileRequest,
    StorePageViewModel,
    build_import_security_view,
    build_my_profiles_view,
    build_profile_rows,
    build_store_view,
    build_switch_options,
    ensure_profile_deletable,
    format_error_feedback,
    list_component_choices,
    prepare_delete_profile,
    summarize_selected_components,
    validate_save_profile_form,
)

__all__ = [
    "COMPONENT_CHOICES",
    "DEFAULT_ROLLBACK_SECONDS",
    "ComponentChoiceViewModel",
    "CountdownPhase",
    "CountdownSnapshot",
    "DeleteConfirmationViewModel",
    "EmptyStateViewModel",
    "ErrorFeedback",
    "ImportSecurityViewModel",
    "MyProfilesViewModel",
    "ProfileRowViewModel",
    "RollbackCountdownController",
    "SaveProfileRequest",
    "StorePageViewModel",
    "build_import_security_view",
    "build_my_profiles_view",
    "build_profile_rows",
    "build_store_view",
    "build_switch_options",
    "ensure_profile_deletable",
    "format_error_feedback",
    "list_component_choices",
    "prepare_delete_profile",
    "run_gui",
    "should_prompt_rollback",
    "summarize_selected_components",
    "validate_save_profile_form",
]


def run_gui(
    argv: Sequence[str] | None = None,
    service_factory: Callable[
        [], ThemeCraftService
    ] = ThemeCraftService.create_default,
    *,
    safe_mode: bool = False,
    archive_path: Path | str | None = None,
) -> int:
    """Import the GTK application lazily and run the main loop.

    Args:
        argv: Optional GTK argument vector.
        service_factory: Factory constructing :class:`ThemeCraftService`.
        safe_mode: Launch the minimal Safe Mode emergency window directly.
        archive_path: Optional ``.utheme.zip`` path to preflight on startup.

    Returns:
        GTK application exit status.
    """
    from theme_craft.ui.app import run_gui as _run_gui  # noqa: PLC0415

    return _run_gui(
        argv=argv,
        service_factory=service_factory,
        safe_mode=safe_mode,
        archive_path=archive_path,
    )
