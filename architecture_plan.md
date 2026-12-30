# Theme Craft 第一期架构计划

> 状态：**已批准（2026-12-30）**。第 11 节中的决策已按用户确认落定。
>
> 环境探测（只读）：Ubuntu 26.04.1 LTS · Python 3.14.4 · GTK 4.22 · Libadwaita 1.9 · `gsettings`、`dconf`、`gnome-extensions`、`gnome-shell` 均可用 · 当前目录是一个空的 git 仓库（还没有任何提交）。

---

## 0. 总体原则

| CS50 维度 | 落地方式 |
|---|---|
| **Correctness** | 事务式切换 + 撤销栈回滚；强类型模型；manifest 严格校验（遇到未知键即拒绝）；约 75 个 pytest 用例，全部在隔离环境中运行 |
| **Design** | 分层单向依赖（models ← adapters ← core ← cli/ui）；用 `Protocol` 实现依赖注入；dry-run 和真实执行共用同一份 `SwitchPlan`；CLI/UI 只调用 `ThemeCraftService` 门面 |
| **Style** | ruff 严格规则（PEP 8，行宽 79，isort，McCabe ≤ 8，Google 风格 docstring，完整类型注解）；函数尽量 ≤ 30 行；不允许裸 `except:` |

**安全红线**（写入 `core/constants.py` 和 `AGENTS.md`，并由测试强制执行）：
1. 禁止 `sudo`、`shell=True`、`os.system`、`os.popen`、`eval`、`exec`。
2. 只读写**白名单内的外观键**；分辨率、缩放（`text-scaling-factor`、`scaling-factor`）、输入法、快捷键、网络/代理、外设等路径进入硬编码黑名单。
3. 扩展只操作 `MANAGED_EXTENSIONS` 托管池；manifest 里引用池外扩展会直接校验失败。
4. GTK4 资产只动追踪清单中登记的条目；不写 `GTK_THEME`，不碰 `environment.d`、`~/.profile`、`/etc/environment`。
5. manifest 是纯声明式配置，不执行任何外部脚本，未知字段（如 `scripts`、`post_install`）一律拒绝。
6. 测试通过 autouse fixture 把 `HOME`/`XDG_*` 重定向到 `tmp_path`，并让真实的 `subprocess.run` 一调用就抛异常。

---

## 1. 目录树

```text
theme-craft/
├── .github/workflows/ci.yml          # ruff check / ruff format --check / pytest
├── .gitignore
├── AGENTS.md                         # 工程规范、目录边界、安全红线、二期约定
├── LICENSE                           # GPL-3.0-or-later 全文
├── README.md                         # 架构、开发指南、一键安装占位
├── pyproject.toml                    # 元数据、入口点、ruff、pytest
├── packaging/
│   ├── desktop/
│   │   └── io.github.theme_craft.ThemeCraft.desktop.in   # @BINDIR@ 占位模板
│   ├── icons/README.md               # 图标占位说明
│   └── deb/
│       ├── README.md                 # 二期 .deb 打包说明
│       └── debian/                   # control.in / changelog.in / rules.in 模板
├── src/theme_craft/
│   ├── __init__.py                   # __version__
│   ├── __main__.py                   # python -m theme_craft → cli.main
│   ├── errors.py                     # 自定义异常体系（叶子模块）
│   ├── models/
│   │   ├── __init__.py               # 统一导出
│   │   ├── enums.py                  # ThemeComponent、ColorScheme、DockPosition…
│   │   ├── settings.py               # SettingKey、AppearanceSettings、LayoutSettings…
│   │   ├── extension.py              # ManagedExtension、ExtensionStatus
│   │   ├── profile.py                # ThemeProfile、Gtk4Assets、ProfileSummary
│   │   ├── options.py                # SwitchOptions
│   │   ├── results.py                # ValidationIssue/Result、SwitchPlan、SwitchReport
│   │   └── state.py                  # AppState、RollbackSnapshot、Gtk4Entry、NativeBaseline
│   ├── adapters/
│   │   ├── __init__.py
│   │   ├── base.py                   # SystemAdapter Protocol
│   │   ├── runner.py                 # CommandRunner（唯一调用 subprocess.run 的位置）
│   │   ├── gvariant.py               # GVariant 文本格式化/解析（纯函数）
│   │   └── gnome.py                  # GnomeSystemAdapter
│   ├── core/
│   │   ├── __init__.py
│   │   ├── constants.py              # 路径名、外观键注册表、MANAGED_EXTENSIONS、黑名单（叶子）
│   │   ├── paths.py                  # AppPaths（XDG 解析，可注入根目录）
│   │   ├── fs.py                     # 原子写入、fcntl 排他锁、sha256
│   │   ├── validation.py             # 方案 ID、路径穿越、URI 校验
│   │   ├── manifest.py               # manifest 解析/序列化 → ThemeProfile + ValidationResult
│   │   ├── backup.py                 # 原生基线捕获与锁定
│   │   ├── gtk4_manager.py           # ~/.config/gtk-4.0 托管资产
│   │   ├── profile_store.py          # 方案持久化（CRUD + 锁定保护）
│   │   ├── state_store.py            # state.json、回滚快照持久化
│   │   ├── switcher.py               # 计划器 + 事务执行器 + 回滚
│   │   ├── service.py                # ThemeCraftService 门面（CLI/UI 唯一入口）
│   │   └── store_api.py              # 二期在线商店 Protocol + NullStoreProvider
│   ├── cli/
│   │   ├── __init__.py
│   │   ├── main.py                   # build_parser()、main(argv) -> int
│   │   ├── commands.py               # 各子命令处理函数
│   │   └── output.py                 # text / json 渲染、退出码映射
│   └── ui/
│       ├── __init__.py
│       ├── app.py                    # ThemeCraftApplication(Adw.Application)
│       ├── window.py                 # 主窗口：Adw.ViewStack + Adw.ViewSwitcher
│       ├── presenters.py             # 纯 Python 视图模型（可测试，不依赖 gi）
│       └── pages/
│           ├── __init__.py
│           ├── my_profiles.py        # 我的方案（读取 core 展示列表）
│           ├── theme_store.py        # 主题商店占位（依赖 StoreProvider）
│           └── import_security.py    # 导入与安全占位（展示安全红线）
└── tests/
    ├── conftest.py                   # 隔离 fixture、工厂函数
    ├── fakes.py                      # FakeSystemAdapter、FakeCommandRunner
    ├── test_models.py
    ├── test_validation.py
    ├── test_manifest.py
    ├── test_safety.py
    ├── test_gvariant.py
    ├── test_gnome_adapter.py
    ├── test_backup.py
    ├── test_gtk4_manager.py
    ├── test_profile_store.py
    ├── test_switcher.py
    ├── test_service.py
    ├── test_cli.py
    └── test_ui_presenters.py
```

### 运行期数据位置（均可经 `AppPaths` 注入，测试中全部指向 `tmp_path`）

| 用途 | 路径 |
|---|---|
| 方案库 | `$XDG_DATA_HOME/theme-craft/profiles/<id>/manifest.json`（以及 `gtk-4.0/`、壁纸等资产） |
| 应用状态 | `$XDG_STATE_HOME/theme-craft/state.json` |
| 原生基线 | `$XDG_STATE_HOME/theme-craft/baseline/native.json` + `native-<path>.dconf`（只读归档） |
| 回滚快照 | `$XDG_STATE_HOME/theme-craft/rollback/last.json` |
| GTK4 追踪清单 | `$XDG_STATE_HOME/theme-craft/gtk4-managed.json` |
| 事务暂存区 | `$XDG_STATE_HOME/theme-craft/txn/<txn-id>/` |
| 进程锁 | `$XDG_STATE_HOME/theme-craft/lock` |
| GTK4 目标目录 | `$XDG_CONFIG_HOME/gtk-4.0/`（**唯一**会写入的 `~/.config` 子目录） |

---

## 2. 分层与依赖规则

```mermaid
flowchart TD
    CLI["cli/"] --> SVC["core/service.py"]
    UI["ui/"] --> SVC
    UI --> PRES["ui/presenters.py"]
    PRES --> SVC
    SVC --> SW["core/switcher.py"]
    SVC --> PS["core/profile_store.py"]
    SVC --> BK["core/backup.py"]
    SW --> G4["core/gtk4_manager.py"]
    SW --> ST["core/state_store.py"]
    SW --> PS
    SW --> BK
    PS --> MF["core/manifest.py"]
    MF --> VAL["core/validation.py"]
    BK --> ADP["adapters/base.py (Protocol)"]
    SW --> ADP
    GN["adapters/gnome.py"] -.implements.-> ADP
    GN --> RUN["adapters/runner.py"]
    GN --> CONST["core/constants.py (leaf)"]
    MODELS["models/"]
    ERR["errors.py (leaf)"]
```

- `models/` 不依赖任何项目内模块；`errors.py` 和 `core/constants.py` 是**叶子模块**，任何层都可以导入。
- `core/` 只依赖 `SystemAdapter` Protocol，从不直接实例化 `GnomeSystemAdapter`（只在 `ThemeCraftService.create_default()` 这一个组装点创建）。
- `cli/` 和 `ui/` 不直接访问 `adapters/`，也不直接访问 `core` 的内部模块，只通过 `ThemeCraftService`。
- `ui/` 是唯一导入 `gi` 的包，且 CLI 里采用惰性导入，所以没装 GTK 的环境（例如 CI）也能用 CLI 并跑完全部核心测试。

---

## 3. 数据模型（`models/`）

所有模型都是 `@dataclass(frozen=True, slots=True)`，集合类字段用 `tuple` / `frozenset`。枚举写成 `class X(str, Enum)`，以兼容 Python 3.10。

### 3.1 枚举（`enums.py`）

| 枚举 | 成员 |
|---|---|
| `ThemeComponent` | `THEME`（GTK 主题 + Shell 主题 + 配色 + 强调色 + GTK4 资产）、`ICONS`、`CURSOR`、`WALLPAPER`、`FONTS`、`LAYOUT`（窗口按钮 + Dock）、`EXTENSIONS` |
| `ColorScheme` | `DEFAULT`、`PREFER_DARK`、`PREFER_LIGHT` |
| `DockPosition` | `LEFT`、`RIGHT`、`BOTTOM`、`TOP` |
| `SettingBackend` | `GSETTINGS`（有类型检查，用于系统 schema）、`DCONF`（不需要 schema，用于扩展设置） |
| `ValueType` | `STRING`、`BOOLEAN`、`INT`、`UINT32`、`DOUBLE` |
| `Gtk4Mode` | `NONE`、`SYMLINK`、`COPY` |
| `Gtk4EntryKind` | `SYMLINK`、`FILE`、`DIRECTORY` |
| `ExtensionRole` | `DOCK`、`PANEL`、`SHELL_THEME`、`BLUR`、`MENU`、`EFFECTS`、`TWEAKS`、`TILING` |
| `ActionKind` | `CAPTURE_BASELINE`、`SAVE_SNAPSHOT`、`DISABLE_EXTENSION`、`STAGE_GTK4`、`INSTALL_GTK4`、`WRITE_SETTING`、`RESET_SETTING`、`ENABLE_EXTENSION`、`COMMIT_STATE` |
| `Severity` | `ERROR`、`WARNING` |
| `OutputFormat` | `TEXT`、`JSON` |

### 3.2 核心数据类

```python
@dataclass(frozen=True, slots=True)
class SettingKey:
    """One whitelisted appearance key (registry lives in constants)."""
    key_id: str                 # "interface.gtk-theme"，唯一标识
    component: ThemeComponent
    backend: SettingBackend
    value_type: ValueType
    schema: str | None          # gsettings schema
    key: str                    # gsettings key / dconf 末段
    dconf_path: str             # 完整 dconf 路径，用于黑名单校验

SettingValue = str | bool | int | float

@dataclass(frozen=True, slots=True)
class WallpaperSettings:
    uri: str | None = None          # file:// 绝对 URI，或方案目录内的相对路径
    uri_dark: str | None = None
    options: str | None = None      # zoom / scaled / ...

@dataclass(frozen=True, slots=True)
class FontSettings:
    interface: str | None = None
    document: str | None = None
    monospace: str | None = None
    titlebar: str | None = None

@dataclass(frozen=True, slots=True)
class AppearanceSettings:
    gtk_theme: str | None = None
    icon_theme: str | None = None
    cursor_theme: str | None = None
    shell_theme: str | None = None
    color_scheme: ColorScheme | None = None
    accent_color: str | None = None
    wallpaper: WallpaperSettings = WallpaperSettings()
    fonts: FontSettings = FontSettings()

@dataclass(frozen=True, slots=True)
class DockSettings:
    position: DockPosition | None = None
    icon_size: int | None = None
    extend_height: bool | None = None
    fixed: bool | None = None
    autohide: bool | None = None

@dataclass(frozen=True, slots=True)
class LayoutSettings:
    button_layout: str | None = None
    dock: DockSettings = DockSettings()

@dataclass(frozen=True, slots=True)
class Gtk4Assets:
    mode: Gtk4Mode = Gtk4Mode.NONE
    source_dir: str = "gtk-4.0"                        # 相对方案目录
    entries: tuple[str, ...] = ("gtk.css", "gtk-dark.css", "assets")

@dataclass(frozen=True, slots=True)
class ThemeProfile:
    profile_id: str
    name: str
    description: str = ""
    author: str = ""
    version: str = "1.0.0"
    schema_version: int = 1
    locked: bool = False
    strict_restore: bool = False     # True：值为 null 的白名单键会被重置（原生方案使用）
    created_at: str = ""             # ISO-8601 UTC
    updated_at: str = ""
    appearance: AppearanceSettings = AppearanceSettings()
    layout: LayoutSettings = LayoutSettings()
    gtk4: Gtk4Assets = Gtk4Assets()
    extensions: tuple[str, ...] = ()  # 必须是 MANAGED_EXTENSIONS 的子集

@dataclass(frozen=True, slots=True)
class ProfileSummary:
    profile_id: str
    name: str
    locked: bool
    is_active: bool
    is_valid: bool
    problem: str | None = None       # 损坏的 manifest 照样列出，但标明原因

@dataclass(frozen=True, slots=True)
class ManagedExtension:
    uuid: str
    display_name: str
    role: ExtensionRole

@dataclass(frozen=True, slots=True)
class ExtensionStatus:
    uuid: str
    installed: bool
    enabled: bool
    managed: bool

@dataclass(frozen=True, slots=True)
class SwitchOptions:
    components: frozenset[ThemeComponent] = frozenset(ThemeComponent)
    dry_run: bool = False
    auto_backup: bool = True         # 第一次真实切换时自动捕获原生基线

@dataclass(frozen=True, slots=True)
class ValidationIssue:
    severity: Severity
    code: str                        # "invalid-id"、"path-traversal"、"unknown-field"…
    message: str
    field: str = ""                  # "appearance.wallpaper.uri"

@dataclass(frozen=True, slots=True)
class ValidationResult:
    issues: tuple[ValidationIssue, ...] = ()
    # 属性：is_valid / errors / warnings；方法：merge()、raise_if_invalid()

@dataclass(frozen=True, slots=True)
class PlannedAction:
    kind: ActionKind
    target: str                      # key_id / uuid / 文件名
    before: SettingValue | None = None
    after: SettingValue | None = None
    description: str = ""

@dataclass(frozen=True, slots=True)
class SwitchPlan:
    profile_id: str
    actions: tuple[PlannedAction, ...]
    warnings: tuple[ValidationIssue, ...] = ()

@dataclass(frozen=True, slots=True)
class SwitchReport:
    plan: SwitchPlan
    dry_run: bool
    executed_actions: int
    previous_profile_id: str | None

@dataclass(frozen=True, slots=True)
class Gtk4Entry:
    name: str
    kind: Gtk4EntryKind
    link_target: str | None = None
    sha256: str | None = None        # FILE 类型才有

@dataclass(frozen=True, slots=True)
class RollbackSnapshot:
    snapshot_id: str
    created_at: str
    previous_profile_id: str | None
    settings: Mapping[str, SettingValue | None]   # key_id → 值（None = 未设置，回滚时 reset）
    enabled_managed_extensions: frozenset[str]
    gtk4_entries: tuple[Gtk4Entry, ...]

@dataclass(frozen=True, slots=True)
class NativeBaseline:
    captured_at: str
    shell_version: str | None
    settings: Mapping[str, SettingValue | None]
    enabled_managed_extensions: frozenset[str]

@dataclass(frozen=True, slots=True)
class AppState:
    schema_version: int = 1
    active_profile_id: str | None = None
    last_switch_at: str | None = None
```

### 3.3 `manifest.json` 示例（schema v1，严格模式）

```json
{
  "schema_version": 1,
  "id": "mac-light",
  "name": "Mac 风格（浅色）",
  "description": "示例",
  "author": "you",
  "version": "1.0.0",
  "locked": false,
  "strict_restore": false,
  "created_at": "2026-12-30T00:00:00Z",
  "updated_at": "2026-12-30T00:00:00Z",
  "appearance": {
    "gtk_theme": "WhiteSur-Light",
    "icon_theme": "WhiteSur",
    "cursor_theme": "WhiteSur-cursors",
    "shell_theme": "WhiteSur-Light",
    "color_scheme": "prefer-light",
    "accent_color": "blue",
    "wallpaper": {"uri": "wallpaper.jpg", "uri_dark": null, "options": "zoom"},
    "fonts": {"interface": null, "document": null, "monospace": null, "titlebar": null}
  },
  "layout": {
    "button_layout": "close,minimize,maximize:",
    "dock": {"position": "BOTTOM", "icon_size": 48, "extend_height": false, "fixed": false, "autohide": true}
  },
  "gtk4": {"mode": "symlink", "source_dir": "gtk-4.0", "entries": ["gtk.css", "gtk-dark.css", "assets"]},
  "extensions": ["dash-to-dock@micxgx.gmail.com", "user-theme@gnome-shell-extensions.gcampax.github.com"]
}
```

校验规则：`id` 必须与目录名一致；遇到未知键即报错；类型和枚举值逐字段检查；文件大小上限 256 KiB；壁纸只接受方案目录内的相对路径（解析后不得越界）或 `file://` 绝对 URI；`gtk4.source_dir` 和 `entries` 必须是相对路径，不得含 `..`，且解析结果（包括跟随符号链接后）必须留在方案目录内；`extensions` 必须 ⊆ 托管池。

---

## 4. `core/constants.py` 内容规划

- **路径名**：`APP_DIR_NAME = "theme-craft"`、`PROFILES_DIR_NAME`、`MANIFEST_FILE_NAME`、`NATIVE_PROFILE_ID = "ubuntu-native"`、`LOCKED_PROFILE_IDS = frozenset({NATIVE_PROFILE_ID})`、`PROFILE_ID_PATTERN = r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$"`、`MAX_MANIFEST_BYTES`、`COMMAND_TIMEOUT_SECONDS = 10`。
- **外观键注册表** `APPEARANCE_KEYS: tuple[SettingKey, ...]`（白名单）：

| 组件 | 后端 | 键 |
|---|---|---|
| THEME | gsettings `org.gnome.desktop.interface` | `gtk-theme`、`color-scheme`、`accent-color`（GNOME 47+，不支持时跳过并给出警告） |
| THEME | dconf `/org/gnome/shell/extensions/user-theme/` | `name` |
| ICONS | gsettings interface | `icon-theme` |
| CURSOR | gsettings interface | `cursor-theme`（**不含** `cursor-size`） |
| FONTS | gsettings interface / `wm.preferences` | `font-name`、`document-font-name`、`monospace-font-name`、`titlebar-font` |
| WALLPAPER | gsettings `org.gnome.desktop.background` | `picture-uri`、`picture-uri-dark`、`picture-options` |
| LAYOUT | gsettings `org.gnome.desktop.wm.preferences` | `button-layout` |
| LAYOUT | dconf `/org/gnome/shell/extensions/dash-to-dock/` | `dock-position`、`dash-max-icon-size`、`extend-height`、`dock-fixed`、`autohide` |

- **dconf 归档白名单** `ARCHIVE_DCONF_PATHS`：`/org/gnome/shell/extensions/user-theme/`、`/org/gnome/desktop/background/`、`/org/gnome/shell/extensions/dash-to-dock/`（这些路径整体只涉及外观；`/org/gnome/desktop/interface/` 里混有缩放相关键，所以**不做整路径 dump**，改为逐键读取）。
- **安全黑名单**：`FORBIDDEN_DCONF_PREFIXES`（`/org/gnome/desktop/input-sources/`、`/org/gnome/desktop/wm/keybindings/`、`/org/gnome/shell/keybindings/`、`/org/gnome/settings-daemon/plugins/media-keys/`、`/org/gnome/mutter/`、`/org/gnome/desktop/peripherals/`、`/system/proxy/`、`/org/gnome/system/proxy/`、`/org/gnome/nm-applet/`、`/org/freedesktop/ibus/`），以及 `FORBIDDEN_KEYS`（`text-scaling-factor`、`scaling-factor`、`cursor-size`）；还有 `FORBIDDEN_ENV_FILES`（`environment.d`、`.profile`、`/etc/environment`）。
- **托管扩展池** `MANAGED_EXTENSIONS: tuple[ManagedExtension, ...]`（草案，见第 9 节决策点）：`ubuntu-dock@ubuntu.com`、`dash-to-dock@micxgx.gmail.com`、`dash-to-panel@jderose9.github.io`、`tilingshell@ferrarodomenico.com`、`user-theme@gnome-shell-extensions.gcampax.github.com`、`blur-my-shell@aunetx`、`arcmenu@arcmenu.com`、`just-perfection-desktop@just-perfection`、`rounded-window-corners@fxgn`、`burn-my-windows@schneegans.github.com`、`compiz-windows-effect@hermes83.github.com`、`logomenu@aryan_k`。
  - **刻意排除**：`ding@rastersoft.com`（桌面图标）、`ubuntu-appindicators@ubuntu.com`（托盘），以及剪贴板、系统监视器等日常扩展。
- `ensure_key_allowed(key: SettingKey) -> None`：键必须在白名单里且不命中黑名单，否则抛 `SafetyViolationError`。core 和 adapter 各检查一次（双重防线）。

---

## 5. 核心模块接口边界

### 5.1 `errors.py`

```text
ThemeCraftError
├── ValidationError
│   ├── InvalidProfileIdError        # 非法 ID / 路径穿越
│   └── ManifestError                # JSON / schema 错误（附带 ValidationResult）
├── SafetyViolationError             # 命中安全红线
├── ProfileNotFoundError
├── ProfileExistsError
├── ProfileLockedError               # ubuntu-native 删除/覆盖
├── BaselineMissingError
├── BaselineExistsError
├── NoSnapshotError
├── Gtk4ConflictError                # 目标位置已有非托管的用户文件
├── SwitchInProgressError            # 进程锁被占用
├── SwitchFailedError                # 带 step、rolled_back=True，__cause__ 指向原始异常
├── RollbackFailedError              # 带 original_error、rollback_errors
└── AdapterError
    ├── CommandNotFoundError
    ├── CommandFailedError           # 带 argv、returncode、stderr
    └── CommandTimeoutError
```

### 5.2 `adapters/`

```python
@dataclass(frozen=True, slots=True)
class CommandResult:
    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str

class CommandRunner(Protocol):
    def run(self, argv: Sequence[str]) -> CommandResult: ...

class SubprocessRunner:  # 唯一的 subprocess 调用点
    """subprocess.run(list(argv), shell=False, check=False, capture_output=True,
    text=True, timeout=..., env=最小化环境)；把 FileNotFoundError 和
    TimeoutExpired 映射成 AdapterError 子类。"""

class SystemAdapter(Protocol):
    def get_shell_version(self) -> str | None: ...
    def is_setting_supported(self, key: SettingKey) -> bool: ...
    def read_setting(self, key: SettingKey) -> SettingValue | None: ...
    def write_setting(self, key: SettingKey, value: SettingValue) -> None: ...
    def reset_setting(self, key: SettingKey) -> None: ...
    def dump_dconf_path(self, path: str) -> str: ...
    def list_installed_extensions(self) -> frozenset[str]: ...
    def list_enabled_extensions(self) -> frozenset[str]: ...
    def enable_extension(self, uuid: str) -> None: ...
    def disable_extension(self, uuid: str) -> None: ...
```

`GnomeSystemAdapter(runner: CommandRunner)` 生成的 argv 示例（全部是列表）：
- `["gsettings", "get", schema, key]`、`["gsettings", "set", schema, key, gvariant_text]`、`["gsettings", "reset", schema, key]`、`["gsettings", "range", schema, key]`（用于判断键是否支持）
- `["dconf", "read", path]`、`["dconf", "write", path, gvariant_text]`、`["dconf", "reset", path]`、`["dconf", "dump", dir_path]`
- `["gnome-extensions", "list"]`、`["gnome-extensions", "list", "--enabled"]`、`["gnome-extensions", "enable", uuid]`、`["gnome-extensions", "disable", uuid]`
- `["gnome-shell", "--version"]`

入参防线：键必须通过 `ensure_key_allowed`；uuid 必须匹配 `^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+$`，且不能以 `-` 开头（防止被当成参数注入）；dconf 路径必须在白名单里。

`gvariant.py`：`format_gvariant(value, value_type) -> str`（字符串加单引号并转义 `\` 和 `'`；bool → `true`/`false`；uint32 → `uint32 48`），`parse_gvariant(text, value_type) -> SettingValue | None`。

### 5.3 `core/` 公有接口

```python
# paths.py
@dataclass(frozen=True, slots=True)
class AppPaths:
    data_dir: Path; state_dir: Path; gtk4_config_dir: Path
    @classmethod
    def from_environment(cls, env: Mapping[str, str] | None = None) -> "AppPaths": ...
    @property profiles_dir / state_file / baseline_dir / rollback_file / gtk4_manifest_file / txn_dir / lock_file

# fs.py
def atomic_write_text(path: Path, content: str) -> None
def atomic_write_json(path: Path, data: Mapping[str, object]) -> None
def read_json(path: Path, max_bytes: int) -> object
def file_sha256(path: Path) -> str
@contextmanager
def exclusive_lock(lock_path: Path) -> Iterator[None]   # 被占用时抛 SwitchInProgressError

# validation.py
def validate_profile_id(profile_id: str) -> ValidationResult
def require_valid_profile_id(profile_id: str) -> str
def resolve_inside(root: Path, relative: str) -> Path   # 越界抛 InvalidProfileIdError/SafetyViolationError
def validate_wallpaper_uri(value: str, profile_dir: Path) -> ValidationResult

# manifest.py
def parse_manifest(data: object, expected_id: str) -> tuple[ThemeProfile | None, ValidationResult]
def serialize_profile(profile: ThemeProfile) -> dict[str, object]
def desired_settings(profile: ThemeProfile, components: frozenset[ThemeComponent]
                     ) -> dict[str, SettingValue | None]     # None = reset（strict_restore 模式）

# profile_store.py
class ProfileStore:
    def __init__(self, paths: AppPaths) -> None
    def list_profiles(self, active_id: str | None) -> list[ProfileSummary]  # 原生方案排第一
    def load(self, profile_id: str) -> ThemeProfile
    def exists(self, profile_id: str) -> bool
    def profile_dir(self, profile_id: str) -> Path          # 经过 ID 校验和路径穿越校验
    def create(self, profile: ThemeProfile) -> ThemeProfile   # 已存在 → ProfileExistsError
    def update(self, profile: ThemeProfile) -> ThemeProfile   # 锁定 → ProfileLockedError
    def delete(self, profile_id: str) -> None                 # 锁定 → ProfileLockedError
    def write_native(self, profile: ThemeProfile) -> None     # 仅供 backup 模块调用的锁定写入通道

# backup.py
class NativeBaselineManager:
    def __init__(self, paths: AppPaths, adapter: SystemAdapter, store: ProfileStore) -> None
    def exists(self) -> bool
    def load(self) -> NativeBaseline
    def capture(self, *, force: bool = False) -> NativeBaseline
        # 逐键读取白名单 + dump 归档路径 + 记录已启用的托管扩展
        # → 写 baseline/native.json、*.dconf、ubuntu-native/manifest.json（locked、strict_restore）
        # force=True 时把旧基线轮换成 .bak.<timestamp>

# gtk4_manager.py
class Gtk4Manager:
    def __init__(self, paths: AppPaths) -> None
    def managed_entries(self) -> tuple[Gtk4Entry, ...]
    def check_conflicts(self, assets: Gtk4Assets, source_root: Path) -> ValidationResult
    def stage_managed(self, staging_dir: Path) -> tuple[Gtk4Entry, ...]
        # 只移动「仍与追踪清单一致」的条目；被用户改动过的条目保留原位并给出警告
    def install(self, assets: Gtk4Assets, source_root: Path) -> tuple[Gtk4Entry, ...]
    def remove_installed(self, entries: Sequence[Gtk4Entry]) -> None   # 只删本次 install 创建的条目
    def restore_staged(self, staging_dir: Path, entries: Sequence[Gtk4Entry]) -> None
    def discard_staging(self, staging_dir: Path) -> None

# state_store.py
class StateStore:
    def load_state(self) -> AppState
    def save_state(self, state: AppState) -> None
    def save_snapshot(self, snapshot: RollbackSnapshot) -> None
    def load_snapshot(self) -> RollbackSnapshot          # 不存在 → NoSnapshotError
    def new_transaction_dir(self) -> Path

# switcher.py
class ThemeSwitcher:
    def __init__(self, paths, adapter, store, baseline, gtk4, state) -> None
    def plan(self, profile_id: str, options: SwitchOptions) -> SwitchPlan   # 纯读
    def apply(self, profile_id: str, options: SwitchOptions) -> SwitchReport
    def rollback_last(self) -> SwitchReport

# service.py —— CLI/UI 唯一入口
class ThemeCraftService:
    @classmethod
    def create_default(cls) -> "ThemeCraftService"     # 唯一组装真实 adapter 的地方
    def list_profiles(self) -> list[ProfileSummary]
    def get_status(self) -> StatusReport
    def backup_native(self, *, force: bool = False) -> NativeBaseline
    def apply_profile(self, profile_id: str, options: SwitchOptions) -> SwitchReport
    def save_profile(self, profile_id: str, *, name: str | None, description: str,
                     update: bool = False) -> ThemeProfile
    def delete_profile(self, profile_id: str) -> DeleteReport
        # 是当前激活方案 → 先 apply(ubuntu-native)，成功后再删除
    def rollback(self) -> SwitchReport

# store_api.py（二期接口）
class ThemeStoreProvider(Protocol):
    def search(self, query: str, *, page: int = 1) -> Sequence[StoreItem]: ...
    def fetch_details(self, item_id: str) -> StoreItem: ...
    def download(self, item_id: str, destination: Path) -> Path: ...
class NullStoreProvider: ...   # 第一期：返回空结果，界面显示「即将推出」
```

### 5.4 事务式切换引擎

```mermaid
sequenceDiagram
    participant S as ThemeSwitcher
    participant A as SystemAdapter
    participant G as Gtk4Manager
    participant T as StateStore
    S->>S: 1. 预检（ID/manifest/冲突/基线/扩展安装情况）→ SwitchPlan
    alt dry_run
        S-->>S: 直接返回 SwitchReport(plan)，零写入
    end
    S->>T: 加 exclusive_lock；必要时自动捕获原生基线
    S->>T: 2. save_snapshot(当前白名单键值 + 已启用的托管扩展 + GTK4 条目)
    S->>A: 3. disable 托管池中「已安装且已启用」的扩展（池外扩展一律不碰）
    S->>G: 4. stage_managed → install 目标 GTK4 资产
    S->>A: 5. write/reset 所选组件的外观键
    S->>A: 6. enable 目标方案中「已安装」的扩展
    S->>T: 7. commit：更新 state.json，丢弃暂存区
    Note over S: 任一步抛异常 → 按撤销栈逆序回滚 → 抛 SwitchFailedError
```

- **计划与执行分离**：`plan()` 只读取，生成 `PlannedAction` 序列；`apply()` 逐个执行，每成功一步就把对应的 undo 闭包压入撤销栈。dry-run 返回的计划和真实执行的计划完全相同。
- **局部切换**：没选 `EXTENSIONS` 时跳过第 3、6 步；没选 `THEME` 时跳过第 4 步；第 5 步只写所选组件的键。
- **回滚**：逆序执行撤销栈（重新启用之前启用的托管扩展、删除新装的 GTK4 条目并恢复暂存条目、把键值恢复成快照值或 reset）。每个 undo 独立 try，失败会收集起来，继续执行剩下的 undo，最后抛 `RollbackFailedError`。快照已持久化，用户可以再执行 `theme-craft rollback` 重试。
- **`rollback` 命令**：读取 `rollback/last.json`，把系统恢复到上一次切换前的状态。

---

## 6. CLI 设计（`theme-craft`）

```text
theme-craft [--format {text,json}] [--version] <command>
  list
  status
  backup-native [--force]
  apply <id> [--dry-run] [--only theme,icons,cursor,wallpaper,fonts,layout,extensions]
  save <id> [--name NAME] [--description TEXT] [--update]
  delete <id> [--yes]
  rollback
  gui                                   # 惰性导入 ui，启动 GTK4 窗口（见决策点）
```

- `main(argv: Sequence[str] | None = None, service_factory: Callable[[], ThemeCraftService] = ...) -> int`：测试可以注入 Fake 服务。
- JSON 输出格式：`{"ok": true, "command": "apply", "data": {...}}` / `{"ok": false, "error": {"type": "ProfileLockedError", "message": "...", "rolled_back": true}}`。
- 退出码：`0` 成功 · `1` 一般错误 · `2` 参数错误（argparse） · `3` 校验 / 安全 / 锁定错误 · `4` 切换失败但已回滚 · `5` 回滚失败（严重）。

## 7. GTK4 骨架（`ui/`）

- `ThemeCraftApplication(Adw.Application)`，`application_id` 待确认（见决策点）。
- `MainWindow(Adw.ApplicationWindow)`：`Adw.ToolbarView` + `Adw.HeaderBar`，标题区放 `Adw.ViewSwitcher`，内容区是 `Adw.ViewStack`，共三页：
  1. **我的方案**：`Adw.PreferencesPage` → `Adw.PreferencesGroup`，每个方案一行 `Adw.ActionRow`，标出「当前」和「锁定」状态；数据来自 `presenters.build_profile_rows(service)`。没有方案时显示 `Adw.StatusPage` 引导用户执行 `backup-native`。第一期**只读展示**。
  2. **主题商店**：`Adw.StatusPage` 占位，构造时注入 `ThemeStoreProvider`（默认是 `NullStoreProvider`）。
  3. **导入与安全**：`Adw.StatusPage`，并列出 `constants` 里的安全红线。
- 启动方式：`theme-craft gui` 或 `python -m theme_craft.ui`。

---

## 8. 测试用例清单（约 75 个）

**全局隔离**（`conftest.py`，autouse）：`HOME`、`XDG_CONFIG_HOME`、`XDG_DATA_HOME`、`XDG_STATE_HOME` → `tmp_path`；用 monkeypatch 替换 `theme_craft.adapters.runner.subprocess.run`，一旦调用就抛 `RealSystemAccessError`；同时删除 `DBUS_SESSION_BUS_ADDRESS`。`FakeSystemAdapter` 在内存中模拟设置值和扩展状态，记录所有**写操作调用日志**，并支持按方法名 + 目标注入故障。

用户要求的 5 类必测项标注为 ①–⑤。

### test_models.py
| ID | 用例 |
|---|---|
| M-01 | 只有警告时 `ValidationResult.is_valid` 为 True；有任一错误即为 False |
| M-02 | `merge()` 保持问题顺序；`raise_if_invalid()` 抛 `ValidationError` |
| M-03 | `SwitchOptions` 默认选中全部组件，且 dry_run=False |
| M-04 | `ThemeComponent` 能从 `"theme,icons"` 解析；未知名称报错 |
| M-05 | 冻结的数据类不可修改 |

### test_validation.py ④
| ID | 用例 |
|---|---|
| V-01 | 合法 ID 通过（参数化：`mac-light`、`a`、`theme2`…） |
| V-02 | 非法 ID 被拒（参数化：`../etc`、`..`、`a/b`、`/abs`、空串、`UPPER`、`a b`、`a.b`、`-x`、`x-`、65 字符、`a\x00b`、`~`、中文） |
| V-03 | 方案目录是指向根目录外的符号链接 → 被拒 |
| V-04 | `gtk4.source_dir` 为 `../x` 或绝对路径 → 被拒 |
| V-05 | 资产目录内有符号链接逃逸到方案目录外 → 被拒 |
| V-06 | 壁纸相对路径越界、`http://` URI → 被拒；`file://` 绝对 URI 通过 |

### test_manifest.py
| ID | 用例 |
|---|---|
| MF-01 | 序列化 ↔ 解析往返相等 |
| MF-02 | 出现未知字段（`scripts`、`post_install`、`exec`）→ 错误（声明式约束） |
| MF-03 | 类型错误会报告具体字段路径 |
| MF-04 | 不支持的 `schema_version` → 错误 |
| MF-05 | `extensions` 含池外 uuid → 错误 ① |
| MF-06 | `id` 与目录名不一致 → 错误 |
| MF-07 | 超过大小上限 / 非法 JSON → `ManifestError` |
| MF-08 | 枚举值（color_scheme、dock position）非法 → 错误 |
| MF-09 | `desired_settings` 只包含所选组件的键；`strict_restore` 下 null 值映射为 reset |

### test_safety.py
| ID | 用例 |
|---|---|
| S-01 | 白名单键与黑名单前缀、黑名单键零交集 |
| S-02 | `ensure_key_allowed` 拒绝 `text-scaling-factor`、输入法、快捷键、代理等键 |
| S-03 | `MANAGED_EXTENSIONS` 中 uuid 唯一且格式合法，且不含 `ding`、`appindicators` |
| S-04 | 静态扫描 `src/`：不存在 `shell=True`、`os.system`、`os.popen`、`sudo`、`eval(`、`exec(`、`GTK_THEME`、`environment.d` |
| S-05 | 隔离护栏生效：测试中调用真实 runner 会抛 `RealSystemAccessError` |
| S-06 | AST 扫描：`src/` 中不存在裸 `except:` |

### test_gvariant.py
| ID | 用例 |
|---|---|
| G-01 | 含引号、反斜杠的字符串能正确格式化 |
| G-02 | 能解析 `'Yaru'`、`uint32 48`、`true`、`0.5`、空 dconf 输出 → None |
| G-03 | 各类型往返一致 |

### test_gnome_adapter.py（FakeCommandRunner）
| ID | 用例 |
|---|---|
| A-01 | `SubprocessRunner` 调用 `subprocess.run` 时，argv 是 list 且 `shell=False`，并带有 timeout（用 monkeypatch 捕获 kwargs） |
| A-02 | gsettings set 的 argv 与预期完全一致 |
| A-03 | dconf 后端键使用 `dconf write` / `dconf reset` |
| A-04 | 写黑名单键 → 在任何命令执行**之前**就抛 `SafetyViolationError` |
| A-05 | 非法 uuid（`--help`、`a;rm -rf`、`x@y z`）→ 被拒，且不执行命令 |
| A-06 | 非零退出码 → `CommandFailedError`；命令不存在 → `CommandNotFoundError`；超时 → `CommandTimeoutError` |
| A-07 | `GNOME Shell 50.1` 解析为 `"50.1"`；命令失败时返回 None |
| A-08 | 能解析 `gnome-extensions list --enabled` 的多行输出 |

### test_backup.py
| ID | 用例 |
|---|---|
| B-01 | `capture` 写出 `native.json` 和 `ubuntu-native/manifest.json`（locked、strict_restore） |
| B-02 | 只读取白名单键；只 dump 归档白名单路径（通过调用日志断言） |
| B-03 | 只记录**托管池内**已启用的扩展，日常扩展不入基线 ① |
| B-04 | 基线已存在时不加 force → `BaselineExistsError`；加 force → 旧基线轮换成 `.bak` |
| B-05 | 基线文件中不出现任何黑名单键 |
| B-06 | 捕获过程中没有任何写系统设置的调用 |

### test_gtk4_manager.py
| ID | 用例 |
|---|---|
| K-01 | symlink 模式：创建链接并写入追踪清单 |
| K-02 | copy 模式：复制文件并记录 sha256 |
| K-03 | 清理时只处理追踪条目；无关用户文件（`settings.ini`、`my.css`）原样保留 |
| K-04 | 目标位置已有非托管的 `gtk.css` → `Gtk4ConflictError`，且不做任何改动 |
| K-05 | 追踪条目被用户改过（哈希不符或链接被改指向）→ 不删除，只给警告 |
| K-06 | stage → restore 后文件树与之前逐字节一致 |
| K-07 | 不会写到 `gtk4_config_dir` 以外；不创建 `environment.d` |
| K-08 | 方案声明的资产缺失 → 预检报错 |

### test_profile_store.py ②④
| ID | 用例 |
|---|---|
| P-01 | 列表排序时原生方案排第一；损坏的 manifest 照样列出并标记 invalid，不会导致崩溃 |
| P-02 | `load` 成功；不存在 → `ProfileNotFoundError` |
| P-03 | `create` 新方案；已存在 → `ProfileExistsError` |
| P-04 | `update` 刷新 `updated_at`，保留 `created_at` |
| P-05 | `delete` 删除整个方案目录 |
| P-06 | 删除 `ubuntu-native` → `ProfileLockedError`，文件完好 ② |
| P-07 | 对 `ubuntu-native` 执行 `create`/`update` → `ProfileLockedError` ② |
| P-08 | 原生 manifest 被篡改为 `locked:false`，依然视为锁定 ② |
| P-09 | `load`/`create`/`delete` 传入穿越 ID 均被拒，根目录外的诱饵文件不受影响 ④ |
| P-10 | 原子写入中途失败时，旧 manifest 完好 |

### test_switcher.py ①③⑤
| ID | 用例 |
|---|---|
| W-01 | 正常路径的调用顺序：快照 → 禁用 → GTK4 → 写键 → 启用 → 提交 |
| W-02 | 日常扩展（如 `clipboard-indicator@tudmotu.com`）在切换前后状态不变，且全程零调用 ① |
| W-03 | 只禁用托管池中「已启用」的扩展；已安装但未启用的不调用 ① |
| W-04 | 只启用目标方案中**已安装**的扩展；未安装的给出警告并跳过 ① |
| W-05 | `--only icons` 只写 `icon-theme`，不产生扩展和 GTK4 动作 |
| W-06 | `--only layout` 只写 button-layout 和 dock 相关键 |
| W-07 | 参数化：在禁用、GTK4 安装、写键、启用四个步骤分别注入故障 → 系统设置、扩展状态、GTK4 文件树、state.json 全部恢复原状，并抛 `SwitchFailedError`（step 正确，`__cause__` 保留）③ |
| W-08 | 在第 N 个键写入失败时，前 N−1 个已写入的键被恢复 ③ |
| W-09 | 回滚本身也失败 → `RollbackFailedError`，同时包含两类错误，快照仍保留在磁盘上 ③ |
| W-10 | dry-run：零写操作调用、`tmp_path` 文件树哈希不变、不写 state、计划与真实执行的动作序列一致 ⑤ |
| W-11 | dry-run 且无基线：计划中包含 `CAPTURE_BASELINE`，但不写任何文件 ⑤ |
| W-12 | 第一次真实切换会自动捕获基线 |
| W-13 | 非法 / 穿越 ID 在任何副作用发生前就被拒绝 ④ |
| W-14 | `rollback_last` 恢复上一次快照；没有快照 → `NoSnapshotError` |
| W-15 | 进程锁被占用 → `SwitchInProgressError` |
| W-16 | 不支持的键（例如老版本 GNOME 的 `accent-color`）被跳过并给出警告 |
| W-17 | 切回原生方案（strict_restore）时，未设置的 dconf 键会被 reset |

### test_service.py
| ID | 用例 |
|---|---|
| SV-01 | 删除当前激活方案：先切回 `ubuntu-native`，再删除（通过调用顺序断言） |
| SV-02 | 删除激活方案但没有原生基线 → 报错，方案保留 |
| SV-03 | `save_profile` 快照只记录托管池扩展，不记录日常扩展 |
| SV-04 | 对 `ubuntu-native` 执行 `save_profile` → `ProfileLockedError` ② |
| SV-05 | `get_status` 汇总的字段正确 |

### test_cli.py
| ID | 用例 |
|---|---|
| C-01 | `--format json list` 输出合法的 JSON 外壳 |
| C-02 | 文本输出可读（包含方案名和「当前」「锁定」标记） |
| C-03 | `apply x --dry-run`：退出码 0，无副作用 ⑤ |
| C-04 | `delete ubuntu-native --yes`：退出码 3 ② |
| C-05 | `apply ../etc`：退出码 3 ④ |
| C-06 | 切换失败：退出码 4，JSON 中 `rolled_back: true` ③ |
| C-07 | 未知子命令或非法 `--only`：退出码 2 |
| C-08 | `--version` 输出版本号 |
| C-09 | 非交互模式下执行 `delete` 且不带 `--yes` → 拒绝 |

### test_ui_presenters.py
| ID | 用例 |
|---|---|
| U-01 | `build_profile_rows` 标出激活和锁定状态，原生方案排第一 |
| U-02 | 方案库为空时返回空状态文案 |
| U-03 | `NullStoreProvider` 返回空结果 |
| U-04 | （没有 `gi` 时自动 skip）`ui.window` 可以导入，但不创建窗口、不连接显示 |

---

## 9. 工程配置要点

- **pyproject.toml**：构建后端用 setuptools，`requires-python = ">=3.10"`，许可证 `GPL-3.0-or-later`，**运行期依赖为空**；`[project.optional-dependencies] dev = ["ruff>=0.8", "pytest>=8"]`；入口 `theme-craft = "theme_craft.cli.main:main"`。
- **ruff**：`line-length = 79`，`target-version = "py310"`；`select = ["E","W","F","I","N","D","UP","B","C90","ANN","S","SIM","RUF","PL","PTH","BLE","TRY","RET"]`；`mccabe.max-complexity = 8`；`pydocstyle.convention = "google"`。`runner.py` 的 S603 用逐行 `# noqa` 并附理由；`tests/` 豁免 `S101`（assert）、`D103`、`PLR2004`。
- **pytest**：`testpaths = ["tests"]`，`addopts = "-ra --strict-markers --strict-config"`，`filterwarnings = ["error"]`。
- **CI**：`ubuntu-latest`，Python 3.10 / 3.12 / 3.13 / 3.14 矩阵；`pip install -e .[dev]` → `ruff check src tests` → `ruff format --check src tests` → `pytest -v`（CI 中没有 `gi`，UI 测试会自动 skip）。
- **AGENTS.md**：目录边界与依赖方向、CS50 三维度规范、安全红线清单、新增外观键或扩展的流程（先改 constants、再补测试）、二期约定（`ThemeStoreProvider` 实现、安全的 tar 解压与 sha256 校验、GUI 应用方案、`.deb` 打包、gettext 国际化）。

## 10. 批准后的执行步骤

1. 创建所有工程文件与源码（按上面的目录树）。
2. `python3 -m venv --system-site-packages .venv`
3. `.venv/bin/pip install -e ".[dev]"`（需要联网拉取 ruff、pytest 和构建依赖；**一旦失败就暂停并提示你配置代理**）。
4. `.venv/bin/ruff check src tests` · `.venv/bin/ruff format --check src tests` · `.venv/bin/pytest -v`，有问题就修，直到 100% 通过。
5. 用临时 `XDG_*` 目录做只读试运行：`list`、`status`、`backup-native`（只写进临时目录）、`apply ubuntu-native --dry-run --format json`。这一步只会**读取**真实 gsettings，不会修改桌面，也不会写真实的 `~/.config`。
6. 汇报结果和试运行命令。**不做** `git commit`（除非你要求）。

---

## 11. 已确认的决策

1. **GUI 启动方式**：`theme-craft gui` 子命令 + `python -m theme_craft.ui`。
2. **GTK4 冲突策略**：发现非托管文件时直接中止并提示，不移动也不覆盖。
3. **托管扩展池**：纳入 `ubuntu-dock@ubuntu.com`；排除 `ding@rastersoft.com` 和托盘扩展；UUID 修正为 `dash-to-panel@jderose9.github.io`；新增 `tilingshell@ferrarodomenico.com`（为分屏方案预留）。
4. **自动基线**：首次真实 `apply` 前自动捕获原生基线。
5. **Python 下限**：`>=3.10`；CI 矩阵为 3.10 / 3.12 / 3.13 / 3.14。
6. **元数据**：作者和版权署名为 `bakaLeo`，邮箱使用 GitHub noreply 占位；App ID 为 `io.github.theme_craft.ThemeCraft`。
7. **`delete` 确认方式**：在 TTY 中交互确认，非交互模式必须带 `--yes`。
