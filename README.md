# Codex Project Keys 1.5

在 macOS 上为 Codex 本机和 SSH 服务器项目管理模型、API 连接和网络路径。每台主机共用项目网关，各项目可单独指定模型、Key 和 Base URL。

## 构建

使用 macOS 13 或更新版本、Xcode 命令行工具、Python 3.11 或更新版本。请将两个目录保留在同一级。以下命令从仓库根目录执行。

```sh
python3 "Codex Project Keys/build.py"
python3 "Codex Project Keys Plugin/install.py" --prepare-only
open "Codex Project Keys/Codex Project Keys.app"
```

第二条命令仅在本机生成插件路径。若要在 Codex 中注册插件，请在构建后运行插件目录中的 `安装插件.command`。安装程序使用 Codex 随附的 Python 环境及 CLI。

## 使用

点击侧栏 Project Keys 旁的显示器图标，选择本机或服务器，在弹窗中开始初始化。服务器更新可能重启网关。初始化保留项目连接设置。测试连接、验证并保存及链路诊断可能产生模型调用费用。

- [管理器使用说明](Codex%20Project%20Keys/使用说明.md)
- [插件使用说明](Codex%20Project%20Keys%20Plugin/使用说明.md)

## 回归测试

构建并生成本机插件路径后执行。界面测试需要 Node.js 18 或更新版本，模拟网关测试需要回环端口。

```sh
(cd "Codex Project Keys/source" && python3 -B -m unittest discover && node test_ui.cjs && node test_ui.cjs --web)
(cd "Codex Project Keys Plugin" && python3 -B -m unittest test_web_ui.py test_plugin.py)
```

请勿提交本机生成的插件路径、凭据、服务配置或备份。原 Provider 的恢复文件可能包含敏感信息，由文件权限保护。
