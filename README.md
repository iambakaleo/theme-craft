# Theme Craft

**Theme Craft** 是一款面向 Ubuntu（GNOME 桌面）的安全、事务式主题方案管理与切换工具。

项目运行期零第三方 PyPI 依赖（仅使用 Python 标准库），图形界面基于系统发行版提供的 PyGObject（GTK 4 + Libadwaita 1），所有切换操作均遵循严格的白名单边界与自动逆序回滚机制。

---

## 核心特性

- **原生基线锁定（`ubuntu-native`）**：首次切换前自动备份当前 Ubuntu 原生外观与已启用的托管扩展，并锁定 `ubuntu-native` 方案，随时可一键无损还原。
- **事务式切换与自动回滚**：将扩展停用、GTK4 资产暂存/部署、外观键写入与状态提交组织为原子事务；任一步骤失败即按撤销栈逆序自动回滚，并保留持久化快照支持 `theme-craft rollback`。
- **零副作用预演与局部切换**：`--dry-run` 与真实执行共用同一份 `SwitchPlan`，可精确查看每项变更；`--only` 支持仅切换主题、图标、光标、壁纸、字体、布局或扩展中的任意子集。
- **严格安全红线**：绝不使用 `sudo` 或 `shell=True`；绝不触碰分辨率、缩放比例、输入法、快捷键、网络代理及非托管日常扩展；绝不写入 `GTK_THEME` 环境变量或覆盖用户自有的 `~/.config/gtk-4.0` 文件。

---

## 架构概览

代码采用单向分层设计，表现层只通过 `ThemeCraftService` 门面访问核心能力：

```text
src/theme_craft/
├── errors.py          # 跨层异常体系（叶子模块）
├── models/            # 冻结数据类与枚举（方案、设置、切换计划、系统状态）
├── adapters/          # SystemAdapter 协议、GVariant 解析与 GnomeSystemAdapter
├── core/              # 白名单常量、XDG 路径、Manifest 校验、GTK4 资产追踪、事务切换引擎与 Service 门面
├── cli/               # 命令行入口（支持人类可读文本与机器可读 JSON 输出）
└── ui/                # GTK 4 / Libadwaita 1 图形界面骨架与纯 Python Presenters
```

### 运行期 XDG 数据布局

所有路径均遵循 XDG Base Directory 规范，可通过环境变量注入重定向：

| 用途 | 默认路径 |
|---|---|
| 方案仓库 | `$XDG_DATA_HOME/theme-craft/profiles/<id>/manifest.json` |
| 当前状态 | `$XDG_STATE_HOME/theme-craft/state.json` |
| 原生基线归档 | `$XDG_STATE_HOME/theme-craft/baseline/native.json` 及 `*.dconf` |
| 最近一次回滚快照 | `$XDG_STATE_HOME/theme-craft/rollback/last.json` |
| GTK4 托管追踪清单 | `$XDG_STATE_HOME/theme-craft/gtk4-managed.json` |
| 事务暂存与进程锁 | `$XDG_STATE_HOME/theme-craft/txn/`、`$XDG_STATE_HOME/theme-craft/lock` |
| GTK4 部署目标 | `$THEME_CRAFT_GTK4_DIR`（优先）或 `$XDG_CONFIG_HOME/gtk-4.0/`（唯一会写入的 `~/.config` 子目录） |

---

## 一键安装（即将推出）

> **第二期规划占位**：原生 `.deb` 安装包与 GitHub Releases 一键安装命令将在第二期正式发布时提供（打包模板已预置于 [`packaging/`](packaging/)）：
>
> ```bash
> # [Phase 2 占位 — 暂未发布]
> # sudo apt install ./theme-craft_<version>_all.deb
> ```
>
> 当前第一期请按下方的「本地开发指南」在虚拟环境中运行与体验。

---

## 本地开发指南

### 1. 系统依赖

- Ubuntu 24.04 LTS / 26.04 LTS（GNOME Shell 桌面环境）
- Python **3.10+**（已适配至 Python 3.14）
- 系统工具：`gsettings`、`dconf`、`gnome-extensions`
- GUI 运行可选依赖（系统包）：`python3-gi`、`gir1.2-gtk-4.0`、`gir1.2-adw-1`

### 2. 初始化开发环境

使用 `--system-site-packages` 创建虚拟环境，以便复用系统提供的 `gi`（PyGObject）绑定：

```bash
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e ".[dev]"
```

### 3. CLI 常用命令

```bash
# 查看已安装方案与当前系统状态
.venv/bin/theme-craft list
.venv/bin/theme-craft status
.venv/bin/theme-craft --format json status

# 捕获原生桌面基线（生成锁定的 ubuntu-native 方案）
.venv/bin/theme-craft backup-native

# 预演切换计划（零写入）或局部切换指定组件
.venv/bin/theme-craft apply ubuntu-native --dry-run
.venv/bin/theme-craft apply my-theme --only theme,icons,cursor

# 将当前桌面外观保存为新方案 / 删除方案 / 回滚上一次切换
.venv/bin/theme-craft save my-theme --name "我的主题" --description "当前桌面快照"
.venv/bin/theme-craft delete my-theme --yes
.venv/bin/theme-craft rollback

# 脱敏导出方案为 .utheme.zip / 只读安全预检 / 导入本地主题包
.venv/bin/theme-craft export my-theme ./my-theme.utheme.zip
.venv/bin/theme-craft import ./my-theme.utheme.zip --dry-run
.venv/bin/theme-craft import ./my-theme.utheme.zip --id my-theme-copy

# 启动 GTK4 / Libadwaita 图形界面
.venv/bin/theme-craft gui
# 或：.venv/bin/python -m theme_craft.ui
```

### 4. 安全沙箱试运行（不触碰真实 `~/.config/gtk-4.0` 与本地数据）

> **重要提示（GNOME / dconf 读写分裂陷阱）**：在真实 GNOME 桌面会话中试跑时，**切勿覆写 `XDG_CONFIG_HOME`**。因为 `gsettings get` 会从 `$XDG_CONFIG_HOME/dconf/user` 读取本地库，而 `gsettings set` 会经由会话 D-Bus 交由宿主机 `dconf-service` 写入真实 `~/.config/dconf/user`，覆写 `XDG_CONFIG_HOME` 会引发读写分裂并导致回滚或切回原生时被差量跳过。
>
> 请始终使用独立环境变量 `THEME_CRAFT_GTK4_DIR`（绝对路径）隔离 GTK4 部署目录，并搭配 `XDG_DATA_HOME` 与 `XDG_STATE_HOME`：

```bash
SANDBOX_DIR="$(mktemp -d)"
XDG_DATA_HOME="$SANDBOX_DIR/data" \
XDG_STATE_HOME="$SANDBOX_DIR/state" \
THEME_CRAFT_GTK4_DIR="$SANDBOX_DIR/gtk-4.0" \
.venv/bin/theme-craft status --format json
```

### 5. 静态检查与质量门禁

代码遵循 CS50 规范与严格 Ruff 规则（PEP 8、行宽 79、McCabe ≤ 8、完整类型注解、Google docstring）：

```bash
.venv/bin/python -m compileall -q src
.venv/bin/ruff check src
.venv/bin/ruff format --check src
```

更多目录边界、安全红线与扩展池规则请参阅 [`AGENTS.md`](AGENTS.md)。

---

## 许可证

本项目基于 [GNU General Public License v3.0 or later (GPL-3.0-or-later)](LICENSE) 授权发布。

Copyright (C) 2026 bakaLeo
