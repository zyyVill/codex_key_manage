#!/usr/bin/env python3
"""Register this local marketplace and plugin, preserving other user settings."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import tomllib

ROOT = Path(__file__).resolve().parent
PLUGIN = ROOT / 'plugins/project-keys'
CLI = Path('/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex')


def prepare():
    manager = ROOT.parent / 'Codex Project Keys'
    app = manager / 'Codex Project Keys.app'
    if not (app / 'Contents/MacOS/ProjectKeys').is_file():
        raise RuntimeError('请将插件目录与 Codex Project Keys 目录放在一起。')
    paths = {'app': str(app), 'source': str(app / 'Contents/Resources/source')}
    (PLUGIN / 'manager.json').write_text(json.dumps(paths, ensure_ascii=False, indent=2) + '\n')
    mcp = {'mcpServers': {'project_keys': {'command': sys.executable, 'args': [str(PLUGIN / 'server.py')],
            'cwd': str(PLUGIN), 'env': {'PYTHONDONTWRITEBYTECODE': '1'},
            'startup_timeout_sec': 15, 'tool_timeout_sec': 30}}}
    (PLUGIN / '.mcp.json').write_text(json.dumps(mcp, ensure_ascii=False, indent=2) + '\n')


def main():
    prepare()
    if '--prepare-only' in sys.argv:
        print('插件路径已配置。')
        return
    codex_home = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex')))
    config = codex_home / 'config.toml'
    previous = config.read_bytes() if config.exists() else b''
    if previous:
        backup = codex_home / 'backups/project-keys-plugin' / (str(time.time_ns()) + '.toml')
        backup.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        backup.write_bytes(previous); backup.chmod(0o600)
    for args in (['plugin', 'marketplace', 'add', str(ROOT), '--json'],
                 ['plugin', 'add', 'project-keys@zhouyue-local', '--json']):
        result = subprocess.run([str(CLI), *args], capture_output=True, timeout=90)
        if result.returncode:
            # CLI errors can contain config paths but must not dump user configs.
            raise RuntimeError('Codex 插件注册未完成，请检查插件列表。原配置已备份。')
    after = tomllib.loads(config.read_text())
    before = tomllib.loads(previous.decode())
    for field in ('model_provider', 'model', 'model_providers', 'hooks', 'mcp_servers'):
        if before.get(field) != after.get(field):
            raise RuntimeError('安装期间其他程序修改了连接配置，请检查配置备份后再使用。')
    print('已安装“项目 Key 管理”插件。请在 Codex 新建对话后选择插件，或输入 $project-keys。')


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
