"""Protocol, redaction helpers and offline fallback for the theme store.

Presentation modules (``cli`` and ``ui``) may import this module safely
without pulling in internal storage or HTTP transport details.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol, runtime_checkable
from urllib.parse import urlsplit, urlunsplit

from theme_craft.errors import StoreUnavailableError
from theme_craft.models.store import StoreItem

ProgressCallback = Callable[[int, int], None]
"""Download callback ``on_progress(downloaded_bytes, total_bytes)``."""

_CREDENTIAL_IN_URL_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/\s@]+@")


def redact_proxy_url(url: str) -> str:
    """Return ``url`` with any ``user[:password]@`` authority masked.

    Args:
        url: Raw proxy or endpoint URL string.

    Returns:
        Sanitized URL string safe for logs, CLI output and error messages.
    """
    cleaned = url.strip()
    if not cleaned:
        return ""
    parsed = urlsplit(cleaned)
    if parsed.scheme and "@" in parsed.netloc:
        _userinfo, _sep, hostport = parsed.netloc.rpartition("@")
        return urlunsplit(
            (
                parsed.scheme,
                f"***@{hostport}",
                parsed.path,
                parsed.query,
                parsed.fragment,
            )
        )
    return _CREDENTIAL_IN_URL_RE.sub(r"\1***@", cleaned)


def redact_sensitive_text(text: str, *known_urls: str) -> str:
    """Scrub URL userinfo and proxy passwords from diagnostic text.

    Args:
        text: Raw diagnostic or exception text.
        *known_urls: Optional raw URLs whose credentials must be scrubbed.

    Returns:
        Text with every credential occurrence replaced by ``***``.
    """
    sanitized = _CREDENTIAL_IN_URL_RE.sub(r"\1***@", text)
    for raw in known_urls:
        cleaned = raw.strip()
        if not cleaned:
            continue
        parsed = urlsplit(cleaned)
        userinfo, sep, _hostport = parsed.netloc.rpartition("@")
        if sep != "@" or not userinfo:
            continue
        sanitized = sanitized.replace(cleaned, redact_proxy_url(cleaned))
        sanitized = sanitized.replace(userinfo, "***")
        if parsed.password:
            sanitized = sanitized.replace(parsed.password, "***")
    return sanitized


@runtime_checkable
class ThemeStoreProvider(Protocol):
    """Source of browsable and downloadable ``.utheme.zip`` theme profiles."""

    @property
    def available(self) -> bool:
        """Return whether the provider can serve requests."""
        ...

    def search(
        self,
        query: str = "",
        *,
        tag: str | None = None,
        page: int = 1,
    ) -> Sequence[StoreItem]:
        """Return store items matching ``query`` and optional ``tag``."""
        ...

    def fetch_details(self, item_id: str) -> StoreItem:
        """Return full catalog details of ``item_id``."""
        ...

    def download(
        self,
        item_id: str,
        destination: Path,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> Path:
        """Download and SHA-256-verify an item archive into ``destination``."""
        ...


class NullStoreProvider:
    """Disabled placeholder store provider: zero items, zero network access."""

    @property
    def available(self) -> bool:
        """The placeholder is never available."""
        return False

    def search(
        self,
        query: str = "",
        *,
        tag: str | None = None,
        page: int = 1,
    ) -> Sequence[StoreItem]:
        """Return no results.

        Args:
            query: Ignored.
            tag: Ignored.
            page: Ignored.

        Returns:
            An empty tuple.
        """
        del query, tag, page
        return ()

    def fetch_details(self, item_id: str) -> StoreItem:
        """Always fail: the null provider holds no items.

        Args:
            item_id: Requested item id.

        Raises:
            StoreUnavailableError: Always.
        """
        raise StoreUnavailableError(f"主题商店当前未启用：{item_id}")

    def download(
        self,
        item_id: str,
        destination: Path,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> Path:
        """Always fail: the null provider performs no downloads.

        Args:
            item_id: Requested item id.
            destination: Ignored.
            on_progress: Ignored.

        Raises:
            StoreUnavailableError: Always.
        """
        del destination, on_progress
        raise StoreUnavailableError(f"主题商店当前未启用：{item_id}")


__all__ = [
    "NullStoreProvider",
    "ProgressCallback",
    "StoreItem",
    "StoreUnavailableError",
    "ThemeStoreProvider",
    "redact_proxy_url",
    "redact_sensitive_text",
]
