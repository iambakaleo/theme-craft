"""Pure-Python view models and presenters for the GTK4 interface.

This module intentionally does not import ``gi`` so that headless CI
runners without GTK 4 / Libadwaita installed can import and test every UI
view transformation, form validation and error mapping directly.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from theme_craft.core.constants import (
    LOCKED_PROFILE_IDS,
    MANAGED_EXTENSIONS,
    PACKAGE_EXTENSION,
    PROFILE_ID_PATTERN,
)
from theme_craft.core.service import ThemeCraftService
from theme_craft.core.store_api import (
    NullStoreProvider,
    StoreItem,
    ThemeStoreProvider,
)
from theme_craft.errors import (
    AdapterError,
    BaselineExistsError,
    BaselineMissingError,
    CommandFailedError,
    CommandNotFoundError,
    CommandTimeoutError,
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
    SwitchFailedError,
    SwitchInProgressError,
    ThemeCraftError,
    UnsafePackageError,
    ValidationError,
)
from theme_craft.models import (
    ALL_COMPONENTS,
    ImportInspectionReport,
    ProfileSummary,
    SwitchOptions,
    ThemeComponent,
)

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


@dataclass(frozen=True, slots=True)
class ImportTargetRequest:
    """Validated target parameters from the import preflight dialog.

    Attributes:
        target_id: Validated canonical destination profile identifier.
        overwrite: Whether replacing an existing unlocked profile is allowed.
    """

    target_id: str
    overwrite: bool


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
    return COMPONENT_CHOICES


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
        raise ValidationError("请至少勾选一项要应用的主题组件。")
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
    total = len(COMPONENT_CHOICES)
    if not components:
        return "当前范围：未勾选任何组件（请至少选择 1 项）"
    if components == ALL_COMPONENTS:
        return f"当前范围：全部组件（共 {total} 项）"
    labels = [
        item.label
        for item in COMPONENT_CHOICES
        if item.component in components
    ]
    joined = "、".join(labels)
    return f"当前范围：{joined}（{len(labels)}/{total} 项）"


def _validate_clean_form_text(
    value: str, *, field_label: str, allow_empty: bool
) -> str:
    """Trim and validate a single-line form field against schema bounds."""
    cleaned = value.strip()
    if not cleaned and not allow_empty:
        raise ValidationError(f"{field_label}不能为空。")
    if len(cleaned) > _MAX_FORM_TEXT_LENGTH:
        raise ValidationError(
            f"{field_label}长度不能超过 {_MAX_FORM_TEXT_LENGTH} 个字符。"
        )
    if any(ord(ch) < _MIN_PRINTABLE_CODEPOINT for ch in cleaned):
        raise ValidationError(f"{field_label}不能包含换行或控制字符。")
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
            f"方案「{profile_id}」为受保护的锁定方案，禁止创建或覆盖。"
        )
    if existing_profiles is None:
        return
    by_id = {item.profile_id: item for item in existing_profiles}
    target = by_id.get(profile_id)
    if target is not None and _is_row_locked(target):
        raise ProfileLockedError(f"方案「{profile_id}」已锁定，禁止覆盖更新。")
    if not update and target is not None:
        raise ProfileExistsError(
            f"方案「{profile_id}」已存在；"
            "如需替换请勾选「覆盖更新已有自定义方案」。"
        )
    if update and target is None:
        raise ProfileNotFoundError(
            f"未找到已有自定义方案「{profile_id}」，无法执行覆盖更新。"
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
            f"非法方案 ID {profile_id!r}：仅允许小写字母、数字和连字符"
            "（1-64 位，且首尾不能为连字符）。"
        )
    _check_existing_for_save(
        profile_id, update=update, existing_profiles=existing_profiles
    )
    name = _validate_clean_form_text(
        raw_name, field_label="方案名称", allow_empty=False
    )
    description = _validate_clean_form_text(
        raw_description, field_label="方案描述", allow_empty=True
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
            f"方案「{profile_id}」为锁定保护方案，禁止删除。"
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
            heading=f"确认删除当前激活方案「{title}」？",
            body=(
                f"方案「{title}」（ID: {target.profile_id}）当前正在使用中。\n"
                "确认删除后，系统将先自动切回 Ubuntu 原生方案"
                "（ubuntu-native），再永久移除该方案。"
            ),
            will_revert_to_native=True,
        )
    return DeleteConfirmationViewModel(
        profile_id=target.profile_id,
        heading=f"确认删除方案「{title}」？",
        body=(
            f"即将永久删除方案「{title}」（ID: {target.profile_id}）"
            "及其关联资产，此操作不可撤销。"
        ),
        will_revert_to_native=False,
    )


_ERROR_TEMPLATES: tuple[tuple[type[ThemeCraftError], str, str, str], ...] = (
    (
        Gtk4ConflictError,
        "检测到 GTK4 配置文件冲突",
        "检测到用户配置目录 gtk-4.0 中存在非本工具托管的自定义文件。"
        "为保护您的个人文件，本次切换已中止且未覆盖任何配置。",
        "GTK4 配置冲突：已保护现有用户文件并中止切换",
    ),
    (
        ProfileLockedError,
        "锁定方案受保护",
        "Ubuntu 原生基线或锁定方案受安全红线保护，禁止删除或覆盖修改。",
        "操作被拦截：锁定方案不可删除或覆盖",
    ),
    (
        BaselineMissingError,
        "尚未备份 Ubuntu 原生基线",
        "执行此操作前需先建立锁定的原生桌面基线。请前往「导入与安全」页"
        "点击「备份原生基线」后再试。",
        "缺少原生基线：请先在「导入与安全」页完成基线备份",
    ),
    (
        BaselineExistsError,
        "Ubuntu 原生基线已存在",
        "当前已存在锁定的原生桌面基线；如确需更新基线，请在确认提示中"
        "选择覆盖重新捕获。",
        "原生基线已存在，未执行覆盖",
    ),
    (
        SwitchInProgressError,
        "正在执行其他主题任务",
        "另一个 Theme Craft 进程或后台任务正在持有事务锁，请稍候再试。",
        "操作繁忙：另一个切换或备份任务正在进行中",
    ),
    (
        NoSnapshotError,
        "暂无可用的回滚快照",
        "当前没有可撤销的上一次切换快照；如需恢复初始外观，可直接应用"
        "「Ubuntu 原生」方案。",
        "暂无可回滚的切换快照",
    ),
    (
        ProfileExistsError,
        "同名主题方案已存在",
        "该方案 ID 已存在；如需替换现有自定义方案，请勾选"
        "「覆盖更新已有自定义方案」。",
        "方案 ID 已存在，请更换 ID 或勾选覆盖更新",
    ),
    (
        ProfileNotFoundError,
        "未找到指定的主题方案",
        "目标方案不存在或已被删除，请刷新方案列表后重试。",
        "未找到目标主题方案",
    ),
    (
        InvalidProfileIdError,
        "方案 ID 格式无效",
        "方案 ID 只能包含小写字母、数字和连字符（1-64 位，首尾非连字符）。",
        "方案 ID 格式不符合要求",
    ),
    (
        ManifestError,
        "方案清单校验未通过",
        "主题方案的 manifest.json 损坏或包含不允许的字段，已拒绝加载。",
        "方案清单损坏或校验失败",
    ),
    (
        UnsafePackageError,
        "拦截到高风险主题归档包",
        "该主题包触发了安全防线（如路径穿越、压缩炸弹、脚本或可执行文件），"
        "已被安全预检拦截且未解压任何文件。",
        "危险主题包已被安全拦截",
    ),
    (
        PackageError,
        "主题归档包无效或损坏",
        "主题归档包无法打开、缺少必要资产或清单校验失败，已中止导入。",
        "主题包无效或校验未通过",
    ),
    (
        ValidationError,
        "输入内容校验未通过",
        "请根据提示检查所填写或勾选的参数后重试。",
        "输入参数校验未通过",
    ),
    (
        SafetyViolationError,
        "触发安全红线拦截",
        "所请求的操作触及系统安全边界，已被自动拦截。",
        "操作触及安全红线，已被拦截",
    ),
    (
        CommandTimeoutError,
        "系统命令响应超时",
        "调用桌面配置接口超时，请确认当前处于正常的 GNOME 桌面会话中。",
        "桌面系统命令执行超时",
    ),
    (
        CommandNotFoundError,
        "缺少必要的系统桌面工具",
        "未找到 gsettings、dconf 或 gnome-extensions 命令，"
        "请确认运行在 Ubuntu GNOME 桌面环境中。",
        "缺少 GNOME 系统命令行工具",
    ),
    (
        CommandFailedError,
        "桌面环境配置命令执行失败",
        "调用 GNOME 配置或扩展接口返回非零状态，请查看下方详细错误信息。",
        "桌面配置命令执行失败",
    ),
    (
        AdapterError,
        "桌面环境交互异常",
        "读取或写入 GNOME 桌面配置时发生错误。",
        "桌面环境交互失败",
    ),
)


def _format_transaction_error(
    error: SwitchFailedError | RollbackFailedError,
) -> ErrorFeedback:
    """Format transactional switch/rollback failures carrying ``step``."""
    if isinstance(error, SwitchFailedError):
        return ErrorFeedback(
            title="主题切换失败（已自动回滚）",
            detail=(
                f"在步骤「{error.step}」遇到错误，已完成逆序回滚，"
                f"桌面保持切换前状态。\n\n详情：{error}"
            ),
            toast=f"切换失败，已在步骤「{error.step}」后自动回滚",
        )
    return ErrorFeedback(
        title="切换失败且自动回滚遇到异常",
        detail=(
            f"步骤「{error.step}」执行失败，且自动回滚未完全成功。"
            "请前往「导入与安全」页执行紧急恢复。\n\n"
            f"详情：{error}"
        ),
        toast="自动回滚异常，请前往「导入与安全」页执行紧急恢复",
    )


def format_error_feedback(error: BaseException) -> ErrorFeedback:
    """Map any exception into localized Chinese UI feedback copy.

    Args:
        error: Raised domain or runtime exception.

    Returns:
        Structured :class:`ErrorFeedback` for ``Adw.Toast`` and dialogs.
    """
    if isinstance(error, (SwitchFailedError, RollbackFailedError)):
        return _format_transaction_error(error)
    message = str(error).strip()
    for exc_type, title, guidance, toast in _ERROR_TEMPLATES:
        if isinstance(error, exc_type):
            if exc_type is ValidationError and message:
                return ErrorFeedback(
                    title=title,
                    detail=message,
                    toast=f"{toast}：{message}",
                )
            detail = f"{guidance}\n\n详情：{message}" if message else guidance
            return ErrorFeedback(title=title, detail=detail, toast=toast)
    detail = f"执行操作时发生错误：{message}" if message else "发生未知错误。"
    return ErrorFeedback(
        title="操作未能完成",
        detail=detail,
        toast=f"操作失败：{message}" if message else "操作失败",
    )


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
    is_locked = summary.locked or summary.profile_id in LOCKED_PROFILE_IDS
    badges: list[str] = []
    if summary.is_active:
        badges.append("当前")
    if is_locked:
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
        is_locked=is_locked,
        is_valid=summary.is_valid,
        problem=summary.problem,
        can_apply=summary.is_valid,
        can_export=summary.is_valid,
        can_delete=not is_locked,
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
            "当前离线模式不发起任何网络请求。"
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
        title="安全保护、恢复与本地导入",
        description=(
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
        f"方案「{initial_id}」已存在，可修改下方目标 ID 重命名导入或开启覆盖。"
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
    size_summary = (
        f"归档 {format_byte_size(report.archive_bytes)} · "
        f"解压后 {format_byte_size(report.total_uncompressed_bytes)}"
        f"（共 {report.file_count} 个文件）"
    )
    status_badge = "安全通过" if report.is_safe else "已拦截"
    status_summary = (
        "已通过防路径穿越、防压缩炸弹、禁脚本与清单结构校验"
        if report.is_safe
        else "检测到安全风险或清单校验错误，已阻止导入"
    )
    return ImportPreflightViewModel(
        archive_name=report.archive_path.name,
        is_safe=report.is_safe,
        status_badge=status_badge,
        status_summary=status_summary,
        initial_profile_id=initial_id,
        name=report.name or "（无法解析方案名称）",
        author=report.author or "未署名",
        description=report.description or "无描述",
        version=report.version or "未知",
        size_summary=size_summary,
        has_collision=has_collision,
        collision_notice=collision_notice,
        missing_extensions=missing_labels,
        blocking_reasons=blocking,
        warnings=non_collision_warnings,
        can_confirm=report.is_safe and not has_collision,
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
            f"非法方案 ID {target_id!r}：仅允许小写字母、数字和连字符"
            "（1-64 位，且首尾不能为连字符）。"
        )
    if target_id in LOCKED_PROFILE_IDS:
        raise ProfileLockedError(
            f"方案「{target_id}」为受保护的锁定方案，禁止导入覆盖。"
        )
    by_id = _known_existing_map(existing_profiles)
    existing = by_id.get(target_id)
    if existing is not None and _is_row_locked(existing):
        raise ProfileLockedError(f"方案「{target_id}」已锁定，禁止覆盖。")
    collides = existing is not None or (
        existing_profiles is None
        and target_id == report.profile_id
        and report.target_exists
    )
    if collides and not overwrite:
        raise ProfileExistsError(
            f"方案「{target_id}」已存在，"
            "请修改目标方案 ID 或开启覆盖已有方案。"
        )
    return ImportTargetRequest(target_id=target_id, overwrite=overwrite)


def _raise_preflight_blocker(report: ImportInspectionReport) -> None:
    """Raise the matching domain error for an unsafe preflight report."""
    details = "；".join(issue.message for issue in report.errors)
    codes = {issue.code for issue in report.errors}
    if codes & _UNSAFE_REPORT_CODES:
        raise UnsafePackageError(details or "归档包触发安全红线")
    if "locked-profile" in codes:
        raise ProfileLockedError(details or "目标方案已锁定")
    raise PackageError(details or "归档包未通过校验")
