"""GTK 4 / Libadwaita pages rendered inside the main ``Adw.ViewStack``."""

from __future__ import annotations

__all__ = [
    "build_import_security_page",
    "build_my_profiles_page",
    "build_theme_store_page",
    "build_tweaker_page",
]


def __getattr__(name: str) -> object:
    """Lazily resolve page builders so ``pages`` imports stay lightweight."""
    if name == "build_my_profiles_page":
        from theme_craft.ui.pages.my_profiles import (  # noqa: PLC0415
            build_my_profiles_page,
        )

        return build_my_profiles_page
    if name == "build_theme_store_page":
        from theme_craft.ui.pages.theme_store import (  # noqa: PLC0415
            build_theme_store_page,
        )

        return build_theme_store_page
    if name == "build_import_security_page":
        from theme_craft.ui.pages.import_security import (  # noqa: PLC0415
            build_import_security_page,
        )

        return build_import_security_page
    if name == "build_tweaker_page":
        from theme_craft.ui.pages.tweaker import (  # noqa: PLC0415
            build_tweaker_page,
        )

        return build_tweaker_page
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
