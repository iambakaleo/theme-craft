"""Exception hierarchy shared by every layer of Theme Craft.

This is a leaf module: it must not import anything from the project so
that models, adapters, core, CLI and UI can all depend on it safely.
"""

from __future__ import annotations

from collections.abc import Sequence


class ThemeCraftError(Exception):
    """Base class for every error raised intentionally by Theme Craft."""


class ValidationError(ThemeCraftError):
    """Input data (profile id, manifest, options) failed validation."""


class InvalidProfileIdError(ValidationError):
    """A profile id is malformed or would escape the profile directory."""


class ManifestError(ValidationError):
    """A ``manifest.json`` file is unreadable or violates the schema."""


class PackageError(ValidationError):
    """A ``.utheme.zip`` archive is unreadable, malformed or invalid."""


class SafetyViolationError(ThemeCraftError):
    """An operation would cross one of the hard-coded safety red lines."""


class UnsafePackageError(SafetyViolationError):
    """A ``.utheme.zip`` archive violates archive safety guardrails."""


class ProfileNotFoundError(ThemeCraftError):
    """The requested profile does not exist in the profile store."""


class ProfileExistsError(ThemeCraftError):
    """A profile with the same id already exists."""


class ProfileLockedError(ThemeCraftError):
    """The profile is locked (for example ``ubuntu-native``)."""


class BaselineMissingError(ThemeCraftError):
    """The native desktop baseline has not been captured yet."""


class BaselineExistsError(ThemeCraftError):
    """A native baseline already exists and ``force`` was not given."""


class NoSnapshotError(ThemeCraftError):
    """No rollback snapshot is available."""


class Gtk4ConflictError(ThemeCraftError):
    """``~/.config/gtk-4.0`` holds files not managed by Theme Craft."""


class SwitchInProgressError(ThemeCraftError):
    """Another Theme Craft process currently holds the switch lock."""


class SwitchFailedError(ThemeCraftError):
    """A switch failed and every completed step was rolled back."""

    def __init__(self, step: str, message: str) -> None:
        """Store the failing step name alongside the message.

        Args:
            step: Name of the transaction step that failed.
            message: Human-readable description of the failure.
        """
        super().__init__(f"切换在步骤 '{step}' 失败，已自动回滚：{message}")
        self.step = step
        self.rolled_back = True


class RollbackFailedError(ThemeCraftError):
    """A switch failed and the automatic rollback failed as well."""

    def __init__(
        self,
        step: str,
        original_error: BaseException,
        rollback_errors: Sequence[BaseException],
    ) -> None:
        """Keep both the original error and every rollback error.

        Args:
            step: Name of the transaction step that failed first.
            original_error: The exception that triggered the rollback.
            rollback_errors: Exceptions raised while undoing steps.
        """
        details = "; ".join(str(error) for error in rollback_errors)
        super().__init__(
            f"步骤 '{step}' 失败（{original_error}），自动回滚也失败："
            f"{details}。请运行 'theme-craft rollback' 重试。"
        )
        self.step = step
        self.original_error = original_error
        self.rollback_errors = tuple(rollback_errors)
        self.rolled_back = False


class AdapterError(ThemeCraftError):
    """A system command could not be executed successfully."""


class CommandNotFoundError(AdapterError):
    """The executable of a system command is not installed."""


class CommandFailedError(AdapterError):
    """A system command exited with a non-zero status."""

    def __init__(
        self, argv: Sequence[str], returncode: int, stderr: str
    ) -> None:
        """Record the failing command for diagnostics.

        Args:
            argv: The argument vector that was executed.
            returncode: The non-zero exit status.
            stderr: Captured standard error output.
        """
        command = " ".join(argv)
        super().__init__(
            f"命令失败（退出码 {returncode}）：{command}：{stderr.strip()}"
        )
        self.argv = tuple(argv)
        self.returncode = returncode
        self.stderr = stderr


class CommandTimeoutError(AdapterError):
    """A system command did not finish within the timeout."""


class StoreError(ThemeCraftError):
    """Base class for theme store, catalog and download failures."""


class StoreUnavailableError(StoreError):
    """The configured theme store provider is not available."""


class CatalogError(StoreError):
    """Fetching, parsing or validating a store ``index.json`` failed."""


class StoreItemNotFoundError(StoreError):
    """The requested theme id is not present in the store catalog."""


class DownloadError(StoreError):
    """Downloading a theme package failed or exceeded safety bounds."""


class ChecksumMismatchError(DownloadError):
    """Downloaded archive SHA-256 digest mismatched the expected checksum."""
