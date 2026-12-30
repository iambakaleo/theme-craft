"""Online and built-in theme store catalog parsing, filtering and downloads.

Security guarantees:
- Strict ``index.json`` schema validation (unknown fields, malformed IDs,
  locked IDs and non-HTTPS remote URLs are rejected immediately).
- ``HttpStoreProvider`` builds an isolated ``OpenerDirector`` via
  ``urllib.request.build_opener(ProxyHandler(...))``, enforces ``https://``
  on requests and redirects, bounds response byte sizes, streams chunks to a
  temporary file and verifies **SHA-256** with ``hmac.compare_digest`` before
  exposing the archive to ``ThemePackager``.
- Any authentication credentials inside ``proxy_url`` are scrubbed from logs
  and error diagnostics.
"""

from __future__ import annotations

import contextlib
import hmac
import http.client
import json
import logging
import os
import ssl
import tempfile
import urllib.error
import urllib.request
from collections.abc import Sequence
from email.message import Message
from pathlib import Path
from typing import IO

from theme_craft import __version__
from theme_craft.core.builtin_catalog import builtin_catalog_dir
from theme_craft.core.constants import (
    CATALOG_INDEX_FILE_NAME,
    CATALOG_SCHEMA_VERSION,
    LOCKED_PROFILE_IDS,
    MAX_CATALOG_BYTES,
    MAX_STORE_DOWNLOAD_BYTES,
    PACKAGE_EXTENSION,
    SHA256_HEX_PATTERN,
    STORE_STREAM_CHUNK_SIZE,
    STORE_TIMEOUT_SECONDS,
)
from theme_craft.core.fs import file_sha256, read_json
from theme_craft.core.settings_store import (
    validate_https_url,
    validate_proxy_url,
)
from theme_craft.core.store_api import (
    ProgressCallback,
    redact_proxy_url,
    redact_sensitive_text,
)
from theme_craft.core.validation import (
    resolve_inside,
    validate_entry_name,
    validate_profile_id,
)
from theme_craft.errors import (
    CatalogError,
    ChecksumMismatchError,
    DownloadError,
    ManifestError,
    SafetyViolationError,
    StoreItemNotFoundError,
    ValidationError,
)
from theme_craft.models.store import StoreItem

logger = logging.getLogger(__name__)

_MAX_TEXT_LENGTH = 1024
_MAX_TAG_LENGTH = 64
_MIN_PRINTABLE_CHAR = 32
_USER_AGENT = f"ThemeCraft/{__version__}"

_CATALOG_TOP_FIELDS: frozenset[str] = frozenset(
    {"schema_version", "generated_at", "themes"}
)
_CATALOG_ITEM_FIELDS: frozenset[str] = frozenset(
    {
        "id",
        "name",
        "description",
        "author",
        "version",
        "tags",
        "size_bytes",
        "sha256",
        "download_url",
        "preview_url",
    }
)


def _require_clean_str(
    data: dict[str, object],
    key: str,
    *,
    non_empty: bool = True,
    max_length: int = _MAX_TEXT_LENGTH,
) -> str:
    """Extract and validate a bounded printable string from ``data[key]``."""
    if key not in data:
        if non_empty:
            raise CatalogError(f"商店目录缺少必填字段：{key}")
        return ""
    value = data[key]
    if not isinstance(value, str):
        raise CatalogError(f"商店目录字段 {key} 必须是字符串")
    if len(value) > max_length or any(
        ord(ch) < _MIN_PRINTABLE_CHAR for ch in value
    ):
        raise CatalogError(f"商店目录字段 {key} 过长或包含控制字符")
    cleaned = value.strip()
    if non_empty and not cleaned:
        raise CatalogError(f"商店目录字段 {key} 不能为空")
    return cleaned


def _parse_tags(raw_tags: object, item_id: str) -> tuple[str, ...]:
    """Validate the ``tags`` list of a catalog theme entry."""
    if not isinstance(raw_tags, list):
        raise CatalogError(f"主题 {item_id!r} 的 tags 必须是字符串数组")
    tags: list[str] = []
    seen: set[str] = set()
    for raw in raw_tags:
        if not isinstance(raw, str):
            raise CatalogError(f"主题 {item_id!r} 的标签必须是字符串")
        tag = raw.strip()
        if (
            not tag
            or len(tag) > _MAX_TAG_LENGTH
            or any(ord(ch) < _MIN_PRINTABLE_CHAR for ch in tag)
        ):
            raise CatalogError(f"主题 {item_id!r} 包含非法标签：{raw!r}")
        lowered = tag.lower()
        if lowered in seen:
            raise CatalogError(f"主题 {item_id!r} 存在重复标签：{tag!r}")
        seen.add(lowered)
        tags.append(tag)
    return tuple(tags)


def _validate_item_download_url(
    raw_url: str, *, item_id: str, allow_relative_urls: bool
) -> str:
    """Validate ``download_url`` for either builtin or remote catalogs."""
    if allow_relative_urls:
        is_safe_name = validate_entry_name(
            raw_url, "download_url"
        ).is_valid and raw_url.endswith(PACKAGE_EXTENSION)
        if not is_safe_name:
            raise CatalogError(
                f"内置主题 {item_id!r} 的包文件名非法：{raw_url!r}"
            )
        return raw_url
    try:
        return validate_https_url(
            raw_url, field_label=f"主题 {item_id!r} 的 download_url"
        )
    except ValidationError as error:
        raise CatalogError(str(error)) from error


def _parse_catalog_item(
    entry: object,
    *,
    allow_relative_urls: bool,
    max_download_bytes: int,
) -> StoreItem:
    """Validate one theme entry dictionary inside ``index.json``."""
    if not isinstance(entry, dict):
        raise CatalogError("商店目录 themes 条目必须是 JSON 对象")
    unknown = sorted(set(entry) - _CATALOG_ITEM_FIELDS)
    if unknown:
        joined = ", ".join(unknown)
        raise CatalogError(f"商店目录条目包含未知字段：{joined}")

    item_id = _require_clean_str(entry, "id")
    if not validate_profile_id(item_id).is_valid:
        raise CatalogError(f"商店目录包含非法方案 ID：{item_id!r}")
    if item_id in LOCKED_PROFILE_IDS:
        raise CatalogError(f"商店目录禁止声明锁定方案 ID：{item_id!r}")

    sha256 = _require_clean_str(entry, "sha256")
    if not SHA256_HEX_PATTERN.fullmatch(sha256):
        raise CatalogError(f"主题 {item_id!r} 的 sha256 格式无效")

    raw_size = entry.get("size_bytes")
    if (
        isinstance(raw_size, bool)
        or not isinstance(raw_size, int)
        or not 1 <= raw_size <= max_download_bytes
    ):
        raise CatalogError(
            f"主题 {item_id!r} 的 size_bytes 无效或超出上限：{raw_size!r}"
        )

    raw_download = _require_clean_str(entry, "download_url")
    download_url = _validate_item_download_url(
        raw_download,
        item_id=item_id,
        allow_relative_urls=allow_relative_urls,
    )
    raw_preview = _require_clean_str(entry, "preview_url", non_empty=False)
    try:
        preview_url = validate_https_url(
            raw_preview,
            field_label=f"主题 {item_id!r} 的 preview_url",
            allow_empty=True,
        )
    except ValidationError as error:
        raise CatalogError(str(error)) from error

    return StoreItem(
        item_id=item_id,
        name=_require_clean_str(entry, "name"),
        author=_require_clean_str(entry, "author"),
        description=_require_clean_str(entry, "description"),
        version=_require_clean_str(entry, "version"),
        tags=_parse_tags(entry.get("tags"), item_id),
        size_bytes=raw_size,
        sha256=sha256.lower(),
        download_url=download_url,
        preview_url=preview_url,
    )


def parse_store_catalog(
    data: object,
    *,
    allow_relative_urls: bool = False,
    max_download_bytes: int = MAX_STORE_DOWNLOAD_BYTES,
) -> tuple[StoreItem, ...]:
    """Validate a decoded ``index.json`` object and build :class:`StoreItem`s.

    Args:
        data: Decoded JSON value of ``index.json``.
        allow_relative_urls: Permit safe relative ``.utheme.zip`` filenames
            (used exclusively for the offline built-in catalog).
        max_download_bytes: Upper limit for ``size_bytes``.

    Returns:
        Validated tuple of :class:`StoreItem` entries.

    Raises:
        CatalogError: If ``data`` violates schema or security constraints.
    """
    if not isinstance(data, dict):
        raise CatalogError("商店目录 index.json 顶层必须是 JSON 对象")
    unknown = sorted(set(data) - _CATALOG_TOP_FIELDS)
    if unknown:
        joined = ", ".join(unknown)
        raise CatalogError(f"商店目录顶层包含未知字段：{joined}")

    version = data.get("schema_version")
    if isinstance(version, bool) or version != CATALOG_SCHEMA_VERSION:
        raise CatalogError(
            f"不支持的商店目录 schema_version：{version!r}"
            f"（仅支持 {CATALOG_SCHEMA_VERSION}）"
        )
    _require_clean_str(data, "generated_at", non_empty=False)

    raw_themes = data.get("themes")
    if not isinstance(raw_themes, list):
        raise CatalogError("商店目录缺少 themes 数组")

    items: list[StoreItem] = []
    seen_ids: set[str] = set()
    for entry in raw_themes:
        item = _parse_catalog_item(
            entry,
            allow_relative_urls=allow_relative_urls,
            max_download_bytes=max_download_bytes,
        )
        if item.item_id in seen_ids:
            raise CatalogError(f"商店目录存在重复的主题 ID：{item.item_id!r}")
        seen_ids.add(item.item_id)
        items.append(item)
    return tuple(items)


def collect_store_tags(items: Sequence[StoreItem]) -> tuple[str, ...]:
    """Return unique tags across ``items`` preserving first-seen order.

    Args:
        items: Store items to inspect.

    Returns:
        Deduplicated tuple of tag labels.
    """
    ordered: list[str] = []
    seen: set[str] = set()
    for item in items:
        for tag in item.tags:
            key = tag.lower()
            if key not in seen:
                seen.add(key)
                ordered.append(tag)
    return tuple(ordered)


def _matches_item(
    item: StoreItem, tokens: Sequence[str], clean_tag: str
) -> bool:
    """Return whether ``item`` matches ``clean_tag`` and all ``tokens``."""
    if clean_tag and not any(t.lower() == clean_tag for t in item.tags):
        return False
    if not tokens:
        return True
    haystack = " ".join(
        (item.item_id, item.name, item.description, item.author, *item.tags)
    ).lower()
    return all(token in haystack for token in tokens)


def filter_store_items(
    items: Sequence[StoreItem],
    *,
    query: str = "",
    tag: str | None = None,
) -> tuple[StoreItem, ...]:
    """Filter ``items`` by keyword query and optional style tag (pure).

    Args:
        items: Candidate store catalog entries.
        query: Space-separated keywords matched case-insensitively against
            id, name, description, author and tags.
        tag: Optional exact style tag filter (case-insensitive).

    Returns:
        Filtered tuple of :class:`StoreItem` entries preserving catalog order.
    """
    clean_tag = (tag or "").strip().lower()
    tokens = [part for part in query.strip().lower().split() if part]
    return tuple(
        item for item in items if _matches_item(item, tokens, clean_tag)
    )


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block HTTP redirect downgrades to non-HTTPS schemes."""

    def redirect_request(  # noqa: PLR0917
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> urllib.request.Request | None:
        """Verify ``newurl`` remains ``https://`` before redirecting."""
        try:
            validate_https_url(newurl, field_label="重定向目标 URL")
        except ValidationError as error:
            raise DownloadError(f"拒绝不安全的重定向：{error}") from error
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def build_proxy_handler(proxy_url: str = "") -> urllib.request.ProxyHandler:
    """Construct a :class:`urllib.request.ProxyHandler` for ``proxy_url``.

    Args:
        proxy_url: Optional ``http://`` or ``https://`` proxy URL; when
            empty, ``ProxyHandler()`` falls back to environment variables.

    Returns:
        Configured :class:`urllib.request.ProxyHandler`.

    Raises:
        ValidationError: If ``proxy_url`` uses an invalid scheme or host.
    """
    cleaned = validate_proxy_url(proxy_url)
    if cleaned:
        return urllib.request.ProxyHandler({"http": cleaned, "https": cleaned})
    return urllib.request.ProxyHandler()


class _ClosingTunnelHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection closing proxy-tunnel responses cleanly on 3.10."""

    def _tunnel(self) -> None:
        """Close proxy-tunnel ``HTTPResponse`` before returning or raising."""
        orig_cls = self.response_class
        responses: list[http.client.HTTPResponse] = []

        def _track_response(
            *args: object, **kwargs: object
        ) -> http.client.HTTPResponse:
            resp = orig_cls(*args, **kwargs)  # type: ignore[arg-type]
            responses.append(resp)
            return resp

        self.response_class = _track_response  # type: ignore[assignment]
        try:
            super()._tunnel()
        finally:
            self.response_class = orig_cls
            for resp in responses:
                resp.close()


class _ClosingTunnelHTTPSHandler(urllib.request.HTTPSHandler):
    """HTTPS handler using :class:`_ClosingTunnelHTTPSConnection`."""

    def https_open(
        self, req: urllib.request.Request
    ) -> http.client.HTTPResponse:
        """Open an HTTPS request with clean proxy-tunnel teardown."""
        return self.do_open(
            _ClosingTunnelHTTPSConnection,
            req,
            context=self._context,
        )


def build_store_opener(
    proxy_url: str = "",
    *,
    ssl_context: ssl.SSLContext | None = None,
    extra_handlers: Sequence[urllib.request.BaseHandler] = (),
) -> urllib.request.OpenerDirector:
    """Build an isolated ``urllib`` opener with proxy and HTTPS redirect guard.

    Args:
        proxy_url: Optional validated HTTP/HTTPS proxy URL.
        ssl_context: Optional TLS context (defaults to system CA bundle).
        extra_handlers: Optional extra handlers (used by offline unit tests).

    Returns:
        Configured :class:`urllib.request.OpenerDirector`.
    """
    handlers: list[urllib.request.BaseHandler] = [
        build_proxy_handler(proxy_url),
        _HttpsOnlyRedirectHandler(),
    ]
    if not any(
        isinstance(h, urllib.request.HTTPSHandler) for h in extra_handlers
    ):
        tls_ctx = (
            ssl.create_default_context()
            if ssl_context is None
            else ssl_context
        )
        handlers.append(_ClosingTunnelHTTPSHandler(context=tls_ctx))
    handlers.extend(extra_handlers)
    return urllib.request.build_opener(*handlers)


def _resolve_download_target(destination: Path, item_id: str) -> Path:
    """Resolve ``destination`` (directory or ``.zip`` path) to a file path."""
    if destination.exists() and destination.is_dir():
        return resolve_inside(destination, f"{item_id}{PACKAGE_EXTENSION}")
    if not destination.name.endswith(".zip"):
        destination.mkdir(parents=True, exist_ok=True)
        return resolve_inside(destination, f"{item_id}{PACKAGE_EXTENSION}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    return destination


def _verify_temp_sha256(
    temp_path: Path, *, item_id: str, expected_sha256: str
) -> None:
    """Compute disk SHA-256 of ``temp_path`` and verify constant-time match."""
    actual_sha256 = file_sha256(temp_path)
    if not hmac.compare_digest(actual_sha256.lower(), expected_sha256.lower()):
        temp_path.unlink(missing_ok=True)
        raise ChecksumMismatchError(
            f"主题包 {item_id!r} SHA-256 校验失败："
            f"期望 {expected_sha256.lower()}，实际 {actual_sha256}"
        )


def _stream_to_verified_archive(
    source_stream: IO[bytes],
    *,
    target_file: Path,
    item_id: str,
    expected_sha256: str,
    total_bytes: int,
    max_bytes: int,
    chunk_size: int = STORE_STREAM_CHUNK_SIZE,
    on_progress: ProgressCallback | None = None,
) -> Path:
    """Stream ``source_stream`` to temp file, bound size & check SHA-256."""
    target_file.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(  # noqa: SIM115 - closed below
        mode="wb",
        dir=target_file.parent,
        prefix=f".{target_file.name}.",
        suffix=".part",
        delete=False,
    )
    temp_path = Path(handle.name)
    downloaded = 0
    try:
        with handle:
            while chunk := source_stream.read(chunk_size):
                downloaded += len(chunk)
                if downloaded > max_bytes:
                    raise DownloadError(
                        f"主题包 {item_id!r} 下载体积超出安全上限"
                        f"（>{max_bytes} 字节）"
                    )
                handle.write(chunk)
                if on_progress is not None:
                    effective_total = max(total_bytes, downloaded)
                    on_progress(downloaded, effective_total)
            handle.flush()
            os.fsync(handle.fileno())
        if downloaded == 0:
            raise DownloadError(f"主题包 {item_id!r} 下载内容为空")
        _verify_temp_sha256(
            temp_path, item_id=item_id, expected_sha256=expected_sha256
        )
        temp_path.replace(target_file)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    return target_file


class BuiltinStoreProvider:
    """Offline theme store provider serving the built-in curated catalog."""

    def __init__(
        self,
        catalog_dir: Path | None = None,
        *,
        max_download_bytes: int = MAX_STORE_DOWNLOAD_BYTES,
        chunk_size: int = STORE_STREAM_CHUNK_SIZE,
    ) -> None:
        """Initialise the provider rooted at ``catalog_dir``.

        Args:
            catalog_dir: Built-in catalog directory; defaults to package data.
            max_download_bytes: Maximum allowed archive byte size.
            chunk_size: Stream read chunk size in bytes.
        """
        self._catalog_dir = (
            builtin_catalog_dir() if catalog_dir is None else catalog_dir
        )
        self._max_download_bytes = max_download_bytes
        self._chunk_size = chunk_size

    @property
    def available(self) -> bool:
        """Return whether ``index.json`` exists in the built-in catalog."""
        return (self._catalog_dir / CATALOG_INDEX_FILE_NAME).is_file()

    def _load_catalog(self) -> tuple[StoreItem, ...]:
        """Read and strictly validate ``index.json`` from disk."""
        index_path = self._catalog_dir / CATALOG_INDEX_FILE_NAME
        try:
            raw = read_json(index_path, MAX_CATALOG_BYTES)
        except ManifestError as error:
            raise CatalogError(f"读取内置商店目录失败：{error}") from error
        return parse_store_catalog(
            raw,
            allow_relative_urls=True,
            max_download_bytes=self._max_download_bytes,
        )

    def search(
        self,
        query: str = "",
        *,
        tag: str | None = None,
        page: int = 1,
    ) -> tuple[StoreItem, ...]:
        """Return built-in store items filtered by ``query`` and ``tag``.

        Args:
            query: Keyword search string.
            tag: Optional style tag filter.
            page: Page number (kept for protocol compatibility).

        Returns:
            Matching :class:`StoreItem` tuple.
        """
        del page
        return filter_store_items(self._load_catalog(), query=query, tag=tag)

    def fetch_details(self, item_id: str) -> StoreItem:
        """Look up one built-in theme by ``item_id``.

        Args:
            item_id: Requested store theme identifier.

        Returns:
            Matching :class:`StoreItem`.

        Raises:
            StoreItemNotFoundError: If ``item_id`` is not in the catalog.
        """
        for item in self._load_catalog():
            if item.item_id == item_id:
                return item
        raise StoreItemNotFoundError(f"主题商店中未找到方案：{item_id!r}")

    def download(
        self,
        item_id: str,
        destination: Path,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> Path:
        """Stream-copy and SHA-256-verify a built-in package to destination.

        Args:
            item_id: Requested store theme identifier.
            destination: Target directory or ``.utheme.zip`` file path.
            on_progress: Optional progress callback ``(downloaded, total)``.

        Returns:
            Path of the SHA-256-verified ``.utheme.zip`` file.

        Raises:
            StoreItemNotFoundError: If ``item_id`` is unknown.
            DownloadError: If the built-in archive is missing or oversized.
            ChecksumMismatchError: If the archive fails SHA-256 verification.
        """
        item = self.fetch_details(item_id)
        try:
            source_path = resolve_inside(self._catalog_dir, item.download_url)
        except (SafetyViolationError, ValidationError) as error:
            raise DownloadError(f"内置主题包路径不安全：{error}") from error
        if not source_path.is_file():
            raise DownloadError(f"缺少内置主题包文件：{source_path.name}")

        target_file = _resolve_download_target(destination, item.item_id)
        total = source_path.stat().st_size
        try:
            with source_path.open("rb") as stream:
                return _stream_to_verified_archive(
                    stream,
                    target_file=target_file,
                    item_id=item.item_id,
                    expected_sha256=item.sha256,
                    total_bytes=total,
                    max_bytes=self._max_download_bytes,
                    chunk_size=self._chunk_size,
                    on_progress=on_progress,
                )
        except OSError as error:
            raise DownloadError(f"读取内置主题包失败：{error}") from error


def _close_http_error(error: BaseException) -> None:
    """Close ``HTTPError`` response streams to prevent ``ResourceWarning``."""
    if isinstance(error, urllib.error.HTTPError):
        with contextlib.suppress(OSError):
            error.close()


def _parse_content_length(headers: object, max_bytes: int) -> int:
    """Validate optional ``Content-Length`` header against ``max_bytes``."""
    getter = getattr(headers, "get", None)
    raw = getter("Content-Length") if callable(getter) else None
    if raw is None or not str(raw).strip():
        return 0
    try:
        length = int(str(raw).strip())
    except ValueError:
        return 0
    if length < 0:
        return 0
    if length > max_bytes:
        raise DownloadError(
            f"远程响应声明的 Content-Length 超出安全上限"
            f"（{length} > {max_bytes} 字节）"
        )
    return length


class HttpStoreProvider:
    """Remote HTTPS theme store provider with proxy and SHA-256 enforcement."""

    def __init__(
        self,
        catalog_url: str,
        proxy_url: str = "",
        *,
        timeout: float = STORE_TIMEOUT_SECONDS,
        max_download_bytes: int = MAX_STORE_DOWNLOAD_BYTES,
        max_catalog_bytes: int = MAX_CATALOG_BYTES,
        chunk_size: int = STORE_STREAM_CHUNK_SIZE,
        opener: urllib.request.OpenerDirector | None = None,
    ) -> None:
        """Initialise the remote store provider.

        Args:
            catalog_url: ``https://`` URL pointing to remote ``index.json``.
            proxy_url: Optional ``http://`` or ``https://`` proxy URL.
            timeout: Socket/HTTP timeout in seconds.
            max_download_bytes: Hard cap on single package download bytes.
            max_catalog_bytes: Hard cap on ``index.json`` response bytes.
            chunk_size: Stream read chunk size in bytes.
            opener: Optional pre-built opener (used in isolated unit tests).

        Raises:
            ValidationError: If ``catalog_url`` is not ``https://`` or
                ``proxy_url`` is malformed.
        """
        self._catalog_url = validate_https_url(
            catalog_url, field_label="远程目录 URL"
        )
        self._proxy_url = validate_proxy_url(proxy_url)
        self._timeout = timeout
        self._max_download_bytes = max_download_bytes
        self._max_catalog_bytes = max_catalog_bytes
        self._chunk_size = chunk_size
        self._opener = (
            build_store_opener(self._proxy_url) if opener is None else opener
        )

    @property
    def available(self) -> bool:
        """Return ``True`` when configured with a valid HTTPS catalog URL."""
        return bool(self._catalog_url)

    @property
    def catalog_url(self) -> str:
        """Configured HTTPS catalog URL."""
        return self._catalog_url

    @property
    def redacted_proxy_url(self) -> str:
        """Configured proxy URL with credentials masked."""
        return redact_proxy_url(self._proxy_url)

    def _open_https(self, url: str) -> IO[bytes]:
        """Validate ``url`` is ``https://`` and open it with timeout."""
        checked = validate_https_url(url, field_label="远程请求 URL")
        logger.debug(
            "发起 HTTPS 请求：url=%s, proxy=%s",
            redact_proxy_url(checked),
            self.redacted_proxy_url or "<system>",
        )
        request = urllib.request.Request(  # noqa: S310 - strictly https://
            checked,
            headers={"User-Agent": _USER_AGENT},
            method="GET",
        )
        return self._opener.open(request, timeout=self._timeout)

    def _fetch_catalog(self) -> tuple[StoreItem, ...]:
        """Fetch, size-bound, decode and validate remote ``index.json``."""
        try:
            with self._open_https(self._catalog_url) as response:
                _parse_content_length(
                    getattr(response, "headers", None),
                    self._max_catalog_bytes,
                )
                payload = response.read(self._max_catalog_bytes + 1)
        except DownloadError as error:
            raise CatalogError(str(error)) from error
        except (
            urllib.error.URLError,
            TimeoutError,
            ssl.SSLError,
            OSError,
        ) as error:
            _close_http_error(error)
            safe_err = redact_sensitive_text(
                str(error), self._proxy_url, self._catalog_url
            )
            logger.warning(
                "拉取远程商店目录失败（proxy=%s）：%s",
                self.redacted_proxy_url or "<system>",
                safe_err,
            )
            raise CatalogError(f"无法拉取远程商店目录：{safe_err}") from error

        if len(payload) > self._max_catalog_bytes:
            raise CatalogError(
                f"远程商店目录超过大小上限（>{self._max_catalog_bytes} 字节）"
            )
        try:
            decoded = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise CatalogError(f"远程商店目录 JSON 格式无效：{error}") from (
                error
            )
        return parse_store_catalog(
            decoded,
            allow_relative_urls=False,
            max_download_bytes=self._max_download_bytes,
        )

    def search(
        self,
        query: str = "",
        *,
        tag: str | None = None,
        page: int = 1,
    ) -> tuple[StoreItem, ...]:
        """Fetch remote catalog and filter items by ``query`` and ``tag``.

        Args:
            query: Keyword search string.
            tag: Optional style tag filter.
            page: Page number (kept for protocol compatibility).

        Returns:
            Matching :class:`StoreItem` tuple.
        """
        del page
        return filter_store_items(self._fetch_catalog(), query=query, tag=tag)

    def fetch_details(self, item_id: str) -> StoreItem:
        """Fetch remote catalog and return metadata for ``item_id``.

        Args:
            item_id: Requested store theme identifier.

        Returns:
            Matching :class:`StoreItem`.

        Raises:
            StoreItemNotFoundError: If ``item_id`` is absent from catalog.
        """
        for item in self._fetch_catalog():
            if item.item_id == item_id:
                return item
        raise StoreItemNotFoundError(f"远程主题商店中未找到方案：{item_id!r}")

    def download(
        self,
        item_id: str,
        destination: Path,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> Path:
        """Stream-download and SHA-256-verify ``item_id`` into ``destination``.

        Args:
            item_id: Requested store theme identifier.
            destination: Target directory or ``.utheme.zip`` file path.
            on_progress: Optional progress callback ``(downloaded, total)``.

        Returns:
            Path of the SHA-256-verified ``.utheme.zip`` file.

        Raises:
            StoreItemNotFoundError: If ``item_id`` is absent from catalog.
            DownloadError: On network error, non-HTTPS URL or size overflow.
            ChecksumMismatchError: If downloaded bytes mismatch ``sha256``.
        """
        item = self.fetch_details(item_id)
        checked_url = validate_https_url(
            item.download_url, field_label="主题包下载地址"
        )
        target_file = _resolve_download_target(destination, item.item_id)
        try:
            with self._open_https(checked_url) as response:
                header_len = _parse_content_length(
                    getattr(response, "headers", None),
                    self._max_download_bytes,
                )
                total = header_len if header_len > 0 else item.size_bytes
                return _stream_to_verified_archive(
                    response,
                    target_file=target_file,
                    item_id=item.item_id,
                    expected_sha256=item.sha256,
                    total_bytes=total,
                    max_bytes=self._max_download_bytes,
                    chunk_size=self._chunk_size,
                    on_progress=on_progress,
                )
        except ChecksumMismatchError:
            raise
        except DownloadError:
            raise
        except (
            urllib.error.URLError,
            TimeoutError,
            ssl.SSLError,
            OSError,
        ) as error:
            _close_http_error(error)
            safe_err = redact_sensitive_text(
                str(error), self._proxy_url, checked_url
            )
            logger.warning(
                "下载主题包 %s 失败（proxy=%s）：%s",
                item.item_id,
                self.redacted_proxy_url or "<system>",
                safe_err,
            )
            raise DownloadError(
                f"下载主题包 {item.item_id!r} 失败：{safe_err}"
            ) from error
