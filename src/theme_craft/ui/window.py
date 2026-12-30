"""Main Libadwaita window hosting ToastOverlay, Banner and ViewStack."""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw  # noqa: E402

from theme_craft.core.service import ThemeCraftService  # noqa: E402
from theme_craft.core.store_api import ThemeStoreProvider  # noqa: E402
from theme_craft.errors import ThemeCraftError  # noqa: E402
from theme_craft.models import ImportInspectionReport  # noqa: E402
from theme_craft.ui.context import UiContext  # noqa: E402
from theme_craft.ui.dialogs import (  # noqa: E402
    present_import_preflight_dialog,
)
from theme_craft.ui.pages.import_security import (  # noqa: E402
    build_import_security_page,
)
from theme_craft.ui.pages.my_profiles import (  # noqa: E402
    build_my_profiles_page,
)
from theme_craft.ui.pages.theme_store import (  # noqa: E402
    build_theme_store_page,
)
from theme_craft.ui.pages.tweaker import (  # noqa: E402
    build_tweaker_page,
)
from theme_craft.ui.presenters import (  # noqa: E402
    inspect_activated_package,
    validate_gui_archive_argument,
)


class MainWindow(Adw.ApplicationWindow):
    """Primary window containing 'My Profiles', 'Store', and 'Security'."""

    def __init__(
        self,
        application: Adw.Application,
        service: ThemeCraftService,
        store_provider: ThemeStoreProvider | None = None,
    ) -> None:
        """Assemble ToastOverlay, ToolbarView, progress banner and ViewStack.

        Args:
            application: Owning Libadwaita application.
            service: Facade instance for reading and switching profiles.
            store_provider: Optional store provider override.
        """
        super().__init__(
            application=application,
            title="Theme Craft",
            default_width=880,
            default_height=640,
        )

        self._toast_overlay = Adw.ToastOverlay()
        self._busy_banner = Adw.Banner(revealed=False)
        self._ctx = UiContext(
            service=service,
            parent_widget=self,
            toast_overlay=self._toast_overlay,
        )
        self._ctx.runner.subscribe_busy(self._on_busy_changed)

        stack = Adw.ViewStack()
        stack.add_titled_with_icon(
            build_my_profiles_page(service, ctx=self._ctx),
            "my-profiles",
            "我的方案",
            "preferences-desktop-appearance-symbolic",
        )
        stack.add_titled_with_icon(
            build_theme_store_page(
                store_provider, service=service, ctx=self._ctx
            ),
            "theme-store",
            "主题商店",
            "system-software-install-symbolic",
        )
        stack.add_titled_with_icon(
            build_import_security_page(service, ctx=self._ctx),
            "import-security",
            "导入与安全",
            "security-high-symbolic",
        )
        stack.add_titled_with_icon(
            build_tweaker_page(service, ctx=self._ctx),
            "tweaker",
            "微调与扩展",
            "applications-graphics-symbolic",
        )

        switcher = Adw.ViewSwitcher(
            stack=stack,
            policy=Adw.ViewSwitcherPolicy.WIDE,
        )
        header = Adw.HeaderBar(title_widget=switcher)

        toolbar_view = Adw.ToolbarView()
        toolbar_view.add_top_bar(header)
        toolbar_view.add_top_bar(self._busy_banner)
        toolbar_view.set_content(stack)

        self._toast_overlay.set_child(toolbar_view)
        self.set_content(self._toast_overlay)

    @property
    def ui_context(self) -> UiContext:
        """Shared coordination context used by child pages."""
        return self._ctx

    def open_package_for_preflight(self, raw_path: str | Path) -> None:
        """Validate ``raw_path`` and present the read-only preflight dialog.

        Never performs silent extraction or installation; the user must
        confirm explicitly inside the preflight report dialog.

        Args:
            raw_path: Candidate ``.utheme.zip`` file path from CLI or ``%f``.
        """
        try:
            checked_path = validate_gui_archive_argument(raw_path)
        except ThemeCraftError as error:
            self._ctx.show_error(error)
            return

        def _work() -> ImportInspectionReport:
            return inspect_activated_package(self._ctx.service, checked_path)

        def _done(report: ImportInspectionReport) -> None:
            present_import_preflight_dialog(self._ctx, report)

        self._ctx.run_task(
            f"正在安全预检「{checked_path.name}」",
            _work,
            on_done=_done,
        )

    def _on_busy_changed(self, is_busy: bool, label: str) -> None:
        """Reveal or hide the top progress banner during background tasks."""
        if is_busy:
            self._busy_banner.set_title(f"{label}，请稍候…")
            self._busy_banner.set_revealed(True)
            return
        self._busy_banner.set_revealed(False)
