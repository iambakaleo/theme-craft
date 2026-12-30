"""Libadwaita application entry point for Theme Craft."""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio  # noqa: E402

from theme_craft import APP_ID  # noqa: E402
from theme_craft.core.service import ThemeCraftService  # noqa: E402
from theme_craft.core.store_api import ThemeStoreProvider  # noqa: E402
from theme_craft.ui.window import MainWindow  # noqa: E402

ServiceFactory = Callable[[], ThemeCraftService]


class ThemeCraftApplication(Adw.Application):
    """Libadwaita application presenting :class:`MainWindow` on activation."""

    def __init__(
        self,
        service_factory: ServiceFactory = ThemeCraftService.create_default,
        store_provider: ThemeStoreProvider | None = None,
    ) -> None:
        """Initialise the application without connecting to a display yet.

        Args:
            service_factory: Factory building :class:`ThemeCraftService`.
            store_provider: Optional store provider override.
        """
        flags = getattr(
            Gio.ApplicationFlags,
            "DEFAULT_FLAGS",
            Gio.ApplicationFlags.FLAGS_NONE,
        )
        super().__init__(application_id=APP_ID, flags=flags)
        self._service_factory = service_factory
        self._store_provider = store_provider

    def do_activate(self) -> None:
        """Present the existing main window or create a new one."""
        window = self.props.active_window
        if window is None:
            service = self._service_factory()
            window = MainWindow(
                application=self,
                service=service,
                store_provider=self._store_provider,
            )
        window.present()


def run_gui(
    argv: Sequence[str] | None = None,
    service_factory: ServiceFactory = ThemeCraftService.create_default,
) -> int:
    """Create :class:`ThemeCraftApplication` and run its main loop.

    Args:
        argv: Optional GTK argument vector; defaults to ``[sys.argv[0]]`` so
            subcommand tokens like ``gui`` are not treated as file arguments.
        service_factory: Factory building :class:`ThemeCraftService`.

    Returns:
        Process exit status returned by ``Gio.Application.run``.
    """
    app = ThemeCraftApplication(service_factory=service_factory)
    gtk_argv = list(argv) if argv is not None else [sys.argv[0]]
    return int(app.run(gtk_argv))
