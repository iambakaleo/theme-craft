"""Facade used by the CLI and the GUI: the only entry point into core.

:meth:`ThemeCraftService.create_default` is the single composition root
that instantiates the real :class:`GnomeSystemAdapter`. Tests construct
the service directly with :class:`AppPaths` under ``tmp_path`` and a fake
adapter.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from theme_craft.adapters.base import SystemAdapter
from theme_craft.adapters.gnome import GnomeSystemAdapter
from theme_craft.core.backup import (
    NativeBaselineManager,
    enabled_managed_extensions,
    read_appearance_settings,
)
from theme_craft.core.constants import (
    GTK4_CONFIG_DIR_NAME,
    MANAGED_EXTENSIONS,
    NATIVE_PROFILE_ID,
    SAFETY_RED_LINES,
)
from theme_craft.core.crash_log import CrashLogManager
from theme_craft.core.desktop_integration import (
    get_desktop_integration_status,
    install_desktop_integration,
    uninstall_desktop_integration,
)
from theme_craft.core.fs import exclusive_lock
from theme_craft.core.gtk4_manager import Gtk4Manager
from theme_craft.core.packager import ThemePackager
from theme_craft.core.paths import AppPaths
from theme_craft.core.profile_store import ProfileStore
from theme_craft.core.settings_map import (
    appearance_from_values,
    drop_invalid_wallpaper,
    emergency_disable_extensions_setting,
    layout_from_values,
)
from theme_craft.core.settings_store import SettingsStore
from theme_craft.core.state_store import StateStore
from theme_craft.core.store import BuiltinStoreProvider, HttpStoreProvider
from theme_craft.core.store_api import (
    ProgressCallback,
    ThemeStoreProvider,
)
from theme_craft.core.switcher import ThemeSwitcher
from theme_craft.core.validation import require_valid_profile_id
from theme_craft.errors import (
    AdapterError,
    BaselineMissingError,
    ManifestError,
    ProfileNotFoundError,
)
from theme_craft.models.desktop import (
    CrashLogEntry,
    DesktopIntegrationReport,
    DesktopIntegrationStatus,
)
from theme_craft.models.enums import Gtk4Mode, StoreSource
from theme_craft.models.extension import ExtensionStatus, ManagedExtension
from theme_craft.models.options import SwitchOptions
from theme_craft.models.packaging import (
    ExportReport,
    ImportInspectionReport,
    ImportReport,
)
from theme_craft.models.profile import Gtk4Assets, ProfileSummary, ThemeProfile
from theme_craft.models.results import SwitchPlan, SwitchReport
from theme_craft.models.state import (
    DeleteReport,
    Gtk4Entry,
    NativeBaseline,
    StatusReport,
)
from theme_craft.models.store import (
    AppSettings,
    PreparedStoreInstall,
    StoreItem,
)


class ThemeCraftService:
    """High-level operations offered to the CLI and the GUI."""

    def __init__(
        self,
        paths: AppPaths,
        adapter: SystemAdapter,
        store_provider: ThemeStoreProvider | None = None,
    ) -> None:
        """Wire every core component.

        Args:
            paths: Application paths.
            adapter: System adapter (real or fake).
            store_provider: Online store provider (phase two).
        """
        self._paths = paths
        self._adapter = adapter
        self._profiles = ProfileStore(paths)
        self._state = StateStore(paths)
        self._gtk4 = Gtk4Manager(paths)
        self._baseline = NativeBaselineManager(paths, adapter, self._profiles)
        self._switcher = ThemeSwitcher(
            paths=paths,
            adapter=adapter,
            store=self._profiles,
            baseline=self._baseline,
            gtk4=self._gtk4,
            state=self._state,
        )
        self._packager = ThemePackager(
            paths=paths,
            adapter=adapter,
            store=self._profiles,
            gtk4=self._gtk4,
        )
        self._settings = SettingsStore(paths)
        self._crash_logs = CrashLogManager(paths, self._settings)
        self._custom_store_provider = store_provider

    @classmethod
    def create_default(cls) -> ThemeCraftService:
        """Build the service for the real desktop session.

        Returns:
            A service using XDG paths and :class:`GnomeSystemAdapter`.
        """
        return cls(AppPaths.from_environment(), GnomeSystemAdapter())

    # -- read-only queries -------------------------------------------------

    @property
    def paths(self) -> AppPaths:
        """Application paths in use."""
        return self._paths

    @property
    def store_provider(self) -> ThemeStoreProvider:
        """Active theme store provider (injected or resolved from settings)."""
        if self._custom_store_provider is not None:
            return self._custom_store_provider
        settings = self._settings.load()
        if settings.store_source is StoreSource.REMOTE:
            return HttpStoreProvider(
                catalog_url=settings.catalog_url,
                proxy_url=settings.proxy_url,
            )
        return BuiltinStoreProvider()

    @staticmethod
    def safety_red_lines() -> tuple[str, ...]:
        """Return the human-readable safety red lines."""
        return SAFETY_RED_LINES

    @staticmethod
    def managed_extensions() -> tuple[ManagedExtension, ...]:
        """Return the managed extension pool."""
        return MANAGED_EXTENSIONS

    def list_profiles(self) -> list[ProfileSummary]:
        """Return every profile, ``ubuntu-native`` first."""
        active = self._state.load_state().active_profile_id
        return self._profiles.list_profiles(active)

    def has_native_baseline(self) -> bool:
        """Return whether the locked native desktop baseline exists."""
        return self._baseline.exists()

    def get_profile(self, profile_id: str) -> ThemeProfile:
        """Load one profile.

        Args:
            profile_id: Profile id.

        Returns:
            The parsed profile.
        """
        return self._profiles.load(profile_id)

    def get_status(self) -> StatusReport:
        """Aggregate state, baseline, extensions and GTK4 information.

        Problems (e.g. not running inside GNOME) become warnings.
        """
        state = self._state.load_state()
        warnings: list[str] = []
        return StatusReport(
            active_profile_id=state.active_profile_id,
            last_switch_at=state.last_switch_at,
            shell_version=self._adapter.get_shell_version(),
            baseline_captured_at=self._baseline_time(warnings),
            snapshot_available=self._state.has_snapshot(),
            extensions=self._extension_statuses(warnings),
            gtk4_entries=self._gtk4_entries(warnings),
            warnings=tuple(warnings),
        )

    def _baseline_time(self, warnings: list[str]) -> str | None:
        """Return the baseline timestamp, recording problems."""
        if not self._baseline.exists():
            return None
        try:
            return self._baseline.load().captured_at
        except ManifestError as error:
            warnings.append(f"原生基线损坏：{error}")
            return None

    def _extension_statuses(
        self, warnings: list[str]
    ) -> tuple[ExtensionStatus, ...]:
        """Return the state of every managed extension."""
        try:
            installed = self._adapter.list_installed_extensions()
            enabled = self._adapter.list_enabled_extensions()
        except AdapterError as error:
            warnings.append(f"无法读取扩展状态：{error}")
            return ()
        return tuple(
            ExtensionStatus(
                uuid=extension.uuid,
                installed=extension.uuid in installed,
                enabled=extension.uuid in enabled,
                managed=True,
            )
            for extension in MANAGED_EXTENSIONS
        )

    def _gtk4_entries(self, warnings: list[str]) -> tuple[Gtk4Entry, ...]:
        """Return tracked GTK4 entries, recording problems."""
        try:
            return self._gtk4.managed_entries()
        except ManifestError as error:
            warnings.append(f"GTK4 追踪清单损坏：{error}")
            return ()

    # -- operations ----------------------------------------------------------

    def backup_native(self, *, force: bool = False) -> NativeBaseline:
        """Capture the native baseline.

        Args:
            force: Replace an existing baseline.

        Returns:
            The captured baseline.
        """
        with exclusive_lock(self._paths.lock_file):
            return self._baseline.capture(force=force)

    def plan_profile(
        self, profile_id: str, options: SwitchOptions | None = None
    ) -> SwitchPlan:
        """Return the read-only plan of switching to ``profile_id``.

        Args:
            profile_id: Target profile id.
            options: Switch options (defaults to all components).

        Returns:
            The plan.
        """
        return self._switcher.plan(profile_id, options or SwitchOptions())

    def apply_profile(
        self, profile_id: str, options: SwitchOptions | None = None
    ) -> SwitchReport:
        """Switch to ``profile_id`` transactionally (or dry-run it).

        Args:
            profile_id: Target profile id.
            options: Switch options (defaults to all components).

        Returns:
            The switch report.
        """
        return self._switcher.apply(profile_id, options or SwitchOptions())

    def rollback(self) -> SwitchReport:
        """Undo the last successful switch."""
        return self._switcher.rollback_last()

    def plan_rollback(self) -> SwitchPlan:
        """Return the read-only plan of :meth:`rollback`."""
        return self._switcher.plan_rollback()

    def save_profile(
        self,
        profile_id: str,
        *,
        name: str | None = None,
        description: str = "",
        update: bool = False,
    ) -> ThemeProfile:
        """Save the current desktop appearance as a profile.

        Only whitelisted keys and managed-pool extensions are recorded;
        managed GTK4 assets are copied into the profile.

        Args:
            profile_id: Target profile id (``ubuntu-native`` is refused).
            name: Display name (defaults to the id or the existing name).
            description: Description.
            update: Overwrite an existing profile instead of creating.

        Returns:
            The stored profile.
        """
        require_valid_profile_id(profile_id)
        self._profiles.ensure_writable(profile_id, update=update)
        with exclusive_lock(self._paths.lock_file):
            if name is None:
                name = (
                    self._profiles.load(profile_id).name
                    if update
                    else profile_id
                )
            profile_dir = self._profiles.profile_dir(profile_id)
            created_dir = not profile_dir.exists()
            try:
                return self._store_snapshot(
                    profile_id, name, description, update=update
                )
            except BaseException:
                if created_dir and profile_dir.is_dir():
                    shutil.rmtree(profile_dir)
                raise

    def _store_snapshot(
        self, profile_id: str, name: str, description: str, *, update: bool
    ) -> ThemeProfile:
        """Read the desktop, export GTK4 assets and write the profile."""
        values = read_appearance_settings(self._adapter)
        extensions = enabled_managed_extensions(self._adapter)
        profile = ThemeProfile(
            profile_id=profile_id,
            name=name,
            description=description,
            appearance=drop_invalid_wallpaper(appearance_from_values(values)),
            layout=layout_from_values(values),
            gtk4=self._export_gtk4(self._profiles.profile_dir(profile_id)),
            extensions=tuple(sorted(extensions)),
        )
        if update:
            return self._profiles.update(profile)
        return self._profiles.create(profile)

    def _export_gtk4(self, profile_dir: Path) -> Gtk4Assets:
        """Copy intact managed GTK4 entries into ``profile_dir``."""
        if not any(
            self._gtk4.is_intact(entry)
            for entry in self._gtk4.managed_entries()
        ):
            return Gtk4Assets()
        temporary = profile_dir / f".{GTK4_CONFIG_DIR_NAME}.tmp"
        if temporary.exists():
            shutil.rmtree(temporary)
        names = self._gtk4.export_managed(temporary)
        final = profile_dir / GTK4_CONFIG_DIR_NAME
        if final.is_dir() and not final.is_symlink():
            shutil.rmtree(final)
        temporary.rename(final)
        return Gtk4Assets(Gtk4Mode.COPY, GTK4_CONFIG_DIR_NAME, names)

    def delete_profile(self, profile_id: str) -> DeleteReport:
        """Delete a profile, reverting to native first if it is active.

        Args:
            profile_id: Profile id.

        Returns:
            Whether the desktop had to be reverted to native first.

        Raises:
            ProfileLockedError: For ``ubuntu-native`` / locked profiles.
            ProfileNotFoundError: If the profile does not exist.
            BaselineMissingError: If the active profile must be reverted
                but no native baseline exists.
        """
        require_valid_profile_id(profile_id)
        self._profiles.ensure_mutable(profile_id)
        if not self._profiles.profile_dir(profile_id).is_dir():
            raise ProfileNotFoundError(f"方案不存在：{profile_id}")
        reverted = False
        if self._state.load_state().active_profile_id == profile_id:
            if not self._baseline.exists():
                raise BaselineMissingError(
                    "删除当前激活方案前必须先回退原生，但尚未备份原生基线"
                )
            self._switcher.apply(NATIVE_PROFILE_ID, SwitchOptions())
            reverted = True
        self._profiles.delete(profile_id)
        return DeleteReport(profile_id=profile_id, reverted_to_native=reverted)

    # -- package export, preflight and import --------------------------------

    def export_profile(
        self,
        profile_id: str,
        output_path: Path,
        *,
        include_wallpaper: bool = False,
    ) -> ExportReport:
        """Export ``profile_id`` to a sanitized ``.utheme.zip`` archive.

        Args:
            profile_id: Identifier of the profile to export.
            output_path: Destination archive file path.
            include_wallpaper: Copy local ``file://`` wallpapers into the
                archive instead of clearing host-private URIs.

        Returns:
            Summary of the exported archive.
        """
        return self._packager.export_profile(
            profile_id,
            output_path,
            include_wallpaper=include_wallpaper,
        )

    def inspect_package(
        self,
        archive_path: Path,
        *,
        target_id: str | None = None,
    ) -> ImportInspectionReport:
        """Perform a read-only security and dependency preflight scan.

        Args:
            archive_path: Path to the ``.utheme.zip`` archive.
            target_id: Optional target profile id overriding ``manifest_id``.

        Returns:
            Structured preflight report (zero filesystem writes).
        """
        return self._packager.inspect_package(
            archive_path, target_id=target_id
        )

    def import_package(
        self,
        archive_path: Path,
        *,
        target_id: str | None = None,
        overwrite: bool = False,
    ) -> ImportReport:
        """Validate and atomically import a ``.utheme.zip`` archive.

        Args:
            archive_path: Path to the ``.utheme.zip`` archive.
            target_id: Optional new profile id overriding ``manifest_id``.
            overwrite: Replace an existing unlocked profile when ``True``.

        Returns:
            Structured import outcome carrying the stored profile.
        """
        return self._packager.import_package(
            archive_path,
            target_id=target_id,
            overwrite=overwrite,
        )

    # -- settings and online/builtin theme store -----------------------------

    def get_settings(self) -> AppSettings:
        """Return persisted store source, catalog URL and HTTP proxy settings.

        Returns:
            Current :class:`AppSettings` (defaults when not yet configured).
        """
        return self._settings.load()

    def update_settings(
        self,
        *,
        store_source: StoreSource | str | None = None,
        catalog_url: str | None = None,
        proxy_url: str | None = None,
        clear_proxy: bool = False,
        crash_logging_enabled: bool | None = None,
    ) -> AppSettings:
        """Validate and persist store, proxy and crash-log settings.

        Args:
            store_source: ``builtin`` or ``remote`` catalog mode.
            catalog_url: Custom remote ``https://`` ``index.json`` URL.
            proxy_url: Optional ``http://`` or ``https://`` proxy URL.
            clear_proxy: Clear the configured proxy URL when ``True``.
            crash_logging_enabled: Enable or disable local sanitized crash
                log persistence when not ``None``.

        Returns:
            Persisted :class:`AppSettings`.
        """
        with exclusive_lock(self._paths.lock_file):
            return self._settings.update(
                store_source=store_source,
                catalog_url=catalog_url,
                proxy_url=proxy_url,
                clear_proxy=clear_proxy,
                crash_logging_enabled=crash_logging_enabled,
            )

    def list_store_themes(
        self,
        query: str = "",
        *,
        tag: str | None = None,
    ) -> tuple[StoreItem, ...]:
        """List theme store catalog items filtered by ``query`` and ``tag``.

        Args:
            query: Optional keyword search query.
            tag: Optional style tag filter.

        Returns:
            Tuple of matching :class:`StoreItem` records.
        """
        return tuple(self.store_provider.search(query, tag=tag))

    def prepare_store_install(
        self,
        theme_id: str,
        *,
        target_id: str | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> PreparedStoreInstall:
        """Download, SHA-256-verify and preflight-scan a store theme package.

        The caller is responsible for calling :meth:`cleanup_prepared_install`
        once finished with the returned temporary archive.

        Args:
            theme_id: Store catalog item identifier.
            target_id: Optional destination profile identifier override.
            on_progress: Optional download progress callback.

        Returns:
            :class:`PreparedStoreInstall` carrying the temporary archive path
            and read-only :class:`ImportInspectionReport`.
        """
        require_valid_profile_id(theme_id)
        if target_id is not None:
            require_valid_profile_id(target_id)
        provider = self.store_provider
        item = provider.fetch_details(theme_id)
        temp_dir = Path(tempfile.mkdtemp(prefix="theme-craft-store-"))
        try:
            archive_path = provider.download(
                theme_id, temp_dir, on_progress=on_progress
            )
            inspection = self._packager.inspect_package(
                archive_path, target_id=target_id
            )
            return PreparedStoreInstall(
                item=item,
                archive_path=archive_path,
                inspection=inspection,
            )
        except BaseException:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise

    @staticmethod
    def cleanup_prepared_install(
        prepared: PreparedStoreInstall | Path,
    ) -> None:
        """Remove temporary files created by :meth:`prepare_store_install`.

        Args:
            prepared: :class:`PreparedStoreInstall` or archive ``Path``.
        """
        archive_path = (
            prepared.archive_path
            if isinstance(prepared, PreparedStoreInstall)
            else prepared
        )
        archive_path.unlink(missing_ok=True)
        parent = archive_path.parent
        if parent.name.startswith("theme-craft-store-"):
            shutil.rmtree(parent, ignore_errors=True)

    def install_store_theme(
        self,
        theme_id: str,
        *,
        target_id: str | None = None,
        overwrite: bool = False,
        on_progress: ProgressCallback | None = None,
    ) -> ImportReport:
        """Download, SHA-256-verify, preflight and atomically import a theme.

        Temporary downloaded files are always removed upon completion or on
        any validation/import error.

        Args:
            theme_id: Store catalog item identifier.
            target_id: Optional destination profile identifier override.
            overwrite: Replace an existing unlocked profile when ``True``.
            on_progress: Optional download progress callback.

        Returns:
            Structured :class:`ImportReport` for the installed profile.
        """
        prepared = self.prepare_store_install(
            theme_id, target_id=target_id, on_progress=on_progress
        )
        try:
            return self._packager.import_package(
                prepared.archive_path,
                target_id=target_id,
                overwrite=overwrite,
            )
        finally:
            self.cleanup_prepared_install(prepared)

    # -- desktop integration, safe-mode fuse and crash logs ------------------

    def get_desktop_integration_status(self) -> DesktopIntegrationStatus:
        """Return user-level XDG desktop launcher, icon and MIME status."""
        return get_desktop_integration_status(self._paths)

    def install_desktop_integration(
        self,
        *,
        exec_path: str | Path | None = None,
        update_databases: bool = True,
        dry_run: bool = False,
    ) -> DesktopIntegrationReport:
        """Install user-level launcher, SVG icon and ``.utheme.zip`` MIME XML.

        Args:
            exec_path: Optional ``theme-craft`` executable path override.
            update_databases: Refresh user MIME and desktop databases.
            dry_run: Preview target files without modifying disk.

        Returns:
            Structured :class:`DesktopIntegrationReport`.
        """
        if dry_run:
            return install_desktop_integration(
                self._paths,
                exec_path=exec_path,
                update_databases=update_databases,
                dry_run=True,
                runner=self._adapter.command_runner,
            )
        with exclusive_lock(self._paths.lock_file):
            return install_desktop_integration(
                self._paths,
                exec_path=exec_path,
                update_databases=update_databases,
                dry_run=False,
                runner=self._adapter.command_runner,
            )

    def uninstall_desktop_integration(
        self,
        *,
        update_databases: bool = True,
        dry_run: bool = False,
    ) -> DesktopIntegrationReport:
        """Remove user-level launcher, SVG icon and ``.utheme.zip`` MIME XML.

        Args:
            update_databases: Refresh user MIME and desktop databases.
            dry_run: Preview target files without modifying disk.

        Returns:
            Structured :class:`DesktopIntegrationReport`.
        """
        if dry_run:
            return uninstall_desktop_integration(
                self._paths,
                update_databases=update_databases,
                dry_run=True,
                runner=self._adapter.command_runner,
            )
        with exclusive_lock(self._paths.lock_file):
            return uninstall_desktop_integration(
                self._paths,
                update_databases=update_databases,
                dry_run=False,
                runner=self._adapter.command_runner,
            )

    def disable_all_user_extensions(self) -> bool:
        """Emergency-fuse all GNOME Shell user extensions via gsettings.

        Sets ``org.gnome.shell disable-user-extensions`` to ``true`` through
        the whitelisted system adapter channel.

        Returns:
            ``True`` once the setting has been written.
        """
        key, value = emergency_disable_extensions_setting(disabled=True)
        with exclusive_lock(self._paths.lock_file):
            self._adapter.write_setting(key, value)
        return True

    def list_crash_logs(self) -> tuple[CrashLogEntry, ...]:
        """Return retained sanitized crash log entries ordered newest-first."""
        return self._crash_logs.list_logs()

    def clear_crash_logs(self) -> int:
        """Delete all retained crash log files and return removed count."""
        return self._crash_logs.clear_logs()

    def record_crash(
        self,
        exc: BaseException,
        *,
        context: str = "unhandled",
    ) -> Path | None:
        """Record a sanitized crash log when ``crash_logging_enabled`` is on.

        Args:
            exc: Captured exception instance.
            context: Short tag identifying the failure origin.

        Returns:
            Log file ``Path`` when written, or ``None`` when disabled.
        """
        return self._crash_logs.record_exception(exc, context=context)

    def install_crash_hooks(self) -> None:
        """Mount ``sys.excepthook`` and ``threading.excepthook`` reversibly."""
        self._crash_logs.install_hooks()

    def uninstall_crash_hooks(self) -> None:
        """Restore previous ``sys`` and ``threading`` exception hooks."""
        self._crash_logs.uninstall_hooks()
