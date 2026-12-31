# Theme Craft

**Theme Craft** 是一款面向 Ubuntu（GNOME 桌面）的安全、事务式桌面主题管理与实时微调工具。

运行期零第三方 PyPI 依赖（仅使用 Python 3.10+ 标准库），图形界面基于系统发行版提供的 PyGObject（GTK 4 + Libadwaita 1），在严格白名单与事务回滚保护下实现主题切换、安全导包、视觉微调与托管扩展管理。

---

## 核心特性

- **四大图形工作区**：
  - **我的方案**：管理本地主题方案、锁定保护 `ubuntu-native` 原生基线、支持整套切换或按组件局部应用，缺失依赖扩展时提供一键修复入口。
  - **主题商店**：内置精选方案与 HTTPS 远程目录，支持独立 HTTP 代理配置、SHA-256 校验与无闪烁差异安装。
  - **导入与安全**：纯声明式 `.utheme.zip` 导出与只读安全预检（拒绝路径穿越、超限压缩比与非白名单扩展）。
  - **微调与扩展**：仿 TranslucentTB 分层视觉微调（200ms 防抖批量写入、不污染原方案 `manifest.json`）与 12 项白名单扩展生命周期管理。
- **原子 `dconf load` 防冻结**：实时微调按共同 `dconf` 目录前缀分组，经单次 `dconf load` 批量提交，避免高频逐键写入引发 GNOME Shell 50.1 Clutter 重排冻结。
- **15 秒防变砖倒计时**：切换至非原生方案后自动弹出 15 秒确认倒计时，超时未确认即自动按撤销栈逆序回滚至切换前快照。
- **安全模式（Safe Mode）**：提供独立轻量 `SafeModeWindow`，跳过商店与代理初始化，直达回滚、恢复 `ubuntu-native`、强制关闭用户扩展（`disable-user-extensions`）及脱敏崩溃日志开关。
- **XDG 环境一致性护栏**：真实执行托管扩展安装/卸载前自动核验 `XDG_DATA_HOME` 与 `state_dir` 是否与宿主机会话路径一致，防止沙箱或 Snap 拆分路径造成扩展漏载与账本脱节（测试隔离可显式设置 `THEME_CRAFT_ALLOW_ISOLATED_EXTENSIONS=1`）。
- **托管扩展互斥槽位与 Wayland 冷加载队列**：仅管理 12 项视觉外观与面板布局扩展；Dock 等同槽位扩展自动互斥停用；Wayland 下新安装但尚未被 GNOME Shell 识别的扩展自动进入 `pending_enable` 队列，重登后执行 `reconcile` 自动激活。

---

## 安装方式

### 方式一：通过 GitHub Releases `.deb` 安装（推荐）

从 [GitHub Releases](https://github.com/iambakaleo/theme-craft/releases) 下载对应版本的 `theme-craft_<version>_all.deb` 与 `SHA256SUMS`：

```bash
sha256sum -c SHA256SUMS --ignore-missing
sudo apt install ./theme-craft_1.0.0_all.deb
```

系统要求：Ubuntu 24.04 LTS / 26.04 LTS（GNOME Shell），依赖包（`python3`、`python3-gi`、`gir1.2-gtk-4.0`、`gir1.2-adw-1`、`dconf-cli`、`gsettings-desktop-schemas`、`gnome-shell`）将由 `apt` 自动补齐。

### 方式二：从源码 `.venv` 开发运行

使用 `--system-site-packages` 复用系统 PyGObject（`gi`）绑定：

```bash
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e ".[dev]"
```

可选注册纯用户态桌面图标与 `.utheme.zip` 双击关联（写入 `$XDG_DATA_HOME`，无需 `sudo`）：

```bash
.venv/bin/theme-craft desktop install
```

如需本地无 `sudo` 构建标准 `.deb` 包与 `.sha256` 校验文件：

```bash
.venv/bin/python packaging/build_deb.py --output-dir ./dist
```

---

## 常用 CLI 速查

> 所有命令均支持 `--format json` 输出机器可读结构化结果；涉及写入的操作大多提供 `--dry-run` 零副作用预演。

```bash
# 查看方案列表、系统状态与原生基线备份
theme-craft list
theme-craft status
theme-craft backup-native

# 事务式切换、局部组件切换、保存快照与回滚
theme-craft apply <id> --dry-run
theme-craft apply <id> --only theme,icons,cursor
theme-craft save <id> --name "我的主题"
theme-craft rollback

# 主题商店与本地包预检导包
theme-craft store list --query macos
theme-craft store install macos-glass --dry-run
theme-craft store config --proxy http://127.0.0.1:7890
theme-craft export <id> ./theme.utheme.zip --include-wallpaper
theme-craft import ./theme.utheme.zip --dry-run

# 仿 TranslucentTB 实时微调与覆盖层管理
theme-craft tweak status
theme-craft tweak preset clear
theme-craft tweak set dock.background-opacity=0.35 blur.panel-blur=true
theme-craft tweak commit          # 合入当前非锁定方案
theme-craft tweak save-as <new-id>
theme-craft tweak discard         # 按记录基线原子还原

# 托管扩展生命周期与 Wayland 待重登队列
theme-craft extensions status
theme-craft extensions plan <profile_id>
theme-craft extensions install <uuid> --yes
theme-craft extensions enable <uuid>
theme-craft extensions disable <uuid>
theme-craft extensions clean <uuid> --yes
theme-craft extensions reconcile

# 用户态桌面集成、脱敏崩溃日志与图形界面
theme-craft desktop status | install | uninstall
theme-craft crash-log status | enable | disable | clear
theme-craft gui [archive.utheme.zip]
theme-craft gui --safe-mode
```

---

## 安全边界与 Wayland 桌面应急说明

### 不可逾越的安全红线

- 绝不调用 `sudo`、`shell=True`、`os.system`、`eval`/`exec`；绝不写入 `GTK_THEME` 或修改 `environment.d` / `/etc/environment`。
- 绝不触碰屏幕分辨率、缩放比例（`text-scaling-factor` / `scaling-factor` / `cursor-size`）、输入法、快捷键、`mutter` 底层开关、网络代理及托管池之外的日常扩展（如 `ding`、`appindicators`）。
- 仅管理 `$XDG_CONFIG_HOME/gtk-4.0/`（或 `$THEME_CRAFT_GTK4_DIR`）中由 `gtk4-managed.json` 追踪的资产，存在未托管用户文件时立即报错中止，绝不覆盖。
- 真实桌面会话沙箱试跑时，**切勿覆写 `XDG_CONFIG_HOME`**（避免 `gsettings get/set` 读写分裂），请使用 `XDG_DATA_HOME`、`XDG_STATE_HOME` 与 `THEME_CRAFT_GTK4_DIR` 进行隔离。

### Wayland 桌面冻结 / 异常应急逃生

1. **安全模式启动**：在 GNOME 应用网格右键点击 **Theme Craft** 选择 **「安全模式启动」**，或在终端执行：
   ```bash
   theme-craft gui --safe-mode
   ```
   也可在命令行直接还原：`theme-craft rollback` 或 `theme-craft apply ubuntu-native`。
2. **Wayland 会话完全卡死时的 TTY 逃生**：
   - 按 `Ctrl + Alt + F3` 切换至虚拟终端并登录；
   - 优先尝试先压制全部用户扩展并切回原生：
     ```bash
     gsettings set org.gnome.shell disable-user-extensions true
     theme-craft apply ubuntu-native
     ```
   - 若 GNOME Shell 仍无响应，可强制重启会话（注意：Wayland 下该操作会结束当前图形会话及未保存窗口）：
     ```bash
     pkill -9 gnome-shell
     ```
   - 随后按 `Ctrl + Alt + F2`（或 `F1`）返回图形登录界面重新登录，并在终端中执行 `theme-craft gui --safe-mode` 检查与恢复。

---

## 开发门禁与文档

提交代码前需零告警通过以下四项门禁（详见 [`AGENTS.md`](AGENTS.md) 与 [`CHANGELOG.md`](CHANGELOG.md)）：

```bash
.venv/bin/python -m compileall -q src tests packaging
.venv/bin/ruff check src tests packaging
.venv/bin/ruff format --check src tests packaging
.venv/bin/pytest -v
```

## 许可证

本项目基于 [GNU General Public License v3.0 or later (GPL-3.0-or-later)](LICENSE) 开源发布。
