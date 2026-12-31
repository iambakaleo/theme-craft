"""Persistence and validation of user store and proxy settings.

Settings live under ``paths.data_dir / "settings.json"`` rather than
``$XDG_CONFIG_HOME`` so sandboxed test/trial runs isolating
``XDG_DATA_HOME`` and ``THEME_CRAFT_GTK4_DIR`` never touch host config or
trigger GNOME ``dconf`` read/write split behaviour.
"""

from __future__ import annotations

import logging
from urllib.parse import SplitResult, urlsplit, urlunsplit

from theme_craft.core.constants import (
    MAX_SETTINGS_BYTES,
    SETTINGS_SCHEMA_VERSION,
)
from theme_craft.core.fs import atomic_write_json, read_json
from theme_craft.core.paths import AppPaths
from theme_craft.core.store_api import (
    redact_proxy_url,
    redact_sensitive_text,
)
from theme_craft.errors import ManifestError, ValidationError
from theme_craft.models.enums import StoreSource
from theme_craft.models.store import AppSettings

logger = logging.getLogger(__name__)

_MAX_URL_LENGTH = 1024
_MIN_VISIBLE_CHAR = 33
_ALLOWED_PROXY_SCHEMES: frozenset[str] = frozenset({"http", "https"})
_ALLOWED_UI_LANGUAGES: frozenset[str] = frozenset({"auto", "zh_CN", "en_US"})
_ALLOWED_SETTINGS_FIELDS: frozenset[str] = frozenset(
    {
        "schema_version",
        "store_source",
        "catalog_url",
        "proxy_url",
        "crash_logging_enabled",
        "ui_language",
    }
)


def normalize_ui_language_setting(raw_language: object) -> str:
    """Normalize ``ui_language`` into ``auto``, ``zh_CN`` or ``en_US``."""
    if isinstance(raw_language, str):
        cleaned = raw_language.strip()
        if cleaned in _ALLOWED_UI_LANGUAGES:
            return cleaned
    return "auto"


def _split_clean_url(raw_url: str, *, field_label: str) -> SplitResult:
    """Reject control/whitespace characters and return ``urlsplit`` result."""
    safe_display = redact_proxy_url(raw_url)
    if len(raw_url) > _MAX_URL_LENGTH:
        raise ValidationError(
            f"{field_label}长度不能超过 {_MAX_URL_LENGTH} 个字符"
        )
    if any(ord(ch) < _MIN_VISIBLE_CHAR for ch in raw_url):
        raise ValidationError(
            f"{field_label}包含非法空白或控制字符：{safe_display}"
        )
    parsed = urlsplit(raw_url)
    try:
        _ = parsed.port
    except ValueError as error:
        raise ValidationError(
            f"{field_label}端口号无效：{safe_display}"
        ) from error
    return parsed


def validate_https_url(
    raw_url: str,
    *,
    field_label: str = "远程目录 URL",
    allow_empty: bool = False,
) -> str:
    """Validate that ``raw_url`` uses ``https://`` and carries a hostname.

    Args:
        raw_url: Candidate URL string.
        field_label: Human-readable field label for error diagnostics.
        allow_empty: Whether an empty/blank string is permitted.

    Returns:
        Trimmed, validated ``https://`` URL (or ``""`` when allowed).

    Raises:
        ValidationError: If the URL is empty, malformed or non-HTTPS.
    """
    cleaned = raw_url.strip()
    if not cleaned:
        if allow_empty:
            return ""
        raise ValidationError(f"{field_label}不能为空")
    parsed = _split_clean_url(cleaned, field_label=field_label)
    safe_display = redact_proxy_url(cleaned)
    if parsed.scheme.lower() != "https":
        raise ValidationError(
            f"{field_label}仅允许使用 https:// 加密协议"
            f"（拒绝明文或本地协议）：{safe_display}"
        )
    if not parsed.hostname:
        raise ValidationError(f"{field_label}缺少有效主机名：{safe_display}")
    return urlunsplit(
        ("https", parsed.netloc, parsed.path, parsed.query, parsed.fragment)
    )


def validate_proxy_url(raw_proxy: str) -> str:
    """Validate an optional ``http://`` or ``https://`` proxy URL.

    Any authentication credentials inside ``raw_proxy`` are redacted in
    raised error messages.

    Args:
        raw_proxy: Candidate proxy URL (empty means system environment).

    Returns:
        Trimmed, validated proxy URL (or ``""``).

    Raises:
        ValidationError: If the scheme is not ``http``/``https`` or the
            host/port is malformed.
    """
    cleaned = raw_proxy.strip()
    if not cleaned:
        return ""
    parsed = _split_clean_url(cleaned, field_label="HTTP 代理地址")
    safe_display = redact_proxy_url(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in _ALLOWED_PROXY_SCHEMES:
        raise ValidationError(
            f"HTTP 代理地址仅支持 http:// 或 https:// 协议：{safe_display}"
        )
    if not parsed.hostname:
        raise ValidationError(f"HTTP 代理地址缺少有效主机名：{safe_display}")
    return urlunsplit(
        (scheme, parsed.netloc, parsed.path, parsed.query, parsed.fragment)
    )


def parse_store_source(raw_source: StoreSource | str) -> StoreSource:
    """Convert ``raw_source`` into a validated :class:`StoreSource`.

    Args:
        raw_source: Enum member or raw string (``builtin`` / ``remote``).

    Returns:
        Matching :class:`StoreSource`.

    Raises:
        ValidationError: If ``raw_source`` is not a supported source mode.
    """
    if isinstance(raw_source, StoreSource):
        return raw_source
    cleaned = raw_source.strip().lower()
    try:
        return StoreSource(cleaned)
    except ValueError as error:
        choices = ", ".join(member.value for member in StoreSource)
        raise ValidationError(
            f"非法商店来源 {raw_source!r}（可选：{choices}）"
        ) from error


def validate_app_settings(settings: AppSettings) -> AppSettings:
    """Validate all fields of an :class:`AppSettings` instance.

    Args:
        settings: Candidate settings object.

    Returns:
        Normalized :class:`AppSettings`.

    Raises:
        ValidationError: If any field violates protocol or schema rules.
    """
    if (
        isinstance(settings.schema_version, bool)
        or settings.schema_version != SETTINGS_SCHEMA_VERSION
    ):
        raise ValidationError(
            f"不支持的 settings.json schema_version：{settings.schema_version}"
        )
    if not isinstance(settings.crash_logging_enabled, bool):
        raise ValidationError(
            "settings.json 的 crash_logging_enabled 必须是布尔值"
        )
    source = parse_store_source(settings.store_source)
    catalog_url = validate_https_url(
        settings.catalog_url,
        field_label="远程目录 URL",
        allow_empty=(source is StoreSource.BUILTIN),
    )
    proxy_url = validate_proxy_url(settings.proxy_url)
    ui_language = normalize_ui_language_setting(settings.ui_language)
    return AppSettings(
        schema_version=SETTINGS_SCHEMA_VERSION,
        store_source=source,
        catalog_url=catalog_url,
        proxy_url=proxy_url,
        crash_logging_enabled=settings.crash_logging_enabled,
        ui_language=ui_language,
    )


def parse_settings_dict(data: object) -> AppSettings:
    """Validate a decoded ``settings.json`` dictionary strictly.

    Args:
        data: Decoded JSON payload.

    Returns:
        Validated :class:`AppSettings`.

    Raises:
        ValidationError: If ``data`` contains unknown keys, bad types or
            invalid URLs.
    """
    if not isinstance(data, dict):
        raise ValidationError("settings.json 必须是 JSON 对象")
    unknown = sorted(set(data) - _ALLOWED_SETTINGS_FIELDS)
    if unknown:
        joined = ", ".join(unknown)
        raise ValidationError(f"settings.json 包含未知字段：{joined}")
    raw_version = data.get("schema_version", SETTINGS_SCHEMA_VERSION)
    if isinstance(raw_version, bool) or not isinstance(raw_version, int):
        raise ValidationError("settings.json schema_version 必须是整数")
    raw_source = data.get("store_source", StoreSource.BUILTIN.value)
    raw_catalog = data.get("catalog_url", "")
    raw_proxy = data.get("proxy_url", "")
    raw_crash = data.get("crash_logging_enabled", False)
    raw_language = data.get("ui_language", "auto")
    if not (
        isinstance(raw_source, str)
        and isinstance(raw_catalog, str)
        and isinstance(raw_proxy, str)
    ):
        raise ValidationError(
            "settings.json 的 store_source、catalog_url 与 "
            "proxy_url 必须是字符串"
        )
    if not isinstance(raw_crash, bool):
        raise ValidationError(
            "settings.json 的 crash_logging_enabled 必须是布尔值"
        )
    return validate_app_settings(
        AppSettings(
            schema_version=raw_version,
            store_source=parse_store_source(raw_source),
            catalog_url=raw_catalog,
            proxy_url=raw_proxy,
            crash_logging_enabled=raw_crash,
            ui_language=normalize_ui_language_setting(raw_language),
        )
    )


def serialize_settings(settings: AppSettings) -> dict[str, object]:
    """Convert :class:`AppSettings` into canonical JSON dictionary form.

    Args:
        settings: Validated settings instance.

    Returns:
        JSON-serialisable dictionary.
    """
    return {
        "schema_version": settings.schema_version,
        "store_source": settings.store_source.value,
        "catalog_url": settings.catalog_url,
        "proxy_url": settings.proxy_url,
        "crash_logging_enabled": settings.crash_logging_enabled,
        "ui_language": settings.ui_language,
    }


class SettingsStore:
    """Read and atomically persist ``<data_dir>/settings.json``."""

    def __init__(self, paths: AppPaths) -> None:
        """Initialise the store bound to ``paths.settings_file``.

        Args:
            paths: Application directories.
        """
        self._paths = paths

    def load(self) -> AppSettings:
        """Load persisted settings, returning defaults when absent.

        Returns:
            Validated :class:`AppSettings`.

        Raises:
            ValidationError: If ``settings.json`` exists but is corrupted.
        """
        path = self._paths.settings_file
        if not path.exists():
            return AppSettings()
        try:
            raw = read_json(path, MAX_SETTINGS_BYTES)
        except ManifestError as error:
            safe_msg = redact_sensitive_text(str(error))
            msg = f"读取 settings.json 失败：{safe_msg}"
            raise ValidationError(msg) from error
        return parse_settings_dict(raw)

    def save(self, settings: AppSettings) -> AppSettings:
        """Validate and atomically write ``settings`` to ``settings.json``.

        Args:
            settings: Settings to persist.

        Returns:
            Normalized :class:`AppSettings`.
        """
        checked = validate_app_settings(settings)
        atomic_write_json(
            self._paths.settings_file, serialize_settings(checked)
        )
        logger.info(
            "已更新主题商店配置：source=%s, catalog=%s, proxy=%s",
            checked.store_source.value,
            redact_proxy_url(checked.catalog_url) or "<builtin>",
            redact_proxy_url(checked.proxy_url) or "<system>",
        )
        return checked

    def update(
        self,
        *,
        store_source: StoreSource | str | None = None,
        catalog_url: str | None = None,
        proxy_url: str | None = None,
        clear_proxy: bool = False,
        crash_logging_enabled: bool | None = None,
        ui_language: str | None = None,
    ) -> AppSettings:
        """Partially update persisted store and diagnostic settings atomically.

        Args:
            store_source: New ``builtin`` or ``remote`` source mode.
            catalog_url: New remote ``https://`` catalog URL.
            proxy_url: New ``http://`` or ``https://`` proxy URL.
            clear_proxy: Reset ``proxy_url`` to ``""`` when ``True``.
            crash_logging_enabled: Enable or disable local sanitized crash
                logs when not ``None``.
            ui_language: GUI language preference (``auto``, ``zh_CN``,
                ``en_US``) when not ``None``.

        Returns:
            Updated and persisted :class:`AppSettings`.

        Raises:
            ValidationError: If inputs conflict or violate validation rules.
        """
        if clear_proxy and proxy_url is not None:
            raise ValidationError("不能同时设置代理地址与 --clear-proxy")
        current = self.load()
        next_source = (
            current.store_source
            if store_source is None
            else parse_store_source(store_source)
        )
        next_catalog = (
            current.catalog_url if catalog_url is None else catalog_url
        )
        next_proxy = _resolve_next_proxy(
            current.proxy_url, proxy_url=proxy_url, clear_proxy=clear_proxy
        )
        next_crash = (
            current.crash_logging_enabled
            if crash_logging_enabled is None
            else crash_logging_enabled
        )
        next_language = (
            current.ui_language
            if ui_language is None
            else normalize_ui_language_setting(ui_language)
        )
        return self.save(
            AppSettings(
                schema_version=SETTINGS_SCHEMA_VERSION,
                store_source=next_source,
                catalog_url=next_catalog,
                proxy_url=next_proxy,
                crash_logging_enabled=next_crash,
                ui_language=next_language,
            )
        )


def _resolve_next_proxy(
    current_proxy: str,
    *,
    proxy_url: str | None,
    clear_proxy: bool,
) -> str:
    """Resolve the next proxy URL from update arguments."""
    if clear_proxy:
        return ""
    if proxy_url is not None:
        return proxy_url
    return current_proxy
