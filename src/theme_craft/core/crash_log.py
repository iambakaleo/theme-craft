"""Opt-in, privacy-sanitized local crash log recorder and hook manager.

Crash logs are written under ``<state_dir>/logs`` exclusively when the user
has explicitly enabled ``crash_logging_enabled`` in ``settings.json``. When
disabled (the default), :class:`CrashLogManager` performs zero filesystem
writes and does not create the logs directory.
"""

from __future__ import annotations

import contextlib
import os
import platform
import re
import sys
import threading
import traceback
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType

from theme_craft import __version__
from theme_craft.core.constants import (
    MAX_CRASH_LOG_BYTES,
    MAX_CRASH_LOG_FILES,
)
from theme_craft.core.fs import atomic_write_text, utc_timestamp
from theme_craft.core.paths import AppPaths
from theme_craft.core.settings_store import SettingsStore
from theme_craft.core.store_api import redact_sensitive_text
from theme_craft.errors import ThemeCraftError
from theme_craft.models.desktop import CrashLogEntry

SysExceptHook = Callable[
    [type[BaseException], BaseException, TracebackType | None], object
]
ThreadExceptHook = Callable[[threading.ExceptHookArgs], object]

_LOG_GLOB = "crash-*.log"
_TRUNCATED_SUFFIX = "\n... [日志超出单文件体积上限，已安全截断]\n"
_POSIX_HOME_RE = re.compile(
    r"/(?:home|Users)/[A-Za-z0-9._-]+(?=/|$|[\s'\":;,)\]])"
)
_PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)


def _candidate_home_prefixes(home_dir: Path | None = None) -> tuple[str, ...]:
    """Return non-root home directory prefixes ordered longest-first."""
    candidates: set[str] = set()
    raw_items: list[str] = []
    if home_dir is not None:
        raw_items.append(str(home_dir))
    env_home = os.environ.get("HOME", "").strip()
    if env_home:
        raw_items.append(env_home)
    with contextlib.suppress(RuntimeError, OSError):
        detected = Path.home()
        raw_items.append(str(detected))
        raw_items.append(str(detected.resolve()))
    for item in raw_items:
        trimmed = item.rstrip("/")
        if trimmed and trimmed != "/":
            candidates.add(trimmed)
    return tuple(sorted(candidates, key=len, reverse=True))


def sanitize_crash_text(
    text: str,
    *known_urls: str,
    home_dir: Path | None = None,
) -> str:
    """Scrub proxy credentials and user home directory paths from log text.

    Args:
        text: Raw diagnostic message or formatted traceback.
        *known_urls: Optional configured proxy/catalog URLs whose credentials
            must be masked even if split out of URL form.
        home_dir: Optional explicit home directory override.

    Returns:
        Sanitized text with credentials replaced by ``***`` and home paths
        replaced by ``~``.
    """
    env_urls = tuple(
        os.environ.get(var, "")
        for var in _PROXY_ENV_KEYS
        if os.environ.get(var)
    )
    sanitized = redact_sensitive_text(text, *known_urls, *env_urls)
    for prefix in _candidate_home_prefixes(home_dir):
        sanitized = sanitized.replace(prefix, "~")
    return _POSIX_HOME_RE.sub("~", sanitized)


def _truncate_utf8(content: str, max_bytes: int) -> str:
    """Bound ``content`` to at most ``max_bytes`` UTF-8 bytes."""
    encoded = content.encode("utf-8")
    if len(encoded) <= max_bytes:
        return content
    suffix_bytes = _TRUNCATED_SUFFIX.encode("utf-8")
    if max_bytes <= len(suffix_bytes):
        return encoded[:max_bytes].decode("utf-8", errors="ignore")
    budget = max_bytes - len(suffix_bytes)
    head = encoded[:budget].decode("utf-8", errors="ignore")
    return f"{head}{_TRUNCATED_SUFFIX}"


def _entry_from_path(path: Path) -> CrashLogEntry | None:
    """Build a :class:`CrashLogEntry` for ``path``, ignoring missing files."""
    try:
        stat_result = path.stat()
    except OSError:
        return None
    created = datetime.fromtimestamp(
        stat_result.st_mtime, tz=timezone.utc
    ).isoformat(timespec="seconds")
    return CrashLogEntry(
        name=path.name,
        path=path,
        size_bytes=stat_result.st_size,
        created_at=created,
    )


class CrashLogManager:
    """Record sanitized crash tracebacks with bounded size and rotation."""

    def __init__(
        self,
        paths: AppPaths,
        settings_store: SettingsStore | None = None,
        *,
        max_files: int = MAX_CRASH_LOG_FILES,
        max_bytes: int = MAX_CRASH_LOG_BYTES,
    ) -> None:
        """Initialise the crash log manager.

        Args:
            paths: Application XDG paths (logs live in ``paths.logs_dir``).
            settings_store: Settings store controlling opt-in enablement.
            max_files: Maximum retained log files before rotating oldest.
            max_bytes: Maximum UTF-8 byte size of a single crash log file.
        """
        self._paths = paths
        self._settings = settings_store or SettingsStore(paths)
        self._max_files = max(1, max_files)
        self._max_bytes = max(512, max_bytes)
        self._lock = threading.Lock()
        self._sequence = 0
        self._hooks_installed = False
        self._prev_sys_hook: SysExceptHook | None = None
        self._prev_thread_hook: ThreadExceptHook | None = None

    @property
    def logs_dir(self) -> Path:
        """Directory storing sanitized crash log files."""
        return self._paths.logs_dir

    @property
    def hooks_installed(self) -> bool:
        """Return whether global exception hooks are currently mounted."""
        with self._lock:
            return self._hooks_installed

    def is_enabled(self) -> bool:
        """Return whether ``crash_logging_enabled`` is active in settings."""
        try:
            return self._settings.load().crash_logging_enabled
        except ThemeCraftError:
            return False

    def _configured_urls(self) -> tuple[str, ...]:
        """Collect persisted URLs so credentials inside them get scrubbed."""
        try:
            current = self._settings.load()
        except ThemeCraftError:
            return ()
        return tuple(
            url for url in (current.proxy_url, current.catalog_url) if url
        )

    def _format_payload(self, exc: BaseException, context: str) -> str:
        """Render and sanitize a bounded crash diagnostic document."""
        known_urls = self._configured_urls()
        raw_tb = "".join(
            traceback.format_exception(type(exc), exc, exc.__traceback__)
        )
        safe_context = sanitize_crash_text(context or "unhandled", *known_urls)
        safe_message = sanitize_crash_text(str(exc), *known_urls)
        safe_tb = sanitize_crash_text(raw_tb, *known_urls)
        lines = [
            f"timestamp: {utc_timestamp()}",
            f"theme_craft_version: {__version__}",
            f"python_version: {platform.python_version()}",
            f"context: {safe_context}",
            f"exception_type: {type(exc).__name__}",
            f"message: {safe_message}",
            "",
            "traceback:",
            safe_tb.rstrip("\n"),
            "",
        ]
        return _truncate_utf8("\n".join(lines), self._max_bytes)

    def record_exception(
        self,
        exc: BaseException,
        *,
        context: str = "unhandled",
    ) -> Path | None:
        """Write a sanitized crash log if ``crash_logging_enabled`` is True.

        Performs zero filesystem writes when crash logging is disabled.

        Args:
            exc: Captured exception instance.
            context: Short tag identifying where the exception occurred.

        Returns:
            Written log file ``Path``, or ``None`` when logging is disabled.
        """
        if not self.is_enabled():
            return None
        payload = self._format_payload(exc, context)
        with self._lock:
            self._sequence = (self._sequence + 1) % 10000
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            filename = f"crash-{stamp}-{self._sequence:04d}.log"
            log_path = self.logs_dir / filename
            atomic_write_text(log_path, payload)
            self._rotate_unlocked()
            return log_path

    def _iter_log_paths(self) -> list[Path]:
        """Return regular ``crash-*.log`` files ordered oldest-first."""
        if not self.logs_dir.is_dir():
            return []
        return sorted(
            path
            for path in self.logs_dir.glob(_LOG_GLOB)
            if path.is_file() and not path.is_symlink()
        )

    def _rotate_unlocked(self) -> None:
        """Delete oldest logs until at most ``max_files`` remain."""
        files = self._iter_log_paths()
        excess = len(files) - self._max_files
        if excess <= 0:
            return
        for stale in files[:excess]:
            stale.unlink(missing_ok=True)

    def list_logs(self) -> tuple[CrashLogEntry, ...]:
        """Return retained crash log metadata ordered newest-first.

        Returns:
            Tuple of :class:`CrashLogEntry` records.
        """
        with self._lock:
            paths = list(reversed(self._iter_log_paths()))
        entries: list[CrashLogEntry] = []
        for path in paths:
            entry = _entry_from_path(path)
            if entry is not None:
                entries.append(entry)
        return tuple(entries)

    def clear_logs(self) -> int:
        """Delete every ``crash-*.log`` file from ``logs_dir``.

        Returns:
            Count of removed crash log files.
        """
        removed = 0
        with self._lock:
            for path in self._iter_log_paths():
                path.unlink(missing_ok=True)
                removed += 1
        return removed

    def install_hooks(self) -> None:
        """Reversibly mount ``sys.excepthook`` and ``threading.excepthook``."""
        with self._lock:
            if self._hooks_installed:
                return
            self._prev_sys_hook = sys.excepthook
            self._prev_thread_hook = threading.excepthook
            sys.excepthook = self._on_sys_exception
            threading.excepthook = self._on_thread_exception
            self._hooks_installed = True

    def uninstall_hooks(self) -> None:
        """Restore the previous ``sys`` and ``threading`` exception hooks."""
        with self._lock:
            if not self._hooks_installed:
                return
            if self._prev_sys_hook is not None:
                sys.excepthook = self._prev_sys_hook
            if self._prev_thread_hook is not None:
                threading.excepthook = self._prev_thread_hook
            self._prev_sys_hook = None
            self._prev_thread_hook = None
            self._hooks_installed = False

    def _on_sys_exception(
        self,
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_tb: TracebackType | None,
    ) -> None:
        """Record uncaught main-thread exceptions and forward to prior hook."""
        if issubclass(exc_type, Exception):
            with contextlib.suppress(Exception):
                if exc_value.__traceback__ is None and exc_tb is not None:
                    exc_value = exc_value.with_traceback(exc_tb)
                self.record_exception(exc_value, context="sys.excepthook")
        prev = self._prev_sys_hook or sys.__excepthook__
        prev(exc_type, exc_value, exc_tb)

    def _on_thread_exception(self, args: threading.ExceptHookArgs) -> None:
        """Record uncaught worker-thread exceptions and forward hook."""
        exc_val = args.exc_value
        if exc_val is not None and isinstance(exc_val, Exception):
            thread_name = (
                args.thread.name if args.thread is not None else "worker"
            )
            with contextlib.suppress(Exception):
                self.record_exception(
                    exc_val, context=f"threading.excepthook:{thread_name}"
                )
        prev = self._prev_thread_hook
        if prev is not None:
            prev(args)
