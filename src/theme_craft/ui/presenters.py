"""Pure-Python view models and presenters for the GTK4 interface.

This module intentionally does not import ``gi`` so that headless CI
runners without GTK 4 / Libadwaita installed can import and test every UI
view transformation directly.
"""

from __future__ import annotations

from dataclasses import dataclass

from theme_craft.core.service import ThemeCraftService
from theme_craft.core.store_api import (
    NullStoreProvider,
    StoreItem,
    ThemeStoreProvider,
)
from theme_craft.models import ProfileSummary


@dataclass(frozen=True, slots=True)
class ProfileRowViewModel:
    """Presentation data for one row in the 'My Profiles' page.

    Attributes:
        profile_id: Unique profile identifier.
        title: Primary display title.
        subtitle: Secondary line (id plus validation problem if any).
        badges: Ordered status labels (``当前``, ``锁定``, ``损坏``).
        is_active: Whether this profile is currently active.
        is_locked: Whether this profile is locked against edits/deletion.
        is_valid: Whether the underlying manifest passed validation.
        problem: Validation failure message when ``is_valid`` is ``False``.
    """

    profile_id: str
    title: str
    subtitle: str
    badges: tuple[str, ...]
    is_active: bool
    is_locked: bool
    is_valid: bool
    problem: str | None = None


@dataclass(frozen=True, slots=True)
class EmptyStateViewModel:
    """Presentation data for an ``Adw.StatusPage`` placeholder.

    Attributes:
        icon_name: Symbolic icon name.
        title: Headline text.
        description: Supporting guidance text.
    """

    icon_name: str
    title: str
    description: str


@dataclass(frozen=True, slots=True)
class MyProfilesViewModel:
    """Complete view state of the 'My Profiles' tab.

    Attributes:
        rows: Ordered profile rows (``ubuntu-native`` first).
        empty_state: Populated only when ``rows`` is empty.
        active_profile_id: Id of the active profile, if any.
    """

    rows: tuple[ProfileRowViewModel, ...]
    empty_state: EmptyStateViewModel | None
    active_profile_id: str | None


@dataclass(frozen=True, slots=True)
class StorePageViewModel:
    """Complete view state of the 'Theme Store' tab.

    Attributes:
        available: Whether the injected provider is online/ready.
        items: Store items matching the initial query.
        placeholder: Status page copy when the store is unavailable/empty.
    """

    available: bool
    items: tuple[StoreItem, ...]
    placeholder: EmptyStateViewModel


@dataclass(frozen=True, slots=True)
class ImportSecurityViewModel:
    """Complete view state of the 'Import & Security' tab.

    Attributes:
        icon_name: Symbolic icon name for the status header.
        title: Page headline.
        description: Summary of phase-one read-only status and phase-two plan.
        red_lines: Hard-coded safety commitments from ``ThemeCraftService``.
        managed_extensions: Human-readable managed extension labels.
    """

    icon_name: str
    title: str
    description: str
    red_lines: tuple[str, ...]
    managed_extensions: tuple[str, ...]


def build_profile_rows(
    service: ThemeCraftService,
) -> tuple[ProfileRowViewModel, ...]:
    """Build ordered profile row view models from ``service``.

    Args:
        service: Facade providing profile summaries.

    Returns:
        Immutable tuple of row view models (``ubuntu-native`` first).
    """
    return tuple(
        _to_profile_row(summary) for summary in service.list_profiles()
    )


def _to_profile_row(summary: ProfileSummary) -> ProfileRowViewModel:
    """Convert one :class:`ProfileSummary` into a row view model."""
    badges: list[str] = []
    if summary.is_active:
        badges.append("当前")
    if summary.locked:
        badges.append("锁定")
    if not summary.is_valid:
        badges.append("损坏")
    subtitle = f"ID: {summary.profile_id}"
    if summary.problem:
        subtitle = f"{subtitle} · 问题：{summary.problem}"
    return ProfileRowViewModel(
        profile_id=summary.profile_id,
        title=summary.name,
        subtitle=subtitle,
        badges=tuple(badges),
        is_active=summary.is_active,
        is_locked=summary.locked,
        is_valid=summary.is_valid,
        problem=summary.problem,
    )


def build_my_profiles_view(
    service: ThemeCraftService,
) -> MyProfilesViewModel:
    """Build the full view model for the 'My Profiles' page.

    Args:
        service: Facade providing profile summaries.

    Returns:
        View model with either rows or a ``backup-native`` empty state.
    """
    rows = build_profile_rows(service)
    active = next((row.profile_id for row in rows if row.is_active), None)
    if not rows:
        empty = EmptyStateViewModel(
            icon_name="folder-symbolic",
            title="暂无已保存的主题方案",
            description=(
                "请先运行 theme-craft backup-native 备份并锁定 "
                "Ubuntu 原生桌面基线。"
            ),
        )
        return MyProfilesViewModel(
            rows=(), empty_state=empty, active_profile_id=None
        )
    return MyProfilesViewModel(
        rows=rows, empty_state=None, active_profile_id=active
    )


def build_store_view(
    provider: ThemeStoreProvider | None = None,
) -> StorePageViewModel:
    """Build the view model for the 'Theme Store' placeholder page.

    Args:
        provider: Injected store provider; defaults to
            :class:`NullStoreProvider`.

    Returns:
        Store page view model.
    """
    store = provider if provider is not None else NullStoreProvider()
    items = tuple(store.search(""))
    placeholder = EmptyStateViewModel(
        icon_name="system-software-install-symbolic",
        title="主题商店即将推出",
        description=(
            "在线主题浏览、SHA-256 校验与安全解包将在第二期提供；"
            "当前第一期不发起任何网络请求。"
        ),
    )
    return StorePageViewModel(
        available=store.available,
        items=items,
        placeholder=placeholder,
    )


def build_import_security_view(
    service: ThemeCraftService | None = None,
) -> ImportSecurityViewModel:
    """Build the view model for the 'Import & Security' page.

    Args:
        service: Optional facade instance; static metadata is read from
            :class:`ThemeCraftService` when omitted.

    Returns:
        Import and security commitments view model.
    """
    red_lines = (
        service.safety_red_lines()
        if service is not None
        else ThemeCraftService.safety_red_lines()
    )
    extensions = (
        service.managed_extensions()
        if service is not None
        else ThemeCraftService.managed_extensions()
    )
    labels = tuple(f"{ext.display_name} ({ext.uuid})" for ext in extensions)
    return ImportSecurityViewModel(
        icon_name="security-high-symbolic",
        title="本地导入与安全边界",
        description=(
            "本地归档包导入与可视化预检将在第二期开放。"
            "Theme Craft 全程严格遵守以下安全红线："
        ),
        red_lines=red_lines,
        managed_extensions=labels,
    )
