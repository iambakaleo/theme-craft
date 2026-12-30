"""Main Libadwaita window hosting the three-tab ``Adw.ViewStack``."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw  # noqa: E402

from theme_craft.core.service import ThemeCraftService  # noqa: E402
from theme_craft.core.store_api import ThemeStoreProvider  # noqa: E402
from theme_craft.ui.pages.import_security import (  # noqa: E402
    build_import_security_page,
)
from theme_craft.ui.pages.my_profiles import (  # noqa: E402
    build_my_profiles_page,
)
from theme_craft.ui.pages.theme_store import (  # noqa: E402
    build_theme_store_page,
)


class MainWindow(Adw.ApplicationWindow):
    """Primary window containing 'My Profiles', 'Store', and 'Security'."""

    def __init__(
        self,
        application: Adw.Application,
        service: ThemeCraftService,
        store_provider: ThemeStoreProvider | None = None,
    ) -> None:
        """Assemble the ``Adw.ToolbarView``, header switcher and stack.

        Args:
            application: Owning Libadwaita application.
            service: Facade instance for reading profiles and red lines.
            store_provider: Optional store provider override.
        """
        super().__init__(
            application=application,
            title="Theme Craft",
            default_width=840,
            default_height=600,
        )
        provider = (
            store_provider
            if store_provider is not None
            else service.store_provider
        )

        stack = Adw.ViewStack()
        stack.add_titled_with_icon(
            build_my_profiles_page(service),
            "my-profiles",
            "我的方案",
            "preferences-desktop-appearance-symbolic",
        )
        stack.add_titled_with_icon(
            build_theme_store_page(provider),
            "theme-store",
            "主题商店",
            "system-software-install-symbolic",
        )
        stack.add_titled_with_icon(
            build_import_security_page(service),
            "import-security",
            "导入与安全",
            "security-high-symbolic",
        )

        switcher = Adw.ViewSwitcher(
            stack=stack,
            policy=Adw.ViewSwitcherPolicy.WIDE,
        )
        header = Adw.HeaderBar(title_widget=switcher)

        toolbar_view = Adw.ToolbarView()
        toolbar_view.add_top_bar(header)
        toolbar_view.set_content(stack)
        self.set_content(toolbar_view)
