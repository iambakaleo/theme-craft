#!/usr/bin/env python3
"""Rootless Debian ``.deb`` staging and package builder for Theme Craft.

Uses only the Python 3.10+ standard library and invokes ``dpkg-deb
--root-owner-group --build`` without shell interpolation or privilege
elevation. Pass ``--stage-only`` in CI environments without ``dpkg-deb`` to
produce and inspect the complete Debian directory tree.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

PACKAGE_NAME = "theme-craft"
APP_ID = "io.github.iambakaleo.ThemeCraft"
DESKTOP_FILE_NAME = f"{APP_ID}.desktop"
DESKTOP_TEMPLATE_NAME = f"{APP_ID}.desktop.in"
ICON_FILE_NAME = f"{APP_ID}.svg"
MIME_FILE_NAME = "theme-craft-mime.xml"
SYSTEM_EXEC_PATH = "/usr/bin/theme-craft"
VERSION_PATTERN = re.compile(r"[0-9][0-9A-Za-z.+~-]*")

LAUNCHER_SCRIPT = """#!/usr/bin/python3
\"\"\"System command-line launcher for Theme Craft.\"\"\"

import sys

from theme_craft.cli.main import main

if __name__ == "__main__":
    raise SystemExit(main())
"""

COPYRIGHT_TEXT = """Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: theme-craft
Source: https://github.com/iambakaleo/theme-craft

Files: *
Copyright: 2026 bakaLeo <289225478+iambakaleo@users.noreply.github.com>
License: GPL-3.0+
"""


@dataclass(frozen=True, slots=True)
class DebBuildResult:
    """Summary of a staged or built Debian package artifact.

    Attributes:
        package_name: Debian binary package name.
        version: Resolved package version string.
        stage_dir: Root of the staged Debian filesystem tree.
        deb_path: Built ``.deb`` archive path (``None`` in ``--stage-only``).
        installed_size_kib: Computed ``Installed-Size`` in KiB.
        checksum_path: Generated ``.sha256`` file path when enabled.
    """

    package_name: str
    version: str
    stage_dir: Path
    deb_path: Path | None
    installed_size_kib: int
    checksum_path: Path | None = None


def repo_root() -> Path:
    """Return the repository root containing ``src/theme_craft``."""
    return Path(__file__).resolve().parent.parent


def read_project_version(root: Path | None = None) -> str:
    """Extract ``__version__`` from ``src/theme_craft/__init__.py`` via AST.

    Args:
        root: Optional repository root directory override.

    Returns:
        Validated Debian-compatible version string.

    Raises:
        ValueError: If ``__version__`` cannot be parsed or is malformed.
    """
    base = repo_root() if root is None else root
    init_file = base / "src" / "theme_craft" / "__init__.py"
    tree = ast.parse(init_file.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Name)
                    and target.id == "__version__"
                    and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)
                ):
                    return validate_deb_version(node.value.value)
    raise ValueError(f"无法从 {init_file} 解析 __version__")


def validate_deb_version(version: str) -> str:
    """Ensure ``version`` satisfies Debian version syntax."""
    cleaned = version.strip()
    if not cleaned or not VERSION_PATTERN.fullmatch(cleaned):
        raise ValueError(f"非法 Debian 版本号：{version!r}")
    return cleaned


def _write_file(path: Path, content: str, *, mode: int = 0o644) -> None:
    """Write UTF-8 text to ``path`` and apply POSIX permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(mode)


def _copy_package_sources(src_pkg: Path, dest_pkg: Path) -> None:
    """Copy ``src/theme_craft`` excluding bytecode caches."""
    for item in sorted(src_pkg.rglob("*")):
        rel = item.relative_to(src_pkg)
        if "__pycache__" in rel.parts or item.suffix in {".pyc", ".pyo"}:
            continue
        target = dest_pkg / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            target.chmod(0o755)
        elif item.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(item, target)
            target.chmod(0o644)


def _write_dist_info(dist_packages: Path, version: str) -> None:
    """Create minimal PEP 376 ``.dist-info`` metadata in ``dist-packages``."""
    dist_info = dist_packages / f"theme_craft-{version}.dist-info"
    metadata = (
        "Metadata-Version: 2.1\n"
        "Name: theme_craft\n"
        f"Version: {version}\n"
        "Summary: Safe, transactional desktop theme switcher for Ubuntu\n"
        "Home-page: https://github.com/iambakaleo/theme-craft\n"
        "Author: bakaLeo\n"
        "License: GPL-3.0-or-later\n"
        "Requires-Python: >=3.10\n"
    )
    entry_points = (
        "[console_scripts]\ntheme-craft = theme_craft.cli.main:main\n"
    )
    _write_file(dist_info / "METADATA", metadata)
    _write_file(dist_info / "INSTALLER", "deb\n")
    _write_file(dist_info / "entry_points.txt", entry_points)


def _stage_desktop_assets(desktop_src: Path, stage_dir: Path) -> None:
    """Populate ``/usr/share`` desktop, icon and MIME files in stage tree."""
    template = (desktop_src / DESKTOP_TEMPLATE_NAME).read_text(
        encoding="utf-8"
    )
    rendered_desktop = template.replace("@EXEC@", SYSTEM_EXEC_PATH)
    if not rendered_desktop.endswith("\n"):
        rendered_desktop = f"{rendered_desktop}\n"

    apps_target = stage_dir / "usr/share/applications" / DESKTOP_FILE_NAME
    icon_target = (
        stage_dir / "usr/share/icons/hicolor/scalable/apps" / ICON_FILE_NAME
    )
    mime_target = stage_dir / "usr/share/mime/packages" / MIME_FILE_NAME

    _write_file(apps_target, rendered_desktop)
    _write_file(
        icon_target,
        (desktop_src / ICON_FILE_NAME).read_text(encoding="utf-8"),
    )
    _write_file(
        mime_target,
        (desktop_src / MIME_FILE_NAME).read_text(encoding="utf-8"),
    )


def _normalize_dir_permissions(stage_dir: Path) -> None:
    """Ensure every staged directory carries ``0o755`` permissions."""
    stage_dir.chmod(0o755)
    for item in stage_dir.rglob("*"):
        if item.is_dir():
            item.chmod(0o755)


def _compute_installed_kib(stage_dir: Path) -> int:
    """Compute non-DEBIAN payload size in KiB for ``Installed-Size``."""
    debian_dir = stage_dir / "DEBIAN"
    total_bytes = sum(
        item.stat().st_size
        for item in stage_dir.rglob("*")
        if item.is_file() and debian_dir not in item.parents
    )
    return max(1, math.ceil(total_bytes / 1024))


def _render_control_file(version: str, installed_kib: int) -> str:
    """Render a Debian policy-compliant ``DEBIAN/control`` file."""
    depends = ", ".join(
        (
            "python3 (>= 3.10)",
            "python3-gi",
            "gir1.2-gtk-4.0",
            "gir1.2-adw-1",
            "dconf-cli",
            "gsettings-desktop-schemas",
            "gnome-shell",
        )
    )
    return (
        f"Package: {PACKAGE_NAME}\n"
        f"Version: {version}\n"
        "Section: gnome\n"
        "Priority: optional\n"
        "Architecture: all\n"
        "Maintainer: bakaLeo <289225478+iambakaleo@users.noreply.github.com>\n"
        f"Installed-Size: {installed_kib}\n"
        f"Depends: {depends}\n"
        "Homepage: https://github.com/iambakaleo/theme-craft\n"
        "Description: Safe, transactional desktop theme switcher for Ubuntu\n"
        " Theme Craft manages declarative desktop appearance profiles on\n"
        " Ubuntu GNOME sessions with automatic native baseline locking,\n"
        " managed-only extension toggling, tracked GTK4 asset deployment,\n"
        " and transactional rollback on failure.\n"
    )


def stage_debian_tree(
    stage_dir: Path,
    *,
    version: str | None = None,
    root: Path | None = None,
) -> DebBuildResult:
    """Assemble a complete rootless Debian staging tree at ``stage_dir``.

    Args:
        stage_dir: Destination staging directory (recreated cleanly).
        version: Optional package version override.
        root: Optional repository root directory override.

    Returns:
        :class:`DebBuildResult` with ``deb_path=None``.
    """
    base = repo_root() if root is None else root
    pkg_version = (
        read_project_version(base)
        if version is None
        else validate_deb_version(version)
    )
    src_pkg = base / "src" / "theme_craft"
    desktop_src = src_pkg / "data" / "desktop"

    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)

    _write_file(
        stage_dir / "usr/bin/theme-craft",
        LAUNCHER_SCRIPT,
        mode=0o755,
    )
    dist_packages = stage_dir / "usr/lib/python3/dist-packages"
    _copy_package_sources(src_pkg, dist_packages / "theme_craft")
    _write_dist_info(dist_packages, pkg_version)
    _stage_desktop_assets(desktop_src, stage_dir)
    _write_file(
        stage_dir / "usr/share/doc" / PACKAGE_NAME / "copyright",
        COPYRIGHT_TEXT,
    )

    installed_kib = _compute_installed_kib(stage_dir)
    _write_file(
        stage_dir / "DEBIAN/control",
        _render_control_file(pkg_version, installed_kib),
    )
    _normalize_dir_permissions(stage_dir)

    return DebBuildResult(
        package_name=PACKAGE_NAME,
        version=pkg_version,
        stage_dir=stage_dir,
        deb_path=None,
        installed_size_kib=installed_kib,
    )


def compute_sha256(file_path: Path) -> str:
    """Return the lowercase SHA-256 hex digest of ``file_path``."""
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def write_sha256sums(files: Sequence[Path], output_path: Path) -> Path:
    """Write ``sha256sum``-compatible checksum lines for ``files``.

    Args:
        files: Artifact file paths to hash.
        output_path: Destination checksum file path.

    Returns:
        Resolved ``output_path``.
    """
    lines = [
        f"{compute_sha256(path)}  {path.name}\n"
        for path in sorted(files, key=lambda item: item.name)
    ]
    _write_file(output_path, "".join(lines))
    return output_path


def build_deb_package(
    output_dir: Path,
    *,
    stage_dir: Path | None = None,
    version: str | None = None,
    stage_only: bool = False,
    checksums: bool = True,
    root: Path | None = None,
) -> DebBuildResult:
    """Stage the Debian directory tree and optionally invoke ``dpkg-deb``.

    Args:
        output_dir: Directory where the ``.deb`` file (and default stage tree)
            will be created.
        stage_dir: Optional explicit staging directory path.
        version: Optional package version override.
        stage_only: Stop after building the staging tree without ``dpkg-deb``.
        checksums: Write ``<deb_path>.sha256`` alongside built ``.deb``.
        root: Optional repository root directory override.

    Returns:
        :class:`DebBuildResult` describing the staged tree and ``.deb`` file.

    Raises:
        RuntimeError: If ``dpkg-deb`` is missing or exits with non-zero code.
    """
    base = repo_root() if root is None else root
    pkg_version = (
        read_project_version(base)
        if version is None
        else validate_deb_version(version)
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    target_stage = (
        output_dir / "stage" / f"{PACKAGE_NAME}_{pkg_version}_all"
        if stage_dir is None
        else stage_dir
    )
    staged = stage_debian_tree(target_stage, version=pkg_version, root=base)
    if stage_only:
        return staged

    dpkg_deb = shutil.which("dpkg-deb")
    if not dpkg_deb:
        raise RuntimeError(
            "系统未找到 dpkg-deb，可使用 --stage-only 仅生成目录树"
        )

    deb_path = output_dir / f"{PACKAGE_NAME}_{pkg_version}_all.deb"
    completed = subprocess.run(  # noqa: S603 - fixed argv, shell=False
        [
            dpkg_deb,
            "--root-owner-group",
            "--build",
            str(staged.stage_dir),
            str(deb_path),
        ],
        shell=False,
        check=False,
        capture_output=True,
        text=True,
        timeout=60.0,
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise RuntimeError(
            f"dpkg-deb 构建失败（退出码 {completed.returncode}）：{detail}"
        )
    checksum_path = (
        write_sha256sums([deb_path], Path(f"{deb_path}.sha256"))
        if checksums
        else None
    )
    return DebBuildResult(
        package_name=staged.package_name,
        version=staged.version,
        stage_dir=staged.stage_dir,
        deb_path=deb_path,
        installed_size_kib=staged.installed_size_kib,
        checksum_path=checksum_path,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    """Create the command-line parser for ``packaging/build_deb.py``."""
    parser = argparse.ArgumentParser(
        prog="build_deb.py",
        description="无需管理员权限的 Theme Craft 标准 .deb 构建脚本。",
    )
    parser.add_argument(
        "--output-dir",
        default="dist",
        help="输出目录（默认：./dist）",
    )
    parser.add_argument(
        "--stage-dir",
        default=None,
        help="自定义 Debian 暂存目录路径",
    )
    parser.add_argument(
        "--version",
        default=None,
        help="覆盖版本号（默认从 src/theme_craft/__init__.py 读取）",
    )
    parser.add_argument(
        "--stage-only",
        action="store_true",
        help="仅生成 Debian 规范暂存目录树，不调用 dpkg-deb",
    )
    parser.add_argument(
        "--checksums",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="构建 .deb 时生成对应的 .sha256 校验文件（默认开启）",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="输出格式：text（默认）或 json",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for staging or building the ``.deb`` package.

    Args:
        argv: Optional argument list excluding ``prog``.

    Returns:
        Exit code ``0`` on success or ``1`` on failure.
    """
    args = build_arg_parser().parse_args(
        list(argv) if argv is not None else None
    )
    stage_override = Path(args.stage_dir) if args.stage_dir else None
    try:
        result = build_deb_package(
            Path(args.output_dir),
            stage_dir=stage_override,
            version=args.version,
            stage_only=bool(args.stage_only),
            checksums=bool(args.checksums),
        )
    except (OSError, RuntimeError, ValueError) as error:
        if args.format == "json":
            payload = {"ok": False, "error": str(error)}
            print(json.dumps(payload, ensure_ascii=False), file=sys.stdout)
        else:
            print(f"构建失败：{error}", file=sys.stderr)
        return 1

    if args.format == "json":
        payload = {
            "ok": True,
            "package": result.package_name,
            "version": result.version,
            "stage_dir": str(result.stage_dir),
            "deb_path": str(result.deb_path) if result.deb_path else None,
            "checksum_path": (
                str(result.checksum_path) if result.checksum_path else None
            ),
            "installed_size_kib": result.installed_size_kib,
        }
        print(json.dumps(payload, ensure_ascii=False), file=sys.stdout)
    elif result.deb_path is not None:
        print(f"已构建 Debian 软件包：{result.deb_path}", file=sys.stdout)
        if result.checksum_path is not None:
            print(
                f"已生成 SHA-256 校验：{result.checksum_path}",
                file=sys.stdout,
            )
    else:
        print(
            f"已生成 Debian 暂存目录树：{result.stage_dir}",
            file=sys.stdout,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
