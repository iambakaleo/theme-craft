"""Tests for GUI internationalization, settings persistence, and packaging."""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import string
import sys
from pathlib import Path

import pytest

from theme_craft.core.paths import AppPaths
from theme_craft.core.service import ThemeCraftService
from theme_craft.errors import (
    BaselineMissingError,
    Gtk4ConflictError,
    SwitchFailedError,
)
from theme_craft.models import (
    DockTransparencyMode,
    ExtensionDeploymentPlan,
    ThemeComponent,
)
from theme_craft.ui.i18n import (
    LANG_AUTO,
    LANG_EN_US,
    LANG_ZH_CN,
    get_effective_language,
    get_ui_language_setting,
    load_en_us_catalog,
    resolve_ui_language,
    set_ui_language,
    tr,
)
from theme_craft.ui.presenters import (
    build_extension_install_confirm_view,
    build_my_profiles_view,
    build_store_view,
    format_error_feedback,
    list_component_choices,
    summarize_dock_feel,
    summarize_selected_components,
    summarize_visual_controls,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_SRC_ROOT = REPO_ROOT / "src" / "theme_craft" / "ui"
EN_US_CATALOG_PATH = (
    REPO_ROOT / "src" / "theme_craft" / "data" / "i18n" / "en_US.json"
)
CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _extract_tr_literals() -> set[str]:
    """Collect every literal string key passed as arg 0 to ``tr(...)``."""
    keys: set[str] = set()
    for path in sorted(UI_SRC_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "tr"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                keys.add(node.args[0].value)
    return keys


def _format_fields(template: str) -> set[str]:
    """Extract all named/positional replacement field names from a template."""
    formatter = string.Formatter()
    return {
        field_name
        for _lit, field_name, _spec, _conv in formatter.parse(template)
        if field_name is not None
    }


def _imported_modules(path: Path) -> set[str]:
    """Return dotted module names imported by ``path``."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def test_i18n_and_presenters_have_zero_gi_imports() -> None:
    """Headless UI modules must never import ``gi`` or ``gi.repository``."""
    for filename in ("i18n.py", "presenters.py"):
        mods = _imported_modules(UI_SRC_ROOT / filename)
        assert "gi" not in mods
        assert "gi.repository" not in mods


def test_ast_all_tr_keys_exist_in_en_us_catalog_with_matching_fields() -> None:
    """Every ``tr('...')`` literal in ``ui/`` must exist with exact fields."""
    code_keys = _extract_tr_literals()
    assert code_keys, "No tr(...) calls discovered under src/theme_craft/ui"

    catalog = json.loads(EN_US_CATALOG_PATH.read_text(encoding="utf-8"))
    assert isinstance(catalog, dict)
    assert load_en_us_catalog() == catalog

    missing = sorted(code_keys - set(catalog))
    assert missing == [], f"Missing keys in en_US.json: {missing[:10]}"

    mismatched: list[str] = []
    for key in sorted(code_keys):
        translated = catalog[key]
        assert isinstance(translated, str) and translated.strip(), key
        if _format_fields(key) != _format_fields(translated):
            mismatched.append(
                f"{key!r}: zh={_format_fields(key)} "
                f"en={_format_fields(translated)}"
            )
    assert mismatched == [], f"Placeholder mismatches: {mismatched[:10]}"


@pytest.mark.parametrize(
    ("setting", "env", "expected"),
    [
        ("zh_CN", {"LANG": "en_US.UTF-8"}, LANG_ZH_CN),
        ("en_US", {"LANG": "zh_CN.UTF-8"}, LANG_EN_US),
        ("auto", {}, LANG_ZH_CN),
        ("auto", {"LANG": "C"}, LANG_ZH_CN),
        ("auto", {"LANG": "POSIX"}, LANG_ZH_CN),
        ("auto", {"LANG": "C.UTF-8"}, LANG_ZH_CN),
        ("auto", {"LANG": "zh_CN.UTF-8"}, LANG_ZH_CN),
        ("auto", {"LANG": "zh_TW.UTF-8"}, LANG_ZH_CN),
        ("auto", {"LANG": "en_US.UTF-8"}, LANG_EN_US),
        ("auto", {"LANG": "fr_FR.UTF-8"}, LANG_EN_US),
        (
            "auto",
            {"LC_ALL": "en_GB.UTF-8", "LANG": "zh_CN.UTF-8"},
            LANG_EN_US,
        ),
        (
            "auto",
            {"LC_ALL": "", "LC_MESSAGES": "zh_CN.UTF-8", "LANG": "en_US"},
            LANG_ZH_CN,
        ),
        ("invalid-lang", {"LANG": "en_US.UTF-8"}, LANG_EN_US),
        ("invalid-lang", {"LANG": "C"}, LANG_ZH_CN),
    ],
)
def test_resolve_ui_language_rules(
    setting: str, env: dict[str, str], expected: str
) -> None:
    """Language resolution honors explicit choices, locale order, fallback."""
    assert resolve_ui_language(setting, env=env) == expected


def test_set_ui_language_and_tr_safe_fallbacks() -> None:
    """Verify state getters, missing-key fallback, and format-error safety."""
    assert set_ui_language("invalid-value", env={"LANG": "en_US.UTF-8"}) == (
        LANG_EN_US
    )
    assert get_ui_language_setting() == LANG_AUTO
    assert get_effective_language() == LANG_EN_US

    assert tr("未登记的兜底文案") == "未登记的兜底文案"
    assert tr("未登记模板 {name}", name="demo") == "未登记模板 demo"
    # Missing placeholder kwarg must never raise.
    assert tr("正在应用方案「{title}」", wrong_key="x") == (
        "正在应用方案「{title}」"
    )

    assert set_ui_language(LANG_ZH_CN) == LANG_ZH_CN
    assert get_ui_language_setting() == LANG_ZH_CN
    assert get_effective_language() == LANG_ZH_CN


def test_legacy_settings_json_defaults_and_ui_language_persistence(
    app_paths: AppPaths, service: ThemeCraftService
) -> None:
    """Old settings.json without ui_language loads cleanly and persists."""
    legacy_payload = {
        "schema_version": 1,
        "store_source": "builtin",
        "catalog_url": "",
        "proxy_url": "",
        "crash_logging_enabled": False,
    }
    app_paths.settings_file.parent.mkdir(parents=True, exist_ok=True)
    app_paths.settings_file.write_text(
        json.dumps(legacy_payload), encoding="utf-8"
    )

    loaded = service.get_settings()
    assert loaded.ui_language == LANG_AUTO

    updated = service.update_settings(ui_language=LANG_EN_US)
    assert updated.ui_language == LANG_EN_US
    assert service.get_ui_language() == LANG_EN_US

    # Invalid value in settings.json safely falls back to "auto".
    raw = json.loads(app_paths.settings_file.read_text(encoding="utf-8"))
    raw["ui_language"] = "ja_JP"
    app_paths.settings_file.write_text(json.dumps(raw), encoding="utf-8")
    assert service.get_settings().ui_language == LANG_AUTO

    # Service helper persists valid choice.
    service.set_ui_language(LANG_ZH_CN)
    assert service.get_settings().ui_language == LANG_ZH_CN


def test_presenters_render_english_without_untranslated_cjk(
    service: ThemeCraftService,
) -> None:
    """Key presenter view models produce clean English in ``en_US`` mode."""
    set_ui_language(LANG_EN_US)

    # 1. My Profiles empty state & component summary
    my_profiles = build_my_profiles_view(service)
    assert my_profiles.empty_state is not None
    assert not CJK_RE.search(my_profiles.empty_state.title)
    assert not CJK_RE.search(my_profiles.empty_state.description)
    for choice in list_component_choices():
        assert not CJK_RE.search(choice.label)
        assert not CJK_RE.search(choice.description)
    scope_summary = summarize_selected_components((ThemeComponent.THEME,))
    assert not CJK_RE.search(scope_summary)

    # 2. Theme Store view
    store_view = build_store_view(service)
    assert not CJK_RE.search(store_view.status_summary)
    assert not CJK_RE.search(store_view.placeholder.title)
    assert not CJK_RE.search(store_view.placeholder.description)
    if store_view.cards:
        assert not CJK_RE.search(store_view.cards[0].action_label)
        assert not CJK_RE.search(store_view.cards[0].metadata_line)

    # 3. Tweaker summaries
    vis = summarize_visual_controls(
        transparency_mode=DockTransparencyMode.FIXED,
        background_opacity=0.6,
        panel_blur=True,
        panel_sigma=30,
        dock_blur=True,
        dock_sigma=20,
    )
    dock = summarize_dock_feel(
        click_minimize=True, floating_island=True, smart_autohide=True
    )
    assert not CJK_RE.search(vis)
    assert not CJK_RE.search(dock)

    # 4. Extension deployment confirmation dialog
    plan = ExtensionDeploymentPlan(
        target_label="test-profile",
        to_download=("blur-my-shell@aunetx",),
        to_enable=(),
        to_disable=(),
        pending_relogin=(),
        relogin_required=True,
    )
    ext_vm = build_extension_install_confirm_view(plan)
    assert not CJK_RE.search(ext_vm.heading)
    assert not CJK_RE.search(ext_vm.body)
    assert not CJK_RE.search(ext_vm.confirm_label)
    assert not CJK_RE.search(ext_vm.cancel_label)

    # 5. Error feedback
    for err in (
        Gtk4ConflictError("gtk.css conflict"),
        BaselineMissingError("missing baseline"),
    ):
        fb = format_error_feedback(err)
        assert not CJK_RE.search(fb.title)
        assert not CJK_RE.search(fb.detail)
        assert not CJK_RE.search(fb.toast)

    tx_fb = format_error_feedback(
        SwitchFailedError("apply-gtk4", "write failed")
    )
    assert not CJK_RE.search(tx_fb.title)
    assert not CJK_RE.search(tx_fb.toast)
    assert not CJK_RE.search(tx_fb.detail.split("\n\nDetails:", 1)[0])


def test_deb_staging_includes_en_us_i18n_catalog(tmp_path: Path) -> None:
    """``packaging/build_deb.py`` stage tree must contain ``en_US.json``."""
    spec = importlib.util.spec_from_file_location(
        "_test_build_deb", REPO_ROOT / "packaging" / "build_deb.py"
    )
    assert spec is not None and spec.loader is not None
    build_deb = importlib.util.module_from_spec(spec)
    sys.modules["_test_build_deb"] = build_deb
    try:
        spec.loader.exec_module(build_deb)
    finally:
        sys.modules.pop("_test_build_deb", None)

    stage_dir = tmp_path / "stage"
    build_deb.stage_debian_tree(stage_dir, root=REPO_ROOT)
    staged_catalog = (
        stage_dir
        / "usr/lib/python3/dist-packages/theme_craft/data/i18n/en_US.json"
    )
    assert staged_catalog.is_file()
    decoded = json.loads(staged_catalog.read_text(encoding="utf-8"))
    assert len(decoded) >= 100
