"""GNOME Shell extension metadata, ownership ledger and lifecycle models."""

from __future__ import annotations

from dataclasses import dataclass

from theme_craft.models.enums import (
    ExtensionCleanMode,
    ExtensionOwnership,
    ExtensionRole,
    ExtensionSlot,
)


@dataclass(frozen=True, slots=True)
class ManagedExtension:
    """An extension inside the managed pool that Theme Craft may toggle.

    Attributes:
        uuid: Extension UUID, e.g. ``dash-to-dock@micxgx.gmail.com``.
        display_name: Human-readable name.
        role: What the extension contributes to a theme.
        slot: Mutual-exclusion functional slot (only one extension per slot
            may be declared in a single profile or enabled concurrently).
    """

    uuid: str
    display_name: str
    role: ExtensionRole
    slot: ExtensionSlot = ExtensionSlot.EFFECTS


@dataclass(frozen=True, slots=True)
class ExtensionStatus:
    """Observed state of one extension on the system."""

    uuid: str
    installed: bool
    enabled: bool
    managed: bool


@dataclass(frozen=True, slots=True)
class ManagedInstallRecord:
    """Ledger entry for a managed extension downloaded by Theme Craft.

    Attributes:
        uuid: Whitelisted managed extension UUID.
        installed_at: ISO-8601 UTC timestamp of installation.
        shell_version: Major GNOME Shell version requested from E.G.O.
        version_tag: Upstream ``version_tag`` or ``version`` identifier.
        download_url: Redacted HTTPS download URL used.
    """

    uuid: str
    installed_at: str
    shell_version: str = ""
    version_tag: str = ""
    download_url: str = ""


@dataclass(frozen=True, slots=True)
class ExtensionInstallLedger:
    """Content of ``managed_installs.json`` tracking tool ownership & queue.

    Attributes:
        installed_by_tool: Records of extensions downloaded by Theme Craft.
        pending_enable: Ordered UUIDs installed on disk awaiting re-login
            before GNOME Shell (especially on Wayland) recognises them.
    """

    installed_by_tool: tuple[ManagedInstallRecord, ...] = ()
    pending_enable: tuple[str, ...] = ()

    @property
    def tool_uuids(self) -> frozenset[str]:
        """Return the set of UUIDs owned by Theme Craft."""
        return frozenset(item.uuid for item in self.installed_by_tool)


@dataclass(frozen=True, slots=True)
class ManagedExtensionDetail:
    """Full lifecycle status of one whitelisted managed extension.

    Attributes:
        uuid: Extension UUID.
        display_name: Human-readable extension title.
        role: Semantic role enum.
        slot: Mutual-exclusion slot enum.
        installed: Whether GNOME Shell currently sees the extension installed.
        enabled: Whether GNOME Shell currently reports the extension enabled.
        pending_enable: Whether freshly installed and awaiting re-login.
        ownership: Whether installed by Theme Craft, system/user, or absent.
    """

    uuid: str
    display_name: str
    role: ExtensionRole
    slot: ExtensionSlot
    installed: bool
    enabled: bool
    pending_enable: bool
    ownership: ExtensionOwnership


@dataclass(frozen=True, slots=True)
class ExtensionsOverview:
    """Aggregated lifecycle snapshot of all 12 managed extensions.

    Attributes:
        shell_version: Detected GNOME Shell version, if available.
        items: Detailed rows for every managed extension in pool order.
        pending_enable: Ordered UUIDs queued for post-relogin activation.
        warnings: Non-fatal diagnostic warnings.
    """

    shell_version: str | None
    items: tuple[ManagedExtensionDetail, ...]
    pending_enable: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExtensionDeploymentPlan:
    """Pre-deployment 4-bucket plan shown before downloading or switching.

    Attributes:
        target_label: Profile ID or explicit install batch label.
        to_download: Missing extensions that need online download/install.
        to_enable: Already-installed extensions that will be enabled.
        to_disable: Currently enabled extensions that will be disabled.
        pending_relogin: Extensions already downloaded awaiting re-login.
        already_enabled: Target extensions already active on the desktop.
        relogin_required: ``True`` when Wayland/Shell re-login is needed for
            newly downloaded or pending extensions to take effect.
    """

    target_label: str
    to_download: tuple[str, ...] = ()
    to_enable: tuple[str, ...] = ()
    to_disable: tuple[str, ...] = ()
    pending_relogin: tuple[str, ...] = ()
    already_enabled: tuple[str, ...] = ()
    relogin_required: bool = False


@dataclass(frozen=True, slots=True)
class InstalledExtensionItem:
    """Per-extension outcome inside an :class:`ExtensionInstallReport`.

    Attributes:
        uuid: Managed extension UUID.
        action: ``installed-pending``, ``installed-enabled``,
            ``already-installed``, or ``planned``.
        enabled: Whether the extension is enabled right now.
        pending_relogin: Whether queued in ``pending_enable`` for re-login.
        version_tag: Upstream version tag when downloaded.
        message: Human-readable outcome description.
    """

    uuid: str
    action: str
    enabled: bool
    pending_relogin: bool
    version_tag: str = ""
    message: str = ""


@dataclass(frozen=True, slots=True)
class ExtensionInstallReport:
    """Outcome of :meth:`ThemeCraftService.install_managed_extensions`.

    Attributes:
        dry_run: Whether executed as a read-only preview.
        shell_version: Detected GNOME Shell version string.
        items: Per-extension outcomes in request order.
        pending_enable: Updated ``pending_enable`` queue after execution.
        warnings: Non-fatal warnings.
    """

    dry_run: bool
    shell_version: str | None
    items: tuple[InstalledExtensionItem, ...]
    pending_enable: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExtensionToggleReport:
    """Outcome of enabling or disabling a single managed extension.

    Attributes:
        uuid: Target managed extension UUID.
        desired_enabled: ``True`` for enable, ``False`` for disable.
        dry_run: Whether executed in read-only dry-run mode.
        changed: Whether an enable/disable state transition occurred.
        disabled_conflicts: Same-slot extensions auto-disabled prior to enable.
        suppressed_in_dconf: Whether fallback ``disabled-extensions`` was used.
        message: Human-readable result summary.
    """

    uuid: str
    desired_enabled: bool
    dry_run: bool
    changed: bool
    disabled_conflicts: tuple[str, ...] = ()
    suppressed_in_dconf: bool = False
    message: str = ""


@dataclass(frozen=True, slots=True)
class ExtensionCleanReport:
    """Outcome of safely cleaning a managed extension.

    Attributes:
        uuid: Target managed extension UUID.
        ownership: Provenance observed prior to cleaning.
        mode: ``uninstall`` for tool-owned extensions, or
            ``disable-and-reset`` for system/user extensions.
        dry_run: Whether executed in preview mode without mutations.
        uninstalled: ``True`` only if ``gnome-extensions uninstall`` ran.
        disabled: Whether the extension was disabled (or dconf-suppressed).
        reset_keys: Whitelisted dconf key IDs reset to default.
        message: Explicit user-facing explanation of the action taken.
    """

    uuid: str
    ownership: ExtensionOwnership
    mode: ExtensionCleanMode
    dry_run: bool
    uninstalled: bool
    disabled: bool
    reset_keys: tuple[str, ...] = ()
    message: str = ""


@dataclass(frozen=True, slots=True)
class ExtensionReconcileReport:
    """Outcome of reconciling queued Wayland ``pending_enable`` extensions.

    Attributes:
        enabled: UUIDs recognised by GNOME Shell and enabled in this run.
        still_pending: UUIDs still awaiting re-login or blocked by conflict.
        warnings: Non-fatal conflict or enablement warnings.
    """

    enabled: tuple[str, ...] = ()
    still_pending: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
