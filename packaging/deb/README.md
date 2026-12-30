# Debian / Ubuntu `.deb` 打包模板说明（Phase 2）

本目录包含面向 Ubuntu 24.04 LTS / 26.04 LTS 的 Debian 原生打包占位模板（`debian/*.in`）。

## 第一期约定

第一期仅提供模板定义，不在开发机上执行安装或修改系统目录。所有模板变量在第二期构建脚本中渲染：

| 占位符 | 含义与示例值 |
|---|---|
| `@VERSION@` | `pyproject.toml` 中的项目版本号（例如 `0.1.0`） |
| `@DISTRO@` | 目标 Ubuntu 发行版代号（例如 `resolute` / `noble`） |
| `@DATE@` | RFC 2822 构建时间戳（`date -R` 输出） |
| `@BINDIR@` | 可执行文件安装目录（Debian 包中固定渲染为 `/usr/bin`） |

## 第二期构建流程概览

1. 将 `debian/*.in` 渲染至临时构建工作区的 `debian/` 目录（去除 `.in` 后缀），并将 `rules` 设为可执行（`chmod 0755 debian/rules`）。
2. 将 `packaging/desktop/io.github.theme_craft.ThemeCraft.desktop.in` 中的 `@BINDIR@` 替换为 `/usr/bin`，输出至 `/usr/share/applications/io.github.theme_craft.ThemeCraft.desktop`。
3. 使用 `dpkg-buildpackage -us -uc -b` 构建 `theme-craft_<version>-1_all.deb`。
