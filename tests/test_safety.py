"""Safety red-line, AST static analysis and layer-isolation tests."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from fakes import (
    DAILY_APPINDICATORS_EXT,
    DAILY_DING_EXT,
    RealSystemAccessError,
)
from theme_craft.adapters.runner import SubprocessRunner
from theme_craft.core.constants import (
    ALLOWED_KEYS,
    APPEARANCE_KEYS,
    ARCHIVE_DCONF_PATHS,
    EMERGENCY_DISABLE_USER_EXTENSIONS_KEY,
    EMERGENCY_KEYS,
    EXTENSION_UUID_PATTERN,
    FORBIDDEN_DCONF_PREFIXES,
    FORBIDDEN_KEYS,
    GTK4_DIR_ENV_VAR,
    MANAGED_EXTENSION_UUIDS,
    MANAGED_EXTENSIONS,
    ensure_archive_path_allowed,
    ensure_key_allowed,
    ensure_managed_extension,
)
from theme_craft.core.paths import AppPaths
from theme_craft.errors import SafetyViolationError
from theme_craft.models import (
    SettingBackend,
    SettingKey,
    ThemeComponent,
    ValueType,
)

SRC_ROOT = Path(__file__).resolve().parent.parent / "src" / "theme_craft"
FORBIDDEN_CALL_NAMES = frozenset({"eval", "exec"})
FORBIDDEN_OS_ATTRS = frozenset({"system", "popen"})
FORBIDDEN_SUBPROCESS_ATTRS = frozenset(
    {"Popen", "call", "check_call", "check_output"}
)
FORBIDDEN_LITERALS = ("sudo", "GTK_THEME", "environment.d", "/etc/environment")


def _iter_source_files() -> list[Path]:
    """Return every Python source file under ``src/theme_craft``."""
    return sorted(SRC_ROOT.rglob("*.py"))


def _docstring_node_ids(tree: ast.AST) -> set[int]:
    """Collect ``id(node)`` of module, class and function docstring nodes."""
    ids: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(
            node,
            (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef),
        ):
            continue
        if (
            node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        ):
            ids.add(id(node.body[0].value))
    return ids


def _imported_modules(tree: ast.AST) -> set[str]:
    """Return every dotted module name imported inside ``tree``."""
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def test_whitelist_keys_and_archives_disjoint_from_blacklists() -> None:
    # S-01: Whitelisted keys & archive paths have zero overlap with blacklists.
    assert len(APPEARANCE_KEYS) == 27
    assert len(EMERGENCY_KEYS) == 1
    assert EMERGENCY_DISABLE_USER_EXTENSIONS_KEY in EMERGENCY_KEYS
    key_ids = [key.key_id for key in ALLOWED_KEYS]
    assert len(key_ids) == len(set(key_ids))

    for key in ALLOWED_KEYS:
        assert key.key not in FORBIDDEN_KEYS
        assert not key.dconf_path.startswith(FORBIDDEN_DCONF_PREFIXES)
        ensure_key_allowed(key)

    assert "/org/gnome/desktop/interface/" not in ARCHIVE_DCONF_PATHS
    for archive_path in ARCHIVE_DCONF_PATHS:
        assert not archive_path.startswith(FORBIDDEN_DCONF_PREFIXES)
        ensure_archive_path_allowed(archive_path)


@pytest.mark.parametrize(
    ("key_name", "dconf_path"),
    [
        (
            "text-scaling-factor",
            "/org/gnome/desktop/interface/text-scaling-factor",
        ),
        ("scaling-factor", "/org/gnome/desktop/interface/scaling-factor"),
        ("cursor-size", "/org/gnome/desktop/interface/cursor-size"),
        ("sources", "/org/gnome/desktop/input-sources/sources"),
        ("close", "/org/gnome/desktop/wm/keybindings/close"),
        ("toggle-overview", "/org/gnome/shell/keybindings/toggle-overview"),
        (
            "screensaver",
            "/org/gnome/settings-daemon/plugins/media-keys/screensaver",
        ),
        ("experimental-features", "/org/gnome/mutter/experimental-features"),
        (
            "natural-scroll",
            "/org/gnome/desktop/peripherals/touchpad/natural-scroll",
        ),
        ("mode", "/system/proxy/mode"),
        ("mode", "/org/gnome/system/proxy/mode"),
        ("show-applet", "/org/gnome/nm-applet/show-applet"),
        ("preload-engines", "/org/freedesktop/ibus/general/preload-engines"),
    ],
)
def test_ensure_key_allowed_rejects_blacklisted_and_forged_keys(
    key_name: str, dconf_path: str
) -> None:
    # S-02: Scaling, input-sources, keybindings, proxy and forged keys fail.
    forbidden = SettingKey(
        key_id=f"forbidden.{key_name}",
        component=ThemeComponent.THEME,
        backend=SettingBackend.DCONF,
        value_type=ValueType.STRING,
        schema=None,
        key=key_name,
        dconf_path=dconf_path,
    )
    with pytest.raises(SafetyViolationError):
        ensure_key_allowed(forbidden)

    # Forging a whitelisted key_id with a blacklisted path must also fail.
    forged = SettingKey(
        key_id="interface.gtk-theme",
        component=ThemeComponent.THEME,
        backend=SettingBackend.GSETTINGS,
        value_type=ValueType.STRING,
        schema="org.gnome.desktop.interface",
        key=key_name,
        dconf_path=dconf_path,
    )
    with pytest.raises(SafetyViolationError):
        ensure_key_allowed(forged)

    with pytest.raises(SafetyViolationError):
        ensure_archive_path_allowed("/org/gnome/desktop/interface/")


def test_managed_extensions_pool_unique_valid_and_excludes_daily() -> None:
    # S-03: MANAGED_EXTENSIONS are 12 unique valid UUIDs excluding daily ones.
    uuids = [ext.uuid for ext in MANAGED_EXTENSIONS]
    assert len(uuids) == 12
    assert len(uuids) == len(set(uuids))
    for uuid in uuids:
        assert EXTENSION_UUID_PATTERN.fullmatch(uuid) is not None
        assert ensure_managed_extension(uuid) == uuid
        assert "ding" not in uuid.lower()
        assert "appindicator" not in uuid.lower()

    assert DAILY_DING_EXT not in MANAGED_EXTENSION_UUIDS
    assert DAILY_APPINDICATORS_EXT not in MANAGED_EXTENSION_UUIDS
    with pytest.raises(SafetyViolationError):
        ensure_managed_extension(DAILY_DING_EXT)
    with pytest.raises(SafetyViolationError):
        ensure_managed_extension(DAILY_APPINDICATORS_EXT)


def _assert_safe_call(node: ast.Call, rel_path: str) -> None:
    """Assert an AST Call node does not invoke forbidden APIs."""
    for kw in node.keywords:
        if kw.arg == "shell":
            assert isinstance(kw.value, ast.Constant)
            assert kw.value.value is False, f"shell=True in {rel_path}"

    if isinstance(node.func, ast.Name):
        assert node.func.id not in FORBIDDEN_CALL_NAMES, rel_path
        return

    if not isinstance(node.func, ast.Attribute):
        return
    if isinstance(node.func.value, ast.Name) and node.func.value.id == "os":
        assert node.func.attr not in FORBIDDEN_OS_ATTRS, rel_path
    if (
        isinstance(node.func.value, ast.Name)
        and node.func.value.id == "subprocess"
    ):
        assert node.func.attr not in FORBIDDEN_SUBPROCESS_ATTRS, rel_path
        if node.func.attr == "run":
            assert rel_path == "adapters/runner.py", rel_path


def test_static_scan_forbids_dangerous_calls_and_env_tampering() -> None:
    # S-04: Static AST/literal scan of src/ for dangerous calls & env edits.
    files = _iter_source_files()
    assert files, "No source files discovered under src/theme_craft"

    for path in files:
        rel_path = path.relative_to(SRC_ROOT).as_posix()
        source = path.read_text(encoding="utf-8")
        assert "shell=True" not in source, rel_path
        assert "os.system" not in source, rel_path
        assert "os.popen" not in source, rel_path

        tree = ast.parse(source, filename=str(path))
        doc_ids = _docstring_node_ids(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                _assert_safe_call(node, rel_path)
            if (
                rel_path != "core/constants.py"
                and isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in doc_ids
            ):
                for token in FORBIDDEN_LITERALS:
                    assert token not in node.value, f"{rel_path}: {token}"


def test_isolation_guard_blocks_real_subprocess_run() -> None:
    # S-05: Calling real SubprocessRunner during tests triggers guardrail.
    runner = SubprocessRunner()
    with pytest.raises(RealSystemAccessError):
        runner.run(["gsettings", "list-schemas"])


def test_ast_scan_no_bare_except_in_src() -> None:
    # S-06: AST scan confirms zero bare 'except:' handlers in src/.
    for path in _iter_source_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        bare = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.ExceptHandler) and node.type is None
        ]
        assert bare == [], f"Bare except in {path}: lines {bare}"


def _assert_presentation_imports_safe(layer: str, path: Path) -> None:
    """Ensure CLI and UI modules obey adapter, core and lazy-gi boundaries."""
    pure_ui_modules = {
        "__init__.py",
        "async_runner.py",
        "countdown.py",
        "presenters.py",
    }
    allowed_core = {
        "theme_craft.core.constants",
        "theme_craft.core.service",
        "theme_craft.core.store_api",
    }
    mods = _imported_modules(ast.parse(path.read_text(encoding="utf-8")))
    assert not any(m.startswith("theme_craft.adapters") for m in mods), (
        f"{path} must not import adapters"
    )
    core_mods = {m for m in mods if m.startswith("theme_craft.core")}
    assert core_mods <= allowed_core, f"{path} imports internal core: {mods}"
    if layer == "cli" or path.name in pure_ui_modules:
        assert "gi" not in mods and "gi.repository" not in mods


def test_unidirectional_layer_dependencies_and_lazy_gi_import() -> None:
    # AGENTS.md §1: Enforce unidirectional imports and lazy gi boundary.
    errors_imports = _imported_modules(
        ast.parse((SRC_ROOT / "errors.py").read_text(encoding="utf-8"))
    )
    assert not any(m.startswith("theme_craft") for m in errors_imports)

    for path in (SRC_ROOT / "models").rglob("*.py"):
        for mod in _imported_modules(
            ast.parse(path.read_text(encoding="utf-8"))
        ):
            if mod.startswith("theme_craft"):
                assert mod == "theme_craft.errors" or mod.startswith(
                    "theme_craft.models"
                )

    for path in (SRC_ROOT / "core").rglob("*.py"):
        mods = _imported_modules(ast.parse(path.read_text(encoding="utf-8")))
        assert "gi" not in mods and "gi.repository" not in mods
        assert not any(
            m.startswith(("theme_craft.cli", "theme_craft.ui")) for m in mods
        ), f"{path} must not import presentation layer"

    for layer in ("cli", "ui"):
        for path in (SRC_ROOT / layer).rglob("*.py"):
            _assert_presentation_imports_safe(layer, path)


def test_theme_craft_gtk4_dir_isolates_gtk4_without_touching_xdg_config(
    tmp_path: Path,
) -> None:
    # S-08: THEME_CRAFT_GTK4_DIR overrides gtk4_config_dir independently so
    # real-session sandboxes never need to override XDG_CONFIG_HOME (dconf).
    real_home = tmp_path / "real-home"
    real_config = real_home / ".config"
    sandbox_data = tmp_path / "sandbox" / "data"
    sandbox_state = tmp_path / "sandbox" / "state"
    sandbox_gtk4 = tmp_path / "sandbox" / "gtk-4.0"

    env = {
        "HOME": str(real_home),
        "XDG_DATA_HOME": str(sandbox_data),
        "XDG_STATE_HOME": str(sandbox_state),
        GTK4_DIR_ENV_VAR: str(sandbox_gtk4),
    }
    paths = AppPaths.from_environment(env)
    assert paths.gtk4_config_dir == sandbox_gtk4
    assert paths.data_dir == sandbox_data / "theme-craft"
    assert paths.state_dir == sandbox_state / "theme-craft"
    assert not paths.gtk4_config_dir.is_relative_to(real_config)

    # Relative or empty THEME_CRAFT_GTK4_DIR falls back to XDG_CONFIG_HOME.
    fallback_paths = AppPaths.from_environment(
        {
            "HOME": str(real_home),
            "XDG_CONFIG_HOME": str(real_config),
            GTK4_DIR_ENV_VAR: "relative/gtk-4.0",
        }
    )
    assert fallback_paths.gtk4_config_dir == real_config / "gtk-4.0"


def test_builtin_curated_packages_strictly_obey_all_safety_red_lines(
    tmp_path: Path,
) -> None:
    # S-09: Built-in curated catalog packages contain zero scripts/binaries
    # and reference exclusively MANAGED_EXTENSION_UUIDS.
    from fakes import FakeSystemAdapter
    from theme_craft.core.builtin_catalog import (
        builtin_catalog_dir,
        verify_builtin_catalog,
    )
    from theme_craft.core.service import ThemeCraftService

    svc = ThemeCraftService(AppPaths.under_root(tmp_path), FakeSystemAdapter())
    cat_dir = builtin_catalog_dir()
    items = verify_builtin_catalog(cat_dir)
    assert len(items) == 3
    for item in items:
        pkg_path = cat_dir / item.download_url
        report = svc.inspect_package(pkg_path)
        assert report.is_safe is True, f"{item.item_id}: {report.errors}"
        imported = svc.import_package(pkg_path)
        assert set(imported.profile.extensions) <= MANAGED_EXTENSION_UUIDS
        assert imported.profile.locked is False


def test_extension_slots_and_tweaker_bounds_enforce_safety_red_lines() -> None:
    # S-10: Every managed extension has a valid slot (dock group is unified),
    # and tweak validation rejects blacklisted or out-of-range inputs.
    from theme_craft.core.constants import (
        DASH_TO_DOCK_UUID,
        DASH_TO_PANEL_UUID,
        EXTENSION_SLOTS_BY_UUID,
        TWEAK_KEYS,
        UBUNTU_DOCK_UUID,
    )
    from theme_craft.core.tweaker import validate_tweak_value
    from theme_craft.errors import ValidationError
    from theme_craft.models import ExtensionSlot

    assert len(EXTENSION_SLOTS_BY_UUID) == 12
    assert EXTENSION_SLOTS_BY_UUID[UBUNTU_DOCK_UUID] is ExtensionSlot.DOCK
    assert EXTENSION_SLOTS_BY_UUID[DASH_TO_DOCK_UUID] is ExtensionSlot.DOCK
    assert EXTENSION_SLOTS_BY_UUID[DASH_TO_PANEL_UUID] is ExtensionSlot.DOCK

    for key in TWEAK_KEYS:
        assert key.backend is SettingBackend.DCONF
        ensure_key_allowed(key)

    with pytest.raises(SafetyViolationError):
        validate_tweak_value("interface.text-scaling-factor", 1.25)
    with pytest.raises(SafetyViolationError):
        validate_tweak_value("/org/gnome/mutter/experimental-features", "x")
    with pytest.raises(ValidationError):
        validate_tweak_value("dock.background-opacity", 1.5)
    with pytest.raises(ValidationError):
        validate_tweak_value("dock.background-opacity", -0.1)
    with pytest.raises(ValidationError):
        validate_tweak_value("blur.panel-sigma", 150)
    with pytest.raises(ValidationError):
        validate_tweak_value("blur.panel-sigma", -5)
