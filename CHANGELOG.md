# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).


## [1.1.0] - 2026-12-31

### Added
- GUI 中/英双语支持与即时热切换（`auto` / `zh_CN` / `en_US`，内置 512 条 GNOME HIG 英文词表，持久化至 `settings.json`）。
- AST 词表完整性与占位符一致性静态测试门禁。

### Fixed
- 修复 15 秒防变砖倒计时弹窗信号竞态，迁移至 `Adw.AlertDialog.choose()`，点击「保留更改」不再误触发自动回滚。

## [1.0.0] - 2026-12-31

### Phase 1 — Core Engine & Safety Foundation
- Established unidirectional layered architecture (`models/` <- `adapters/` <- `core/` <- `cli/` & `ui/`) with strict `ThemeCraftService` facade isolation.
- Implemented declarative `manifest.json` schema validation (256 KiB cap, unknown-key rejection, `resolve_inside` path traversal protection) and `ubuntu-native` baseline capture & lock protection.
- Built transactional `SwitchPlan` & `Switcher` with reverse-order undo stack, persistent rollback snapshots (`rollback`), `--dry-run` preview parity, and `--only` component subset switching.
- Implemented `gtk4-managed.json` tracked GTK4 asset deployment with non-destructive conflict abort (`Gtk4ConflictError`) and manual-edit preservation.
- Added strict safety boundaries enforced by AST/literal audits (`tests/test_safety.py`): zero `sudo` / `shell=True`, 27 whitelisted appearance keys, 12-item managed extension pool, and blacklist rejection for scaling, input sources, keybindings, `mutter`, and network proxies.

### Phase 2 — GTK4 UI, `.utheme.zip` Packaging & Theme Store
- Built GTK 4 / Libadwaita 1 graphical application (`MainWindow` with `Adw.ViewStack`, `ToastOverlay`, async worker runner, and pure-Python presenters).
- Added 15-second auto-rollback confirmation countdown (`CountdownController`) when applying non-native profiles to guard against unusable desktop states.
- Implemented `.utheme.zip` declarative export (with path/URI redaction) and read-only `inspect_package` security preflight (Zip Slip, symlink/special-file, zip-bomb ratio/size, and whitelist checks) before atomic import.
- Added `ThemeStoreProvider` with built-in offline curated catalog (`macos-glass`, `win11-fluent`, `geek-dark`), HTTPS-only remote catalog fetching, SHA-256 verification, optional HTTP proxy support, and flicker-free extension diffing.

### Phase 3 — Desktop Integration, Live Tweaker, Extensions Lifecycle & Release Pipeline
- Added zero-`sudo` XDG user-level desktop integration (`theme-craft desktop status|install|uninstall`), launcher icon, `safe-mode` desktop action, and `.utheme.zip` MIME double-click association routing directly to read-only preflight.
- Added standalone `SafeModeWindow` (`theme-craft gui --safe-mode`) with emergency rollback, `ubuntu-native` restore, `disable-user-extensions` fuse, and opt-in redacted crash log controls (`theme-craft crash-log`).
- Added TranslucentTB-inspired real-time layered tweaker (`theme-craft tweak`) with 200ms UI debounce, `tweak_overrides.json` isolation, atomic per-prefix `dconf load` batching (preventing GNOME Shell 50.1 Clutter freezes), and `commit` / `save-as` / `discard` exits.
- Added 12-item managed extension lifecycle manager (`theme-craft extensions`) with mutually exclusive slots (Dock group), `installed_by_tool` ownership ledger, Wayland `pending_enable` / `reconcile` cold-load queue, linked repair prompts across Store/My Profiles/Preflight UI, and XDG path consistency guardrail (`THEME_CRAFT_ALLOW_ISOLATED_EXTENSIONS=1` bypass for sandboxes).
- Unified project version to `1.0.0`, enhanced rootless `packaging/build_deb.py` with `.sha256` checksum output, and added automated GitHub Actions release pipeline (`.github/workflows/release.yml`).
