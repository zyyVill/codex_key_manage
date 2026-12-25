---
name: project-keys
description: 在 Mac 打开项目 Key 管理器，查看 Codex 项目的独立连接和默认来源，或指导首次环境初始化。
---

Use this plugin's open_manager for setup or when the user requests the manager.
On first open, the plugin checks macOS, Python and Swift, then builds a local
window. Explain any setup error returned by the tool. On a new machine, tell
the user to choose a host in the initialization dialog and start only when
ready. Never start a gateway or change connections just to demonstrate setup.

Use list_projects or connection_status for read-only questions. A remote
project without loaded details is unknown, not necessarily using defaults.
Never ask for keys in chat or pass them to tools. Keys are entered only in
the window. Local projects inherit CC Switch or Codex defaults; remote
projects inherit their own host defaults. Do not copy credentials across hosts.
