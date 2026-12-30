# Theme Craft 工程规范（AGENTS.md）

本文档定义了 `theme-craft` 仓库的架构边界、编码准则、安全红线、托管扩展池变更规则以及第二期演进约定。所有人类贡献者与 AI 编程助手在修改代码前必须严格遵守。

---

## 1. 目录边界与单向依赖

项目采用严格的单向分层架构：

```text
models/  <--  adapters/  <--  core/  <--  cli/ & ui/
(errors.py 与 core/constants.py 为跨层共享叶子模块)
```

- **`src/theme_craft/errors.py`（叶子模块）**：定义统一异常体系，**禁止**导入项目内任何其他模块。
- **`src/theme_craft/models/`**：纯数据层，全部使用 `@dataclass(frozen=True, slots=True)` 与 `str, Enum`，集合字段一律使用不可变容器（`tuple`、`frozenset`）。不依赖项目内除 `errors.py` 以外的模块。
- **`src/theme_craft/core/constants.py`（叶子模块）**：集中维护路径常量、外观键白名单、安全黑名单与托管扩展池。仅允许导入 `models` 与 `errors`。
- **`src/theme_craft/adapters/`**：外部系统交互隔离层。
  - `runner.py` 中的 `SubprocessRunner` 是全仓库**唯一**允许调用 `subprocess.run` 的位置（强制 `shell=False`、列表参数、显式超时、最小化环境变量）。
  - `gnome.py` 实现 `SystemAdapter` Protocol，只接受通过白名单与格式校验的参数。
- **`src/theme_craft/core/`**：核心领域与事务引擎（`backup`、`gtk4_manager`、`manifest`、`packager`、`profile_store`、`state_store`、`switcher`、`service`、`store_api`）。
  - `core/` 内部逻辑只依赖 `SystemAdapter` Protocol，**绝不**直接实例化 `GnomeSystemAdapter`；唯一的真实适配器组装点位于 `ThemeCraftService.create_default()`。
- **`src/theme_craft/cli/` 与 `src/theme_craft/ui/`**：表现层。
  - **严禁**直接导入或调用 `adapters/`，也**严禁**直接访问 `core/` 内部模块（如 `switcher`、`profile_store`、`gtk4_manager`、`backup`、`state_store`）；所有业务读写必须经由 `ThemeCraftService` 门面（以及 `ThemeStoreProvider` 商店协议）。
  - **`gi` 惰性导入约束**：`ui/` 是全仓库唯一允许导入 `gi`（PyGObject / GTK 4 / Libadwaita 1）的包，且必须在窗口/应用模块内延迟加载，确保无 GTK 依赖的 CI 环境可以正常导入 `theme_craft.cli` 与 `theme_craft.ui.presenters`。

---

## 2. CS50 代码质量规范

| 维度 | 强制要求 |
|---|---|
| **Correctness** | 切换全程采用事务 + 撤销栈逆序回滚；`manifest.json` 执行严格 schema 校验（未知键即拒绝，大小上限 256 KiB）；单元测试必须在完全隔离的环境中运行。 |
| **Design** | 通过 `Protocol` 实现依赖注入；`plan()`（纯读）与 `apply()` 共享同一套 `SwitchPlan`，保证 `--dry-run` 与真实执行的动作序列完全一致且零副作用。 |
| **Style** | 严格遵守 PEP 8，最大行宽 **79** 字符；McCabe 圈复杂度 **≤ 8**；全部函数与方法具备完整类型注解与 Google 风格 docstring；函数保持短小单一职责；**严禁**裸 `except:` 或吞掉异常。 |

提交前必须确保以下命令 100% 零告警通过：

```bash
.venv/bin/python -m compileall -q src
.venv/bin/ruff check src
.venv/bin/ruff format --check src
```

（若包含测试变更，还须通过 `.venv/bin/ruff check tests`、`.venv/bin/ruff format --check tests` 与 `.venv/bin/pytest -v`。）

---

## 3. 安全红线（不可逾越）

以下红线同时固化在 `core/constants.py` 与安全测试中，任何改动均不得违背：

1. **禁止提权与危险调用**：严禁使用 `sudo`、`shell=True`、`os.system`、`os.popen`、`eval`、`exec`。
2. **外观键白名单与硬编码黑名单**：
   - 只允许读写 `APPEARANCE_KEYS` 中显式登记的外观键。
   - 分辨率、缩放（`text-scaling-factor`、`scaling-factor`、`cursor-size`）、输入法（`input-sources`、`ibus`）、快捷键（`keybindings`、`media-keys`）、窗口合成器底层（`mutter`）、外设（`peripherals`）、网络与代理（`proxy`、`nm-applet`）均在黑名单中，由 `core` 与 `adapters` 双重拦截。
   - `/org/gnome/desktop/interface/` 混有缩放相关键，**严禁**对该路径做整路径 `dconf dump` 或 `dconf load`。
3. **扩展托管池边界**：只允许读取与启停 `MANAGED_EXTENSIONS` 池内的扩展；池外的日常扩展（桌面图标、托盘、剪贴板、系统监视器等）一律不得触碰，`manifest.json` 引用池外扩展直接判定校验失败。
4. **GTK4 资产安全**：
   - `$XDG_CONFIG_HOME/gtk-4.0/`（或由 `$THEME_CRAFT_GTK4_DIR` 显式指定的隔离目录）是唯一允许写入的 GTK4 配置目标，且只管理 `gtk4-managed.json` 追踪清单中登记的条目。
   - 若目标位置已存在非托管的同名用户文件，必须立即抛出 `Gtk4ConflictError` 中止，不覆盖也不挪动。
   - 若追踪条目被用户手动修改（哈希或软链目标不一致），卸载/暂存时保留原位并产生警告，绝不静默删除。
   - 严禁写入 `GTK_THEME` 环境变量，严禁修改 `environment.d`、`~/.profile` 或 `/etc/environment`。
5. **纯声明式 Manifest 与防路径穿越**：
   - `manifest.json` 仅承载静态配置数据，绝不执行任何外部脚本；出现 `scripts`、`post_install` 等未知字段一律报错拒绝。
   - 方案 ID、壁纸相对路径、`gtk4.source_dir` 与资产条目（含跟随软链后的真实路径）必须通过 `resolve_inside` 校验，严禁逃逸出对应根目录。
6. **原生方案锁定保护**：`ubuntu-native` 属于硬编码锁定方案（`LOCKED_PROFILE_IDS`），即使磁盘 manifest 被手工篡改 `locked: false` 也不可删除或通过 `save` 覆盖；删除当前激活方案前必须先自动回退至 `ubuntu-native`。
7. **宿主机桌面保护与真机沙箱隔离规范**：
   - 开发调试与自动化测试期间，严禁在未隔离目录的情况下对开发者真实 Ubuntu 会话执行写入命令；单元测试必须拦截真实 `subprocess.run` 并清理 `DBUS_SESSION_BUS_ADDRESS` 与 `THEME_CRAFT_GTK4_DIR`。
   - **GNOME / dconf 读写分裂陷阱（严禁在真机调试时覆写 `XDG_CONFIG_HOME`）**：在真实 GNOME 桌面会话中，`gsettings get` / `dconf read` 从本地 `$XDG_CONFIG_HOME/dconf/user` 读取配置，而 `gsettings set` / `dconf write` 则通过会话 D-Bus 请求宿主机 `dconf-service` 写入真实 `~/.config/dconf/user`。一旦覆写 `XDG_CONFIG_HOME`，将导致读取侧看到空库默认值、写入侧改写宿主机真实桌面，进而造成差量规划与回滚失效。
   - **正确真机沙箱试跑方式**：保持 `XDG_CONFIG_HOME` 不变，仅重定向 `XDG_DATA_HOME`、`XDG_STATE_HOME` 与 `THEME_CRAFT_GTK4_DIR`（均须为绝对路径）：
     ```bash
     SANDBOX_DIR="$(mktemp -d)"
     XDG_DATA_HOME="$SANDBOX_DIR/data" \
     XDG_STATE_HOME="$SANDBOX_DIR/state" \
     THEME_CRAFT_GTK4_DIR="$SANDBOX_DIR/gtk-4.0" \
     .venv/bin/theme-craft status --format json
     ```

---

## 4. 托管扩展池与白名单变更规则

### 4.1 当前托管扩展池（12 项）

- Dock / 面板：`ubuntu-dock@ubuntu.com`、`dash-to-dock@micxgx.gmail.com`、`dash-to-panel@jderose9.github.io`
- 平铺布局：`tilingshell@ferrarodomenico.com`
- Shell 主题与视觉特效：`user-theme@gnome-shell-extensions.gcampax.github.com`、`blur-my-shell@aunetx`、`rounded-window-corners@fxgn`、`burn-my-windows@schneegans.github.com`、`compiz-windows-effect@hermes83.github.com`
- 菜单与外观微调：`arcmenu@arcmenu.com`、`logomenu@aryan_k`、`just-perfection-desktop@just-perfection`

**刻意排除（严禁加入托管池）**：`ding@rastersoft.com`（桌面图标）、`ubuntu-appindicators@ubuntu.com`（系统托盘）及各类输入增强、剪贴板、硬件状态监控扩展。

### 4.2 新增外观键或托管扩展的流程

1. 评估安全性：确认目标键或扩展仅影响视觉外观/面板布局，不涉及缩放、无障碍、输入法、快捷键或系统功能。
2. 修改 `src/theme_craft/core/constants.py`：在 `APPEARANCE_KEYS` 或 `MANAGED_EXTENSIONS` 中登记，确认与 `FORBIDDEN_DCONF_PREFIXES` / `FORBIDDEN_KEYS` 零交集。
3. 若新增外观键：同步更新 `models/settings.py`、`core/settings_map.py` 与 `core/manifest.py` 的序列化/反序列化字段白名单。
4. 补齐对应的安全断言测试与 manifest 往返测试。

---

## 5. 第二期（Phase 2）演进约定

第一期已为二期功能预留了稳定的协议边界与目录占位，二期开发须遵循以下约定：

1. **在线主题商店（`ThemeStoreProvider`）**：
   - 在独立模块中实现 `core/store_api.py` 定义的 `ThemeStoreProvider` 协议，并通过 `ThemeCraftService` 注入，保持第一期 `NullStoreProvider` 作为离线回退。
   - 网络请求只允许使用 `https://`；下载产物只能落入调用方传入的临时隔离目录，必须先校验 `sha256` 再解包。
2. **主题归档安全解包与本地导入**：
   - 解包 `.tar.gz` / `.tar.zst` / `.zip` 时必须逐条目做成员检查：拒绝绝对路径、拒绝 `..` 段、拒绝块设备/特殊文件、拒绝指向方案目录外部的软硬链接（防范 Tar Slip）。
   - 解包后必须先通过 `manifest.py` 与 `gtk4_manager.py` 全量校验，再原子移入 `$XDG_DATA_HOME/theme-craft/profiles/<id>/`，全程不执行包内任何脚本或可执行文件。
3. **GUI 交互增强**：
   - 在 `ui/pages/` 三页骨架上增量扩展方案一键应用、局部组件勾选弹窗、回滚确认与在线商店浏览，所有状态变更仍须经由 `ThemeCraftService` 与 `ui/presenters.py`，不得把业务逻辑塞进 GTK 控件回调。
4. **`.deb` 打包与国际化**：
   - 基于 `packaging/desktop/`、`packaging/icons/` 与 `packaging/deb/debian/*.in` 模板渲染正式构建文件，填充 `@BINDIR@`、`@VERSION@` 等占位符。
   - 用户可见字符串预留 `gettext` 提取边界，同时保证 `--format json` 的机器可读字段名向后兼容。
