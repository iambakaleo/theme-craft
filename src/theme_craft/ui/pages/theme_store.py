"""'Theme Store' placeholder page backed by ThemeStoreProvider."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from theme_craft.core.store_api import (  # noqa: E402
    NullStoreProvider,
    ThemeStoreProvider,
)
from theme_craft.ui.presenters import build_store_view  # noqa: E402


def build_theme_store_page(
    provider: ThemeStoreProvider | None = None,
) -> Gtk.Widget:
    """Build the phase-one 'Theme Store' placeholder ``Adw.StatusPage``.

    Args:
        provider: Injected store provider; defaults to
            :class:`NullStoreProvider`.

    Returns:
        Root GTK widget for the store page.
    """
    active_provider = provider if provider is not None else NullStoreProvider()
    view = build_store_view(active_provider)
    return Adw.StatusPage(
        icon_name=view.placeholder.icon_name,
        title=view.placeholder.title,
        description=view.placeholder.description,
    )
