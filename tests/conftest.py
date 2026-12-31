"""Global host-isolation fixtures and profile factories for pytest."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

import pytest

from fakes import FakeSystemAdapter, RealSystemAccessError
from theme_craft.core.paths import AppPaths
from theme_craft.core.service import ThemeCraftService
from theme_craft.models import (
    AppearanceSettings,
    ColorScheme,
    DockPosition,
    DockSettings,
    FontSettings,
    Gtk4Assets,
    Gtk4Mode,
    LayoutSettings,
    ThemeProfile,
    WallpaperSettings,
)
from theme_craft.ui.i18n import LANG_ZH_CN, set_ui_language


@pytest.fixture(autouse=True)
def pin_default_ui_language() -> None:
    """Fix GUI language to ``zh_CN`` so tests are locale-deterministic."""
    set_ui_language(LANG_ZH_CN)


@pytest.fixture(autouse=True)
def isolate_host_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AppPaths:
    """Redirect HOME/XDG_*, scrub DBus, and block real subprocesses."""
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("THEME_CRAFT_GTK4_DIR", raising=False)
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    for proxy_var in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    ):
        monkeypatch.delenv(proxy_var, raising=False)

    def _forbid_subprocess(*args: object, **kwargs: object) -> NoReturn:
        del kwargs
        raise RealSystemAccessError(
            f"禁止在单元测试中调用真实 subprocess.run: {args!r}"
        )

    monkeypatch.setattr(
        "theme_craft.adapters.runner.subprocess.run",
        _forbid_subprocess,
    )
    return AppPaths.from_environment()


@pytest.fixture
def app_paths(isolate_host_environment: AppPaths) -> AppPaths:
    """Return the isolated :class:`AppPaths` rooted in ``tmp_path``."""
    return isolate_host_environment


@pytest.fixture
def fake_adapter() -> FakeSystemAdapter:
    """Return a fresh :class:`FakeSystemAdapter` with stock Ubuntu values."""
    return FakeSystemAdapter()


@pytest.fixture
def service(
    app_paths: AppPaths, fake_adapter: FakeSystemAdapter
) -> ThemeCraftService:
    """Return a :class:`ThemeCraftService` wired to ``tmp_path`` and fakes."""
    return ThemeCraftService(app_paths, fake_adapter)


def make_sample_profile(
    profile_id: str = "mac-light",
    *,
    name: str = "Mac 风格（浅色）",
    gtk4_mode: Gtk4Mode = Gtk4Mode.NONE,
    gtk4_entries: tuple[str, ...] = ("gtk.css", "gtk-dark.css", "assets"),
    extensions: tuple[str, ...] = (
        "dash-to-dock@micxgx.gmail.com",
        "user-theme@gnome-shell-extensions.gcampax.github.com",
    ),
    strict_restore: bool = False,
) -> ThemeProfile:
    """Construct a complete, valid :class:`ThemeProfile` for testing."""
    return ThemeProfile(
        profile_id=profile_id,
        name=name,
        description="示例主题方案",
        author="bakaLeo",
        version="1.0.0",
        strict_restore=strict_restore,
        appearance=AppearanceSettings(
            gtk_theme="WhiteSur-Light",
            icon_theme="WhiteSur",
            cursor_theme="WhiteSur-cursors",
            shell_theme="WhiteSur-Light",
            color_scheme=ColorScheme.PREFER_LIGHT,
            accent_color="blue",
            wallpaper=WallpaperSettings(
                uri="file:///usr/share/backgrounds/whitesur.jpg",
                uri_dark=None,
                options="zoom",
            ),
            fonts=FontSettings(
                interface="Inter 11",
                document="Inter 11",
                monospace="JetBrains Mono 12",
                titlebar="Inter Bold 11",
            ),
        ),
        layout=LayoutSettings(
            button_layout="close,minimize,maximize:",
            dock=DockSettings(
                position=DockPosition.BOTTOM,
                icon_size=44,
                extend_height=False,
                fixed=False,
                autohide=True,
            ),
        ),
        gtk4=Gtk4Assets(
            mode=gtk4_mode,
            source_dir="gtk-4.0",
            entries=gtk4_entries,
        ),
        extensions=extensions,
    )


def populate_gtk4_sources(
    profile_dir: Path,
    entries: Sequence[str] = ("gtk.css", "gtk-dark.css", "assets"),
    *,
    tag: str = "mac-light",
) -> Path:
    """Create sample GTK4 asset files inside ``<profile_dir>/gtk-4.0``."""
    gtk4_root = profile_dir / "gtk-4.0"
    gtk4_root.mkdir(parents=True, exist_ok=True)
    for name in entries:
        target = gtk4_root / name
        if name == "assets":
            target.mkdir(parents=True, exist_ok=True)
            (target / "close.svg").write_text(
                f"<svg><!-- {tag} --></svg>\n", encoding="utf-8"
            )
        else:
            target.write_text(
                f"/* {tag}: {name} */\nwindow {{ color: #111; }}\n",
                encoding="utf-8",
            )
    return gtk4_root
