"""Deterministic builder and verifier for the built-in curated store catalog.

All three built-in community packages are pure declarative ``.utheme.zip``
archives (``manifest.json`` + ``gtk-4.0/gtk.css``) containing zero scripts,
zero executables, and extension UUIDs drawn exclusively from the 12-item
``MANAGED_EXTENSIONS`` whitelist.
"""

from __future__ import annotations

import hmac
import json
import os
import stat
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

from theme_craft.core.constants import (
    CATALOG_INDEX_FILE_NAME,
    CATALOG_SCHEMA_VERSION,
    MANAGED_EXTENSION_UUIDS,
    MANIFEST_FILE_NAME,
    MAX_CATALOG_BYTES,
    PACKAGE_EXTENSION,
)
from theme_craft.core.fs import atomic_write_json, file_sha256, read_json
from theme_craft.core.manifest import serialize_profile, validate_profile
from theme_craft.core.validation import resolve_inside
from theme_craft.errors import (
    CatalogError,
    ChecksumMismatchError,
    ManifestError,
)
from theme_craft.models.enums import ColorScheme, DockPosition, Gtk4Mode
from theme_craft.models.profile import Gtk4Assets, ThemeProfile
from theme_craft.models.settings import (
    AppearanceSettings,
    DockSettings,
    FontSettings,
    LayoutSettings,
    WallpaperSettings,
)
from theme_craft.models.store import StoreItem

_FIXED_TIMESTAMP = "2026-01-01T00:00:00+00:00"
_FIXED_ZIP_DATETIME = (2026, 1, 1, 0, 0, 0)
_UNIX_SYSTEM = 3
_ZIP_REGULAR_FILE_ATTR = (stat.S_IFREG | 0o644) << 16


@dataclass(frozen=True, slots=True)
class CuratedPackageSpec:
    """Complete deterministic specification of one built-in curated package.

    Attributes:
        profile: Validated declarative :class:`ThemeProfile`.
        tags: Store filter tags for ``index.json``.
        gtk4_css: Safe declarative GTK4 CSS stylesheet bundled in the package.
    """

    profile: ThemeProfile
    tags: tuple[str, ...]
    gtk4_css: str


CURATED_SPECS: tuple[CuratedPackageSpec, ...] = (
    CuratedPackageSpec(
        profile=ThemeProfile(
            profile_id="macos-glass",
            name="macOS 玻璃风",
            description=(
                "窗口按钮移至左上角，搭配底部居中浮动 Dock、"
                "清爽浅色视觉与通透圆角毛玻璃观感。"
            ),
            author="Theme Craft Community",
            version="1.0.0",
            created_at=_FIXED_TIMESTAMP,
            updated_at=_FIXED_TIMESTAMP,
            appearance=AppearanceSettings(
                gtk_theme="Yaru-blue",
                icon_theme="Yaru-blue",
                cursor_theme="Yaru",
                shell_theme="Yaru",
                color_scheme=ColorScheme.PREFER_LIGHT,
                accent_color="blue",
                wallpaper=WallpaperSettings(options="zoom"),
                fonts=FontSettings(
                    interface="Ubuntu Sans 11",
                    document="Sans 11",
                    monospace="Ubuntu Sans Mono 12",
                    titlebar="Ubuntu Sans Bold 11",
                ),
            ),
            layout=LayoutSettings(
                button_layout="close,minimize,maximize:",
                dock=DockSettings(
                    position=DockPosition.BOTTOM,
                    icon_size=48,
                    extend_height=False,
                    fixed=True,
                    autohide=False,
                ),
            ),
            gtk4=Gtk4Assets(
                mode=Gtk4Mode.COPY,
                source_dir="gtk-4.0",
                entries=("gtk.css",),
            ),
            extensions=(
                "ubuntu-dock@ubuntu.com",
                "user-theme@gnome-shell-extensions.gcampax.github.com",
                "blur-my-shell@aunetx",
                "rounded-window-corners@fxgn",
            ),
        ),
        tags=("macos", "light", "glass", "dock"),
        gtk4_css=(
            "/* Theme Craft Curated: macOS Glass (declarative CSS) */\n"
            ".theme-craft-curated-macos-glass {\n"
            "  border-radius: 12px;\n"
            "}\n"
        ),
    ),
    CuratedPackageSpec(
        profile=ThemeProfile(
            profile_id="win11-fluent",
            name="Win11 顺手风",
            description=(
                "保留右上角经典窗口控制按钮，采用底部通栏任务栏面板、"
                "圆润清晰默认配色与分屏平铺布局。"
            ),
            author="Theme Craft Community",
            version="1.0.0",
            created_at=_FIXED_TIMESTAMP,
            updated_at=_FIXED_TIMESTAMP,
            appearance=AppearanceSettings(
                gtk_theme="Yaru",
                icon_theme="Yaru",
                cursor_theme="Yaru",
                shell_theme="Yaru",
                color_scheme=ColorScheme.DEFAULT,
                accent_color="blue",
                wallpaper=WallpaperSettings(options="zoom"),
                fonts=FontSettings(
                    interface="Ubuntu Sans 11",
                    document="Sans 11",
                    monospace="Ubuntu Sans Mono 12",
                    titlebar="Ubuntu Sans Bold 11",
                ),
            ),
            layout=LayoutSettings(
                button_layout=":minimize,maximize,close",
                dock=DockSettings(
                    position=DockPosition.BOTTOM,
                    icon_size=40,
                    extend_height=True,
                    fixed=True,
                    autohide=False,
                ),
            ),
            gtk4=Gtk4Assets(
                mode=Gtk4Mode.COPY,
                source_dir="gtk-4.0",
                entries=("gtk.css",),
            ),
            extensions=(
                "ubuntu-dock@ubuntu.com",
                "arcmenu@arcmenu.com",
                "tilingshell@ferrarodomenico.com",
                "rounded-window-corners@fxgn",
            ),
        ),
        tags=("windows", "fluent", "light", "panel"),
        gtk4_css=(
            "/* Theme Craft Curated: Win11 Fluent (declarative CSS) */\n"
            ".theme-craft-curated-win11-fluent {\n"
            "  border-radius: 8px;\n"
            "}\n"
        ),
    ),
    CuratedPackageSpec(
        profile=ThemeProfile(
            profile_id="geek-dark",
            name="极客暗黑风",
            description=(
                "专注编程与终端阅读的深色模式（Yaru-dark），搭配左侧紧凑自动"
                "隐藏 Dock、清晰等宽代码字体与无干扰极简界面。"
            ),
            author="Theme Craft Community",
            version="1.0.0",
            created_at=_FIXED_TIMESTAMP,
            updated_at=_FIXED_TIMESTAMP,
            appearance=AppearanceSettings(
                gtk_theme="Yaru-dark",
                icon_theme="Yaru-dark",
                cursor_theme="Yaru",
                shell_theme="Yaru-dark",
                color_scheme=ColorScheme.PREFER_DARK,
                accent_color="slate",
                wallpaper=WallpaperSettings(options="zoom"),
                fonts=FontSettings(
                    interface="Ubuntu Sans 11",
                    document="Ubuntu Sans 11",
                    monospace="Ubuntu Sans Mono 13",
                    titlebar="Ubuntu Sans Bold 11",
                ),
            ),
            layout=LayoutSettings(
                button_layout=":minimize,maximize,close",
                dock=DockSettings(
                    position=DockPosition.LEFT,
                    icon_size=36,
                    extend_height=False,
                    fixed=False,
                    autohide=True,
                ),
            ),
            gtk4=Gtk4Assets(
                mode=Gtk4Mode.COPY,
                source_dir="gtk-4.0",
                entries=("gtk.css",),
            ),
            extensions=(
                "ubuntu-dock@ubuntu.com",
                "just-perfection-desktop@just-perfection",
            ),
        ),
        tags=("dark", "geek", "minimal", "coding"),
        gtk4_css=(
            "/* Theme Craft Curated Profile: Geek Dark (declarative CSS) */\n"
            ".theme-craft-curated-geek-dark {\n"
            "  border-radius: 6px;\n"
            "}\n"
        ),
    ),
)


def builtin_catalog_dir() -> Path:
    """Return the package directory storing built-in catalog data."""
    return Path(__file__).resolve().parent.parent / "data" / "catalog"


def _deterministic_zip_info(arcname: str) -> zipfile.ZipInfo:
    """Create a reproducible ``0o644`` regular-file ``ZipInfo`` record."""
    info = zipfile.ZipInfo(filename=arcname, date_time=_FIXED_ZIP_DATETIME)
    info.create_system = _UNIX_SYSTEM
    info.external_attr = _ZIP_REGULAR_FILE_ATTR
    info.compress_type = zipfile.ZIP_DEFLATED
    return info


def _write_curated_package(spec: CuratedPackageSpec, output_dir: Path) -> Path:
    """Validate ``spec`` and write ``<id>.utheme.zip`` deterministically."""
    profile = spec.profile
    if not set(profile.extensions) <= MANAGED_EXTENSION_UUIDS:
        raise ManifestError(f"精选方案包含非托管扩展：{profile.profile_id}")
    validate_profile(profile).raise_if_invalid(ManifestError)

    archive_name = f"{profile.profile_id}{PACKAGE_EXTENSION}"
    output_path = output_dir / archive_name
    manifest_bytes = (
        json.dumps(serialize_profile(profile), ensure_ascii=False, indent=2)
        + "\n"
    ).encode("utf-8")
    css_bytes = spec.gtk4_css.encode("utf-8")

    output_dir.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(  # noqa: SIM115 - closed below
        mode="wb",
        dir=output_dir,
        prefix=f".{archive_name}.",
        suffix=".tmp",
        delete=False,
    )
    temp_path = Path(handle.name)
    try:
        with handle:
            with zipfile.ZipFile(
                handle, mode="w", compression=zipfile.ZIP_DEFLATED
            ) as zf:
                zf.writestr(
                    _deterministic_zip_info("gtk-4.0/gtk.css"), css_bytes
                )
                zf.writestr(
                    _deterministic_zip_info(MANIFEST_FILE_NAME),
                    manifest_bytes,
                )
            handle.flush()
            os.fsync(handle.fileno())
        temp_path.replace(output_path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    return output_path


def build_builtin_catalog(
    output_dir: Path | None = None,
) -> dict[str, object]:
    """Generate the three curated ``.utheme.zip`` files and ``index.json``.

    Args:
        output_dir: Target catalog directory; defaults to
            :func:`builtin_catalog_dir`.

    Returns:
        The generated ``index.json`` dictionary payload.
    """
    target_dir = builtin_catalog_dir() if output_dir is None else output_dir
    themes_payload: list[dict[str, object]] = []
    for spec in CURATED_SPECS:
        archive_path = _write_curated_package(spec, target_dir)
        profile = spec.profile
        themes_payload.append(
            {
                "id": profile.profile_id,
                "name": profile.name,
                "description": profile.description,
                "author": profile.author,
                "version": profile.version,
                "tags": list(spec.tags),
                "size_bytes": archive_path.stat().st_size,
                "sha256": file_sha256(archive_path),
                "download_url": archive_path.name,
            }
        )
    catalog_data: dict[str, object] = {
        "schema_version": CATALOG_SCHEMA_VERSION,
        "generated_at": _FIXED_TIMESTAMP,
        "themes": themes_payload,
    }
    atomic_write_json(target_dir / CATALOG_INDEX_FILE_NAME, catalog_data)
    return catalog_data


def verify_builtin_catalog(
    catalog_dir: Path | None = None,
) -> tuple[StoreItem, ...]:
    """Verify every built-in archive matches ``index.json`` size and SHA-256.

    Args:
        catalog_dir: Directory containing ``index.json`` and archives;
            defaults to :func:`builtin_catalog_dir`.

    Returns:
        Tuple of verified :class:`StoreItem` entries.

    Raises:
        CatalogError: If ``index.json`` or any archive is missing/malformed.
        ChecksumMismatchError: If any archive SHA-256 disagrees with index.
    """
    from theme_craft.core.store import parse_store_catalog  # noqa: PLC0415

    target_dir = builtin_catalog_dir() if catalog_dir is None else catalog_dir
    index_path = target_dir / CATALOG_INDEX_FILE_NAME
    try:
        raw = read_json(index_path, MAX_CATALOG_BYTES)
    except ManifestError as error:
        raise CatalogError(f"无法读取内置精选目录：{error}") from error

    items = parse_store_catalog(raw, allow_relative_urls=True)
    for item in items:
        archive_path = resolve_inside(target_dir, item.download_url)
        if not archive_path.is_file():
            raise CatalogError(f"缺少内置精选主题包：{archive_path.name}")
        actual_size = archive_path.stat().st_size
        if actual_size != item.size_bytes:
            raise CatalogError(
                f"内置主题包 {item.item_id!r} 大小不一致："
                f"期望 {item.size_bytes}，实际 {actual_size}"
            )
        actual_hash = file_sha256(archive_path)
        if not hmac.compare_digest(actual_hash, item.sha256.lower()):
            raise ChecksumMismatchError(
                f"内置主题包 {item.item_id!r} SHA-256 不匹配："
                f"期望 {item.sha256}，实际 {actual_hash}"
            )
    return items
