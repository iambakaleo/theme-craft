"""Unit tests for XDG desktop integration, emergency fuse and build_deb.py."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import ModuleType

import pytest

from fakes import FakeCommandRunner, FakeSystemAdapter
from theme_craft import __version__
from theme_craft.adapters.gnome import GnomeSystemAdapter
from theme_craft.core.constants import (
    DESKTOP_APP_ID,
    EMERGENCY_DISABLE_USER_EXTENSIONS_KEY,
    MIME_TYPE_NAME,
)
from theme_craft.core.desktop_integration import (
    get_desktop_integration_status,
    install_desktop_integration,
    uninstall_desktop_integration,
)
from theme_craft.core.fs import tree_sha256
from theme_craft.core.paths import AppPaths
from theme_craft.core.service import ThemeCraftService
from theme_craft.errors import (
    CommandNotFoundError,
    SafetyViolationError,
    ValidationError,
)


def _load_build_deb_module() -> ModuleType:
    """Import ``packaging/build_deb.py`` dynamically without subprocesses."""
    script_path = (
        Path(__file__).resolve().parent.parent / "packaging" / "build_deb.py"
    )
    spec = importlib.util.spec_from_file_location("tc_build_deb", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_desktop_integration_install_dry_run_status_and_clean_uninstall(
    app_paths: AppPaths,
) -> None:
    # DP-01: Install & uninstall stay inside isolated XDG_DATA_HOME cleanly.
    xdg_data = app_paths.xdg_data_home
    xdg_data.mkdir(parents=True, exist_ok=True)
    before_hash = tree_sha256(xdg_data)
    runner = FakeCommandRunner()

    initial = get_desktop_integration_status(app_paths)
    assert initial.is_installed is False
    assert initial.xdg_data_home == xdg_data

    # Dry-run writes zero files and runs zero database commands.
    dry = install_desktop_integration(
        app_paths,
        exec_path="/opt/sandbox/bin/theme-craft",
        dry_run=True,
        runner=runner,
    )
    assert dry.dry_run is True
    assert len(dry.written_files) == 3
    assert runner.calls == []
    assert tree_sha256(xdg_data) == before_hash

    # Full install writes SVG, .desktop (%f + safe-mode) and MIME XML.
    installed = install_desktop_integration(
        app_paths,
        exec_path="/opt/sandbox/bin/theme-craft",
        runner=runner,
    )
    assert installed.status.is_installed is True
    assert installed.status.exec_path == "/opt/sandbox/bin/theme-craft"
    assert set(installed.updated_databases) == {"mime", "desktop"}
    assert (
        "update-mime-database",
        str(xdg_data / "mime"),
    ) in runner.calls
    assert (
        "update-desktop-database",
        str(xdg_data / "applications"),
    ) in runner.calls

    desktop_text = installed.status.desktop_file.read_text(encoding="utf-8")
    assert "Exec=/opt/sandbox/bin/theme-craft gui %f" in desktop_text
    assert f"MimeType={MIME_TYPE_NAME};" in desktop_text
    assert "Categories=Settings;DesktopSettings;GTK;" in desktop_text
    assert f"StartupWMClass={DESKTOP_APP_ID}" in desktop_text
    assert f"Icon={DESKTOP_APP_ID}" in desktop_text
    assert "[Desktop Action safe-mode]" in desktop_text
    assert "Name=安全模式启动" in desktop_text
    assert "Exec=/opt/sandbox/bin/theme-craft gui --safe-mode" in desktop_text

    # Validate XML syntax and *.utheme.zip glob rule of MIME XML and SVG.
    svg_text = installed.status.icon_file.read_text(encoding="utf-8")
    svg_root = ET.fromstring(svg_text)  # noqa: S314 - bundled package XML
    assert svg_root.tag.endswith("svg")

    mime_text = installed.status.mime_file.read_text(encoding="utf-8")
    mime_root = ET.fromstring(mime_text)  # noqa: S314 - bundled package XML
    ns = {"m": "http://www.freedesktop.org/standards/shared-mime-info"}
    mime_elem = mime_root.find("m:mime-type", ns)
    assert mime_elem is not None
    assert mime_elem.attrib["type"] == MIME_TYPE_NAME
    subclass = mime_elem.find("m:sub-class-of", ns)
    assert subclass is not None
    assert subclass.attrib["type"] == "application/zip"
    glob_elem = mime_elem.find("m:glob", ns)
    assert glob_elem is not None
    assert glob_elem.attrib["pattern"] == "*.utheme.zip"
    assert glob_elem.attrib["weight"] == "60"

    # Uninstall removes all 3 files and prunes empty created directories.
    removed = uninstall_desktop_integration(app_paths, runner=runner)
    assert removed.status.is_installed is False
    assert removed.status.has_any_file is False
    assert len(removed.removed_files) == 3
    assert list(xdg_data.rglob("*")) == []


def test_desktop_integration_degrades_gracefully_and_blocks_system_paths(
    app_paths: AppPaths,
) -> None:
    # DP-02: Missing DB binaries become warnings; /usr/share & bad exec fail.
    runner = FakeCommandRunner()
    mime_dir = str(app_paths.xdg_data_home / "mime")
    apps_dir = str(app_paths.xdg_data_home / "applications")
    runner.set_error(
        ["update-mime-database", mime_dir],
        CommandNotFoundError("找不到命令：update-mime-database"),
    )
    runner.set_response(
        ["update-desktop-database", apps_dir],
        returncode=1,
        stderr="cache error",
    )

    report = install_desktop_integration(
        app_paths,
        exec_path="/home/user/My Venv/bin/theme-craft",
        runner=runner,
    )
    assert report.status.is_installed is True
    assert report.updated_databases == ()
    assert len(report.warnings) == 2
    desktop_text = report.status.desktop_file.read_text(encoding="utf-8")
    assert 'Exec="/home/user/My Venv/bin/theme-craft" gui %f' in desktop_text

    # Unrelated user .desktop file in applications/ is preserved on uninstall.
    other_desktop = app_paths.xdg_data_home / "applications" / "user.desktop"
    other_desktop.write_text("[Desktop Entry]\nName=Other\n", encoding="utf-8")
    uninstall_desktop_integration(app_paths, update_databases=False)
    assert other_desktop.is_file()
    assert not report.status.desktop_file.exists()

    # Control characters in exec_path and /usr/share targets are blocked.
    with pytest.raises(ValidationError):
        install_desktop_integration(
            app_paths,
            exec_path="/usr/bin/theme-craft\nExec=evil",
            update_databases=False,
        )

    usr_paths = AppPaths(
        data_dir=Path("/usr/share/theme-craft"),
        state_dir=app_paths.state_dir,
        gtk4_config_dir=app_paths.gtk4_config_dir,
    )
    with pytest.raises(SafetyViolationError):
        install_desktop_integration(usr_paths, update_databases=False)


def test_disable_all_user_extensions_uses_whitelisted_adapter_channel(
    fake_adapter: FakeSystemAdapter,
    service: ThemeCraftService,
) -> None:
    # DP-03: Emergency fuse sets org.gnome.shell disable-user-extensions=true.
    assert service.disable_all_user_extensions() is True
    assert fake_adapter.settings["shell.disable-user-extensions"] is True
    assert any(
        call.method == "write_setting"
        and call.target == "shell.disable-user-extensions"
        and call.value is True
        for call in fake_adapter.write_calls
    )

    # Real GnomeSystemAdapter emits exact gsettings argv vector.
    runner = FakeCommandRunner()
    gnome = GnomeSystemAdapter(runner)
    gnome.write_setting(EMERGENCY_DISABLE_USER_EXTENSIONS_KEY, True)
    assert (
        "gsettings",
        "set",
        "org.gnome.shell",
        "disable-user-extensions",
        "true",
    ) in runner.calls


def test_build_deb_stage_only_tree_and_zero_sudo_static_audit(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # DP-04: packaging/build_deb.py --stage-only stages Debian tree cleanly.
    build_deb = _load_build_deb_module()
    script_file = (
        Path(__file__).resolve().parent.parent / "packaging" / "build_deb.py"
    )
    source = script_file.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(script_file))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert "sudo" not in node.value.lower()
        if isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg == "shell":
                    assert isinstance(kw.value, ast.Constant)
                    assert kw.value.value is False
    assert "--root-owner-group" in source

    stage_dir = tmp_path / "deb-stage"
    exit_code = build_deb.main(
        [
            "--stage-only",
            "--output-dir",
            str(tmp_path / "dist"),
            "--stage-dir",
            str(stage_dir),
            "--version",
            "0.2.0",
            "--format",
            "json",
        ]
    )
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["package"] == "theme-craft"
    assert payload["version"] == "0.2.0"
    assert payload["deb_path"] is None

    control_file = stage_dir / "DEBIAN/control"
    launcher_file = stage_dir / "usr/bin/theme-craft"
    desktop_file = (
        stage_dir / "usr/share/applications" / f"{DESKTOP_APP_ID}.desktop"
    )
    icon_file = (
        stage_dir
        / "usr/share/icons/hicolor/scalable/apps"
        / f"{DESKTOP_APP_ID}.svg"
    )
    mime_file = stage_dir / "usr/share/mime/packages/theme-craft-mime.xml"
    pkg_init = (
        stage_dir / "usr/lib/python3/dist-packages/theme_craft/__init__.py"
    )

    for required in (
        control_file,
        launcher_file,
        desktop_file,
        icon_file,
        mime_file,
        pkg_init,
    ):
        assert required.is_file(), f"Missing staged file: {required}"

    control_text = control_file.read_text(encoding="utf-8")
    assert "Package: theme-craft" in control_text
    assert "Version: 0.2.0" in control_text
    assert "Architecture: all" in control_text
    assert "Depends: python3 (>= 3.10)" in control_text

    assert (launcher_file.stat().st_mode & 0o777) == 0o755
    staged_desktop = desktop_file.read_text(encoding="utf-8")
    assert "Exec=/usr/bin/theme-craft gui %f" in staged_desktop
    assert "Exec=/usr/bin/theme-craft gui --safe-mode" in staged_desktop


def _read_pyproject_version(pyproject_path: Path) -> str:
    """Read ``[project].version`` from ``pyproject.toml`` on Python 3.10+."""
    text = pyproject_path.read_text(encoding="utf-8")
    if sys.version_info >= (3, 11):
        import tomllib

        data = tomllib.loads(text)
        return str(data["project"]["version"])
    match = re.search(
        r'^\[project\]\s.*?^version\s*=\s*"([^"]+)"',
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    assert match is not None, "Missing [project].version in pyproject.toml"
    return match.group(1)


def test_project_version_single_source_alignment() -> None:
    # DP-05: pyproject.toml, theme_craft.__version__, and build_deb align.
    root = Path(__file__).resolve().parent.parent
    pyproject_ver = _read_pyproject_version(root / "pyproject.toml")
    build_deb = _load_build_deb_module()
    deb_ver = build_deb.read_project_version(root)

    assert len(__version__.split(".")) == 3
    assert all(part.isdigit() for part in __version__.split("."))
    assert pyproject_ver == __version__
    assert deb_ver == __version__


def test_build_deb_stage_assets_and_checksum_format(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # DP-06: Staged tree includes catalog/desktop assets & valid SHA256SUMS.
    build_deb = _load_build_deb_module()
    stage_dir = tmp_path / "stage"
    result = build_deb.stage_debian_tree(stage_dir)
    assert result.version == __version__
    pkg_root = stage_dir / "usr/lib/python3/dist-packages/theme_craft"

    expected_assets = (
        pkg_root / "data/catalog/index.json",
        pkg_root / "data/catalog/macos-glass.utheme.zip",
        pkg_root / "data/catalog/win11-fluent.utheme.zip",
        pkg_root / "data/catalog/geek-dark.utheme.zip",
        pkg_root / "data/desktop" / f"{DESKTOP_APP_ID}.desktop.in",
        pkg_root / "data/desktop" / f"{DESKTOP_APP_ID}.svg",
        pkg_root / "data/desktop/theme-craft-mime.xml",
    )
    for asset in expected_assets:
        assert asset.is_file(), f"Missing bundled asset: {asset}"
        assert (asset.stat().st_mode & 0o777) == 0o644

    for subpkg in ("models", "adapters", "core", "cli", "ui", "data"):
        assert (pkg_root / subpkg / "__init__.py").is_file()

    # Verify build_deb_package writes valid sha256sum-format .sha256 sidecar.
    out_dir = tmp_path / "dist"
    fake_payload = b"mock-deb-archive-payload"

    def _fake_dpkg_run(
        argv: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        Path(argv[-1]).write_bytes(fake_payload)
        return subprocess.CompletedProcess(
            args=argv, returncode=0, stdout="", stderr=""
        )

    monkeypatch.setattr(build_deb.shutil, "which", lambda _name: "/usr/bin/d")
    monkeypatch.setattr(build_deb.subprocess, "run", _fake_dpkg_run)

    built = build_deb.build_deb_package(out_dir)
    assert built.deb_path == out_dir / f"theme-craft_{__version__}_all.deb"
    assert built.checksum_path == Path(f"{built.deb_path}.sha256")
    assert built.checksum_path.is_file()

    lines = built.checksum_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    expected_digest = hashlib.sha256(fake_payload).hexdigest()
    assert re.fullmatch(r"[0-9a-f]{64}  \S+", lines[0]) is not None
    assert lines[0] == f"{expected_digest}  {built.deb_path.name}"


def test_release_workflow_static_security_and_gates() -> None:
    # DP-07: release.yml enforces tag trigger, version check, zero sudo.
    root = Path(__file__).resolve().parent.parent
    workflow = root / ".github" / "workflows" / "release.yml"
    assert workflow.is_file()
    text = workflow.read_text(encoding="utf-8")

    assert "sudo" not in text.lower()
    assert "write-all" not in text
    assert '"v*"' in text or "'v*'" in text
    assert "workflow_dispatch:" in text
    assert "contents: read" in text
    assert "contents: write" in text
    assert "compileall" in text
    assert "ruff check" in text
    assert "ruff format --check" in text
    assert "pytest" in text
    assert "pyproject.toml" in text
    assert "__version__" in text
    assert "packaging/build_deb.py" in text
    assert "python -m build" in text
    assert "SHA256SUMS" in text
    assert "startsWith(github.ref, 'refs/tags/v')" in text
