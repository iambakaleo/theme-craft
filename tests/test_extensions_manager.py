"""Unit tests for ExtensionsManager, mutual-exclusion slots & E.G.O. mock."""

from __future__ import annotations

import gc
import http.client
import io
import json
import logging
import socketserver
import stat
import threading
import urllib.request
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import make_sample_profile
from fakes import DAILY_DING_EXT, FakeCommandRunner, FakeSystemAdapter
from theme_craft.adapters.gnome import GnomeSystemAdapter
from theme_craft.core.constants import (
    ALLOW_ISOLATED_EXTENSIONS_ENV_VAR,
    BLUR_MY_SHELL_UUID,
    DASH_TO_DOCK_UUID,
    DASH_TO_PANEL_UUID,
    UBUNTU_DOCK_UUID,
)
from theme_craft.core.extensions_manager import (
    ExtensionsManager,
    parse_shell_major_version,
)
from theme_craft.core.manifest import parse_manifest, serialize_profile
from theme_craft.core.paths import AppPaths
from theme_craft.core.profile_store import ProfileStore
from theme_craft.core.service import ThemeCraftService
from theme_craft.core.settings_store import SettingsStore
from theme_craft.core.store import build_store_opener
from theme_craft.errors import (
    DownloadError,
    ManifestError,
    PackageError,
    SafetyViolationError,
    UnsafePackageError,
    ValidationError,
)
from theme_craft.models import (
    ExtensionCleanMode,
    ExtensionInstallLedger,
    ExtensionOwnership,
    ManagedInstallRecord,
)

ARCMENU_UUID = "arcmenu@arcmenu.com"
LOGOMENU_UUID = "logomenu@aryan_k"


@dataclass(slots=True)
class _EgoRoute:
    """Canned HTTP response served by the local E.G.O. loopback server."""

    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)


class _LocalEgoHttpsBridge(urllib.request.HTTPSHandler):
    """Route ``https://extensions.gnome.org/...`` to local loopback HTTP."""

    def __init__(self, port: int) -> None:
        super().__init__()
        self._port = port
        self.requested_urls: list[str] = []

    def https_open(
        self, req: urllib.request.Request
    ) -> http.client.HTTPResponse:
        """Forward ``req`` to ``127.0.0.1:port`` and close excess sockets."""
        self.requested_urls.append(req.full_url)
        conn = http.client.HTTPConnection("127.0.0.1", self._port, timeout=5.0)
        selector = req.selector or "/"
        hdrs = {**dict(req.header_items()), "Connection": "close"}
        try:
            conn.request(req.get_method(), selector, headers=hdrs)
            response = conn.getresponse()
        except OSError:
            conn.close()
            raise
        if conn.sock is not None:
            conn.sock.close()
            conn.sock = None
        response.url = req.full_url  # type: ignore[attr-defined]
        response.msg = response.headers  # type: ignore[attr-defined]
        if response.status >= 300:
            response.read()
            response.close()
            return self.parent.error(  # type: ignore[no-any-return]
                "http",
                req,
                io.BytesIO(b""),
                response.status,
                response.reason,
                response.headers,
            )
        return response


@dataclass(slots=True)
class _LocalEgoServer:
    """Ephemeral ``127.0.0.1`` mock ``extensions.gnome.org`` server."""

    routes: dict[str, _EgoRoute]
    bridge: _LocalEgoHttpsBridge
    opener: urllib.request.OpenerDirector


@pytest.fixture
def local_ego_server() -> Iterator[_LocalEgoServer]:
    """Start an isolated loopback HTTP server bridged from HTTPS."""
    routes: dict[str, _EgoRoute] = {}

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            route = routes.get(self.path)
            if route is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(route.status)
            for k, v in route.headers.items():
                self.send_header(k, v)
            if "Content-Length" not in route.headers:
                self.send_header("Content-Length", str(len(route.body)))
            self.end_headers()
            if route.body:
                self.wfile.write(route.body)

        def log_message(self, fmt: str, *args: object) -> None:
            del fmt, args

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    bridge = _LocalEgoHttpsBridge(port)
    opener = build_store_opener(extra_handlers=(bridge,))
    try:
        yield _LocalEgoServer(routes=routes, bridge=bridge, opener=opener)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)
        gc.collect()


def _make_extension_zip_bytes(
    uuid: str = ARCMENU_UUID,
    *,
    extra_entries: dict[str, bytes] | None = None,
    add_symlink: bool = False,
    omit_metadata: bool = False,
) -> bytes:
    """Build an in-memory GNOME Shell extension ``.zip`` archive."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if not omit_metadata:
            meta = {"uuid": uuid, "name": "Demo Ext", "shell-version": ["48"]}
            zf.writestr("metadata.json", json.dumps(meta))
        zf.writestr("extension.js", "export default class Demo {}\n")
        zf.writestr("stylesheet.css", ".panel-button { opacity: 0.9; }\n")
        for arcname, payload in (extra_entries or {}).items():
            zf.writestr(arcname, payload)
        if add_symlink:
            sym = zipfile.ZipInfo("escape-link.js")
            sym.create_system = 3
            sym.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(sym, b"/etc/passwd")
    return buf.getvalue()


def test_mutex_slot_conflict_rejected_in_manifest_and_utheme_zip(
    tmp_path: Path,
    app_paths: AppPaths,
    service: ThemeCraftService,
) -> None:
    # EX-01: Declaring ubuntu-dock + dash-to-panel (both slot='dock') or
    # arcmenu + logomenu (both slot='menu') is blocked in manifest & zip!
    conflicting = make_sample_profile(
        "dual-dock",
        extensions=(UBUNTU_DOCK_UUID, DASH_TO_PANEL_UUID),
    )
    raw = serialize_profile(conflicting)
    parsed, result = parse_manifest(raw, "dual-dock")
    assert parsed is None
    assert result.is_valid is False
    assert any(
        err.code == "extension-slot-conflict" and "dock" in err.message
        for err in result.errors
    )

    with pytest.raises(ManifestError, match="dock"):
        ProfileStore(app_paths).create(conflicting)

    # Build a .utheme.zip containing conflicting menu extensions and verify
    # inspect_package + import_package reject it with zero disk writes.
    bad_zip = tmp_path / "conflict.utheme.zip"
    menu_conflict = serialize_profile(
        make_sample_profile(
            "dual-menu",
            extensions=(ARCMENU_UUID, LOGOMENU_UUID),
        )
    )
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("manifest.json", json.dumps(menu_conflict))

    inspection = service.inspect_package(bad_zip)
    assert inspection.is_safe is False
    assert any(
        err.code == "extension-slot-conflict" for err in inspection.errors
    )
    with pytest.raises(PackageError):
        service.import_package(bad_zip)
    assert not ProfileStore(app_paths).exists("dual-menu")


def test_ego_unmanaged_uuid_and_zip_traversal_symlink_mismatch_blocked(
    app_paths: AppPaths,
    fake_adapter: FakeSystemAdapter,
    local_ego_server: _LocalEgoServer,
) -> None:
    # EX-02: Non-whitelisted UUIDs fail before HTTP; Zip Slip, symlinks,
    # missing/mismatched metadata.json and oversize downloads are blocked.
    fake_adapter.shell_version = "50.1"
    fake_adapter.installed_extensions.discard(ARCMENU_UUID)
    svc = ThemeCraftService(
        app_paths, fake_adapter, extension_opener=local_ego_server.opener
    )

    with pytest.raises(SafetyViolationError):
        svc.install_managed_extensions([DAILY_DING_EXT])
    assert local_ego_server.bridge.requested_urls == []

    info_path = "/extension-info/?uuid=arcmenu%40arcmenu.com&shell_version=50"
    dl_path = "/download-extension/arcmenu.zip?version_tag=99"
    local_ego_server.routes[info_path] = _EgoRoute(
        body=json.dumps(
            {
                "uuid": ARCMENU_UUID,
                "version_tag": 99,
                "download_url": dl_path,
            }
        ).encode("utf-8")
    )

    # 1. Path traversal in extension zip -> UnsafePackageError, 0 CLI calls.
    local_ego_server.routes[dl_path] = _EgoRoute(
        body=_make_extension_zip_bytes(
            ARCMENU_UUID, extra_entries={"../pwn.js": b"alert(1)"}
        )
    )
    with pytest.raises(UnsafePackageError, match="路径穿越"):
        svc.install_managed_extensions([ARCMENU_UUID])
    assert fake_adapter.runner.calls == []

    # 2. Symlink inside extension zip -> UnsafePackageError, 0 CLI calls.
    local_ego_server.routes[dl_path] = _EgoRoute(
        body=_make_extension_zip_bytes(ARCMENU_UUID, add_symlink=True)
    )
    with pytest.raises(UnsafePackageError, match="符号链接"):
        svc.install_managed_extensions([ARCMENU_UUID])
    assert fake_adapter.runner.calls == []

    # 3. metadata.json UUID mismatch -> UnsafePackageError, 0 CLI calls.
    local_ego_server.routes[dl_path] = _EgoRoute(
        body=_make_extension_zip_bytes(uuid="spoofed@evil.ext")
    )
    with pytest.raises(UnsafePackageError, match="UUID"):
        svc.install_managed_extensions([ARCMENU_UUID])
    assert fake_adapter.runner.calls == []
    gc.collect()


def test_ego_proxy_credentials_redacted_with_zero_socket_leaks(
    app_paths: AppPaths,
    fake_adapter: FakeSystemAdapter,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # EX-03: Proxy credentials never leak in error diagnostics; sockets close.
    fake_adapter.installed_extensions.discard(ARCMENU_UUID)
    received: list[bytes] = []

    class _RejectingProxyHandler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            received.append(self.rfile.readline(1024))
            while self.rfile.readline(1024) not in {b"\r\n", b""}:
                pass
            self.wfile.write(
                b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n"
            )

    with socketserver.TCPServer(
        ("127.0.0.1", 0), _RejectingProxyHandler
    ) as proxy_srv:
        port = proxy_srv.server_address[1]
        worker = threading.Thread(target=proxy_srv.serve_forever, daemon=True)
        worker.start()
        try:
            settings = SettingsStore(app_paths)
            settings.update(
                proxy_url=f"http://extproxy:SecretToken88@127.0.0.1:{port}"
            )
            mgr = ExtensionsManager(
                paths=app_paths,
                adapter=fake_adapter,
                profiles=ProfileStore(app_paths),
                settings=settings,
                timeout=3.0,
            )
            with (
                caplog.at_level(logging.DEBUG),
                pytest.raises(DownloadError) as exc_info,
            ):
                mgr.install_extensions([ARCMENU_UUID])
            assert received
            assert "SecretToken88" not in str(exc_info.value)
            assert "extproxy" not in str(exc_info.value)
            assert "SecretToken88" not in caplog.text
        finally:
            proxy_srv.shutdown()
            worker.join(timeout=2.0)
    gc.collect()


def test_wayland_cold_load_pending_queue_reconcile_and_ownership_clean(
    app_paths: AppPaths,
    fake_adapter: FakeSystemAdapter,
    local_ego_server: _LocalEgoServer,
) -> None:
    # EX-04: Full lifecycle: 4-bucket plan -> online install enters Wayland
    # pending_enable without premature enable -> simulated re-login reconcile
    # activates extension -> tool-owned clean uninstalls while system-owned
    # clean only disables + resets whitelisted dconf keys.
    assert parse_shell_major_version("50.1") == "50"
    assert parse_shell_major_version("3.38.4") == "3.38"

    fake_adapter.shell_version = "50.1"
    fake_adapter.installed_extensions = {UBUNTU_DOCK_UUID, DASH_TO_DOCK_UUID}
    fake_adapter.enabled_extensions = {UBUNTU_DOCK_UUID}
    fake_adapter.settings["dock.background-opacity"] = 0.4

    store = ProfileStore(app_paths)
    store.create(
        make_sample_profile(
            "fluent-arc",
            extensions=(DASH_TO_DOCK_UUID, ARCMENU_UUID, BLUR_MY_SHELL_UUID),
        )
    )
    svc = ThemeCraftService(
        app_paths, fake_adapter, extension_opener=local_ego_server.opener
    )

    plan = svc.plan_profile_extensions("fluent-arc")
    assert plan.to_download == (ARCMENU_UUID, BLUR_MY_SHELL_UUID)
    assert plan.to_enable == (DASH_TO_DOCK_UUID,)
    assert plan.to_disable == (UBUNTU_DOCK_UUID,)
    assert plan.relogin_required is True

    # Configure E.G.O. routes for ARCMENU_UUID.
    info_path = "/extension-info/?uuid=arcmenu%40arcmenu.com&shell_version=50"
    dl_path = "/download-extension/arcmenu.zip?version_tag=62"
    local_ego_server.routes[info_path] = _EgoRoute(
        body=json.dumps(
            {
                "uuid": ARCMENU_UUID,
                "version_tag": 62,
                "download_url": dl_path,
            }
        ).encode("utf-8")
    )
    local_ego_server.routes[dl_path] = _EgoRoute(
        body=_make_extension_zip_bytes(ARCMENU_UUID)
    )

    inst_report = svc.install_managed_extensions([ARCMENU_UUID])
    assert len(inst_report.items) == 1
    assert inst_report.items[0].pending_relogin is True
    assert "注销重登后自动生效" in inst_report.items[0].message
    assert inst_report.pending_enable == (ARCMENU_UUID,)
    assert any(
        c[:3] == ("gnome-extensions", "install", "--force")
        for c in fake_adapter.runner.calls
    )
    # Must NOT have blindly called enable_extension before re-login!
    assert ARCMENU_UUID not in fake_adapter.enabled_extensions

    # Before re-login, reconcile keeps ARCMENU_UUID in still_pending.
    early_rec = svc.reconcile_pending_extensions()
    assert early_rec.enabled == ()
    assert early_rec.still_pending == (ARCMENU_UUID,)

    # Simulate Wayland logout + re-login: GNOME Shell now sees ARCMENU_UUID!
    fake_adapter.installed_extensions.add(ARCMENU_UUID)
    rec = svc.reconcile_pending_extensions()
    assert rec.enabled == (ARCMENU_UUID,)
    assert rec.still_pending == ()
    assert ARCMENU_UUID in fake_adapter.enabled_extensions

    overview = {
        item.uuid: item for item in svc.get_extensions_overview().items
    }
    assert overview[ARCMENU_UUID].ownership is ExtensionOwnership.TOOL
    assert (
        overview[UBUNTU_DOCK_UUID].ownership
        is ExtensionOwnership.SYSTEM_OR_USER
    )

    # 1. Clean tool-installed extension -> invokes gnome-extensions uninstall!
    clean_tool = svc.clean_managed_extension(ARCMENU_UUID)
    assert clean_tool.mode is ExtensionCleanMode.UNINSTALL
    assert clean_tool.uninstalled is True
    assert (
        "gnome-extensions",
        "uninstall",
        ARCMENU_UUID,
    ) in fake_adapter.runner.calls
    assert ARCMENU_UUID not in fake_adapter.installed_extensions

    # 2. Clean system/user extension (ubuntu-dock) -> NEVER calls uninstall;
    # disables ubuntu-dock and resets whitelisted dock.* dconf keys!
    fake_adapter.runner.calls.clear()
    clean_sys = svc.clean_managed_extension(UBUNTU_DOCK_UUID)
    assert clean_sys.mode is ExtensionCleanMode.DISABLE_AND_RESET
    assert clean_sys.uninstalled is False
    assert fake_adapter.runner.calls == []
    assert UBUNTU_DOCK_UUID not in fake_adapter.enabled_extensions
    assert "dock.background-opacity" in clean_sys.reset_keys
    assert fake_adapter.settings["dock.background-opacity"] is None
    gc.collect()


def _make_gnome_mock_runner(
    installed: set[str],
    *,
    shell_version: str = "50.1",
) -> FakeCommandRunner:
    """Create a mock CommandRunner backing GnomeSystemAdapter."""
    runner = FakeCommandRunner()
    runner.set_response(
        ["gnome-shell", "--version"],
        stdout=f"GNOME Shell {shell_version}\n",
    )
    runner.set_response(
        ["gnome-extensions", "list"],
        stdout="\n".join(sorted(installed)),
    )
    runner.set_response(
        ["gnome-extensions", "list", "--enabled"],
        stdout="",
    )
    return runner


def test_xdg_guardrail_blocks_isolated_gnome_install_and_uninstall(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Real GnomeSystemAdapter under /tmp or ~/snap/ XDG or mismatched state_dir
    # must fail fast with ValidationError before running gnome-extensions.
    home_dir = tmp_path / "user-home"
    home_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.delenv(ALLOW_ISOLATED_EXTENSIONS_ENV_VAR, raising=False)

    runner = _make_gnome_mock_runner(set())
    adapter = GnomeSystemAdapter(runner)

    # 1. XDG_DATA_HOME=/tmp sandbox blocks real install, allows dry_run.
    sandbox_paths = AppPaths.under_root(tmp_path / "sandbox")
    monkeypatch.setenv("XDG_DATA_HOME", str(sandbox_paths.xdg_data_home))
    monkeypatch.setenv("XDG_STATE_HOME", str(sandbox_paths.state_dir.parent))
    mgr = ExtensionsManager(
        paths=sandbox_paths,
        adapter=adapter,
        profiles=ProfileStore(sandbox_paths),
    )
    dry_report = mgr.install_extensions([ARCMENU_UUID], dry_run=True)
    assert dry_report.dry_run is True

    runner.calls.clear()
    with pytest.raises(ValidationError, match="偏离真实目录"):
        mgr.install_extensions([ARCMENU_UUID])
    assert runner.calls == []

    # 2. Snap-style XDG_DATA_HOME (~/snap/...) blocked even with real state.
    real_paths = AppPaths.from_environment({"HOME": str(home_dir)})
    monkeypatch.setenv(
        "XDG_DATA_HOME",
        str(home_dir / "snap" / "code" / "current" / ".local" / "share"),
    )
    snap_mgr = ExtensionsManager(
        paths=real_paths,
        adapter=adapter,
        profiles=ProfileStore(real_paths),
    )
    with pytest.raises(ValidationError, match="XDG_DATA_HOME"):
        snap_mgr.install_extensions([ARCMENU_UUID])
    assert runner.calls == []

    # 3. Real XDG_DATA_HOME with isolated state_dir blocks install & clean.
    monkeypatch.setenv("XDG_DATA_HOME", str(home_dir / ".local" / "share"))
    split_paths = AppPaths(
        data_dir=home_dir / ".local" / "share" / "theme-craft",
        state_dir=tmp_path / "isolated-state" / "theme-craft",
        gtk4_config_dir=home_dir / ".config" / "gtk-4.0",
    )
    split_mgr = ExtensionsManager(
        paths=split_paths,
        adapter=adapter,
        profiles=ProfileStore(split_paths),
    )
    with pytest.raises(ValidationError, match="state_dir"):
        split_mgr.install_extensions([ARCMENU_UUID])

    split_mgr.save_ledger(
        ExtensionInstallLedger(
            installed_by_tool=(
                ManagedInstallRecord(
                    uuid=ARCMENU_UUID, installed_at="2026-12-31T00:00:00Z"
                ),
            ),
            pending_enable=(),
        )
    )
    dry_clean = split_mgr.clean_extension(ARCMENU_UUID, dry_run=True)
    assert dry_clean.dry_run is True
    runner.calls.clear()
    with pytest.raises(ValidationError, match="state_dir"):
        split_mgr.clean_extension(ARCMENU_UUID)
    assert not any(
        c[:2] == ("gnome-extensions", "uninstall") for c in runner.calls
    )


def test_xdg_guardrail_allows_aligned_env_and_explicit_bypass(
    tmp_path: Path,
    local_ego_server: _LocalEgoServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home_dir = tmp_path / "user-home"
    home_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home_dir))

    info_path = "/extension-info/?uuid=arcmenu%40arcmenu.com&shell_version=50"
    dl_path = "/download-extension/arcmenu.zip?version_tag=62"
    local_ego_server.routes[info_path] = _EgoRoute(
        body=json.dumps(
            {
                "uuid": ARCMENU_UUID,
                "version_tag": 62,
                "download_url": dl_path,
            }
        ).encode("utf-8")
    )
    local_ego_server.routes[dl_path] = _EgoRoute(
        body=_make_extension_zip_bytes(ARCMENU_UUID)
    )

    # 1. Explicit bypass THEME_CRAFT_ALLOW_ISOLATED_EXTENSIONS=1 in sandbox.
    sandbox_paths = AppPaths.under_root(tmp_path / "sandbox")
    monkeypatch.setenv("XDG_DATA_HOME", str(sandbox_paths.xdg_data_home))
    monkeypatch.setenv("XDG_STATE_HOME", str(sandbox_paths.state_dir.parent))
    monkeypatch.setenv(ALLOW_ISOLATED_EXTENSIONS_ENV_VAR, "1")

    runner = _make_gnome_mock_runner(set())
    adapter = GnomeSystemAdapter(runner)
    sandbox_mgr = ExtensionsManager(
        paths=sandbox_paths,
        adapter=adapter,
        profiles=ProfileStore(sandbox_paths),
        opener=local_ego_server.opener,
    )
    report = sandbox_mgr.install_extensions([ARCMENU_UUID])
    assert report.items[0].pending_relogin is True
    assert any(
        c[:3] == ("gnome-extensions", "install", "--force")
        for c in runner.calls
    )
    clean_report = sandbox_mgr.clean_extension(ARCMENU_UUID)
    assert clean_report.uninstalled is True
    assert ("gnome-extensions", "uninstall", ARCMENU_UUID) in runner.calls

    # 2. Aligned real ~/.local/share and ~/.local/state/theme-craft succeeds
    # without the bypass env var.
    monkeypatch.delenv(ALLOW_ISOLATED_EXTENSIONS_ENV_VAR, raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    real_paths = AppPaths.from_environment({"HOME": str(home_dir)})
    real_runner = _make_gnome_mock_runner(set())
    real_mgr = ExtensionsManager(
        paths=real_paths,
        adapter=GnomeSystemAdapter(real_runner),
        profiles=ProfileStore(real_paths),
        opener=local_ego_server.opener,
    )
    real_report = real_mgr.install_extensions([ARCMENU_UUID])
    assert real_report.items[0].pending_relogin is True
    assert any(
        c[:3] == ("gnome-extensions", "install", "--force")
        for c in real_runner.calls
    )
    gc.collect()
