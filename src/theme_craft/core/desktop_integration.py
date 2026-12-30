"""User-level XDG desktop launcher, SVG icon and Shared MIME Info installer.

All operations stay strictly inside ``paths.xdg_data_home``
(``$XDG_DATA_HOME``, defaulting to ``~/.local/share``) without ever touching
system directories such as ``/usr/share`` or elevating privileges.
"""

from __future__ import annotations

import contextlib
import shutil
import sys
from pathlib import Path

from theme_craft.adapters.base import CommandRunner
from theme_craft.adapters.runner import SubprocessRunner
from theme_craft.core.constants import (
    DESKTOP_FILE_NAME,
    DESKTOP_ICON_FILE_NAME,
    DESKTOP_TEMPLATE_NAME,
    MIME_PACKAGE_FILE_NAME,
)
from theme_craft.core.fs import atomic_write_text
from theme_craft.core.paths import AppPaths
from theme_craft.core.validation import resolve_inside
from theme_craft.errors import (
    AdapterError,
    SafetyViolationError,
    ValidationError,
)
from theme_craft.models.desktop import (
    DesktopIntegrationReport,
    DesktopIntegrationStatus,
)

_EXEC_PLACEHOLDER = "@EXEC@"
_MIN_PRINTABLE_CHAR = 32
_SYSTEM_PREFIXES: tuple[Path, ...] = (
    Path("/usr"),
    Path("/etc"),
    Path("/bin"),
    Path("/sbin"),
    Path("/lib"),
)
_PRUNABLE_REL_DIRS: tuple[str, ...] = (
    "mime/packages",
    "mime",
    "applications",
    "icons/hicolor/scalable/apps",
    "icons/hicolor/scalable",
    "icons/hicolor",
    "icons",
)


def desktop_assets_dir() -> Path:
    """Return the bundled package directory containing desktop assets."""
    return Path(__file__).resolve().parent.parent / "data" / "desktop"


def _ensure_safe_xdg_data_home(xdg_data_home: Path) -> Path:
    """Ensure ``xdg_data_home`` is absolute and outside system prefixes."""
    if not xdg_data_home.is_absolute():
        raise SafetyViolationError(
            f"XDG_DATA_HOME 必须是绝对路径：{xdg_data_home}"
        )
    resolved = xdg_data_home.resolve(strict=False)
    if resolved == Path("/"):
        raise SafetyViolationError("禁止将根目录作为 XDG_DATA_HOME 目标")
    for prefix in _SYSTEM_PREFIXES:
        if resolved == prefix or prefix in resolved.parents:
            raise SafetyViolationError(
                f"桌面集成仅允许写入用户态 XDG_DATA_HOME，拒绝触碰系统目录："
                f"{resolved}"
            )
    return xdg_data_home


def _target_files(xdg_data_home: Path) -> tuple[Path, Path, Path]:
    """Return ``(desktop_file, icon_file, mime_file)`` inside XDG_DATA_HOME."""
    _ensure_safe_xdg_data_home(xdg_data_home)
    desktop_file = resolve_inside(
        xdg_data_home, f"applications/{DESKTOP_FILE_NAME}"
    )
    icon_file = resolve_inside(
        xdg_data_home,
        f"icons/hicolor/scalable/apps/{DESKTOP_ICON_FILE_NAME}",
    )
    mime_file = resolve_inside(
        xdg_data_home, f"mime/packages/{MIME_PACKAGE_FILE_NAME}"
    )
    return desktop_file, icon_file, mime_file


def _quote_desktop_token(token: str) -> str:
    """Quote an executable path token according to the Desktop Entry Spec."""
    needs_quotes = any(ch in token for ch in (" ", "\t", '"', "'", "\\"))
    if not needs_quotes:
        return token
    escaped = token.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def resolve_theme_craft_exec(exec_path: str | Path | None = None) -> str:
    """Resolve and validate the ``theme-craft`` command token for ``Exec=``.

    Args:
        exec_path: Optional explicit executable path override.

    Returns:
        Safe command token suitable for ``Exec=<exec> gui %f``.

    Raises:
        ValidationError: If ``exec_path`` is empty or contains control chars.
    """
    if exec_path is not None:
        cleaned = str(exec_path).strip()
        if not cleaned or any(ord(ch) < _MIN_PRINTABLE_CHAR for ch in cleaned):
            raise ValidationError(
                "可执行文件路径不能为空，且不能包含换行或控制字符。"
            )
        return _quote_desktop_token(cleaned)

    venv_candidate = Path(sys.executable).resolve().parent / "theme-craft"
    if venv_candidate.is_file():
        return _quote_desktop_token(str(venv_candidate))

    argv0 = Path(sys.argv[0]) if sys.argv else None
    if argv0 is not None and argv0.name == "theme-craft" and argv0.is_file():
        return _quote_desktop_token(str(argv0.resolve()))

    found = shutil.which("theme-craft")
    if found:
        return _quote_desktop_token(str(Path(found).resolve()))

    py_token = _quote_desktop_token(str(Path(sys.executable).resolve()))
    return f"{py_token} -m theme_craft"


def render_desktop_entry(exec_command: str) -> str:
    """Render the bundled ``.desktop.in`` template with ``exec_command``.

    Args:
        exec_command: Validated executable command token.

    Returns:
        Rendered ``.desktop`` file text ending with a newline.
    """
    template_path = desktop_assets_dir() / DESKTOP_TEMPLATE_NAME
    template = template_path.read_text(encoding="utf-8")
    rendered = template.replace(_EXEC_PLACEHOLDER, exec_command)
    return rendered if rendered.endswith("\n") else f"{rendered}\n"


def _extract_registered_exec(desktop_file: Path) -> str | None:
    """Extract the configured executable command from an installed launcher."""
    if not desktop_file.is_file() or desktop_file.is_symlink():
        return None
    try:
        lines = desktop_file.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    for raw_line in lines:
        stripped = raw_line.strip()
        if stripped.startswith("[") and stripped != "[Desktop Entry]":
            break
        if stripped.startswith("Exec="):
            value = stripped[len("Exec=") :].strip()
            for suffix in (" gui %f", " gui"):
                if value.endswith(suffix):
                    return value[: -len(suffix)].strip()
            return value
    return None


def get_desktop_integration_status(
    paths: AppPaths,
) -> DesktopIntegrationStatus:
    """Inspect user-level XDG desktop integration state without mutations.

    Args:
        paths: Application XDG directory paths.

    Returns:
        :class:`DesktopIntegrationStatus` snapshot.
    """
    xdg_data_home = paths.xdg_data_home
    desktop_file, icon_file, mime_file = _target_files(xdg_data_home)
    desktop_ok = desktop_file.is_file() and not desktop_file.is_symlink()
    icon_ok = icon_file.is_file() and not icon_file.is_symlink()
    mime_ok = mime_file.is_file() and not mime_file.is_symlink()
    return DesktopIntegrationStatus(
        xdg_data_home=xdg_data_home,
        desktop_file=desktop_file,
        icon_file=icon_file,
        mime_file=mime_file,
        desktop_installed=desktop_ok,
        icon_installed=icon_ok,
        mime_installed=mime_ok,
        exec_path=_extract_registered_exec(desktop_file),
    )


def _refresh_one_database(
    runner: CommandRunner,
    label: str,
    argv: list[str],
    updated: list[str],
    warnings: list[str],
) -> None:
    """Run one desktop/MIME cache update command, degrading to warnings."""
    try:
        result = runner.run(argv)
    except AdapterError as error:
        warnings.append(f"跳过刷新 {label} 数据库（工具不可用）：{error}")
        return
    if not result.succeeded:
        detail = result.stderr.strip() or f"退出码 {result.returncode}"
        warnings.append(f"刷新 {label} 数据库未成功：{detail}")
        return
    updated.append(label)


def _refresh_databases(
    xdg_data_home: Path,
    runner: CommandRunner | None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Refresh user MIME and desktop databases when target folders exist."""
    active_runner = runner if runner is not None else SubprocessRunner()
    updated: list[str] = []
    warnings: list[str] = []
    mime_dir = xdg_data_home / "mime"
    if mime_dir.is_dir():
        _refresh_one_database(
            active_runner,
            "mime",
            ["update-mime-database", str(mime_dir)],
            updated,
            warnings,
        )
    apps_dir = xdg_data_home / "applications"
    if apps_dir.is_dir():
        _refresh_one_database(
            active_runner,
            "desktop",
            ["update-desktop-database", str(apps_dir)],
            updated,
            warnings,
        )
    return tuple(updated), tuple(warnings)


def install_desktop_integration(
    paths: AppPaths,
    *,
    exec_path: str | Path | None = None,
    update_databases: bool = True,
    dry_run: bool = False,
    runner: CommandRunner | None = None,
) -> DesktopIntegrationReport:
    """Install user-level SVG icon, ``.desktop`` entry and MIME XML.

    Args:
        paths: Application XDG paths (uses ``paths.xdg_data_home``).
        exec_path: Optional executable path override for ``Exec=``.
        update_databases: Refresh MIME and desktop caches after writing.
        dry_run: Compute planned writes without modifying disk or caches.
        runner: Optional argument-list command runner for database updates.

    Returns:
        :class:`DesktopIntegrationReport` summarizing the operation.
    """
    xdg_data_home = paths.xdg_data_home
    desktop_file, icon_file, mime_file = _target_files(xdg_data_home)
    exec_cmd = resolve_theme_craft_exec(exec_path)
    assets_dir = desktop_assets_dir()
    svg_text = (assets_dir / DESKTOP_ICON_FILE_NAME).read_text(
        encoding="utf-8"
    )
    mime_text = (assets_dir / MIME_PACKAGE_FILE_NAME).read_text(
        encoding="utf-8"
    )
    desktop_text = render_desktop_entry(exec_cmd)
    planned = (icon_file, desktop_file, mime_file)

    if dry_run:
        return DesktopIntegrationReport(
            action="install",
            dry_run=True,
            status=get_desktop_integration_status(paths),
            exec_command=exec_cmd,
            written_files=planned,
        )

    atomic_write_text(icon_file, svg_text)
    atomic_write_text(desktop_file, desktop_text)
    atomic_write_text(mime_file, mime_text)

    updated: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    if update_databases:
        updated, warnings = _refresh_databases(xdg_data_home, runner)

    return DesktopIntegrationReport(
        action="install",
        dry_run=False,
        status=get_desktop_integration_status(paths),
        exec_command=exec_cmd,
        written_files=planned,
        updated_databases=updated,
        warnings=warnings,
    )


def _prune_empty_dirs(xdg_data_home: Path) -> None:
    """Remove empty leaf directories under ``xdg_data_home`` safely."""
    for rel in _PRUNABLE_REL_DIRS:
        candidate = resolve_inside(xdg_data_home, rel)
        if candidate.is_dir() and not candidate.is_symlink():
            with contextlib.suppress(OSError):
                candidate.rmdir()


def uninstall_desktop_integration(
    paths: AppPaths,
    *,
    update_databases: bool = True,
    dry_run: bool = False,
    runner: CommandRunner | None = None,
) -> DesktopIntegrationReport:
    """Remove user-level Theme Craft launcher, icon and MIME association.

    Args:
        paths: Application XDG paths (uses ``paths.xdg_data_home``).
        update_databases: Refresh MIME and desktop caches after removal.
        dry_run: Compute planned removals without modifying disk or caches.
        runner: Optional argument-list command runner for database updates.

    Returns:
        :class:`DesktopIntegrationReport` summarizing removed files.
    """
    before = get_desktop_integration_status(paths)
    present = tuple(
        target
        for target, exists in (
            (before.desktop_file, before.desktop_installed),
            (before.icon_file, before.icon_installed),
            (before.mime_file, before.mime_installed),
        )
        if exists
    )
    if dry_run:
        return DesktopIntegrationReport(
            action="uninstall",
            dry_run=True,
            status=before,
            removed_files=present,
        )

    for target in present:
        target.unlink(missing_ok=True)

    updated: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    if update_databases and present:
        updated, warnings = _refresh_databases(before.xdg_data_home, runner)
    _prune_empty_dirs(before.xdg_data_home)

    return DesktopIntegrationReport(
        action="uninstall",
        dry_run=False,
        status=get_desktop_integration_status(paths),
        removed_files=present,
        updated_databases=updated,
        warnings=warnings,
    )
