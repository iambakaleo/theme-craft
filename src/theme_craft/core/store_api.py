"""Interface of the online theme store (implemented in phase two).

Phase one ships only the protocol and a :class:`NullStoreProvider` so the
GUI can render the "Theme Store" page without any network access.
Phase-two providers must download into a caller-provided directory only,
verify checksums, extract archives safely (no absolute paths, no ``..``,
no symlinks escaping the destination) and never execute downloaded code.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from theme_craft.errors import ThemeCraftError


class StoreUnavailableError(ThemeCraftError):
    """The online store is not available (always so in phase one)."""


@dataclass(frozen=True, slots=True)
class StoreItem:
    """One entry of the online theme store.

    Attributes:
        item_id: Store-wide unique id (also a valid profile id).
        name: Display name.
        author: Author name.
        summary: Short description.
        preview_url: HTTPS URL of a preview image.
        download_url: HTTPS URL of the profile archive.
        sha256: Expected archive checksum.
    """

    item_id: str
    name: str
    author: str = ""
    summary: str = ""
    preview_url: str = ""
    download_url: str = ""
    sha256: str = ""


@runtime_checkable
class ThemeStoreProvider(Protocol):
    """Source of downloadable theme profiles."""

    @property
    def available(self) -> bool:
        """Return whether the provider can serve requests."""
        ...

    def search(self, query: str, *, page: int = 1) -> Sequence[StoreItem]:
        """Return store items matching ``query``."""
        ...

    def fetch_details(self, item_id: str) -> StoreItem:
        """Return full details of one item."""
        ...

    def download(self, item_id: str, destination: Path) -> Path:
        """Download and verify an item archive into ``destination``."""
        ...


class NullStoreProvider:
    """Phase-one placeholder: no items, no network access."""

    @property
    def available(self) -> bool:
        """The placeholder is never available."""
        return False

    def search(self, query: str, *, page: int = 1) -> Sequence[StoreItem]:
        """Return no results.

        Args:
            query: Ignored.
            page: Ignored.

        Returns:
            An empty tuple.
        """
        del query, page
        return ()

    def fetch_details(self, item_id: str) -> StoreItem:
        """Always fail: there are no items.

        Args:
            item_id: Requested item id.

        Raises:
            StoreUnavailableError: Always.
        """
        raise StoreUnavailableError(f"主题商店将在第二期提供：{item_id}")

    def download(self, item_id: str, destination: Path) -> Path:
        """Always fail: downloads arrive in phase two.

        Args:
            item_id: Requested item id.
            destination: Ignored.

        Raises:
            StoreUnavailableError: Always.
        """
        del destination
        raise StoreUnavailableError(f"主题商店将在第二期提供：{item_id}")
