"""Unit tests for the theme-craft command-line interface and exit codes."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from conftest import make_sample_profile, populate_gtk4_sources
from fakes import FakeSystemAdapter
from theme_craft import __version__
from theme_craft.cli.main import main
from theme_craft.cli.output import (
    EXIT_OK,
    EXIT_SWITCH_ROLLED_BACK,
    EXIT_USAGE_ERROR,
    EXIT_VALIDATION_ERROR,
)
from theme_craft.core.constants import NATIVE_PROFILE_ID
from theme_craft.core.fs import tree_sha256
from theme_craft.core.paths import AppPaths
from theme_craft.core.profile_store import ProfileStore
from theme_craft.core.service import ThemeCraftService


class _NonInteractiveStdin(io.StringIO):
    """Simulated non-TTY standard input stream."""

    def isatty(self) -> bool:
        """Always report non-interactive mode."""
        return False


def test_list_json_format_outputs_valid_envelope(
    service: ThemeCraftService, capsys: pytest.CaptureFixture[str]
) -> None:
    # C-01: --format json list emits valid JSON envelope {"ok": true, ...}.
    service.backup_native()
    code = main(["--format", "json", "list"], service_factory=lambda: service)
    assert code == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["command"] == "list"
    profiles = payload["data"]["profiles"]
    assert len(profiles) == 1
    assert profiles[0]["id"] == NATIVE_PROFILE_ID
    assert profiles[0]["locked"] is True


def test_list_text_format_displays_names_and_badges(
    app_paths: AppPaths,
    service: ThemeCraftService,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # C-02: Human-readable text list shows profile names plus 当前/锁定 badges.
    service.backup_native()
    ProfileStore(app_paths).create(
        make_sample_profile("mac-light", name="Mac 浅色")
    )
    service.apply_profile("mac-light")
    capsys.readouterr()

    code = main(["list"], service_factory=lambda: service)
    assert code == EXIT_OK
    out = capsys.readouterr().out
    assert "ubuntu-native" in out and "锁定" in out
    assert "mac-light" in out and "Mac 浅色" in out and "当前" in out


def test_apply_dry_run_exits_zero_with_no_side_effects(
    tmp_path: Path,
    app_paths: AppPaths,
    fake_adapter: FakeSystemAdapter,
    service: ThemeCraftService,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # C-03 (⑤): apply <id> --dry-run returns exit 0 with zero side effects.
    service.backup_native()
    ProfileStore(app_paths).create(make_sample_profile("mac-light"))
    fake_adapter.clear_logs()
    before_hash = tree_sha256(tmp_path)

    code = main(
        ["apply", "mac-light", "--dry-run", "--format", "json"],
        service_factory=lambda: service,
    )
    assert code == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["data"]["dry_run"] is True
    assert payload["data"]["executed_actions"] == 0
    assert fake_adapter.write_calls == []
    assert tree_sha256(tmp_path) == before_hash


def test_delete_ubuntu_native_returns_exit_code_3(
    service: ThemeCraftService, capsys: pytest.CaptureFixture[str]
) -> None:
    # C-04 (②): delete ubuntu-native --yes fails with exit code 3.
    service.backup_native()
    code = main(
        ["delete", NATIVE_PROFILE_ID, "--yes", "--format", "json"],
        service_factory=lambda: service,
    )
    assert code == EXIT_VALIDATION_ERROR
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error"]["type"] == "ProfileLockedError"


def test_apply_traversal_id_returns_exit_code_3(
    service: ThemeCraftService, capsys: pytest.CaptureFixture[str]
) -> None:
    # C-05 (④): apply ../etc fails validation with exit code 3.
    code = main(
        ["apply", "../etc", "--format", "json"],
        service_factory=lambda: service,
    )
    assert code == EXIT_VALIDATION_ERROR
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error"]["type"] == "InvalidProfileIdError"


def test_switch_failure_returns_exit_code_4_with_rolled_back_json(
    app_paths: AppPaths,
    fake_adapter: FakeSystemAdapter,
    service: ThemeCraftService,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # C-06 (③): Failed switch exits with 4 and rolled_back: true in JSON.
    service.backup_native()
    ProfileStore(app_paths).create(make_sample_profile("mac-light"))
    fake_adapter.inject_failure(
        "write_setting", "*", RuntimeError("gsettings crashed")
    )

    code = main(
        ["--format", "json", "apply", "mac-light"],
        service_factory=lambda: service,
    )
    assert code == EXIT_SWITCH_ROLLED_BACK
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error"]["type"] == "SwitchFailedError"
    assert payload["error"]["rolled_back"] is True
    assert payload["error"]["step"] == "write-setting"


def test_unknown_command_or_invalid_only_returns_exit_code_2(
    service: ThemeCraftService, capsys: pytest.CaptureFixture[str]
) -> None:
    # C-07: Unknown subcommand or invalid --only component exits with 2.
    assert (
        main(["unknown-subcmd"], service_factory=lambda: service)
        == EXIT_USAGE_ERROR
    )
    assert (
        main(
            ["apply", "mac-light", "--only", "theme,bogus"],
            service_factory=lambda: service,
        )
        == EXIT_USAGE_ERROR
    )
    capsys.readouterr()


def test_version_flag_outputs_package_version(
    service: ThemeCraftService, capsys: pytest.CaptureFixture[str]
) -> None:
    # C-08: --version prints the package version and exits with 0.
    code = main(["--version"], service_factory=lambda: service)
    assert code == EXIT_OK
    assert __version__ in capsys.readouterr().out


def test_delete_non_interactive_without_yes_refused(
    app_paths: AppPaths,
    service: ThemeCraftService,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # C-09: Non-TTY delete without --yes exits with 3 and preserves profile.
    store = ProfileStore(app_paths)
    store.create(make_sample_profile("mac-light"))
    monkeypatch.setattr("sys.stdin", _NonInteractiveStdin(""))

    code = main(["delete", "mac-light"], service_factory=lambda: service)
    assert code == EXIT_VALIDATION_ERROR
    assert "必须显式指定 --yes" in capsys.readouterr().err
    assert store.exists("mac-light") is True


def test_cli_export_and_import_dry_run_and_full_roundtrip(
    tmp_path: Path,
    app_paths: AppPaths,
    service: ThemeCraftService,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # C-10: CLI export -> import --dry-run (zero writes) -> import --id.
    from theme_craft.models import Gtk4Mode

    store = ProfileStore(app_paths)
    store.create(make_sample_profile("mac-light", gtk4_mode=Gtk4Mode.COPY))
    populate_gtk4_sources(store.profile_dir("mac-light"))
    archive = tmp_path / "mac-light.utheme.zip"

    code_exp = main(
        ["export", "mac-light", str(archive), "--format", "json"],
        service_factory=lambda: service,
    )
    assert code_exp == EXIT_OK
    exp_payload = json.loads(capsys.readouterr().out)
    assert exp_payload["ok"] is True
    assert exp_payload["command"] == "export"
    assert archive.is_file()

    # Delete original, then verify import --dry-run performs zero writes.
    store.delete("mac-light")
    before_hash = tree_sha256(app_paths.data_dir)
    code_dry = main(
        ["import", str(archive), "--dry-run", "--format", "json"],
        service_factory=lambda: service,
    )
    assert code_dry == EXIT_OK
    dry_payload = json.loads(capsys.readouterr().out)
    assert dry_payload["ok"] is True
    assert dry_payload["data"]["dry_run"] is True
    assert dry_payload["data"]["is_safe"] is True
    assert tree_sha256(app_paths.data_dir) == before_hash
    assert store.exists("mac-light") is False

    # Real import with --id rename.
    code_imp = main(
        ["import", str(archive), "--id", "mac-renamed", "--format", "json"],
        service_factory=lambda: service,
    )
    assert code_imp == EXIT_OK
    imp_payload = json.loads(capsys.readouterr().out)
    assert imp_payload["ok"] is True
    assert imp_payload["data"]["id"] == "mac-renamed"
    assert imp_payload["data"]["renamed"] is True
    assert store.exists("mac-renamed") is True


def test_cli_import_blocks_unsafe_archive_and_locked_native(
    tmp_path: Path,
    app_paths: AppPaths,
    service: ThemeCraftService,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # C-11: CLI import rejects Zip Slip packages and ubuntu-native overwrites.
    service.backup_native()
    evil_zip = tmp_path / "evil.utheme.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../pwn.txt", "boom")

    before_hash = tree_sha256(app_paths.data_dir)
    code_dry = main(
        ["import", str(evil_zip), "--dry-run", "--format", "json"],
        service_factory=lambda: service,
    )
    assert code_dry == EXIT_VALIDATION_ERROR
    dry_payload = json.loads(capsys.readouterr().out)
    assert dry_payload["ok"] is False
    assert dry_payload["data"]["is_safe"] is False
    assert tree_sha256(app_paths.data_dir) == before_hash

    code_real = main(
        ["import", str(evil_zip), "--format", "json"],
        service_factory=lambda: service,
    )
    assert code_real == EXIT_VALIDATION_ERROR
    err_payload = json.loads(capsys.readouterr().out)
    assert err_payload["ok"] is False
    assert err_payload["error"]["type"] == "UnsafePackageError"
    assert tree_sha256(app_paths.data_dir) == before_hash

    # Attempting to overwrite ubuntu-native via CLI import returns exit 3.
    native_zip = tmp_path / "native.utheme.zip"
    service.export_profile(NATIVE_PROFILE_ID, native_zip)
    code_locked = main(
        [
            "import",
            str(native_zip),
            "--overwrite",
            "--format",
            "json",
        ],
        service_factory=lambda: service,
    )
    assert code_locked == EXIT_VALIDATION_ERROR
    locked_payload = json.loads(capsys.readouterr().out)
    assert locked_payload["error"]["type"] == "ProfileLockedError"


def test_cli_store_list_filter_dry_run_and_install_roundtrip(
    app_paths: AppPaths,
    service: ThemeCraftService,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # C-12: CLI store list (--query/--tag) + store install (--dry-run & real).
    code_list = main(
        ["store", "list", "--format", "json"],
        service_factory=lambda: service,
    )
    assert code_list == EXIT_OK
    list_payload = json.loads(capsys.readouterr().out)
    assert list_payload["ok"] is True
    assert [t["id"] for t in list_payload["data"]["themes"]] == [
        "macos-glass",
        "win11-fluent",
        "geek-dark",
    ]
    assert all(t["installed"] is False for t in list_payload["data"]["themes"])

    code_tag = main(
        ["--format", "json", "store", "list", "--tag", "dark"],
        service_factory=lambda: service,
    )
    assert code_tag == EXIT_OK
    tag_payload = json.loads(capsys.readouterr().out)
    assert [t["id"] for t in tag_payload["data"]["themes"]] == ["geek-dark"]

    code_text = main(
        ["store", "list", "--query", "玻璃"],
        service_factory=lambda: service,
    )
    assert code_text == EXIT_OK
    text_out = capsys.readouterr().out
    assert "macos-glass" in text_out and "macOS 玻璃风" in text_out
    assert "geek-dark" not in text_out

    # store install --dry-run makes zero filesystem writes in data_dir.
    service.backup_native()
    before_hash = tree_sha256(app_paths.data_dir)
    code_dry = main(
        ["store", "install", "macos-glass", "--dry-run", "--format", "json"],
        service_factory=lambda: service,
    )
    assert code_dry == EXIT_OK
    dry_payload = json.loads(capsys.readouterr().out)
    assert dry_payload["ok"] is True
    assert dry_payload["data"]["dry_run"] is True
    assert dry_payload["data"]["sha256_verified"] is True
    assert dry_payload["data"]["is_safe"] is True
    assert tree_sha256(app_paths.data_dir) == before_hash

    # Real store install + renamed store install.
    code_inst = main(
        ["store", "install", "macos-glass", "--format", "json"],
        service_factory=lambda: service,
    )
    assert code_inst == EXIT_OK
    inst_payload = json.loads(capsys.readouterr().out)
    assert inst_payload["ok"] is True
    assert inst_payload["data"]["id"] == "macos-glass"

    code_renamed = main(
        ["store", "install", "win11-fluent", "--id", "my-win11"],
        service_factory=lambda: service,
    )
    assert code_renamed == EXIT_OK
    assert "my-win11" in capsys.readouterr().out

    # Subsequent store list marks macos-glass as installed.
    main(["store", "list"], service_factory=lambda: service)
    after_list_text = capsys.readouterr().out
    assert "[已安装]" in after_list_text


def test_cli_store_config_proxy_redaction_clear_and_https_guard(
    app_paths: AppPaths,
    service: ThemeCraftService,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # C-13: CLI store config validates schemes, redacts credentials & clears.
    code_cfg = main(
        [
            "store",
            "config",
            "--proxy",
            "http://bob:MyProxySecret77@127.0.0.1:7890",
            "--format",
            "json",
        ],
        service_factory=lambda: service,
    )
    assert code_cfg == EXIT_OK
    raw_out = capsys.readouterr().out
    assert "MyProxySecret77" not in raw_out
    assert "bob" not in raw_out
    cfg_payload = json.loads(raw_out)
    assert cfg_payload["data"]["proxy_url"] == "http://***@127.0.0.1:7890"
    assert cfg_payload["data"]["proxy_configured"] is True
    assert app_paths.settings_file.is_file()

    code_clear = main(
        ["store", "config", "--clear-proxy", "--format", "json"],
        service_factory=lambda: service,
    )
    assert code_clear == EXIT_OK
    clear_payload = json.loads(capsys.readouterr().out)
    assert clear_payload["data"]["proxy_url"] == ""
    assert clear_payload["data"]["proxy_configured"] is False

    # Plain HTTP remote catalog URL and non-HTTP(S) proxy are rejected (3).
    code_http = main(
        [
            "store",
            "config",
            "--source",
            "remote",
            "--catalog-url",
            "http://example.com/index.json",
            "--format",
            "json",
        ],
        service_factory=lambda: service,
    )
    assert code_http == EXIT_VALIDATION_ERROR
    http_err = json.loads(capsys.readouterr().out)
    assert http_err["ok"] is False
    assert http_err["error"]["type"] == "ValidationError"

    code_socks = main(
        [
            "store",
            "config",
            "--proxy",
            "socks5://user:Secret99@127.0.0.1:1080",
            "--format",
            "json",
        ],
        service_factory=lambda: service,
    )
    assert code_socks == EXIT_VALIDATION_ERROR
    socks_out = capsys.readouterr().out
    assert "Secret99" not in socks_out


def test_cli_desktop_and_crash_log_commands_json_and_text(
    app_paths: AppPaths,
    service: ThemeCraftService,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # C-14: desktop status/install/uninstall + crash-log lifecycle via CLI.
    assert (
        main(
            ["desktop", "status", "--format", "json"],
            service_factory=lambda: service,
        )
        == EXIT_OK
    )
    st0 = json.loads(capsys.readouterr().out)
    assert st0["data"]["installed"] is False

    assert (
        main(
            [
                "desktop",
                "install",
                "--dry-run",
                "--exec-path",
                "/opt/tc/bin/theme-craft",
                "--format",
                "json",
            ],
            service_factory=lambda: service,
        )
        == EXIT_OK
    )
    dry_inst = json.loads(capsys.readouterr().out)
    assert dry_inst["data"]["dry_run"] is True
    assert dry_inst["data"]["installed"] is False

    assert (
        main(
            [
                "desktop",
                "install",
                "--no-update-db",
                "--exec-path",
                "/opt/tc/bin/theme-craft",
            ],
            service_factory=lambda: service,
        )
        == EXIT_OK
    )
    assert "已完成用户态桌面快捷方式" in capsys.readouterr().out

    assert (
        main(
            ["desktop", "uninstall", "--no-update-db", "--format", "json"],
            service_factory=lambda: service,
        )
        == EXIT_OK
    )
    uninst = json.loads(capsys.readouterr().out)
    assert uninst["data"]["installed"] is False
    assert len(uninst["data"]["removed_files"]) == 3

    # crash-log status -> enable -> record -> status -> clear -> disable.
    assert (
        main(
            ["crash-log", "enable", "--format", "json"],
            service_factory=lambda: service,
        )
        == EXIT_OK
    )
    en_out = json.loads(capsys.readouterr().out)
    assert en_out["data"]["enabled"] is True

    service.record_crash(RuntimeError("cli crash /home/bob/a.py"))
    assert (
        main(
            ["crash-log", "status", "--format", "json"],
            service_factory=lambda: service,
        )
        == EXIT_OK
    )
    st_log = json.loads(capsys.readouterr().out)
    assert st_log["data"]["log_count"] == 1
    assert str(app_paths.logs_dir) == st_log["data"]["logs_dir"]

    assert (
        main(["crash-log", "clear"], service_factory=lambda: service)
        == EXIT_OK
    )
    assert "共清理 1 份" in capsys.readouterr().out

    assert (
        main(
            ["crash-log", "disable", "--format", "json"],
            service_factory=lambda: service,
        )
        == EXIT_OK
    )
    dis_out = json.loads(capsys.readouterr().out)
    assert dis_out["data"]["enabled"] is False


def test_cli_gui_safe_mode_and_archive_argument_without_gi(
    tmp_path: Path,
    app_paths: AppPaths,
    service: ThemeCraftService,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # C-15: gui --safe-mode & gui <archive.utheme.zip> parse & validate cleanly
    # in headless environments without importing gi.
    from types import SimpleNamespace

    ProfileStore(app_paths).create(make_sample_profile("mac-light"))
    archive = tmp_path / "mac-light.utheme.zip"
    service.export_profile("mac-light", archive)

    # Validation failures occur before gi import and return exit code 3.
    bad_ext = tmp_path / "notes.txt"
    bad_ext.write_text("hi", encoding="utf-8")
    assert (
        main(
            ["--format", "json", "gui", str(bad_ext)],
            service_factory=lambda: service,
        )
        == EXIT_VALIDATION_ERROR
    )
    err_ext = json.loads(capsys.readouterr().out)
    assert err_ext["error"]["type"] == "ValidationError"

    assert (
        main(
            ["--format", "json", "gui", "--safe-mode", str(archive)],
            service_factory=lambda: service,
        )
        == EXIT_VALIDATION_ERROR
    )
    capsys.readouterr()

    # Stub theme_craft.ui.app without gi to verify parsed options forwarded.
    invocations: list[dict[str, object]] = []

    def _fake_run_gui(**kwargs: object) -> int:
        invocations.append(dict(kwargs))
        return EXIT_OK

    fake_app_mod = SimpleNamespace(run_gui=_fake_run_gui)
    monkeypatch.setitem(
        __import__("sys").modules, "theme_craft.ui.app", fake_app_mod
    )

    assert (
        main(["gui", "--safe-mode"], service_factory=lambda: service)
        == EXIT_OK
    )
    assert invocations[-1]["safe_mode"] is True
    assert invocations[-1]["archive_path"] is None

    assert (
        main(["gui", str(archive)], service_factory=lambda: service) == EXIT_OK
    )
    assert invocations[-1]["safe_mode"] is False
    assert invocations[-1]["archive_path"] == archive.resolve()


def test_cli_tweak_lifecycle_set_preset_commit_save_as_discard(
    capsys: pytest.CaptureFixture[str],
    fake_adapter: FakeSystemAdapter,
    service: ThemeCraftService,
) -> None:
    service.backup_native()
    service.apply_profile("ubuntu-native")

    assert (
        main(
            ["--format", "json", "tweak", "status"],
            service_factory=lambda: service,
        )
        == EXIT_OK
    )
    assert json.loads(capsys.readouterr().out)["ok"] is True

    assert (
        main(
            [
                "--format",
                "json",
                "tweak",
                "set",
                "dock.background-opacity=0.35",
                "dock.click-action=minimize-or-previews",
            ],
            service_factory=lambda: service,
        )
        == EXIT_OK
    )
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert fake_adapter.settings["dock.background-opacity"] == 0.35

    rc_commit = main(
        ["--format", "json", "tweak", "commit"],
        service_factory=lambda: service,
    )
    assert rc_commit != EXIT_OK
    err_commit = json.loads(capsys.readouterr().out)
    assert err_commit["error"]["type"] == "ProfileLockedError"

    assert (
        main(
            [
                "--format",
                "json",
                "tweak",
                "save-as",
                "my-glass",
                "--name",
                "My Glass",
            ],
            service_factory=lambda: service,
        )
        == EXIT_OK
    )
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert any(p.profile_id == "my-glass" for p in service.list_profiles())

    assert (
        main(
            ["--format", "json", "tweak", "preset", "acrylic", "--dry-run"],
            service_factory=lambda: service,
        )
        == EXIT_OK
    )
    assert json.loads(capsys.readouterr().out)["ok"] is True

    assert (
        main(
            [
                "--format",
                "json",
                "tweak",
                "set",
                "dock.background-opacity=0.2",
            ],
            service_factory=lambda: service,
        )
        == EXIT_OK
    )
    capsys.readouterr()

    assert (
        main(
            ["--format", "json", "tweak", "discard"],
            service_factory=lambda: service,
        )
        == EXIT_OK
    )
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert fake_adapter.settings["dock.background-opacity"] == 0.35


def test_cli_extensions_status_plan_confirm_toggle_clean_reconcile(
    capsys: pytest.CaptureFixture[str],
    fake_adapter: FakeSystemAdapter,
    service: ThemeCraftService,
) -> None:
    dock_uuid = "ubuntu-dock@ubuntu.com"
    blur_uuid = "blur-my-shell@aunetx"
    service.backup_native()
    fake_adapter.installed_extensions.add(dock_uuid)
    fake_adapter.enabled_extensions.add(dock_uuid)
    fake_adapter.installed_extensions.discard(blur_uuid)
    fake_adapter.enabled_extensions.discard(blur_uuid)

    for argv in (
        ["--format", "json", "extensions", "status"],
        ["--format", "json", "extensions", "plan", "ubuntu-native"],
        [
            "--format",
            "json",
            "extensions",
            "install",
            blur_uuid,
            "--dry-run",
        ],
        ["--format", "json", "extensions", "reconcile"],
    ):
        assert main(argv, service_factory=lambda: service) == EXIT_OK
        assert json.loads(capsys.readouterr().out)["ok"] is True

    rc_no_yes = main(
        ["--format", "json", "extensions", "install", blur_uuid],
        service_factory=lambda: service,
    )
    assert rc_no_yes != EXIT_OK
    assert (
        json.loads(capsys.readouterr().out)["error"]["type"]
        == "ValidationError"
    )

    assert (
        main(
            ["--format", "json", "extensions", "disable", dock_uuid],
            service_factory=lambda: service,
        )
        == EXIT_OK
    )
    capsys.readouterr()
    assert dock_uuid not in fake_adapter.enabled_extensions

    assert (
        main(
            ["--format", "json", "extensions", "enable", dock_uuid],
            service_factory=lambda: service,
        )
        == EXIT_OK
    )
    capsys.readouterr()
    assert dock_uuid in fake_adapter.enabled_extensions

    rc_clean_no_yes = main(
        ["--format", "json", "extensions", "clean", dock_uuid],
        service_factory=lambda: service,
    )
    assert rc_clean_no_yes != EXIT_OK
    capsys.readouterr()

    assert (
        main(
            ["--format", "json", "extensions", "clean", dock_uuid, "--yes"],
            service_factory=lambda: service,
        )
        == EXIT_OK
    )
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert dock_uuid in fake_adapter.installed_extensions
    assert dock_uuid not in fake_adapter.enabled_extensions
