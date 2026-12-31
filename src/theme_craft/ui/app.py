"""Libadwaita application entry point supporting safe mode and file open."""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio  # noqa: E402

from theme_craft import APP_ID  # noqa: E402
from theme_craft.core.service import ThemeCraftService  # noqa: E402
from theme_craft.core.store_api import ThemeStoreProvider  # noqa: E402
from theme_craft.errors import ThemeCraftError, ValidationError  # noqa: E402
from theme_craft.ui.i18n import (  # noqa: E402
    DEFAULT_UI_LANGUAGE,
    set_ui_language,
    tr,
)
from theme_craft.ui.presenters import resolve_gui_launch_options  # noqa: E402
from theme_craft.ui.safe_window import SafeModeWindow  # noqa: E402
from theme_craft.ui.window import MainWindow  # noqa: E402

ServiceFactory = Callable[[], ThemeCraftService]


class ThemeCraftApplication(Adw.Application):
    """Libadwaita application supporting normal, file-open and safe modes."""

    def __init__(
        self,
        service_factory: ServiceFactory = ThemeCraftService.create_default,
        store_provider: ThemeStoreProvider | None = None,
        *,
        safe_mode: bool = False,
    ) -> None:
        """Initialise the application without connecting to a display yet.

        Args:
            service_factory: Factory building :class:`ThemeCraftService`.
            store_provider: Optional store provider override.
            safe_mode: Present :class:`SafeModeWindow` directly when ``True``.
        """
        base_flags = getattr(
            Gio.ApplicationFlags,
            "DEFAULT_FLAGS",
            Gio.ApplicationFlags.FLAGS_NONE,
        )
        if safe_mode:
            flags = base_flags | Gio.ApplicationFlags.NON_UNIQUE
        else:
            flags = base_flags | Gio.ApplicationFlags.HANDLES_OPEN
        super().__init__(application_id=APP_ID, flags=flags)
        self._service_factory = service_factory
        self._store_provider = store_provider
        self._safe_mode = safe_mode
        self._service: ThemeCraftService | None = None
        self.connect("open", self._on_open)
        self.connect("shutdown", self._on_shutdown)

    def _ensure_service(self) -> ThemeCraftService:
        """Instantiate :class:`ThemeCraftService` once and arm crash hooks."""
        if self._service is None:
            self._service = self._service_factory()
            self._service.install_crash_hooks()
            try:
                lang = self._service.get_settings().ui_language
            except ThemeCraftError:
                lang = DEFAULT_UI_LANGUAGE
            set_ui_language(lang)
        return self._service

    def _ensure_main_window(self) -> MainWindow:
        """Return the active :class:`MainWindow`, creating one if needed."""
        for win in self.get_windows():
            if isinstance(win, MainWindow):
                return win
        return MainWindow(
            application=self,
            service=self._ensure_service(),
            store_provider=self._store_provider,
        )

    def _switch_to_main_window(self) -> None:
        """Transition from :class:`SafeModeWindow` into :class:`MainWindow`."""
        safe_windows = [
            win
            for win in self.get_windows()
            if isinstance(win, SafeModeWindow)
        ]
        self._safe_mode = False
        main_win = self._ensure_main_window()
        main_win.present()
        for safe_win in safe_windows:
            safe_win.close()

    def do_activate(self) -> None:
        """Present either :class:`SafeModeWindow` or :class:`MainWindow`."""
        if self._safe_mode:
            active = self.props.active_window
            if active is None:
                active = SafeModeWindow(
                    application=self,
                    service=self._ensure_service(),
                    on_continue_normal=self._switch_to_main_window,
                )
            active.present()
            return

        main_win = self._ensure_main_window()
        main_win.present()

    def _on_open(
        self,
        _app: Gio.Application,
        files: Sequence[Gio.File],
        _n_files: int,
        _hint: str,
    ) -> None:
        """Handle ``.utheme.zip`` activation via read-only preflight dialog."""
        main_win = self._ensure_main_window()
        main_win.present()
        if not files:
            return
        local_path = files[0].get_path()
        if not local_path:
            err = ValidationError(
                tr("仅支持打开本地文件系统上的 .utheme.zip 归档包。")
            )
            main_win.ui_context.show_error(err)
            return
        main_win.open_package_for_preflight(Path(local_path))

    def _on_shutdown(self, _app: Gio.Application) -> None:
        """Restore global exception hooks cleanly when the app exits."""
        if self._service is not None:
            self._service.uninstall_crash_hooks()


def run_gui(
    argv: Sequence[str] | None = None,
    service_factory: ServiceFactory = ThemeCraftService.create_default,
    *,
    safe_mode: bool = False,
    archive_path: Path | str | None = None,
) -> int:
    """Create :class:`ThemeCraftApplication` and run its main loop.

    Args:
        argv: Optional GTK argument vector; defaults to ``[sys.argv[0]]`` (plus
            validated ``archive_path`` when opening a ``.utheme.zip`` file).
        service_factory: Factory building :class:`ThemeCraftService`.
        safe_mode: Launch :class:`SafeModeWindow` directly when ``True``.
        archive_path: Optional ``.utheme.zip`` file path to preflight on open.

    Returns:
        Process exit status returned by ``Gio.Application.run``.
    """
    options = resolve_gui_launch_options(
        safe_mode=safe_mode,
        archive_path=archive_path,
    )
    app = ThemeCraftApplication(
        service_factory=service_factory,
        safe_mode=options.safe_mode,
    )
    if argv is not None:
        gtk_argv = list(argv)
    elif options.archive_path is not None:
        gtk_argv = [sys.argv[0], str(options.archive_path)]
    else:
        gtk_argv = [sys.argv[0]]
    return int(app.run(gtk_argv))
