"""Pure-Python view models and presenters for the GTK4 interface.

This module intentionally does not import ``gi`` so that headless CI
runners without GTK 4 / Libadwaita installed can import and test every UI
view transformation, form validation and error mapping directly.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from theme_craft.core.constants import (
    LOCKED_PROFILE_IDS,
    MANAGED_EXTENSIONS,
    MANAGED_EXTENSIONS_BY_UUID,
    NATIVE_PROFILE_ID,
    PACKAGE_EXTENSION,
    PROFILE_ID_PATTERN,
)
from theme_craft.core.service import ThemeCraftService
from theme_craft.core.store_api import (
    NullStoreProvider,
    StoreItem,
    ThemeStoreProvider,
    redact_proxy_url,
)
from theme_craft.errors import (
    AdapterError,
    BaselineExistsError,
    BaselineMissingError,
    CatalogError,
    ChecksumMismatchError,
    CommandFailedError,
    CommandNotFoundError,
    CommandTimeoutError,
    DownloadError,
    Gtk4ConflictError,
    InvalidProfileIdError,
    ManifestError,
    NoSnapshotError,
    PackageError,
    ProfileExistsError,
    ProfileLockedError,
    ProfileNotFoundError,
    RollbackFailedError,
    SafetyViolationError,
    StoreError,
    StoreItemNotFoundError,
    StoreUnavailableError,
    SwitchFailedError,
    SwitchInProgressError,
    ThemeCraftError,
    UnsafePackageError,
    ValidationError,
)
from theme_craft.models import (
    ALL_COMPONENTS,
    AppSettings,
    DesktopIntegrationStatus,
    DockClickAction,
    DockPosition,
    DockTransparencyMode,
    ExtensionDeploymentPlan,
    ExtensionOwnership,
    ExtensionSlot,
    ExtensionsOverview,
    ImportInspectionReport,
    ManagedExtensionDetail,
    ProfileSummary,
    SettingValue,
    StoreSource,
    SwitchOptions,
    ThemeComponent,
    TweakPreset,
    TweakStateReport,
)
from theme_craft.ui.i18n import tr

_MAX_FORM_TEXT_LENGTH = 1024
_MIN_PRINTABLE_CODEPOINT = 32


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
        can_apply: Whether this row's Apply button should be enabled.
        can_export: Whether this row's Export button should be enabled.
        can_delete: Whether this row's Delete button should be enabled.
    """

    profile_id: str
    title: str
    subtitle: str
    badges: tuple[str, ...]
    is_active: bool
    is_locked: bool
    is_valid: bool
    problem: str | None = None
    can_apply: bool = True
    can_export: bool = True
    can_delete: bool = True
    missing_extensions: tuple[str, ...] = ()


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
class StoreCardViewModel:
    """Presentation data for one curated or remote theme card in Tab 2.

    Attributes:
        item_id: Unique theme identifier.
        title: Display name.
        version: Package version string.
        author: Author name.
        description: Summary paragraph.
        size_label: Human-readable archive size (for example ``1.0 KiB``).
        metadata_line: Compact line combining version, author and size.
        tags: Style filter tags.
        is_installed: Whether a profile with ``item_id`` exists locally.
        is_active: Whether ``item_id`` is the currently active desktop theme.
        badges: Status badges such as ``("当前", "已安装")``.
        action_label: Button label (``下载并安装``).
    """

    item_id: str
    title: str
    version: str
    author: str
    description: str
    size_label: str
    metadata_line: str
    tags: tuple[str, ...]
    is_installed: bool
    is_active: bool
    badges: tuple[str, ...]
    action_label: str = "下载并安装"
    missing_extensions: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StoreDownloadProgressViewModel:
    """Progress bar view state during store package streaming download.

    Attributes:
        fraction: Progress ratio in ``[0.0, 1.0]``.
        indeterminate: ``True`` when total byte size is unknown.
        label: Localized human-readable progress text.
    """

    fraction: float
    indeterminate: bool
    label: str


@dataclass(frozen=True, slots=True)
class StoreSettingsViewModel:
    """View state for the store source and HTTP proxy configuration form.

    Attributes:
        store_source: Active :class:`StoreSource` enum member.
        source_index: ComboRow index (0 for ``builtin``, 1 for ``remote``).
        is_remote: Whether ``store_source`` is ``REMOTE``.
        catalog_url: Persisted remote ``https://`` catalog URL.
        proxy_url: Persisted proxy URL (raw for editing if non-credentialed,
            or current value).
        redacted_proxy_url: Credential-masked proxy URL for status labels.
        status_summary: Single-line summary of active source and proxy.
    """

    store_source: StoreSource
    source_index: int
    is_remote: bool
    catalog_url: str
    proxy_url: str
    redacted_proxy_url: str
    status_summary: str


@dataclass(frozen=True, slots=True)
class StoreSettingsRequest:
    """Validated form payload for updating store source and HTTP proxy.

    Attributes:
        store_source: Validated :class:`StoreSource`.
        catalog_url: Normalized ``https://`` URL (or ``""`` for builtin).
        proxy_url: Normalized ``http://`` or ``https://`` proxy URL.
    """

    store_source: StoreSource
    catalog_url: str
    proxy_url: str


@dataclass(frozen=True, slots=True)
class StorePageViewModel:
    """Complete view state of the 'Theme Store' tab.

    Attributes:
        available: Whether the injected provider is online/ready.
        items: Store items matching the current query and tag filter.
        placeholder: Status page copy when unavailable, empty or failed.
        cards: Presentation cards built from ``items``.
        available_tags: Deduplicated style tags across the catalog.
        selected_tag: Active tag filter (``""`` means all tags).
        query: Active search query text.
        status_summary: Current store source and redacted proxy status hint.
        has_error: Whether fetching the catalog failed with a store error.
    """

    available: bool
    items: tuple[StoreItem, ...]
    placeholder: EmptyStateViewModel
    cards: tuple[StoreCardViewModel, ...] = ()
    available_tags: tuple[str, ...] = ()
    selected_tag: str = ""
    query: str = ""
    status_summary: str = ""
    has_error: bool = False


@dataclass(frozen=True, slots=True)
class ImportSecurityViewModel:
    """Complete view state of the 'Import & Security' tab.

    Attributes:
        icon_name: Symbolic icon name for the status header.
        title: Page headline.
        description: Summary of safety guardrails and phase-two plan.
        red_lines: Hard-coded safety commitments from ``ThemeCraftService``.
        managed_extensions: Human-readable managed extension labels.
        has_baseline: Whether ``ubuntu-native`` baseline has been captured.
        active_profile_id: Currently active profile identifier, if any.
    """

    icon_name: str
    title: str
    description: str
    red_lines: tuple[str, ...]
    managed_extensions: tuple[str, ...]
    has_baseline: bool = False
    active_profile_id: str | None = None


@dataclass(frozen=True, slots=True)
class ComponentChoiceViewModel:
    """Display metadata for one selectable :class:`ThemeComponent`.

    Attributes:
        component: Domain enum value.
        label: Short localized component title.
        description: Explanation of which settings belong to this group.
    """

    component: ThemeComponent
    label: str
    description: str


@dataclass(frozen=True, slots=True)
class SaveProfileRequest:
    """Validated form payload for saving the current desktop as a profile.

    Attributes:
        profile_id: Validated canonical profile identifier.
        name: Non-empty display name.
        description: Optional clean description string.
        update: Whether to overwrite an existing unlocked profile.
    """

    profile_id: str
    name: str
    description: str
    update: bool


@dataclass(frozen=True, slots=True)
class DeleteConfirmationViewModel:
    """Dialog copy generated after verifying a profile may be deleted.

    Attributes:
        profile_id: Target profile identifier.
        heading: Confirmation dialog title.
        body: Confirmation warning message.
        will_revert_to_native: ``True`` when deleting the active profile
            requires switching back to ``ubuntu-native`` first.
    """

    profile_id: str
    heading: str
    body: str
    will_revert_to_native: bool


@dataclass(frozen=True, slots=True)
class ErrorFeedback:
    """Localized user-facing error copy mapped from domain exceptions.

    Attributes:
        title: Short dialog headline.
        detail: Friendly explanation and recovery guidance.
        toast: Concise one-line message suitable for ``Adw.Toast``.
    """

    title: str
    detail: str
    toast: str


@dataclass(frozen=True, slots=True)
class ImportPreflightViewModel:
    """Presentation data for the ``.utheme.zip`` preflight inspection dialog.

    Attributes:
        archive_name: Basename of the selected ``.utheme.zip`` file.
        is_safe: Whether the archive passed all security and schema checks.
        status_badge: Short status badge label (``安全通过`` or ``已拦截``).
        status_summary: Headline summary of the preflight scan.
        initial_profile_id: Default target profile identifier.
        name: Display name from ``manifest.json`` (or fallback).
        author: Author text (or fallback).
        description: Description text (or fallback).
        version: Profile version string.
        size_summary: Formatted archive size, uncompressed size and file count.
        has_collision: Whether ``initial_profile_id`` collides locally.
        collision_notice: Warning guidance when ``has_collision`` is ``True``.
        missing_extensions: Human-readable labels of missing extensions.
        blocking_reasons: Blocking security or validation error messages.
        warnings: Non-blocking compatibility warning messages.
        can_confirm: Initial sensitivity of the 'Confirm Import' button.
        extension_settings_summary: Localized summary of bundled managed
            extension dconf parameters.
    """

    archive_name: str
    is_safe: bool
    status_badge: str
    status_summary: str
    initial_profile_id: str
    name: str
    author: str
    description: str
    version: str
    size_summary: str
    has_collision: bool
    collision_notice: str
    missing_extensions: tuple[str, ...]
    blocking_reasons: tuple[str, ...]
    warnings: tuple[str, ...]
    can_confirm: bool
    extension_settings_summary: str = ""


@dataclass(frozen=True, slots=True)
class ImportTargetRequest:
    """Validated target parameters from the import preflight dialog.

    Attributes:
        target_id: Validated canonical destination profile identifier.
        overwrite: Whether replacing an existing unlocked profile is allowed.
    """

    target_id: str
    overwrite: bool


@dataclass(frozen=True, slots=True)
class GuiLaunchOptions:
    """Validated command-line options for ``theme-craft gui``.

    Attributes:
        safe_mode: Launch the minimal Safe Mode emergency window directly.
        archive_path: Validated local ``.utheme.zip`` path for preflight open.
    """

    safe_mode: bool = False
    archive_path: Path | None = None


@dataclass(frozen=True, slots=True)
class DiagnosticsViewModel:
    """View state for the 'Diagnostics & Crash Logs' section in Tab 3.

    Attributes:
        crash_logging_enabled: Whether opt-in sanitized crash logs are active.
        log_count: Number of retained crash log files currently on disk.
        logs_dir: Filesystem path of the crash logs directory.
        status_subtitle: Localized summary of log count and storage location.
        can_clear: Whether the 'Clear Crash Logs' button should be enabled.
    """

    crash_logging_enabled: bool
    log_count: int
    logs_dir: str
    status_subtitle: str
    can_clear: bool


@dataclass(frozen=True, slots=True)
class DesktopIntegrationViewModel:
    """View state for user-level desktop shortcut & MIME association in Tab 3.

    Attributes:
        is_installed: Whether launcher, SVG icon and MIME XML are all present.
        has_any_file: Whether any of the three integration files is present.
        status_badge: Status badge (``已注册``, ``部分注册`` or ``未注册``).
        status_subtitle: Localized summary of shortcut & ``.utheme.zip`` state.
        install_label: Button label (``重新注册`` or ``一键注册``).
        can_install: Whether the register button is enabled.
        can_uninstall: Whether the unregister button is enabled.
    """

    is_installed: bool
    has_any_file: bool
    status_badge: str
    status_subtitle: str
    install_label: str
    can_install: bool
    can_uninstall: bool


@dataclass(frozen=True, slots=True)
class SafeModeActionViewModel:
    """Metadata for one emergency recovery action in ``SafeModeWindow``.

    Attributes:
        action_id: Stable identifier (``rollback``, ``restore-native``,
            ``disable-extensions``, ``continue-normal``).
        title: Primary action headline.
        subtitle: Explanation of what the emergency action changes.
        button_label: Action button label.
        enabled: Whether the button can currently be clicked.
        destructive: Whether to apply Libadwaita destructive button styling.
        requires_confirm: Whether clicking opens a confirmation dialog first.
        confirm_heading: Confirmation dialog title when ``requires_confirm``.
        confirm_body: Confirmation dialog explanation text.
    """

    action_id: str
    title: str
    subtitle: str
    button_label: str
    enabled: bool = True
    destructive: bool = False
    requires_confirm: bool = False
    confirm_heading: str = ""
    confirm_body: str = ""


@dataclass(frozen=True, slots=True)
class SafeModeViewModel:
    """Complete pure-Python view state for the Safe Mode emergency window.

    Attributes:
        title: Window title.
        headline: Status banner headline.
        description: Guidance paragraph explaining safe mode isolation.
        active_profile_id: Currently active profile id, if any.
        snapshot_available: Whether a rollback snapshot is ready.
        has_baseline: Whether ``ubuntu-native`` baseline is captured.
        actions: Ordered four emergency actions.
        diagnostics: Crash log status and clear button state.
    """

    title: str
    headline: str
    description: str
    active_profile_id: str | None
    snapshot_available: bool
    has_baseline: bool
    actions: tuple[SafeModeActionViewModel, ...]
    diagnostics: DiagnosticsViewModel


COMPONENT_CHOICES: tuple[ComponentChoiceViewModel, ...] = (
    ComponentChoiceViewModel(
        ThemeComponent.THEME,
        "主题与配色",
        "GTK / Shell 主题、GTK4 资产、深浅色模式与强调色",
    ),
    ComponentChoiceViewModel(
        ThemeComponent.ICONS,
        "图标主题",
        "系统应用与文件夹图标集",
    ),
    ComponentChoiceViewModel(
        ThemeComponent.CURSOR,
        "光标主题",
        "鼠标指针外观样式（不修改指针大小）",
    ),
    ComponentChoiceViewModel(
        ThemeComponent.WALLPAPER,
        "桌面壁纸",
        "浅色与深色模式桌面背景图片及缩放方式",
    ),
    ComponentChoiceViewModel(
        ThemeComponent.FONTS,
        "字体设置",
        "界面字体、文档字体、等宽字体与窗口标题栏字体",
    ),
    ComponentChoiceViewModel(
        ThemeComponent.LAYOUT,
        "面板与窗口布局",
        "窗口标题栏按钮位置与 Dock 面板停靠布局",
    ),
    ComponentChoiceViewModel(
        ThemeComponent.EXTENSIONS,
        "托管扩展启停",
        "12 项视觉与面板托管扩展开关（不触碰日常工具扩展）",
    ),
)


def list_component_choices() -> tuple[ComponentChoiceViewModel, ...]:
    """Return ordered metadata for every selectable theme component.

    Returns:
        Tuple of all seven :class:`ComponentChoiceViewModel` definitions.
    """
    return (
        ComponentChoiceViewModel(
            ThemeComponent.THEME,
            tr("主题与配色"),
            tr("GTK / Shell 主题、GTK4 资产、深浅色模式与强调色"),
        ),
        ComponentChoiceViewModel(
            ThemeComponent.ICONS,
            tr("图标主题"),
            tr("系统应用与文件夹图标集"),
        ),
        ComponentChoiceViewModel(
            ThemeComponent.CURSOR,
            tr("光标主题"),
            tr("鼠标指针外观样式（不修改指针大小）"),
        ),
        ComponentChoiceViewModel(
            ThemeComponent.WALLPAPER,
            tr("桌面壁纸"),
            tr("浅色与深色模式桌面背景图片及缩放方式"),
        ),
        ComponentChoiceViewModel(
            ThemeComponent.FONTS,
            tr("字体设置"),
            tr("界面字体、文档字体、等宽字体与窗口标题栏字体"),
        ),
        ComponentChoiceViewModel(
            ThemeComponent.LAYOUT,
            tr("面板与窗口布局"),
            tr("窗口标题栏按钮位置与 Dock 面板停靠布局"),
        ),
        ComponentChoiceViewModel(
            ThemeComponent.EXTENSIONS,
            tr("托管扩展启停"),
            tr("12 项视觉与面板托管扩展开关（不触碰日常工具扩展）"),
        ),
    )


def build_switch_options(
    selected: Iterable[ThemeComponent],
    *,
    dry_run: bool = False,
) -> SwitchOptions:
    """Validate selected components and construct :class:`SwitchOptions`.

    Args:
        selected: Iterable of checked :class:`ThemeComponent` items.
        dry_run: Whether to build dry-run options.

    Returns:
        Validated :class:`SwitchOptions`.

    Raises:
        ValidationError: If no component is selected.
    """
    components = frozenset(selected)
    if not components:
        raise ValidationError(tr("请至少勾选一项要应用的主题组件。"))
    return SwitchOptions(components=components, dry_run=dry_run)


def summarize_selected_components(
    selected: Iterable[ThemeComponent],
) -> str:
    """Build a concise localized summary of checked components.

    Args:
        selected: Iterable of checked :class:`ThemeComponent` items.

    Returns:
        Human-readable summary line for UI subtitles.
    """
    components = frozenset(selected)
    choices = list_component_choices()
    total = len(choices)
    if not components:
        return tr("当前范围：未勾选任何组件（请至少选择 1 项）")
    if components == ALL_COMPONENTS:
        return tr("当前范围：全部组件（共 {total} 项）", total=total)
    labels = [item.label for item in choices if item.component in components]
    joined = tr("、").join(labels)
    return tr(
        "当前范围：{labels}（{count}/{total} 项）",
        labels=joined,
        count=len(labels),
        total=total,
    )


def _validate_clean_form_text(
    value: str, *, field_label: str, allow_empty: bool
) -> str:
    """Trim and validate a single-line form field against schema bounds."""
    cleaned = value.strip()
    if not cleaned and not allow_empty:
        raise ValidationError(tr("{field}不能为空。", field=field_label))
    if len(cleaned) > _MAX_FORM_TEXT_LENGTH:
        raise ValidationError(
            tr(
                "{field}长度不能超过 {max_len} 个字符。",
                field=field_label,
                max_len=_MAX_FORM_TEXT_LENGTH,
            )
        )
    if any(ord(ch) < _MIN_PRINTABLE_CODEPOINT for ch in cleaned):
        raise ValidationError(
            tr("{field}不能包含换行或控制字符。", field=field_label)
        )
    return cleaned


def _is_row_locked(item: ProfileSummary | ProfileRowViewModel) -> bool:
    """Extract the lock status from a summary or row view model."""
    if item.profile_id in LOCKED_PROFILE_IDS:
        return True
    if isinstance(item, ProfileRowViewModel):
        return item.is_locked
    return item.locked


def _check_existing_for_save(
    profile_id: str,
    *,
    update: bool,
    existing_profiles: Sequence[ProfileSummary | ProfileRowViewModel] | None,
) -> None:
    """Enforce lock, duplicate and update constraints against known rows."""
    if profile_id in LOCKED_PROFILE_IDS:
        raise ProfileLockedError(
            tr(
                "方案「{profile_id}」为受保护的锁定方案，禁止创建或覆盖。",
                profile_id=profile_id,
            )
        )
    if existing_profiles is None:
        return
    by_id = {item.profile_id: item for item in existing_profiles}
    target = by_id.get(profile_id)
    if target is not None and _is_row_locked(target):
        raise ProfileLockedError(
            tr(
                "方案「{profile_id}」已锁定，禁止覆盖更新。",
                profile_id=profile_id,
            )
        )
    if not update and target is not None:
        raise ProfileExistsError(
            tr(
                "方案「{profile_id}」已存在；"
                "如需替换请勾选「覆盖更新已有自定义方案」。",
                profile_id=profile_id,
            )
        )
    if update and target is None:
        raise ProfileNotFoundError(
            tr(
                "未找到已有自定义方案「{profile_id}」，无法执行覆盖更新。",
                profile_id=profile_id,
            )
        )


def validate_save_profile_form(
    raw_profile_id: str,
    raw_name: str,
    raw_description: str = "",
    *,
    update: bool = False,
    existing_profiles: (
        Sequence[ProfileSummary | ProfileRowViewModel] | None
    ) = None,
) -> SaveProfileRequest:
    """Validate user inputs from the 'Save Current Desktop' dialog.

    Args:
        raw_profile_id: Candidate profile id entered by the user.
        raw_name: Display name entered by the user.
        raw_description: Optional description text.
        update: Whether the user checked overwrite-existing mode.
        existing_profiles: Optional snapshot of current profiles for
            immediate collision and lock checks.

    Returns:
        Validated :class:`SaveProfileRequest`.

    Raises:
        InvalidProfileIdError: If ``raw_profile_id`` is empty or malformed.
        ProfileLockedError: If targeting ``ubuntu-native`` or a locked item.
        ProfileExistsError: If creating an already-existing id.
        ProfileNotFoundError: If updating a non-existent id.
        ValidationError: If ``raw_name`` is empty or text fields are invalid.
    """
    profile_id = raw_profile_id.strip()
    if not profile_id or not PROFILE_ID_PATTERN.fullmatch(profile_id):
        raise InvalidProfileIdError(
            tr(
                "非法方案 ID {profile_id}：仅允许小写字母、数字和连字符"
                "（1-64 位，且首尾不能为连字符）。",
                profile_id=repr(profile_id),
            )
        )
    _check_existing_for_save(
        profile_id, update=update, existing_profiles=existing_profiles
    )
    name = _validate_clean_form_text(
        raw_name, field_label=tr("方案名称"), allow_empty=False
    )
    description = _validate_clean_form_text(
        raw_description, field_label=tr("方案描述"), allow_empty=True
    )
    return SaveProfileRequest(
        profile_id=profile_id,
        name=name,
        description=description,
        update=update,
    )


def ensure_profile_deletable(
    profile_id: str, *, is_locked: bool = False
) -> None:
    """Verify that ``profile_id`` is not protected against deletion.

    Args:
        profile_id: Target profile identifier.
        is_locked: Whether the profile's manifest marks it locked.

    Raises:
        ProfileLockedError: If ``profile_id`` is locked.
    """
    if is_locked or profile_id in LOCKED_PROFILE_IDS:
        raise ProfileLockedError(
            tr(
                "方案「{profile_id}」为锁定保护方案，禁止删除。",
                profile_id=profile_id,
            )
        )


def prepare_delete_profile(
    target: ProfileRowViewModel | ProfileSummary,
) -> DeleteConfirmationViewModel:
    """Validate deletion eligibility and build confirmation dialog copy.

    Args:
        target: Profile row or summary selected for deletion.

    Returns:
        Confirmation dialog view model.

    Raises:
        ProfileLockedError: If ``target`` is ``ubuntu-native`` or locked.
    """
    ensure_profile_deletable(
        target.profile_id, is_locked=_is_row_locked(target)
    )
    title = (
        target.title
        if isinstance(target, ProfileRowViewModel)
        else target.name
    )
    if target.is_active:
        return DeleteConfirmationViewModel(
            profile_id=target.profile_id,
            heading=tr("确认删除当前激活方案「{title}」？", title=title),
            body=tr(
                "方案「{title}」（ID: {profile_id}）当前正在使用中。\n"
                "确认删除后，系统将先自动切回 Ubuntu 原生方案"
                "（ubuntu-native），再永久移除该方案。",
                title=title,
                profile_id=target.profile_id,
            ),
            will_revert_to_native=True,
        )
    return DeleteConfirmationViewModel(
        profile_id=target.profile_id,
        heading=tr("确认删除方案「{title}」？", title=title),
        body=tr(
            "即将永久删除方案「{title}」（ID: {profile_id}）"
            "及其关联资产，此操作不可撤销。",
            title=title,
            profile_id=target.profile_id,
        ),
        will_revert_to_native=False,
    )


def _error_templates() -> tuple[
    tuple[type[ThemeCraftError], str, str, str], ...
]:
    """Return localized exception-to-feedback templates in active language."""
    return (
        (
            Gtk4ConflictError,
            tr("检测到 GTK4 配置文件冲突"),
            tr(
                "检测到用户配置目录 gtk-4.0 中存在非本工具托管的自定义文件。"
                "为保护您的个人文件，本次切换已中止且未覆盖任何配置。"
            ),
            tr("GTK4 配置冲突：已保护现有用户文件并中止切换"),
        ),
        (
            ProfileLockedError,
            tr("锁定方案受保护"),
            tr(
                "Ubuntu 原生基线或锁定方案受安全红线保护，禁止删除或覆盖修改。"
            ),
            tr("操作被拦截：锁定方案不可删除或覆盖"),
        ),
        (
            BaselineMissingError,
            tr("尚未备份 Ubuntu 原生基线"),
            tr(
                "执行此操作前需先建立锁定的原生桌面基线。"
                "请前往「导入与安全」页点击「备份原生基线」后再试。"
            ),
            tr("缺少原生基线：请先在「导入与安全」页完成基线备份"),
        ),
        (
            BaselineExistsError,
            tr("Ubuntu 原生基线已存在"),
            tr(
                "当前已存在锁定的原生桌面基线；如确需更新基线，"
                "请在确认提示中选择覆盖重新捕获。"
            ),
            tr("原生基线已存在，未执行覆盖"),
        ),
        (
            SwitchInProgressError,
            tr("正在执行其他主题任务"),
            tr(
                "另一个 Theme Craft 进程或后台任务正在持有事务锁，请稍候再试。"
            ),
            tr("操作繁忙：另一个切换或备份任务正在进行中"),
        ),
        (
            NoSnapshotError,
            tr("暂无可用的回滚快照"),
            tr(
                "当前没有可撤销的上一次切换快照；如需恢复初始外观，"
                "可直接应用「Ubuntu 原生」方案。"
            ),
            tr("暂无可回滚的切换快照"),
        ),
        (
            ProfileExistsError,
            tr("同名主题方案已存在"),
            tr(
                "该方案 ID 已存在；如需替换现有自定义方案，"
                "请勾选「覆盖更新已有自定义方案」。"
            ),
            tr("方案 ID 已存在，请更换 ID 或勾选覆盖更新"),
        ),
        (
            ProfileNotFoundError,
            tr("未找到指定的主题方案"),
            tr("目标方案不存在或已被删除，请刷新方案列表后重试。"),
            tr("未找到目标主题方案"),
        ),
        (
            InvalidProfileIdError,
            tr("方案 ID 格式无效"),
            tr(
                "方案 ID 只能包含小写字母、数字和连字符"
                "（1-64 位，首尾非连字符）。"
            ),
            tr("方案 ID 格式不符合要求"),
        ),
        (
            ManifestError,
            tr("方案清单校验未通过"),
            tr(
                "主题方案的 manifest.json 损坏或包含不允许的字段，已拒绝加载。"
            ),
            tr("方案清单损坏或校验失败"),
        ),
        (
            UnsafePackageError,
            tr("拦截到高风险主题归档包"),
            tr(
                "该主题包触发了安全防线（如路径穿越、压缩炸弹、脚本或"
                "可执行文件），已被安全预检拦截且未解压任何文件。"
            ),
            tr("危险主题包已被安全拦截"),
        ),
        (
            PackageError,
            tr("主题归档包无效或损坏"),
            tr("主题归档包无法打开、缺少必要资产或清单校验失败，已中止导入。"),
            tr("主题包无效或校验未通过"),
        ),
        (
            ChecksumMismatchError,
            tr("主题包 SHA-256 校验未通过"),
            tr(
                "下载的主题包哈希值与商店目录声明不一致，可能已损坏或被篡改，"
                "临时下载文件已被立即清除。"
            ),
            tr("SHA-256 校验失败：已拒绝并清理临时文件"),
        ),
        (
            DownloadError,
            tr("主题包下载失败"),
            tr(
                "无法完成主题包安全下载或文件超出体积上限，"
                "请检查网络连接与 HTTP 代理配置。"
            ),
            tr("主题包下载失败，请检查网络或代理设置"),
        ),
        (
            CatalogError,
            tr("无法加载主题商店目录"),
            tr(
                "拉取或校验商店目录 index.json 失败，请检查远程 HTTPS 目录"
                "地址或切回内置精选目录。"
            ),
            tr("加载主题商店目录失败"),
        ),
        (
            StoreItemNotFoundError,
            tr("未找到指定的商店主题"),
            tr("当前商店目录中不存在该主题方案，请刷新商店列表后重试。"),
            tr("未在商店目录中找到该主题"),
        ),
        (
            StoreUnavailableError,
            tr("主题商店当前不可用"),
            tr("当前商店服务未启用，可在「导入与安全」页切换为内置精选目录。"),
            tr("主题商店当前不可用"),
        ),
        (
            StoreError,
            tr("主题商店访问异常"),
            tr("访问主题商店目录或校验下载文件时发生错误。"),
            tr("主题商店操作未成功"),
        ),
        (
            ValidationError,
            tr("输入内容校验未通过"),
            tr("请根据提示检查所填写或勾选的参数后重试。"),
            tr("输入参数校验未通过"),
        ),
        (
            SafetyViolationError,
            tr("触发安全红线拦截"),
            tr("所请求的操作触及系统安全边界，已被自动拦截。"),
            tr("操作触及安全红线，已被拦截"),
        ),
        (
            CommandTimeoutError,
            tr("系统命令响应超时"),
            tr(
                "调用桌面配置接口超时，请确认当前处于正常的 GNOME 桌面会话中。"
            ),
            tr("桌面系统命令执行超时"),
        ),
        (
            CommandNotFoundError,
            tr("缺少必要的系统桌面工具"),
            tr(
                "未找到 gsettings、dconf 或 gnome-extensions 命令，"
                "请确认运行在 Ubuntu GNOME 桌面环境中。"
            ),
            tr("缺少 GNOME 系统命令行工具"),
        ),
        (
            CommandFailedError,
            tr("桌面环境配置命令执行失败"),
            tr(
                "调用 GNOME 配置或扩展接口返回非零状态，"
                "请查看下方详细错误信息。"
            ),
            tr("桌面配置命令执行失败"),
        ),
        (
            AdapterError,
            tr("桌面环境交互异常"),
            tr("读取或写入 GNOME 桌面配置时发生错误。"),
            tr("桌面环境交互失败"),
        ),
    )


def _format_transaction_error(
    error: SwitchFailedError | RollbackFailedError,
) -> ErrorFeedback:
    """Format transactional switch/rollback failures carrying ``step``."""
    if isinstance(error, SwitchFailedError):
        return ErrorFeedback(
            title=tr("主题切换失败（已自动回滚）"),
            detail=tr(
                "在步骤「{step}」遇到错误，已完成逆序回滚，"
                "桌面保持切换前状态。\n\n详情：{error}",
                step=error.step,
                error=error,
            ),
            toast=tr(
                "切换失败，已在步骤「{step}」后自动回滚", step=error.step
            ),
        )
    return ErrorFeedback(
        title=tr("切换失败且自动回滚遇到异常"),
        detail=tr(
            "步骤「{step}」执行失败，且自动回滚未完全成功。"
            "请前往「导入与安全」页执行紧急恢复。\n\n详情：{error}",
            step=error.step,
            error=error,
        ),
        toast=tr("自动回滚异常，请前往「导入与安全」页执行紧急恢复"),
    )


def format_error_feedback(error: BaseException) -> ErrorFeedback:
    """Map any exception into localized UI feedback copy.

    Args:
        error: Raised domain or runtime exception.

    Returns:
        Structured :class:`ErrorFeedback` for ``Adw.Toast`` and dialogs.
    """
    if isinstance(error, (SwitchFailedError, RollbackFailedError)):
        return _format_transaction_error(error)
    message = str(error).strip()
    for exc_type, title, guidance, toast in _error_templates():
        if isinstance(error, exc_type):
            if exc_type is ValidationError and message:
                return ErrorFeedback(
                    title=title,
                    detail=message,
                    toast=tr(
                        "{toast}：{message}", toast=toast, message=message
                    ),
                )
            detail = (
                tr(
                    "{guidance}\n\n详情：{message}",
                    guidance=guidance,
                    message=message,
                )
                if message
                else guidance
            )
            return ErrorFeedback(title=title, detail=detail, toast=toast)
    detail = (
        tr("执行操作时发生错误：{message}", message=message)
        if message
        else tr("发生未知错误。")
    )
    return ErrorFeedback(
        title=tr("操作未能完成"),
        detail=detail,
        toast=(
            tr("操作失败：{message}", message=message)
            if message
            else tr("操作失败")
        ),
    )


def _resolve_profile_missing_extensions(
    service: ThemeCraftService | None,
    profile_id: str,
    *,
    is_valid: bool,
) -> tuple[str, ...]:
    """Return missing downloadable extension UUIDs for ``profile_id``."""
    if service is None or not is_valid or profile_id in LOCKED_PROFILE_IDS:
        return ()
    try:
        return service.plan_profile_extensions(profile_id).to_download
    except ThemeCraftError:
        return ()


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
        _to_profile_row(
            summary,
            missing_extensions=_resolve_profile_missing_extensions(
                service,
                summary.profile_id,
                is_valid=summary.is_valid,
            ),
        )
        for summary in service.list_profiles()
    )


def _to_profile_row(
    summary: ProfileSummary,
    *,
    missing_extensions: tuple[str, ...] = (),
) -> ProfileRowViewModel:
    """Convert one :class:`ProfileSummary` into a row view model."""
    is_locked = summary.locked or summary.profile_id in LOCKED_PROFILE_IDS
    badges: list[str] = []
    if summary.is_active:
        badges.append(tr("当前"))
    if is_locked:
        badges.append(tr("锁定"))
    if not summary.is_valid:
        badges.append(tr("损坏"))
    if missing_extensions:
        badges.append(tr("缺 {count} 项扩展", count=len(missing_extensions)))
    subtitle = f"ID: {summary.profile_id}"
    if summary.problem:
        subtitle = tr(
            "{subtitle} · 问题：{problem}",
            subtitle=subtitle,
            problem=summary.problem,
        )
    return ProfileRowViewModel(
        profile_id=summary.profile_id,
        title=summary.name,
        subtitle=subtitle,
        badges=tuple(badges),
        is_active=summary.is_active,
        is_locked=is_locked,
        is_valid=summary.is_valid,
        problem=summary.problem,
        can_apply=summary.is_valid,
        can_export=summary.is_valid,
        can_delete=not is_locked,
        missing_extensions=missing_extensions,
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
            title=tr("暂无已保存的主题方案"),
            description=tr(
                "请先前往「导入与安全」页备份原生基线，或运行 "
                "theme-craft backup-native 锁定 Ubuntu 原生桌面。"
            ),
        )
        return MyProfilesViewModel(
            rows=(), empty_state=empty, active_profile_id=None
        )
    return MyProfilesViewModel(
        rows=rows, empty_state=None, active_profile_id=active
    )


def format_store_status_summary(settings: AppSettings) -> str:
    """Format a credential-safe status line for the active store & proxy.

    Args:
        settings: Active :class:`AppSettings`.

    Returns:
        Human-readable localized summary string.
    """
    if settings.store_source is StoreSource.REMOTE:
        safe_catalog = redact_proxy_url(settings.catalog_url) or tr("未配置")
        source_text = tr("远程 HTTPS 仓库（{catalog}）", catalog=safe_catalog)
    else:
        source_text = tr("内置精选目录（离线可用）")
    safe_proxy = redact_proxy_url(settings.proxy_url)
    proxy_text = (
        tr("HTTP 代理：{proxy}", proxy=safe_proxy)
        if safe_proxy
        else tr("网络代理：系统默认")
    )
    return tr(
        "当前来源：{source} · {proxy}",
        source=source_text,
        proxy=proxy_text,
    )


def extract_store_tags(items: Sequence[StoreItem]) -> tuple[str, ...]:
    """Collect unique style tags across ``items`` preserving catalog order.

    Args:
        items: Catalog items.

    Returns:
        Deduplicated tuple of tag strings.
    """
    tags: list[str] = []
    seen: set[str] = set()
    for item in items:
        for tag in item.tags:
            key = tag.lower()
            if key not in seen:
                seen.add(key)
                tags.append(tag)
    return tuple(tags)


def filter_store_catalog(
    items: Sequence[StoreItem],
    *,
    query: str = "",
    tag: str | None = None,
) -> tuple[StoreItem, ...]:
    """Filter store items by keyword query and optional style tag (pure).

    Args:
        items: Candidate catalog entries.
        query: Search text matched against id, name, description, author, tags.
        tag: Optional exact style tag filter (case-insensitive).

    Returns:
        Filtered tuple of :class:`StoreItem` records.
    """
    clean_tag = (tag or "").strip().lower()
    tokens = [part for part in query.strip().lower().split() if part]
    matched: list[StoreItem] = []
    for item in items:
        if clean_tag and not any(t.lower() == clean_tag for t in item.tags):
            continue
        if tokens:
            haystack = " ".join(
                (
                    item.item_id,
                    item.name,
                    item.description,
                    item.author,
                    *item.tags,
                )
            ).lower()
            if not all(token in haystack for token in tokens):
                continue
        matched.append(item)
    return tuple(matched)


def _to_store_card(
    item: StoreItem,
    *,
    installed_ids: set[str],
    active_id: str | None,
    missing_extensions: tuple[str, ...] = (),
) -> StoreCardViewModel:
    """Convert one :class:`StoreItem` into a :class:`StoreCardViewModel`."""
    is_installed = item.item_id in installed_ids
    is_active = item.item_id == active_id
    badges: list[str] = []
    if is_active:
        badges.append(tr("当前"))
    if is_installed:
        badges.append(tr("已安装"))
    size_label = (
        format_byte_size(item.size_bytes)
        if item.size_bytes > 0
        else tr("未知大小")
    )
    author = item.author or tr("社区贡献者")
    version = item.version or "1.0.0"
    meta = tr(
        "v{version} · 作者：{author} · 大小：{size}",
        version=version,
        author=author,
        size=size_label,
    )
    return StoreCardViewModel(
        item_id=item.item_id,
        title=item.name,
        version=version,
        author=author,
        description=item.description or tr("纯声明式精选桌面主题方案"),
        size_label=size_label,
        metadata_line=meta,
        tags=item.tags,
        is_installed=is_installed,
        is_active=is_active,
        badges=tuple(badges),
        action_label=tr("下载并安装"),
        missing_extensions=missing_extensions,
    )


def _resolve_store_target(
    target: ThemeCraftService | ThemeStoreProvider | None,
    installed_profiles: Sequence[ProfileSummary] | None,
) -> tuple[ThemeStoreProvider, str, Sequence[ProfileSummary]]:
    """Extract provider, status summary and installed profiles from target."""
    if isinstance(target, ThemeCraftService):
        settings = target.get_settings()
        profiles = (
            target.list_profiles()
            if installed_profiles is None
            else installed_profiles
        )
        return (
            target.store_provider,
            format_store_status_summary(settings),
            profiles,
        )
    provider = target if target is not None else NullStoreProvider()
    summary = format_store_status_summary(AppSettings())
    return provider, summary, installed_profiles or ()


def build_store_view(
    provider: ThemeCraftService | ThemeStoreProvider | None = None,
    *,
    query: str = "",
    tag: str | None = None,
    installed_profiles: Sequence[ProfileSummary] | None = None,
    service: ThemeCraftService | None = None,
) -> StorePageViewModel:
    """Build the view model for the 'Theme Store' tab.

    Args:
        provider: :class:`ThemeCraftService` or injected
            :class:`ThemeStoreProvider` (defaults to ``NullStoreProvider``).
        query: Optional keyword search query.
        tag: Optional style tag filter.
        installed_profiles: Optional installed profile summaries override.
        service: Optional :class:`ThemeCraftService` used to inspect missing
            extensions for already-installed store cards when ``provider`` is
            an injected :class:`ThemeStoreProvider`.

    Returns:
        Complete :class:`StorePageViewModel`.
    """
    store, status_summary, profiles = _resolve_store_target(
        provider, installed_profiles
    )
    ext_service = (
        service
        if service is not None
        else (provider if isinstance(provider, ThemeCraftService) else None)
    )
    clean_query = query.strip()
    clean_tag = (tag or "").strip()
    if not store.available:
        placeholder = EmptyStateViewModel(
            icon_name="system-software-install-symbolic",
            title=tr("主题商店即将推出"),
            description=tr(
                "在线主题浏览、SHA-256 校验与安全解包将在第二期提供；"
                "当前离线模式不发起任何网络请求。"
            ),
        )
        return StorePageViewModel(
            available=False,
            items=(),
            placeholder=placeholder,
            query=clean_query,
            selected_tag=clean_tag,
            status_summary=status_summary,
        )

    try:
        all_items = tuple(store.search(""))
    except StoreError as error:
        feedback = format_error_feedback(error)
        return StorePageViewModel(
            available=True,
            items=(),
            placeholder=EmptyStateViewModel(
                icon_name="network-error-symbolic",
                title=feedback.title,
                description=feedback.detail,
            ),
            query=clean_query,
            selected_tag=clean_tag,
            status_summary=status_summary,
            has_error=True,
        )

    tags = extract_store_tags(all_items)
    filtered = filter_store_catalog(
        all_items, query=clean_query, tag=clean_tag or None
    )
    installed_by_id = {row.profile_id: row for row in profiles}
    installed_ids = set(installed_by_id)
    active_id = next((r.profile_id for r in profiles if r.is_active), None)
    cards = tuple(
        _to_store_card(
            item,
            installed_ids=installed_ids,
            active_id=active_id,
            missing_extensions=(
                _resolve_profile_missing_extensions(
                    ext_service,
                    item.item_id,
                    is_valid=installed_by_id[item.item_id].is_valid,
                )
                if item.item_id in installed_by_id
                else ()
            ),
        )
        for item in filtered
    )
    empty = EmptyStateViewModel(
        icon_name="edit-find-symbolic",
        title=tr("未找到匹配的精选主题方案"),
        description=tr(
            "请尝试调整搜索关键词，或将标签筛选切换回「全部风格」。"
        ),
    )
    return StorePageViewModel(
        available=True,
        items=filtered,
        placeholder=empty,
        cards=cards,
        available_tags=tags,
        selected_tag=clean_tag,
        query=clean_query,
        status_summary=status_summary,
        has_error=False,
    )


def format_download_progress(
    theme_name: str,
    downloaded_bytes: int,
    total_bytes: int,
) -> StoreDownloadProgressViewModel:
    """Build progress bar display state for a running store download.

    Args:
        theme_name: Display title of the theme being downloaded.
        downloaded_bytes: Bytes transferred so far.
        total_bytes: Expected total bytes (``0`` if unknown).

    Returns:
        :class:`StoreDownloadProgressViewModel`.
    """
    done = max(0, downloaded_bytes)
    if total_bytes > 0:
        fraction = min(1.0, done / total_bytes)
        percent = round(fraction * 100)
        label = tr(
            "正在下载「{name}」并校验 SHA-256：{done} / {total} ({percent}%)",
            name=theme_name,
            done=format_byte_size(done),
            total=format_byte_size(total_bytes),
            percent=percent,
        )
        return StoreDownloadProgressViewModel(
            fraction=fraction,
            indeterminate=False,
            label=label,
        )
    return StoreDownloadProgressViewModel(
        fraction=0.0,
        indeterminate=True,
        label=tr(
            "正在下载「{name}」：{done}",
            name=theme_name,
            done=format_byte_size(done),
        ),
    )


def build_store_settings_view(
    service: ThemeCraftService | None = None,
) -> StoreSettingsViewModel:
    """Build the form view state for store source and HTTP proxy settings.

    Args:
        service: Optional facade providing persisted :class:`AppSettings`.

    Returns:
        :class:`StoreSettingsViewModel`.
    """
    settings = service.get_settings() if service is not None else AppSettings()
    is_remote = settings.store_source is StoreSource.REMOTE
    redacted = redact_proxy_url(settings.proxy_url)
    return StoreSettingsViewModel(
        store_source=settings.store_source,
        source_index=1 if is_remote else 0,
        is_remote=is_remote,
        catalog_url=settings.catalog_url,
        proxy_url=settings.proxy_url,
        redacted_proxy_url=redacted,
        status_summary=format_store_status_summary(settings),
    )


def _validate_ui_url(
    raw_url: str,
    *,
    field_label: str,
    allowed_schemes: frozenset[str],
    allow_empty: bool,
) -> str:
    """Validate an HTTPS catalog URL or HTTP/HTTPS proxy URL for UI forms."""
    cleaned = raw_url.strip()
    if not cleaned:
        if allow_empty:
            return ""
        raise ValidationError(tr("{field}不能为空。", field=field_label))
    safe_display = redact_proxy_url(cleaned)
    if len(cleaned) > _MAX_FORM_TEXT_LENGTH or any(
        ord(ch) <= _MIN_PRINTABLE_CODEPOINT for ch in cleaned
    ):
        raise ValidationError(
            tr(
                "{field}包含非法空白或控制字符：{value}",
                field=field_label,
                value=safe_display,
            )
        )
    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in allowed_schemes:
        allowed = tr(" 或 ").join(f"{s}://" for s in sorted(allowed_schemes))
        raise ValidationError(
            tr(
                "{field}仅允许使用 {allowed} 协议：{value}",
                field=field_label,
                allowed=allowed,
                value=safe_display,
            )
        )
    if not parsed.hostname:
        raise ValidationError(
            tr(
                "{field}缺少有效主机名：{value}",
                field=field_label,
                value=safe_display,
            )
        )
    try:
        _ = parsed.port
    except ValueError as error:
        raise ValidationError(
            tr(
                "{field}端口号无效：{value}",
                field=field_label,
                value=safe_display,
            )
        ) from error
    return urlunsplit(
        (scheme, parsed.netloc, parsed.path, parsed.query, parsed.fragment)
    )


def validate_store_settings_form(
    raw_source: StoreSource | str,
    raw_catalog_url: str,
    raw_proxy_url: str,
) -> StoreSettingsRequest:
    """Validate user inputs from the store source & HTTP proxy form.

    Args:
        raw_source: Selected source mode (``builtin`` or ``remote``).
        raw_catalog_url: Custom remote ``index.json`` HTTPS URL input.
        raw_proxy_url: Optional ``http://`` or ``https://`` proxy URL input.

    Returns:
        Validated :class:`StoreSettingsRequest`.

    Raises:
        ValidationError: If any input violates protocol or hostname rules.
    """
    if isinstance(raw_source, StoreSource):
        source = raw_source
    else:
        try:
            source = StoreSource(raw_source.strip().lower())
        except ValueError as error:
            raise ValidationError(
                tr("不支持的商店目录来源：{source}", source=repr(raw_source))
            ) from error

    catalog_url = _validate_ui_url(
        raw_catalog_url,
        field_label=tr("远程目录 URL"),
        allowed_schemes=frozenset({"https"}),
        allow_empty=(source is StoreSource.BUILTIN),
    )
    proxy_url = _validate_ui_url(
        raw_proxy_url,
        field_label=tr("HTTP 代理地址"),
        allowed_schemes=frozenset({"http", "https"}),
        allow_empty=True,
    )
    return StoreSettingsRequest(
        store_source=source,
        catalog_url=catalog_url,
        proxy_url=proxy_url,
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
    has_baseline = (
        service.has_native_baseline() if service is not None else False
    )
    active_id: str | None = None
    if service is not None:
        active_id = next(
            (p.profile_id for p in service.list_profiles() if p.is_active),
            None,
        )
    labels = tuple(f"{ext.display_name} ({ext.uuid})" for ext in extensions)
    return ImportSecurityViewModel(
        icon_name="security-high-symbolic",
        title=tr("安全保护、恢复与本地导入"),
        description=tr(
            "支持 15 秒自动回滚保护、原生基线备份与一键紧急恢复。"
            "Theme Craft 全程严格遵守以下安全红线："
        ),
        red_lines=red_lines,
        managed_extensions=labels,
        has_baseline=has_baseline,
        active_profile_id=active_id,
    )


_KIB = 1024
_MIB = 1024 * 1024
_EXTENSION_LABELS: dict[str, str] = {
    ext.uuid: f"{ext.display_name} ({ext.uuid})" for ext in MANAGED_EXTENSIONS
}
_UNSAFE_REPORT_CODES: frozenset[str] = frozenset(
    {
        "encrypted-entry",
        "executable-file",
        "forbidden-script",
        "path-traversal",
        "special-file",
        "zip-bomb",
        "zip-symlink",
    }
)


def default_export_filename(profile_id: str) -> str:
    """Return the default sanitized archive filename for ``profile_id``.

    Args:
        profile_id: Source profile identifier.

    Returns:
        ``<profile_id>.utheme.zip``.
    """
    return f"{profile_id}{PACKAGE_EXTENSION}"


def format_byte_size(num_bytes: int) -> str:
    """Format a byte count into a compact human-readable string.

    Args:
        num_bytes: Non-negative byte size.

    Returns:
        Formatted text in ``B``, ``KiB`` or ``MiB``.
    """
    if num_bytes < _KIB:
        return f"{num_bytes} B"
    if num_bytes < _MIB:
        return f"{num_bytes / _KIB:.1f} KiB"
    return f"{num_bytes / _MIB:.2f} MiB"


def _known_existing_map(
    existing_profiles: Sequence[ProfileSummary | ProfileRowViewModel] | None,
) -> dict[str, ProfileSummary | ProfileRowViewModel]:
    """Index existing profiles by ``profile_id`` when provided."""
    if existing_profiles is None:
        return {}
    return {item.profile_id: item for item in existing_profiles}


def build_import_preflight_view(
    report: ImportInspectionReport,
    existing_profiles: (
        Sequence[ProfileSummary | ProfileRowViewModel] | None
    ) = None,
) -> ImportPreflightViewModel:
    """Transform an :class:`ImportInspectionReport` into dialog view data.

    Args:
        report: Read-only preflight inspection report.
        existing_profiles: Optional current profile rows for collision checks.

    Returns:
        Pure-Python :class:`ImportPreflightViewModel` ready for the UI dialog.
    """
    by_id = _known_existing_map(existing_profiles)
    initial_id = report.profile_id or report.manifest_id
    has_collision = report.target_exists or (
        bool(initial_id) and initial_id in by_id
    )
    collision_notice = (
        tr(
            "方案「{profile_id}」已存在，可修改下方目标 ID 重命名导入"
            "或开启覆盖。",
            profile_id=initial_id,
        )
        if report.is_safe and has_collision
        else ""
    )
    missing_labels = tuple(
        _EXTENSION_LABELS.get(uuid, uuid) for uuid in report.missing_extensions
    )
    blocking = tuple(
        f"{issue.field}: {issue.message}" if issue.field else issue.message
        for issue in report.errors
    )
    non_collision_warnings = tuple(
        issue.message
        for issue in report.warnings
        if issue.code not in {"profile-exists", "extension-missing"}
    )
    size_summary = tr(
        "归档 {archive} · 解压后 {uncompressed}（共 {count} 个文件）",
        archive=format_byte_size(report.archive_bytes),
        uncompressed=format_byte_size(report.total_uncompressed_bytes),
        count=report.file_count,
    )
    status_badge = tr("安全通过") if report.is_safe else tr("已拦截")
    status_summary = (
        tr("已通过防路径穿越、防压缩炸弹、禁脚本与清单结构校验")
        if report.is_safe
        else tr("检测到安全风险或清单校验错误，已阻止导入")
    )
    extension_settings_summary = (
        tr(
            "内含扩展配置：共 {ext_count} 项托管扩展（{key_count} 个参数）",
            ext_count=report.extension_settings_extension_count,
            key_count=report.extension_settings_key_count,
        )
        if report.extension_settings_extension_count > 0
        else tr("无托管扩展配置参数")
    )
    return ImportPreflightViewModel(
        archive_name=report.archive_path.name,
        is_safe=report.is_safe,
        status_badge=status_badge,
        status_summary=status_summary,
        initial_profile_id=initial_id,
        name=report.name or tr("（无法解析方案名称）"),
        author=report.author or tr("未署名"),
        description=report.description or tr("无描述"),
        version=report.version or tr("未知"),
        size_summary=size_summary,
        has_collision=has_collision,
        collision_notice=collision_notice,
        missing_extensions=missing_labels,
        blocking_reasons=blocking,
        warnings=non_collision_warnings,
        can_confirm=report.is_safe and not has_collision,
        extension_settings_summary=extension_settings_summary,
    )


def validate_import_target_form(
    report: ImportInspectionReport,
    raw_target_id: str,
    *,
    overwrite: bool = False,
    existing_profiles: (
        Sequence[ProfileSummary | ProfileRowViewModel] | None
    ) = None,
) -> ImportTargetRequest:
    """Validate target ID and overwrite settings for package import.

    Args:
        report: Preflight report of the candidate package.
        raw_target_id: Target profile ID entered in the preflight dialog.
        overwrite: Whether replacing an existing unlocked profile is enabled.
        existing_profiles: Optional snapshot of existing profiles.

    Returns:
        Validated :class:`ImportTargetRequest`.

    Raises:
        UnsafePackageError: If ``report`` flagged archive security violations.
        ProfileLockedError: If ``report`` or ``raw_target_id`` targets a lock.
        PackageError: If ``report`` failed format or schema checks.
        InvalidProfileIdError: If ``raw_target_id`` is malformed.
        ProfileExistsError: If ``raw_target_id`` collides without overwrite.
    """
    if not report.is_safe:
        _raise_preflight_blocker(report)
    target_id = raw_target_id.strip()
    if not target_id or not PROFILE_ID_PATTERN.fullmatch(target_id):
        raise InvalidProfileIdError(
            tr(
                "非法方案 ID {profile_id}：仅允许小写字母、数字和连字符"
                "（1-64 位，且首尾不能为连字符）。",
                profile_id=repr(target_id),
            )
        )
    if target_id in LOCKED_PROFILE_IDS:
        raise ProfileLockedError(
            tr(
                "方案「{profile_id}」为受保护的锁定方案，禁止导入覆盖。",
                profile_id=target_id,
            )
        )
    by_id = _known_existing_map(existing_profiles)
    existing = by_id.get(target_id)
    if existing is not None and _is_row_locked(existing):
        raise ProfileLockedError(
            tr("方案「{profile_id}」已锁定，禁止覆盖。", profile_id=target_id)
        )
    collides = existing is not None or (
        existing_profiles is None
        and target_id == report.profile_id
        and report.target_exists
    )
    if collides and not overwrite:
        raise ProfileExistsError(
            tr(
                "方案「{profile_id}」已存在，"
                "请修改目标方案 ID 或开启覆盖已有方案。",
                profile_id=target_id,
            )
        )
    return ImportTargetRequest(target_id=target_id, overwrite=overwrite)


def _raise_preflight_blocker(report: ImportInspectionReport) -> None:
    """Raise the matching domain error for an unsafe preflight report."""
    details = tr("；").join(issue.message for issue in report.errors)
    codes = {issue.code for issue in report.errors}
    if codes & _UNSAFE_REPORT_CODES:
        raise UnsafePackageError(details or tr("归档包触发安全红线"))
    if "locked-profile" in codes:
        raise ProfileLockedError(details or tr("目标方案已锁定"))
    raise PackageError(details or tr("归档包未通过校验"))


def validate_gui_archive_argument(raw_path: str | Path) -> Path:
    """Validate a file-association ``.utheme.zip`` path passed to the GUI.

    Args:
        raw_path: Raw file path string or :class:`Path` from CLI or ``%f``.

    Returns:
        Resolved absolute path to an existing regular ``.utheme.zip`` file.

    Raises:
        ValidationError: If the path is blank, contains control characters,
            does not exist, is not a regular file or lacks ``.utheme.zip``.
    """
    text = str(raw_path).strip()
    if not text or "\x00" in text:
        raise ValidationError(tr("待打开的主题归档包路径不能为空。"))
    candidate = Path(text).expanduser()
    if not candidate.name.lower().endswith(PACKAGE_EXTENSION):
        raise ValidationError(
            tr(
                "仅支持打开 {ext} 主题归档包：{name}",
                ext=PACKAGE_EXTENSION,
                name=candidate.name,
            )
        )
    if not candidate.exists():
        raise ValidationError(
            tr("未找到指定的主题归档包文件：{path}", path=candidate)
        )
    if not candidate.is_file():
        raise ValidationError(
            tr("主题归档包路径不是普通文件：{path}", path=candidate)
        )
    return candidate.resolve()


def resolve_gui_launch_options(
    *,
    safe_mode: bool = False,
    archive_path: str | Path | None = None,
) -> GuiLaunchOptions:
    """Validate ``theme-craft gui [--safe-mode] [archive_path]`` options.

    Args:
        safe_mode: Whether ``--safe-mode`` was passed.
        archive_path: Optional positional ``.utheme.zip`` archive path.

    Returns:
        Validated :class:`GuiLaunchOptions`.

    Raises:
        ValidationError: If ``--safe-mode`` is combined with ``archive_path``
            or ``archive_path`` fails validation.
    """
    if safe_mode and archive_path is not None:
        raise ValidationError(
            tr(
                "安全模式（--safe-mode）下不支持直接打开主题归档包，"
                "请先进入正常模式后再打开。"
            )
        )
    validated = (
        validate_gui_archive_argument(archive_path)
        if archive_path is not None
        else None
    )
    return GuiLaunchOptions(safe_mode=bool(safe_mode), archive_path=validated)


def inspect_activated_package(
    service: ThemeCraftService,
    raw_path: str | Path,
) -> ImportInspectionReport:
    """Validate an activated ``.utheme.zip`` file and run read-only preflight.

    Never imports or extracts the package silently; callers must present the
    resulting :class:`ImportInspectionReport` in the preflight dialog for
    explicit user confirmation.

    Args:
        service: Active :class:`ThemeCraftService` facade.
        raw_path: Candidate file path from CLI or desktop double-click.

    Returns:
        Read-only :class:`ImportInspectionReport`.
    """
    checked_path = validate_gui_archive_argument(raw_path)
    return service.inspect_package(checked_path)


def build_diagnostics_view(
    service: ThemeCraftService | None = None,
) -> DiagnosticsViewModel:
    """Build view state for opt-in crash log settings and log list summary.

    Args:
        service: Optional facade providing settings and crash log metadata.

    Returns:
        :class:`DiagnosticsViewModel`.
    """
    if service is None:
        return DiagnosticsViewModel(
            crash_logging_enabled=False,
            log_count=0,
            logs_dir=tr("（未初始化）"),
            status_subtitle=tr("当前共 0 份脱敏日志"),
            can_clear=False,
        )
    enabled = service.get_settings().crash_logging_enabled
    logs = service.list_crash_logs()
    count = len(logs)
    logs_dir = str(service.paths.logs_dir)
    state_label = tr("已开启记录") if enabled else tr("默认关闭（零写入）")
    subtitle = tr(
        "{state} · 当前共 {count} 份日志 · 目录：{logs_dir}",
        state=state_label,
        count=count,
        logs_dir=logs_dir,
    )
    return DiagnosticsViewModel(
        crash_logging_enabled=enabled,
        log_count=count,
        logs_dir=logs_dir,
        status_subtitle=subtitle,
        can_clear=count > 0,
    )


def _desktop_status_copy(
    status: DesktopIntegrationStatus,
) -> tuple[str, str]:
    """Build ``(badge, subtitle)`` copy from ``DesktopIntegrationStatus``."""
    base = str(status.xdg_data_home)
    if status.is_installed:
        return (
            tr("已注册"),
            tr(
                "已注册应用快捷方式与 .utheme.zip 双击预检关联"
                "（目录：{base}）",
                base=base,
            ),
        )
    if status.has_any_file:
        return (
            tr("部分注册"),
            tr(
                "检测到部分桌面集成文件缺失，可点击重新注册修复"
                "（目录：{base}）",
                base=base,
            ),
        )
    return (
        tr("未注册"),
        tr(
            "尚未注册用户态桌面快捷方式与 .utheme.zip 双击关联"
            "（目录：{base}）",
            base=base,
        ),
    )


def build_desktop_integration_view(
    service: ThemeCraftService | None = None,
) -> DesktopIntegrationViewModel:
    """Build view state for user-level XDG desktop integration in Tab 3.

    Args:
        service: Optional facade providing desktop integration status.

    Returns:
        :class:`DesktopIntegrationViewModel`.
    """
    if service is None:
        return DesktopIntegrationViewModel(
            is_installed=False,
            has_any_file=False,
            status_badge=tr("未注册"),
            status_subtitle=tr("尚未连接桌面服务"),
            install_label=tr("一键注册"),
            can_install=False,
            can_uninstall=False,
        )
    status = service.get_desktop_integration_status()
    badge, subtitle = _desktop_status_copy(status)
    return DesktopIntegrationViewModel(
        is_installed=status.is_installed,
        has_any_file=status.has_any_file,
        status_badge=badge,
        status_subtitle=subtitle,
        install_label=(
            tr("重新注册") if status.is_installed else tr("一键注册")
        ),
        can_install=True,
        can_uninstall=status.has_any_file,
    )


def build_safe_mode_view(
    service: ThemeCraftService,
) -> SafeModeViewModel:
    """Build pure-Python view state for the Safe Mode emergency window.

    Skips store catalog and HTTP proxy inspection so recovery remains fast
    and offline even if store configuration or desktop extensions misbehave.

    Args:
        service: Active :class:`ThemeCraftService` facade.

    Returns:
        :class:`SafeModeViewModel` containing the four emergency actions.
    """
    status = service.get_status()
    has_baseline = service.has_native_baseline()
    snapshot_ok = status.snapshot_available
    rollback_sub = (
        tr("立即撤销最近一次主题切换，还原切换前的外观与托管扩展状态")
        if snapshot_ok
        else tr("当前暂无可用的切换前快照（可直接恢复 Ubuntu 原生基线）")
    )
    native_sub = (
        tr(
            "一键切回锁定的 {native_id} 原生方案，还原外观与受管 GTK4",
            native_id=NATIVE_PROFILE_ID,
        )
        if has_baseline
        else tr("尚未检测到原生桌面基线备份，请先进入主界面捕获基线")
    )
    actions = (
        SafeModeActionViewModel(
            action_id="rollback",
            title=tr("回滚到切换前快照"),
            subtitle=rollback_sub,
            button_label=tr("立即回滚"),
            enabled=snapshot_ok,
        ),
        SafeModeActionViewModel(
            action_id="restore-native",
            title=tr("恢复 Ubuntu 原生基线"),
            subtitle=native_sub,
            button_label=tr("恢复原生"),
            enabled=has_baseline,
        ),
        SafeModeActionViewModel(
            action_id="disable-extensions",
            title=tr("紧急熔断全部用户扩展"),
            subtitle=tr(
                "将 org.gnome.shell disable-user-extensions 设为 true，"
                "立即停用所有第三方 GNOME 用户扩展以解除壳层冲突"
            ),
            button_label=tr("紧急熔断"),
            enabled=True,
            destructive=True,
            requires_confirm=True,
            confirm_heading=tr("确认紧急熔断全部用户扩展？"),
            confirm_body=tr(
                "该操作将暂时关闭当前账号下的全部 GNOME 用户扩展"
                "（disable-user-extensions = true），直至您在 GNOME「扩展」"
                "应用中手动重新开启总开关。确定立即熔断吗？"
            ),
        ),
        SafeModeActionViewModel(
            action_id="continue-normal",
            title=tr("以正常模式继续进入主界面"),
            subtitle=tr(
                "关闭安全模式急救台，加载完整的三页主题管理与商店界面"
            ),
            button_label=tr("进入主界面"),
            enabled=True,
        ),
    )
    active_label = status.active_profile_id or tr("未设置")
    return SafeModeViewModel(
        title=tr("Theme Craft 安全模式"),
        headline=tr("安全模式急救台（已跳过商店与网络初始化）"),
        description=tr(
            "当前激活方案：{active}。如果桌面主题或扩展出现显示异常，"
            "请按需执行以下本地急救操作：",
            active=active_label,
        ),
        active_profile_id=status.active_profile_id,
        snapshot_available=snapshot_ok,
        has_baseline=has_baseline,
        actions=actions,
        diagnostics=build_diagnostics_view(service),
    )


# ---------------------------------------------------------------------------
# Phase 3 Relay 2: 200ms DebouncedBatcher & Tweaker + Extensions View Models
# ---------------------------------------------------------------------------

DEFAULT_DEBOUNCE_MS = 200
TimerArmer = Callable[[int, Callable[[], None]], int]
TimerCanceller = Callable[[int], None]


class DebouncedBatcher:
    """Coalesce high-frequency slider/switch updates over a 200ms window.

    Pure-Python scheduler with injectable ``arm_timer`` / ``cancel_timer``
    hooks (bound to ``GLib.timeout_add`` / ``GLib.source_remove`` in GTK4, or
    a deterministic clock in unit tests, falling back to cancelable
    ``threading.Timer`` when omitted).
    """

    def __init__(
        self,
        on_flush: Callable[[dict[str, SettingValue]], None],
        *,
        delay_ms: int = DEFAULT_DEBOUNCE_MS,
        arm_timer: TimerArmer | None = None,
        cancel_timer: TimerCanceller | None = None,
    ) -> None:
        """Initialise the debouncer.

        Args:
            on_flush: Callback receiving the merged ``key_id -> value`` dict.
            delay_ms: Quiet-period window in milliseconds (defaults to 200).
            arm_timer: Optional timer installer ``(delay_ms, cb) -> handle``.
            cancel_timer: Optional timer canceller ``(handle) -> None``.

        Raises:
            ValueError: If ``delay_ms <= 0`` or only one timer hook is given.
        """
        if delay_ms <= 0:
            raise ValueError("防抖延迟毫秒数必须为正整数")
        if (arm_timer is None) != (cancel_timer is None):
            raise ValueError(
                "arm_timer 与 cancel_timer 必须同时提供或同时省略"
            )
        self._on_flush = on_flush
        self._delay_ms = delay_ms
        self._arm_custom = arm_timer
        self._cancel_custom = cancel_timer
        self._lock = threading.Lock()
        self._pending: dict[str, SettingValue] = {}
        self._custom_handle: int | None = None
        self._thread_timer: threading.Timer | None = None
        self._generation = 0

    @property
    def delay_ms(self) -> int:
        """Configured debounce window in milliseconds."""
        return self._delay_ms

    @property
    def has_pending(self) -> bool:
        """Return ``True`` when buffered updates await flushing."""
        with self._lock:
            return bool(self._pending)

    def pending_snapshot(self) -> dict[str, SettingValue]:
        """Return a shallow copy of buffered updates without flushing."""
        with self._lock:
            return dict(self._pending)

    def schedule(self, key_id: str, value: SettingValue) -> None:
        """Buffer ``key_id = value`` and reset the 200ms quiet timer."""
        self.schedule_many({key_id: value})

    def schedule_many(self, updates: Mapping[str, SettingValue]) -> None:
        """Buffer ``updates`` and restart the 200ms quiet timer."""
        if not updates:
            return
        with self._lock:
            self._cancel_locked()
            self._pending.update(updates)
            self._generation += 1
            gen = self._generation
            if self._arm_custom is not None:
                self._custom_handle = self._arm_custom(
                    self._delay_ms,
                    lambda g=gen: self._on_timer_fired(g),
                )
            else:
                timer = threading.Timer(
                    self._delay_ms / 1000.0,
                    self._on_timer_fired,
                    args=(gen,),
                )
                timer.daemon = True
                self._thread_timer = timer
                timer.start()

    def flush(self) -> bool:
        """Cancel any armed timer and immediately flush pending updates.

        Returns:
            ``True`` if a non-empty batch was flushed; ``False`` otherwise.
        """
        with self._lock:
            self._cancel_locked()
            if not self._pending:
                return False
            batch = dict(self._pending)
            self._pending.clear()
            self._generation += 1
        self._on_flush(batch)
        return True

    def cancel(self) -> None:
        """Cancel any armed timer and discard buffered updates."""
        with self._lock:
            self._cancel_locked()
            self._pending.clear()
            self._generation += 1

    def _cancel_locked(self) -> None:
        """Cancel the active timer while holding ``self._lock``."""
        if self._custom_handle is not None and self._cancel_custom is not None:
            handle = self._custom_handle
            self._custom_handle = None
            self._cancel_custom(handle)
        if self._thread_timer is not None:
            timer = self._thread_timer
            self._thread_timer = None
            timer.cancel()

    def _on_timer_fired(self, generation: int) -> None:
        """Deliver buffered batch if ``generation`` is still current."""
        with self._lock:
            if generation != self._generation or not self._pending:
                return
            self._custom_handle = None
            self._thread_timer = None
            batch = dict(self._pending)
            self._pending.clear()
        self._on_flush(batch)


@dataclass(frozen=True, slots=True)
class DirtyBannerViewModel:
    """View state for the top dirty-state bar on Tab 4."""

    visible: bool
    override_count: int
    headline: str
    subtitle: str
    can_commit: bool
    commit_tooltip: str
    can_save_as: bool
    can_discard: bool


@dataclass(frozen=True, slots=True)
class TweakPresetChoiceViewModel:
    """Metadata for one TranslucentTB visual preset card/button."""

    preset: TweakPreset
    label: str
    description: str


@dataclass(frozen=True, slots=True)
class VisualControlsViewModel:
    """Normalized slider/switch values for the upper Tweaker section."""

    transparency_mode: DockTransparencyMode
    transparency_index: int
    background_opacity: float
    panel_blur: bool
    panel_sigma: int
    panel_brightness: float
    dock_blur: bool
    dock_sigma: int
    click_minimize: bool
    floating_island: bool
    smart_autohide: bool
    blur_installed: bool
    blur_enabled: bool
    blur_pending: bool
    show_install_blur_cta: bool
    blur_notice: str
    visual_summary: str = ""
    dock_summary: str = ""


@dataclass(frozen=True, slots=True)
class ManagedExtensionRowViewModel:
    """Presentation model for one managed extension row in Tab 4."""

    uuid: str
    display_name: str
    slot: ExtensionSlot
    slot_badge: str
    ownership: ExtensionOwnership
    ownership_badge: str
    status_badge: str
    subtitle: str
    installed: bool
    enabled: bool
    pending_enable: bool
    can_install: bool
    can_toggle: bool
    toggle_label: str
    can_clean: bool
    clean_label: str


@dataclass(frozen=True, slots=True)
class ExtensionInstallConfirmViewModel:
    """Dialog copy for the mandatory pre-deployment extension confirmation."""

    heading: str
    body: str
    confirm_label: str
    to_download: tuple[str, ...]
    to_enable: tuple[str, ...]
    to_disable: tuple[str, ...]
    pending_relogin: tuple[str, ...]
    relogin_required: bool
    cancel_label: str = "取消"


@dataclass(frozen=True, slots=True)
class ExtensionCleanConfirmViewModel:
    """Dialog copy explaining ownership-aware extension cleaning."""

    uuid: str
    heading: str
    body: str
    confirm_label: str
    destructive: bool


@dataclass(frozen=True, slots=True)
class TweakerPageViewModel:
    """Complete view model for Tab 4 ('微调与扩展')."""

    dirty_banner: DirtyBannerViewModel
    presets: tuple[TweakPresetChoiceViewModel, ...]
    controls: VisualControlsViewModel
    extensions: tuple[ManagedExtensionRowViewModel, ...]
    pending_count: int
    reconcile_subtitle: str


TWEAK_PRESET_CHOICES: tuple[TweakPresetChoiceViewModel, ...] = (
    TweakPresetChoiceViewModel(
        TweakPreset.NATIVE,
        "原生默认",
        "还原 Ubuntu 默认实色/半透顶栏与 Dock 观感",
    ),
    TweakPresetChoiceViewModel(
        TweakPreset.CLEAR,
        "全透明",
        "顶栏与 Dock 背景完全透明，最大化呈现桌面壁纸",
    ),
    TweakPresetChoiceViewModel(
        TweakPreset.ACRYLIC,
        "毛玻璃亚克力",
        "高质感高斯模糊毛玻璃顶栏与亚克力半透 Dock",
    ),
    TweakPresetChoiceViewModel(
        TweakPreset.DYNAMIC,
        "动态自适应",
        "桌面空闲时通透毛玻璃，窗口最大化时自动变回实色",
    ),
)

_TRANSPARENCY_COMBO_MODES: tuple[DockTransparencyMode, ...] = (
    DockTransparencyMode.DEFAULT,
    DockTransparencyMode.FIXED,
    DockTransparencyMode.DYNAMIC,
)

_SLOT_LABELS: dict[ExtensionSlot, str] = {
    ExtensionSlot.DOCK: "槽位: Dock/任务栏",
    ExtensionSlot.BLUR: "槽位: 毛玻璃",
    ExtensionSlot.CORNERS: "槽位: 窗口圆角",
    ExtensionSlot.MENU: "槽位: 应用菜单",
    ExtensionSlot.THEME: "槽位: Shell 主题",
    ExtensionSlot.PANEL: "槽位: 面板微调",
    ExtensionSlot.TILING: "槽位: 窗口平铺",
    ExtensionSlot.EFFECTS: "槽位: 窗口动效",
}

_OWNERSHIP_LABELS: dict[ExtensionOwnership, str] = {
    ExtensionOwnership.TOOL: "本工具安装",
    ExtensionOwnership.SYSTEM_OR_USER: "系统/用户预装",
    ExtensionOwnership.NOT_INSTALLED: "未安装",
}


def _slot_label(slot: ExtensionSlot) -> str:
    """Return the localized slot badge label for ``slot``."""
    mapping = {
        ExtensionSlot.DOCK: tr("槽位: Dock/任务栏"),
        ExtensionSlot.BLUR: tr("槽位: 毛玻璃"),
        ExtensionSlot.CORNERS: tr("槽位: 窗口圆角"),
        ExtensionSlot.MENU: tr("槽位: 应用菜单"),
        ExtensionSlot.THEME: tr("槽位: Shell 主题"),
        ExtensionSlot.PANEL: tr("槽位: 面板微调"),
        ExtensionSlot.TILING: tr("槽位: 窗口平铺"),
        ExtensionSlot.EFFECTS: tr("槽位: 窗口动效"),
    }
    return mapping[slot]


def _ownership_label(ownership: ExtensionOwnership) -> str:
    """Return the localized ownership badge label for ``ownership``."""
    mapping = {
        ExtensionOwnership.TOOL: tr("本工具安装"),
        ExtensionOwnership.SYSTEM_OR_USER: tr("系统/用户预装"),
        ExtensionOwnership.NOT_INSTALLED: tr("未安装"),
    }
    return mapping[ownership]


def list_tweak_preset_choices() -> tuple[TweakPresetChoiceViewModel, ...]:
    """Return the four TranslucentTB-inspired visual presets."""
    return (
        TweakPresetChoiceViewModel(
            TweakPreset.NATIVE,
            tr("原生默认"),
            tr("还原 Ubuntu 默认实色/半透顶栏与 Dock 观感"),
        ),
        TweakPresetChoiceViewModel(
            TweakPreset.CLEAR,
            tr("全透明"),
            tr("顶栏与 Dock 背景完全透明，最大化呈现桌面壁纸"),
        ),
        TweakPresetChoiceViewModel(
            TweakPreset.ACRYLIC,
            tr("毛玻璃亚克力"),
            tr("高质感高斯模糊毛玻璃顶栏与亚克力半透 Dock"),
        ),
        TweakPresetChoiceViewModel(
            TweakPreset.DYNAMIC,
            tr("动态自适应"),
            tr("桌面空闲时通透毛玻璃，窗口最大化时自动变回实色"),
        ),
    )


def transparency_mode_from_index(index: int) -> DockTransparencyMode:
    """Map ``Adw.ComboRow`` index ``0..2`` to :class:`DockTransparencyMode`."""
    if 0 <= index < len(_TRANSPARENCY_COMBO_MODES):
        return _TRANSPARENCY_COMBO_MODES[index]
    return DockTransparencyMode.DEFAULT


def build_click_minimize_patch(enabled: bool) -> dict[str, SettingValue]:
    """Return the Dock ``click-action`` tweak map for click-to-minimize."""
    action = (
        DockClickAction.MINIMIZE_OR_PREVIEWS
        if enabled
        else DockClickAction.FOCUS_OR_PREVIEWS
    )
    return {"dock.click-action": action.value}


def build_floating_island_patch(enabled: bool) -> dict[str, SettingValue]:
    """Return the atomic Dock tweak map for floating-island mode."""
    if enabled:
        return {
            "dock.extend-height": False,
            "dock.dock-position": DockPosition.BOTTOM.value,
        }
    return {
        "dock.extend-height": True,
        "dock.dock-position": DockPosition.LEFT.value,
    }


def build_smart_autohide_patch(enabled: bool) -> dict[str, SettingValue]:
    """Return the atomic Dock tweak map for smart window-dodge autohide."""
    return {
        "dock.dock-fixed": not enabled,
        "dock.autohide": enabled,
    }


def _build_dirty_banner(tweak_state: TweakStateReport) -> DirtyBannerViewModel:
    """Construct the top dirty-state warning bar view model."""
    count = len(tweak_state.overrides)
    active = tweak_state.active_profile_id
    base_label = active or tr("未激活方案")
    if tweak_state.active_profile_locked:
        tooltip = tr(
            "当前方案「{base}」受安全红线锁定保护，不可覆盖；"
            "请点击「另存为新方案」。",
            base=base_label,
        )
    elif active is None:
        tooltip = tr("当前尚未激活任何方案，请点击「另存为新方案」。")
    else:
        tooltip = tr(
            "将 {count} 项微调合并写入方案「{base}」",
            count=count,
            base=base_label,
        )
    return DirtyBannerViewModel(
        visible=tweak_state.is_dirty,
        override_count=count,
        headline=tr(
            "存在 {count} 项未保存的实时视觉微调（基线：{base}）",
            count=count,
            base=base_label,
        ),
        subtitle=tr(
            "实时微调仅保存在独立覆盖层，不会污染原方案；"
            "您可合入当前解锁方案、另存为新方案或一键还原放弃。"
        ),
        can_commit=tweak_state.can_commit_to_active,
        commit_tooltip=tooltip,
        can_save_as=tweak_state.is_dirty,
        can_discard=tweak_state.is_dirty,
    )


def _extract_controls_view(
    tweak_state: TweakStateReport,
) -> VisualControlsViewModel:
    """Normalize live + overridden values into safe GTK slider defaults."""
    vals = dict(tweak_state.current_values)
    vals.update(tweak_state.overrides)

    raw_mode = vals.get("dock.transparency-mode")
    try:
        mode = (
            DockTransparencyMode(str(raw_mode))
            if isinstance(raw_mode, str)
            else DockTransparencyMode.DEFAULT
        )
    except ValueError:
        mode = DockTransparencyMode.DEFAULT
    combo_idx = (
        _TRANSPARENCY_COMBO_MODES.index(mode)
        if mode in _TRANSPARENCY_COMBO_MODES
        else 0
    )

    opacity = _float_or_default(vals.get("dock.background-opacity"), 0.8)
    p_blur = bool(vals.get("blur.panel-blur") is True)
    p_sigma = _int_or_default(vals.get("blur.panel-sigma"), 30)
    p_bright = _float_or_default(vals.get("blur.panel-brightness"), 0.65)
    d_blur = bool(vals.get("blur.dock-blur") is True)
    d_sigma = _int_or_default(vals.get("blur.dock-sigma"), 30)

    click_min = (
        vals.get("dock.click-action")
        == DockClickAction.MINIMIZE_OR_PREVIEWS.value
    )
    island = (
        vals.get("dock.extend-height") is False
        and vals.get("dock.dock-position") == DockPosition.BOTTOM.value
    )
    smart_hide = (
        vals.get("dock.dock-fixed") is False
        and vals.get("dock.autohide") is True
    )
    show_cta, notice = _build_blur_notice(tweak_state)
    visual_summary = summarize_visual_controls(
        transparency_mode=mode,
        background_opacity=opacity,
        panel_blur=p_blur,
        panel_sigma=p_sigma,
        dock_blur=d_blur,
        dock_sigma=d_sigma,
    )
    dock_summary = summarize_dock_feel(
        click_minimize=click_min,
        floating_island=island,
        smart_autohide=smart_hide,
    )
    return VisualControlsViewModel(
        transparency_mode=mode,
        transparency_index=combo_idx,
        background_opacity=opacity,
        panel_blur=p_blur,
        panel_sigma=p_sigma,
        panel_brightness=p_bright,
        dock_blur=d_blur,
        dock_sigma=d_sigma,
        click_minimize=click_min,
        floating_island=island,
        smart_autohide=smart_hide,
        blur_installed=tweak_state.blur_installed,
        blur_enabled=tweak_state.blur_enabled,
        blur_pending=tweak_state.blur_pending,
        show_install_blur_cta=show_cta,
        blur_notice=notice,
        visual_summary=visual_summary,
        dock_summary=dock_summary,
    )


def summarize_visual_controls(
    *,
    transparency_mode: DockTransparencyMode,
    background_opacity: float,
    panel_blur: bool,
    panel_sigma: int,
    dock_blur: bool = False,
    dock_sigma: int = 30,
) -> str:
    """Format a compact one-line summary for the collapsed visual expander."""
    pct = round(background_opacity * 100)
    if transparency_mode is DockTransparencyMode.FIXED:
        mode_part = tr("固定透明 {pct}%", pct=pct)
    elif transparency_mode is DockTransparencyMode.DYNAMIC:
        mode_part = tr("动态透明 {pct}%", pct=pct)
    else:
        mode_part = tr("原生默认透明")
    panel_part = (
        tr("顶栏模糊 {sigma}", sigma=panel_sigma)
        if panel_blur
        else tr("顶栏未模糊")
    )
    parts = [mode_part, panel_part]
    if dock_blur:
        parts.append(tr("Dock 模糊 {sigma}", sigma=dock_sigma))
    return " · ".join(parts)


def summarize_dock_feel(
    *,
    click_minimize: bool,
    floating_island: bool,
    smart_autohide: bool,
) -> str:
    """Format a compact one-line summary for the Dock feel expander."""
    enabled: list[str] = []
    if click_minimize:
        enabled.append(tr("点击最小化"))
    if floating_island:
        enabled.append(tr("底部悬浮岛"))
    if smart_autohide:
        enabled.append(tr("智能避让隐藏"))
    if not enabled:
        return tr("全部为默认行为（点击展开快捷开关）")
    return tr("已开启：{items}", items=" · ".join(enabled))


def _build_blur_notice(tweak_state: TweakStateReport) -> tuple[bool, str]:
    """Return ``(show_install_cta, notice_text)`` for ``blur-my-shell``."""
    if tweak_state.blur_pending:
        return (
            False,
            tr(
                "Blur my Shell 已下载落盘，"
                "请注销并重新登录桌面会话后即可启用毛玻璃特效。"
            ),
        )
    if not tweak_state.blur_installed:
        return (
            True,
            tr(
                "检测到本机尚未安装 Blur my Shell 扩展；"
                "顶栏与 Dock 毛玻璃效果"
                "需在下方托管扩展区一键安装并启用后方可见效。"
            ),
        )
    if not tweak_state.blur_enabled:
        return (
            False,
            tr(
                "Blur my Shell 已安装但当前处于停用状态，"
                "可在下方托管扩展区一键启用。"
            ),
        )
    return (False, "")


def _float_or_default(raw: object, default: float) -> float:
    """Coerce ``raw`` to ``[0.0, 1.0]`` float or return ``default``."""
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return default
    return max(0.0, min(1.0, float(raw)))


def _int_or_default(raw: object, default: int) -> int:
    """Coerce ``raw`` to ``[0, 100]`` integer or return ``default``."""
    if isinstance(raw, bool) or not isinstance(raw, int):
        return default
    return max(0, min(100, raw))


def _to_extension_row_vm(
    item: ManagedExtensionDetail,
) -> ManagedExtensionRowViewModel:
    """Convert one :class:`ManagedExtensionDetail` to a UI row view model."""
    slot_badge = _slot_label(item.slot)
    ownership_badge = _ownership_label(item.ownership)
    if item.enabled:
        status_badge = tr("已启用")
    elif item.pending_enable:
        status_badge = tr("待重登生效")
    elif item.installed:
        status_badge = tr("已停用")
    else:
        status_badge = tr("未安装")

    can_install = not item.installed and not item.pending_enable
    can_toggle = item.installed
    toggle_label = tr("停用") if item.enabled else tr("启用")
    can_clean = (
        item.installed
        or item.pending_enable
        or (item.ownership is ExtensionOwnership.TOOL)
    )
    clean_label = (
        tr("卸载清除")
        if item.ownership is ExtensionOwnership.TOOL
        else tr("重置停用")
    )
    subtitle = tr(
        "{uuid} · {slot} · 来源：{ownership}",
        uuid=item.uuid,
        slot=slot_badge,
        ownership=ownership_badge,
    )
    return ManagedExtensionRowViewModel(
        uuid=item.uuid,
        display_name=item.display_name,
        slot=item.slot,
        slot_badge=slot_badge,
        ownership=item.ownership,
        ownership_badge=ownership_badge,
        status_badge=status_badge,
        subtitle=subtitle,
        installed=item.installed,
        enabled=item.enabled,
        pending_enable=item.pending_enable,
        can_install=can_install,
        can_toggle=can_toggle,
        toggle_label=toggle_label,
        can_clean=can_clean,
        clean_label=clean_label,
    )


def build_tweaker_page_view(
    service: ThemeCraftService,
) -> TweakerPageViewModel:
    """Build the complete pure-Python view state for Tab 4 ('微调与扩展')."""
    tweak_state = service.get_tweak_state()
    overview: ExtensionsOverview = service.get_extensions_overview()
    ext_rows = tuple(_to_extension_row_vm(item) for item in overview.items)
    pending_count = len(overview.pending_enable)
    reconcile_sub = (
        tr(
            "当前有 {count} 项新装扩展等待注销重登后启用；"
            "重登后可点击「同步启用」立即激活。",
            count=pending_count,
        )
        if pending_count > 0
        else tr("所有托管扩展队列已同步就绪。")
    )
    return TweakerPageViewModel(
        dirty_banner=_build_dirty_banner(tweak_state),
        presets=list_tweak_preset_choices(),
        controls=_extract_controls_view(tweak_state),
        extensions=ext_rows,
        pending_count=pending_count,
        reconcile_subtitle=reconcile_sub,
    )


def _format_ext_label(uuid: str) -> str:
    """Format ``Display Name (uuid)`` for confirmation dialogs."""
    ext = MANAGED_EXTENSIONS_BY_UUID.get(uuid)
    return f"{ext.display_name} ({uuid})" if ext is not None else uuid


def build_extension_install_confirm_view(
    plan: ExtensionDeploymentPlan,
) -> ExtensionInstallConfirmViewModel:
    """Build mandatory pre-deployment confirmation copy before E.G.O. fetch."""
    downloads = tuple(_format_ext_label(u) for u in plan.to_download)
    enables = tuple(_format_ext_label(u) for u in plan.to_enable)
    disables = tuple(_format_ext_label(u) for u in plan.to_disable)
    pendings = tuple(_format_ext_label(u) for u in plan.pending_relogin)

    sections: list[str] = [
        tr(
            "仅从官方 HTTPS 仓库 extensions.gnome.org 下载白名单扩展，"
            "并在安装前校验路径安全、无符号链接及 metadata.json UUID 一致性。"
        )
    ]
    if downloads:
        sections.append(
            tr("• 需下载安装：\n  {items}", items="\n  ".join(downloads))
        )
    if enables:
        sections.append(
            tr("• 已装将启用：\n  {items}", items="\n  ".join(enables))
        )
    if disables:
        sections.append(
            tr("• 切换将自动停用：\n  {items}", items="\n  ".join(disables))
        )
    if pendings:
        sections.append(
            tr("• 待重登生效：\n  {items}", items="\n  ".join(pendings))
        )
    if plan.relogin_required:
        sections.append(
            tr(
                "Wayland 会话提示：新下载落盘的扩展在当前 Wayland 会话中"
                "无法由 GNOME Shell 热加载，下载完成后需注销并重新登录桌面"
                "方可生效。"
            )
        )
    return ExtensionInstallConfirmViewModel(
        heading=tr("托管扩展部署前声明确认"),
        body="\n\n".join(sections),
        confirm_label=(tr("确认下载并安装") if downloads else tr("确认执行")),
        to_download=downloads,
        to_enable=enables,
        to_disable=disables,
        pending_relogin=pendings,
        relogin_required=plan.relogin_required,
        cancel_label=tr("取消"),
    )


def should_prompt_missing_extensions(
    plan: ExtensionDeploymentPlan,
) -> bool:
    """Return whether ``plan`` requires downloading missing extensions.

    Args:
        plan: Read-only 4-bucket extension deployment plan.

    Returns:
        ``True`` only when ``plan.to_download`` is non-empty; already
        installed or ``pending_relogin`` extensions do not trigger a prompt.
    """
    return bool(plan.to_download)


def build_missing_extensions_prompt_view(
    profile_name: str,
    plan: ExtensionDeploymentPlan,
) -> ExtensionInstallConfirmViewModel:
    """Build missing-extension prompt copy reusing deployment confirmation.

    Args:
        profile_name: Human-readable profile name shown in the heading.
        plan: 4-bucket extension deployment plan for that profile.

    Returns:
        :class:`ExtensionInstallConfirmViewModel` with contextual heading and
        localized action button labels.
    """
    base = build_extension_install_confirm_view(plan)
    missing_count = len(plan.to_download)
    display_name = profile_name.strip() or plan.target_label
    return replace(
        base,
        heading=tr(
            "方案「{name}」缺少 {count} 项配套扩展",
            name=display_name,
            count=missing_count,
        ),
        confirm_label=tr("立即下载安装"),
        cancel_label=tr("暂不安装"),
    )


def build_extension_clean_confirm_view(
    row: ManagedExtensionRowViewModel,
) -> ExtensionCleanConfirmViewModel:
    """Build ownership-aware confirmation dialog copy for extension clean."""
    label = _format_ext_label(row.uuid)
    if row.ownership is ExtensionOwnership.TOOL:
        return ExtensionCleanConfirmViewModel(
            uuid=row.uuid,
            heading=tr("确认卸载托管扩展「{name}」？", name=row.display_name),
            body=tr(
                "扩展 {label} 确由 Theme Craft 下载安装"
                "（已登记在所有权账本）。\n"
                "确认后将调用 gnome-extensions uninstall 卸载扩展文件、"
                "重置关联白名单 dconf 配置并从账本移除。",
                label=label,
            ),
            confirm_label=tr("确认卸载"),
            destructive=True,
        )
    return ExtensionCleanConfirmViewModel(
        uuid=row.uuid,
        heading=tr("确认停用并重置「{name}」？", name=row.display_name),
        body=tr(
            "扩展 {label} 属于系统预装或您自行安装的扩展，受所有权账本保护，"
            "Theme Craft 绝不删除其磁盘文件。\n"
            "确认后将安全降级为：停用该扩展，"
            "并将其托管白名单 dconf 键还原为默认值。",
            label=label,
        ),
        confirm_label=tr("停用并重置配置"),
        destructive=False,
    )
