"""Unit tests for opt-in sanitized crash logging, rotation and hooks."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest

from theme_craft.core.constants import (
    MAX_CRASH_LOG_FILES,
    SETTINGS_SCHEMA_VERSION,
)
from theme_craft.core.crash_log import CrashLogManager, sanitize_crash_text
from theme_craft.core.fs import tree_sha256
from theme_craft.core.paths import AppPaths
from theme_craft.core.service import ThemeCraftService
from theme_craft.core.settings_store import SettingsStore
from theme_craft.errors import ValidationError
from theme_craft.ui.async_runner import BackgroundTaskRunner


def test_crash_logging_defaults_disabled_and_performs_zero_writes(
    tmp_path: Path,
    app_paths: AppPaths,
    service: ThemeCraftService,
) -> None:
    # CL-01: Default crash_logging_enabled is False and creates zero files.
    assert service.get_settings().crash_logging_enabled is False
    before_hash = tree_sha256(tmp_path)

    result = service.record_crash(
        RuntimeError("http://alice:SecretPass@127.0.0.1:7890 /home/alice/x"),
        context="unit-test",
    )
    assert result is None
    assert not app_paths.logs_dir.exists()
    assert service.list_crash_logs() == ()
    assert tree_sha256(tmp_path) == before_hash


def test_legacy_settings_json_without_crash_field_loads_as_disabled(
    app_paths: AppPaths,
) -> None:
    # CL-02: v0.2.0 settings.json lacking crash_logging_enabled defaults False.
    app_paths.settings_file.parent.mkdir(parents=True, exist_ok=True)
    legacy_payload = {
        "schema_version": SETTINGS_SCHEMA_VERSION,
        "store_source": "builtin",
        "catalog_url": "",
        "proxy_url": "",
    }
    app_paths.settings_file.write_text(
        json.dumps(legacy_payload),
        encoding="utf-8",
    )

    store = SettingsStore(app_paths)
    loaded = store.load()
    assert loaded.crash_logging_enabled is False

    # Non-boolean crash_logging_enabled is strictly rejected.
    bad_payload = {**legacy_payload, "crash_logging_enabled": "yes"}
    app_paths.settings_file.write_text(
        json.dumps(bad_payload),
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="布尔值"):
        store.load()


def test_enabled_crash_log_redacts_proxy_passwords_and_home_paths(
    app_paths: AppPaths,
    service: ThemeCraftService,
) -> None:
    # CL-03: Enabled logger scrubs proxy passwords, $HOME and /home/<user>.
    service.update_settings(
        proxy_url="http://proxyuser:TopSecretProxy99@127.0.0.1:7890",
        crash_logging_enabled=True,
    )
    home_file = Path.home() / "Downloads" / "demo.utheme.zip"
    try:
        raise RuntimeError(
            f"下载失败 proxy=http://proxyuser:TopSecretProxy99@127.0.0.1:7890 "
            f"token=TopSecretProxy99 local={home_file} "
            "other=/home/realuser/.config/gtk-4.0/gtk.css"
        )
    except RuntimeError as exc:
        written = service.record_crash(exc, context="store:/home/realuser")

    assert written is not None
    assert written.is_file()
    assert written.parent == app_paths.state_dir / "logs"

    content = written.read_text(encoding="utf-8")
    assert "TopSecretProxy99" not in content
    assert "proxyuser" not in content
    assert "realuser" not in content
    assert str(Path.home()) not in content
    assert "http://***@127.0.0.1:7890" in content
    assert "~/Downloads/demo.utheme.zip" in content
    assert "~/.config/gtk-4.0/gtk.css" in content
    assert "context: store:~" in content

    # Direct helper check on /Users/<user> as well.
    scrubbed = sanitize_crash_text(
        "path=/Users/macbob/themes/a.zip url=https://u:Pw123@example.com/i.json"
    )
    assert "macbob" not in scrubbed and "Pw123" not in scrubbed
    assert "~/themes/a.zip" in scrubbed


def test_crash_log_size_bound_rotation_to_five_and_clear(
    app_paths: AppPaths,
) -> None:
    # CL-04: Single log size cap, automatic 5-file rotation, and clear_logs().
    settings = SettingsStore(app_paths)
    settings.update(crash_logging_enabled=True)
    manager = CrashLogManager(
        app_paths,
        settings,
        max_files=MAX_CRASH_LOG_FILES,
        max_bytes=1024,
    )

    created_names: list[str] = []
    for idx in range(8):
        huge_msg = f"err-{idx}-" + ("X" * 4000)
        log_path = manager.record_exception(
            ValueError(huge_msg),
            context=f"step-{idx}",
        )
        assert log_path is not None
        assert len(log_path.read_bytes()) <= 1024
        created_names.append(log_path.name)

    retained = manager.list_logs()
    assert len(retained) == MAX_CRASH_LOG_FILES
    # Newest 5 logs are retained in newest-first order; oldest 3 rotated out.
    assert [entry.name for entry in retained] == list(
        reversed(created_names[-MAX_CRASH_LOG_FILES:])
    )
    for stale_name in created_names[:3]:
        assert not (app_paths.logs_dir / stale_name).exists()

    removed = manager.clear_logs()
    assert removed == MAX_CRASH_LOG_FILES
    assert manager.list_logs() == ()
    assert list(app_paths.logs_dir.glob("crash-*.log")) == []


def test_reversible_excepthooks_record_and_restore_cleanly(
    service: ThemeCraftService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # CL-05: Reversible sys.excepthook and threading.excepthook mounting.
    called_sys: list[str] = []
    called_thread: list[str] = []

    def _fake_sys_hook(
        exc_type: type[BaseException],
        exc_val: BaseException,
        _tb: object,
    ) -> None:
        called_sys.append(f"{exc_type.__name__}:{exc_val}")

    def _fake_thread_hook(args: threading.ExceptHookArgs) -> None:
        called_thread.append(str(args.exc_value))

    monkeypatch.setattr(sys, "excepthook", _fake_sys_hook)
    monkeypatch.setattr(threading, "excepthook", _fake_thread_hook)

    service.update_settings(crash_logging_enabled=True)
    service.install_crash_hooks()
    try:
        assert sys.excepthook is not _fake_sys_hook
        assert threading.excepthook is not _fake_thread_hook

        err = RuntimeError("uncaught from /home/tester/app.py")
        sys.excepthook(RuntimeError, err, err.__traceback__)
        assert len(called_sys) == 1
        assert len(service.list_crash_logs()) == 1

        worker_done = threading.Event()

        def _crashing_thread() -> None:
            try:
                raise ValueError("thread secret http://u:ThrPw@127.0.0.1:8080")
            finally:
                worker_done.set()

        th = threading.Thread(target=_crashing_thread, name="tc-worker")
        th.start()
        th.join(timeout=5.0)
        assert worker_done.is_set()
        assert len(called_thread) == 1
        assert len(service.list_crash_logs()) == 2
    finally:
        service.uninstall_crash_hooks()

    assert sys.excepthook is _fake_sys_hook
    assert threading.excepthook is _fake_thread_hook
    for entry in service.list_crash_logs():
        text = entry.path.read_text(encoding="utf-8")
        assert "tester" not in text and "ThrPw" not in text


def test_gui_background_task_runner_records_sanitized_worker_crash(
    service: ThemeCraftService,
) -> None:
    # CL-06: BackgroundTaskRunner error_logger linkage (headless, zero gi).
    service.update_settings(crash_logging_enabled=True)
    done_evt = threading.Event()

    def _immediate_main(cb: object) -> None:
        assert callable(cb)
        cb()
        done_evt.set()

    runner = BackgroundTaskRunner(
        _immediate_main,
        error_logger=lambda exc, lbl: service.record_crash(
            exc, context=f"ui_task:{lbl}"
        ),
    )
    caught_ui: list[BaseException] = []

    def _fail_work() -> int:
        raise RuntimeError("background failure in /home/guiuser/pack.zip")

    assert runner.submit(
        "导入预检",
        _fail_work,
        on_success=lambda _res: None,
        on_error=caught_ui.append,
    )
    assert done_evt.wait(timeout=5.0)
    assert len(caught_ui) == 1

    logs = service.list_crash_logs()
    assert len(logs) == 1
    latest_text = logs[0].path.read_text(encoding="utf-8")
    assert "guiuser" not in latest_text
    assert "ui_task:导入预检" in latest_text
