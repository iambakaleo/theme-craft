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
