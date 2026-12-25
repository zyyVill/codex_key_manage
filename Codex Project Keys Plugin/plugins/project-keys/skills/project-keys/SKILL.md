---
name: project-keys
description: Open the standalone right-side Codex project Key manager or inspect connection status. Use for separate API keys or Base URLs by project, with blank fields inheriting CC Switch.
---

Use this plugin's `open_manager` tool when the user wants to configure project keys. It opens the existing native manager on the right side of the screen. Use `list_projects` or `connection_status` for read-only checks.

The manager discovers Codex projects and stores project credentials outside project source. Do not request keys in chat, read raw credentials into the conversation, or put keys in tool arguments. This plugin has no MCP tool for returning or setting secret values; users enter them directly in the manager.

Only project overrides are managed here. On this Mac, blank Key and Base URL fields inherit CC Switch's currently selected Codex provider. A filled project field takes priority for that field. Do not add another default-key editor or write CC Switch's database. Remote projects inherit their server's Codex defaults; do not silently copy the Mac Key to a server.

The plugin opens the manager beside Codex, separate from Codex's native Settings menu. A local background routing service still applies project credentials because project `.codex/config.toml` provider settings are filtered by this Codex version. Do not restart Codex app-server to configure credentials. Preserve project overrides and hooks.

If tools are unavailable immediately after installation, ask the user to start a new chat and select this plugin. For model errors, inspect status before changing anything; never substitute another project's key.
