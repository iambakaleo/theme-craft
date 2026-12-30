"""Unit tests for built-in catalog, online theme store and HTTP proxy."""

from __future__ import annotations

import gc
import http.client
import io
import json
import logging
import socketserver
import threading
import urllib.request
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from fakes import FakeSystemAdapter
from theme_craft.core.builtin_catalog import (
    build_builtin_catalog,
    builtin_catalog_dir,
    verify_builtin_catalog,
)
from theme_craft.core.constants import MANAGED_EXTENSION_UUIDS
from theme_craft.core.fs import file_sha256, tree_sha256
from theme_craft.core.paths import AppPaths
from theme_craft.core.service import ThemeCraftService
from theme_craft.core.settings_store import SettingsStore
from theme_craft.core.store import (
    BuiltinStoreProvider,
    HttpStoreProvider,
    build_proxy_handler,
    build_store_opener,
    collect_store_tags,
    filter_store_items,
    parse_store_catalog,
)
from theme_craft.core.store_api import redact_proxy_url, redact_sensitive_text
from theme_craft.errors import (
    CatalogError,
    ChecksumMismatchError,
    DownloadError,
    ProfileExistsError,
    StoreItemNotFoundError,
    UnsafePackageError,
    ValidationError,
)
from theme_craft.models import (
    ColorScheme,
    DockPosition,
    StoreSource,
)


@dataclass(slots=True)
class _RouteResponse:
    """Canned HTTP response served by the local loopback server."""

    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    send_content_length: bool = True


class _LocalHttpsBridgeHandler(urllib.request.HTTPSHandler):
    """Route ``https://store.theme-craft.test/...`` to local loopback HTTP."""

    def __init__(self, port: int) -> None:
        """Bind to the ephemeral local ``ThreadingHTTPServer`` port."""
        super().__init__()
        self._port = port
        self.requested_urls: list[str] = []

    def https_open(
        self, req: urllib.request.Request
    ) -> http.client.HTTPResponse:
        """Forward ``req`` over loopback TCP without touching external DNS."""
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
class _LocalStoreServer:
    """Ephemeral ``127.0.0.1`` HTTP server + HTTPS bridge opener for tests."""

    routes: dict[str, _RouteResponse]
    port: int
    bridge: _LocalHttpsBridgeHandler
    opener: urllib.request.OpenerDirector


@pytest.fixture
def local_store_server() -> Iterator[_LocalStoreServer]:
    """Spin up a local loopback HTTP server with programmable routes."""
    routes: dict[str, _RouteResponse] = {}

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            route = routes.get(self.path)
            if route is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(route.status)
            for key, value in route.headers.items():
                self.send_header(key, value)
            if (
                route.send_content_length
                and "Content-Length" not in route.headers
            ):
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

    bridge = _LocalHttpsBridgeHandler(port)
    opener = build_store_opener(extra_handlers=(bridge,))
    try:
        yield _LocalStoreServer(
            routes=routes, port=port, bridge=bridge, opener=opener
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_builtin_three_curated_themes_sha256_reproducible_and_safe(
    tmp_path: Path,
    service: ThemeCraftService,
) -> None:
    # ST-01: Built-in macos-glass, win11-fluent, geek-dark match SHA-256,
    # pass inspect_package(is_safe=True), use only managed extensions, and
    # regenerate deterministically.
    items = verify_builtin_catalog()
    assert [item.item_id for item in items] == [
        "macos-glass",
        "win11-fluent",
        "geek-dark",
    ]

    rebuilt_dir = tmp_path / "rebuilt-catalog"
    build_builtin_catalog(rebuilt_dir)
    rebuilt_items = verify_builtin_catalog(rebuilt_dir)
    assert [(i.item_id, i.sha256, i.size_bytes) for i in rebuilt_items] == [
        (i.item_id, i.sha256, i.size_bytes) for i in items
    ]

    cat_dir = builtin_catalog_dir()
    for item in items:
        archive = cat_dir / item.download_url
        assert archive.is_file()
        assert archive.stat().st_size == item.size_bytes
        assert file_sha256(archive) == item.sha256
        report = service.inspect_package(archive)
        assert report.is_safe is True
        assert report.errors == ()
        assert report.manifest_id == item.item_id
        assert report.name == item.name
        assert report.author == item.author
        assert report.version == item.version

        imported = service.import_package(archive)
        profile = imported.profile
        assert len(profile.extensions) >= 2
        assert set(profile.extensions) <= MANAGED_EXTENSION_UUIDS

    macos = service.get_profile("macos-glass")
    assert macos.layout.button_layout == "close,minimize,maximize:"
    assert macos.layout.dock.position is DockPosition.BOTTOM
    assert macos.layout.dock.extend_height is False
    assert macos.appearance.color_scheme is ColorScheme.PREFER_LIGHT

    win11 = service.get_profile("win11-fluent")
    assert win11.layout.button_layout == ":minimize,maximize,close"
    assert win11.layout.dock.position is DockPosition.BOTTOM
    assert win11.layout.dock.extend_height is True

    geek = service.get_profile("geek-dark")
    assert geek.appearance.color_scheme is ColorScheme.PREFER_DARK
    assert geek.appearance.gtk_theme == "Yaru-dark"
    assert geek.layout.dock.position is DockPosition.LEFT
    assert geek.layout.dock.autohide is True
    assert geek.appearance.fonts.monospace is not None


def test_catalog_search_tag_filtering_and_malformed_json_rejection() -> None:
    # ST-02: Pure keyword/tag filtering and strict index.json schema checks.
    provider = BuiltinStoreProvider()
    all_items = provider.search()
    assert len(all_items) == 3
    assert "macos" in collect_store_tags(all_items)
    assert "dark" in collect_store_tags(all_items)

    assert [
        i.item_id for i in filter_store_items(all_items, query="玻璃")
    ] == ["macos-glass"]
    assert [
        i.item_id for i in filter_store_items(all_items, query="WIN11")
    ] == ["win11-fluent"]
    assert [
        i.item_id for i in filter_store_items(all_items, query="编程")
    ] == ["geek-dark"]
    assert [i.item_id for i in filter_store_items(all_items, tag="dark")] == [
        "geek-dark"
    ]
    assert [i.item_id for i in filter_store_items(all_items, tag="LIGHT")] == [
        "macos-glass",
        "win11-fluent",
    ]
    assert filter_store_items(all_items, query="macos", tag="dark") == ()
    with pytest.raises(StoreItemNotFoundError):
        provider.fetch_details("non-existent-theme")

    valid_entry = {
        "id": "demo-theme",
        "name": "Demo",
        "description": "Clean theme",
        "author": "Author",
        "version": "1.0.0",
        "tags": ["dark"],
        "size_bytes": 512,
        "sha256": "a" * 64,
        "download_url": "https://example.com/demo-theme.utheme.zip",
    }
    assert (
        len(
            parse_store_catalog({"schema_version": 1, "themes": [valid_entry]})
        )
        == 1
    )

    bad_catalogs: list[object] = [
        [],
        {"schema_version": 2, "themes": []},
        {"schema_version": True, "themes": []},
        {"schema_version": 1, "themes": [], "scripts": "evil.sh"},
        {"schema_version": 1, "themes": "not-a-list"},
        {
            "schema_version": 1,
            "themes": [{**valid_entry, "post_install": "rm"}],
        },
        {"schema_version": 1, "themes": [{**valid_entry, "id": "../escape"}]},
        {
            "schema_version": 1,
            "themes": [{**valid_entry, "id": "ubuntu-native"}],
        },
        {"schema_version": 1, "themes": [valid_entry, valid_entry]},
        {"schema_version": 1, "themes": [{**valid_entry, "sha256": "xyz"}]},
        {"schema_version": 1, "themes": [{**valid_entry, "size_bytes": 0}]},
        {"schema_version": 1, "themes": [{**valid_entry, "size_bytes": True}]},
        {
            "schema_version": 1,
            "themes": [{**valid_entry, "tags": ["dup", "DUP"]}],
        },
        {
            "schema_version": 1,
            "themes": [
                {
                    **valid_entry,
                    "download_url": "http://example.com/insecure.utheme.zip",
                }
            ],
        },
        {
            "schema_version": 1,
            "themes": [
                {
                    **valid_entry,
                    "preview_url": "http://example.com/preview.png",
                }
            ],
        },
    ]
    for bad in bad_catalogs:
        with pytest.raises(CatalogError):
            parse_store_catalog(bad, allow_relative_urls=False)


def test_http_proxy_settings_validation_redaction_and_proxy_handler(
    tmp_path: Path,
    app_paths: AppPaths,
    service: ThemeCraftService,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # ST-03: Proxy config saved in data_dir/settings.json, scheme check,
    # clear proxy, credential redaction in logs/errors, and ProxyHandler build.
    assert service.get_settings().store_source is StoreSource.BUILTIN
    assert not app_paths.settings_file.exists()

    saved = service.update_settings(
        store_source="remote",
        catalog_url="https://themes.example.com/catalog/index.json",
        proxy_url="http://127.0.0.1:7890",
    )
    assert app_paths.settings_file == app_paths.data_dir / "settings.json"
    assert app_paths.settings_file.is_file()
    assert not (tmp_path / "config").exists()
    assert saved.store_source is StoreSource.REMOTE
    assert saved.proxy_url == "http://127.0.0.1:7890"

    # ProxyHandler verification for explicit proxy vs empty system default.
    handler = build_proxy_handler("http://127.0.0.1:7890")
    assert handler.proxies == {
        "http": "http://127.0.0.1:7890",
        "https": "http://127.0.0.1:7890",
    }
    opener = build_store_opener("https://127.0.0.1:8443")
    proxy_handlers = [
        h
        for h in opener.handlers
        if isinstance(h, urllib.request.ProxyHandler)
    ]
    assert len(proxy_handlers) == 1
    assert proxy_handlers[0].proxies == {
        "http": "https://127.0.0.1:8443",
        "https": "https://127.0.0.1:8443",
    }

    # Clear proxy preserves remote source & catalog_url.
    cleared = service.update_settings(clear_proxy=True)
    assert cleared.proxy_url == ""
    assert (
        cleared.catalog_url == "https://themes.example.com/catalog/index.json"
    )

    # Invalid schemes, missing HTTPS on catalog_url, and empty remote URL fail.
    for bad_proxy in (
        "socks5://127.0.0.1:1080",
        "ftp://127.0.0.1:21",
        "file:///tmp/proxy",
        "127.0.0.1:7890",
        "http://:7890",
        "http://127.0.0.1:99999",
    ):
        with pytest.raises(ValidationError):
            service.update_settings(proxy_url=bad_proxy)

    with pytest.raises(ValidationError):
        service.update_settings(
            store_source="remote",
            catalog_url="http://themes.example.com/index.json",
        )
    with pytest.raises(ValidationError):
        service.update_settings(store_source="remote", catalog_url="")

    # Credential redaction in validation errors, logs and TCP proxy errors.
    auth_socks_url = "socks5://alice:SuperSecretPass42@127.0.0.1:1080"
    with pytest.raises(ValidationError) as exc_info:
        service.update_settings(proxy_url=auth_socks_url)
    assert "SuperSecretPass42" not in str(exc_info.value)
    assert "alice" not in str(exc_info.value)
    assert "***@127.0.0.1:1080" in str(exc_info.value)

    caplog.set_level(logging.DEBUG)
    auth_proxy_url = "http://alice:SuperSecretPass42@127.0.0.1:7890"
    service.update_settings(
        store_source="builtin",
        proxy_url=auth_proxy_url,
    )
    assert "SuperSecretPass42" not in caplog.text
    assert "alice" not in caplog.text
    assert redact_proxy_url(auth_proxy_url) == "http://***@127.0.0.1:7890"
    assert (
        redact_sensitive_text(
            f"proxy error via {auth_proxy_url}", auth_proxy_url
        )
        == "proxy error via http://***@127.0.0.1:7890"
    )

    # Corrupted or unknown-key settings.json is rejected by SettingsStore.
    app_paths.settings_file.write_text(
        json.dumps({"schema_version": 1, "unknown_key": "x"}),
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        SettingsStore(app_paths).load()


def test_real_local_proxy_socket_receives_connect_and_redacts_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Verify urllib ProxyHandler actually connects to our local proxy socket
    # on 127.0.0.1 and redacts proxy credentials on failure.
    received_lines: list[bytes] = []

    class _ProxyStubHandler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            line = self.rfile.readline(512)
            received_lines.append(line)
            self.wfile.write(
                b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n"
            )

    with socketserver.TCPServer(
        ("127.0.0.1", 0), _ProxyStubHandler
    ) as proxy_srv:
        proxy_port = int(proxy_srv.server_address[1])
        worker = threading.Thread(target=proxy_srv.serve_forever, daemon=True)
        worker.start()
        try:
            proxy_url = (
                f"http://proxyuser:TopSecretToken99@127.0.0.1:{proxy_port}"
            )
            provider = HttpStoreProvider(
                catalog_url="https://store.theme-craft.test/index.json",
                proxy_url=proxy_url,
                timeout=3.0,
            )
            caplog.set_level(logging.DEBUG)
            with pytest.raises(CatalogError) as exc_info:
                provider.search()
            assert received_lines
            assert b"CONNECT store.theme-craft.test:443" in received_lines[0]
            assert "TopSecretToken99" not in str(exc_info.value)
            assert "proxyuser" not in str(exc_info.value)
            assert "TopSecretToken99" not in caplog.text
        finally:
            proxy_srv.shutdown()
            worker.join(timeout=2.0)
    gc.collect()


def test_download_sha256_mismatch_oversize_and_non_https_interception(
    tmp_path: Path,
    local_store_server: _LocalStoreServer,
) -> None:
    # ST-04: SHA-256 mismatch deletes temp file immediately; oversized headers
    # or bodies abort; non-HTTPS URLs and HTTP downgrade redirects are blocked.
    with pytest.raises(ValidationError):
        HttpStoreProvider("http://store.theme-craft.test/index.json")

    good_pkg = builtin_catalog_dir() / "macos-glass.utheme.zip"
    good_bytes = good_pkg.read_bytes()
    wrong_hash = "0" * 64

    catalog = {
        "schema_version": 1,
        "themes": [
            {
                "id": "bad-hash",
                "name": "Bad Hash",
                "description": "Tampered package",
                "author": "Tester",
                "version": "1.0.0",
                "tags": ["test"],
                "size_bytes": len(good_bytes),
                "sha256": wrong_hash,
                "download_url": "https://store.theme-craft.test/bad-hash.utheme.zip",
            },
            {
                "id": "too-big",
                "name": "Too Big",
                "description": "Oversized stream",
                "author": "Tester",
                "version": "1.0.0",
                "tags": ["test"],
                "size_bytes": 512,
                "sha256": file_sha256(good_pkg),
                "download_url": "https://store.theme-craft.test/too-big.utheme.zip",
            },
            {
                "id": "downgrade-redir",
                "name": "Downgrade Redirect",
                "description": "Redirects HTTPS -> HTTP",
                "author": "Tester",
                "version": "1.0.0",
                "tags": ["test"],
                "size_bytes": 512,
                "sha256": file_sha256(good_pkg),
                "download_url": "https://store.theme-craft.test/redir.utheme.zip",
            },
        ],
    }
    local_store_server.routes["/index.json"] = _RouteResponse(
        body=json.dumps(catalog).encode("utf-8")
    )
    local_store_server.routes["/bad-hash.utheme.zip"] = _RouteResponse(
        body=good_bytes
    )
    # Chunked/unadvertised body larger than max_download_bytes=2048.
    local_store_server.routes["/too-big.utheme.zip"] = _RouteResponse(
        body=b"x" * 4096,
        send_content_length=False,
    )
    local_store_server.routes["/redir.utheme.zip"] = _RouteResponse(
        status=302,
        headers={
            "Location": "http://evil.theme-craft.test/payload.utheme.zip"
        },
    )

    provider = HttpStoreProvider(
        catalog_url="https://store.theme-craft.test/index.json",
        max_download_bytes=2048,
        chunk_size=256,
        opener=local_store_server.opener,
    )
    dl_dir = tmp_path / "downloads"
    dl_dir.mkdir()

    with pytest.raises(ChecksumMismatchError):
        provider.download("bad-hash", dl_dir)
    assert list(dl_dir.iterdir()) == []

    with pytest.raises(DownloadError, match="安全上限"):
        provider.download("too-big", dl_dir)
    assert list(dl_dir.iterdir()) == []

    # Advertised Content-Length > max_download_bytes is also intercepted early.
    local_store_server.routes["/too-big.utheme.zip"] = _RouteResponse(
        body=b"x" * 4096,
        send_content_length=True,
    )
    with pytest.raises(DownloadError, match="Content-Length"):
        provider.download("too-big", dl_dir)
    assert list(dl_dir.iterdir()) == []

    with pytest.raises(DownloadError, match="重定向"):
        provider.download("downgrade-redir", dl_dir)
    assert list(dl_dir.iterdir()) == []


def test_store_end_to_end_download_sha256_inspect_import_and_safety_gate(
    tmp_path: Path,
    app_paths: AppPaths,
    fake_adapter: FakeSystemAdapter,
    local_store_server: _LocalStoreServer,
) -> None:
    # ST-05: Full pipeline over local HTTP server:
    # progress callbacks monotonically increase -> SHA-256 -> inspect_package
    # -> import_package -> apply_profile; plus malicious zip with valid SHA-256
    # is still blocked by ThemePackager!
    geek_pkg = builtin_catalog_dir() / "geek-dark.utheme.zip"
    geek_bytes = geek_pkg.read_bytes()
    geek_sha = file_sha256(geek_pkg)

    evil_zip_path = tmp_path / "evil.utheme.zip"
    with zipfile.ZipFile(evil_zip_path, "w") as zf:
        zf.writestr("manifest.json", '{"schema_version": 1}')
        zf.writestr("post_install.sh", "#!/bin/sh\necho pwn\n")
    evil_bytes = evil_zip_path.read_bytes()
    evil_sha = file_sha256(evil_zip_path)

    catalog = {
        "schema_version": 1,
        "themes": [
            {
                "id": "geek-dark",
                "name": "极客暗黑风",
                "description": "远程精选暗黑方案",
                "author": "Theme Craft Community",
                "version": "1.0.0",
                "tags": ["dark", "geek"],
                "size_bytes": len(geek_bytes),
                "sha256": geek_sha,
                "download_url": "https://store.theme-craft.test/geek-dark.utheme.zip",
            },
            {
                "id": "trojan-theme",
                "name": "Trojan Theme",
                "description": "Valid SHA-256 but contains shell script",
                "author": "Attacker",
                "version": "1.0.0",
                "tags": ["dark"],
                "size_bytes": len(evil_bytes),
                "sha256": evil_sha,
                "download_url": "https://store.theme-craft.test/trojan.utheme.zip",
            },
        ],
    }
    local_store_server.routes["/index.json"] = _RouteResponse(
        body=json.dumps(catalog).encode("utf-8")
    )
    local_store_server.routes["/geek-dark.utheme.zip"] = _RouteResponse(
        body=geek_bytes
    )
    local_store_server.routes["/trojan.utheme.zip"] = _RouteResponse(
        body=evil_bytes
    )

    provider = HttpStoreProvider(
        catalog_url="https://store.theme-craft.test/index.json",
        chunk_size=128,
        opener=local_store_server.opener,
    )
    svc = ThemeCraftService(app_paths, fake_adapter, store_provider=provider)

    # 1. Dry-run prepare + cleanup makes zero writes to data_dir / state_dir.
    before_data = (
        tree_sha256(app_paths.data_dir) if app_paths.data_dir.exists() else ""
    )
    progress_events: list[tuple[int, int]] = []
    prepared = svc.prepare_store_install(
        "geek-dark",
        on_progress=lambda done, total: progress_events.append((done, total)),
    )
    temp_archive_dir = prepared.archive_path.parent
    assert prepared.archive_path.is_file()
    assert prepared.inspection.is_safe is True
    assert len(progress_events) >= 3
    downloaded_seq = [done for done, _total in progress_events]
    assert downloaded_seq == sorted(downloaded_seq)
    assert downloaded_seq[-1] == len(geek_bytes)
    assert all(total == len(geek_bytes) for _done, total in progress_events)

    svc.cleanup_prepared_install(prepared)
    assert not prepared.archive_path.exists()
    assert not temp_archive_dir.exists()
    after_data = (
        tree_sha256(app_paths.data_dir) if app_paths.data_dir.exists() else ""
    )
    assert after_data == before_data

    # 2. Malicious package with valid SHA-256 is caught by inspect/import.
    with pytest.raises(UnsafePackageError):
        svc.install_store_theme("trojan-theme")
    assert [p.profile_id for p in svc.list_profiles()] == []

    # 3. Full install, collision protection, overwrite, and desktop apply.
    install_progress: list[int] = []
    imported = svc.install_store_theme(
        "geek-dark",
        on_progress=lambda done, _total: install_progress.append(done),
    )
    assert imported.profile.profile_id == "geek-dark"
    assert imported.overwritten is False
    assert install_progress[-1] == len(geek_bytes)
    assert not imported.inspection.archive_path.exists()

    with pytest.raises(ProfileExistsError):
        svc.install_store_theme("geek-dark", overwrite=False)
    overwritten = svc.install_store_theme("geek-dark", overwrite=True)
    assert overwritten.overwritten is True

    svc.apply_profile("geek-dark")
    assert fake_adapter.settings["interface.gtk-theme"] == "Yaru-dark"
    assert fake_adapter.settings["interface.color-scheme"] == "prefer-dark"
