# ⌘ Codex Project Keys 1.6.5

给 Mac 和 SSH 服务器上的 Codex 项目分别指定 API Key、模型、Base URL 和网络路径。同一主机共用一个网关，每个项目只填写需要单独设置的字段。其余字段沿用所在主机的默认配置。

![项目列表与连接设置，使用模拟数据](plugins/project-keys/assets/projects.png)

## 从 GitHub 安装

这是由 zyyVill 维护的 Codex 自建插件市场。需要 macOS 13 或更新版本、支持 `codex plugin` 的 Codex CLI、Git、Python 3.11+ 和 Xcode 命令行工具。启动器优先查找 Codex 自带的 Python，也支持 Homebrew 和系统 PATH。缺少 Swift 时可运行 `xcode-select --install`。

```sh
codex plugin marketplace add zyyVill/codex_key_manage --ref main
codex plugin add project-keys@zyyvill-tools
```

也可以下载仓库并运行根目录的 `安装插件.command`。它会从 GitHub 安装或更新 main 分支，注册前将已有的 Codex 配置备份到 Codex 目录下的 `backups/project-keys-plugin/`。备份可能含敏感信息，请妥善保管。

## 第一次打开

1. 在 Codex 的本机新对话中选择「项目 Key 管理」，输入「打开项目 Key 管理窗口」。也可以使用 `$project-keys`。
2. 首次打开会在本机编译并签名管理器，后续打开会复用已验证的版本。仅查询状态无需编译。
3. 在弹窗中选择主机，点击「开始初始化」。也可选「稍后设置」，以后从左侧 Project Keys 旁的显示器图标进入。所有已保存的 SSH 连接都会出现在列表中，零项目也可初始化。仅初始化成功的连接会出现在管理列表。旧版已运行网关的服务器可选择「验证已有网关并加入」，无需重新部署。
4. 选择项目，按需填写 Base URL 和 API Key。可直接点「读取模型」并搜索选择，确认后点击「验证并保存」，再到对应项目新建对话。测试、诊断和保存可能产生模型调用费用。

![首次打开时选择主机](plugins/project-keys/assets/setup.png)

**只在管理窗口中输入 Key。** 本机独立 Key 存入 macOS 钥匙串。远程项目使用服务器自己的默认连接，独立 Key 存在服务器用户私有目录。同一 SSH 用户的配置会共享。使用自定义地址前，请确认它可以接收所选凭据。

## 更新

先退出管理窗口，执行以下命令，再新建本机对话打开插件。

```sh
codex plugin marketplace upgrade zyyvill-tools
codex plugin add project-keys@zyyvill-tools
```

从旧版迁移前请阅读[插件使用说明](插件使用说明.md)。安装插件不会自动迁移运行中的网关。详细的路由规则、服务路径和恢复步骤见[管理器使用说明](plugins/project-keys/manager/使用说明.md)。

## 源码与测试

在仓库根目录运行 `/bin/sh plugins/project-keys/start.sh --open` 可直接构建并打开管理器。开发时可用 `codex plugin marketplace add "$PWD"` 在独立的 `CODEX_HOME` 注册本地市场，避免与 GitHub 同名市场冲突。

以下测试需要 Python 3.11+、Node.js 18+ 和本机回环端口，使用模拟凭据与测试服务。

```sh
python3 -B -m unittest discover
(cd plugins/project-keys/manager/source && python3 -B -m unittest discover && node test_ui.cjs && node test_ui.cjs --web)
```
