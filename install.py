#!/usr/bin/env python3
"""Install or update this GitHub marketplace via Codex's own CLI."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import tomllib

REPO = 'zyyVill/codex_key_manage'
MARKET = 'zyyvill-tools'
PLUGIN = 'project-keys@' + MARKET


def find_cli():
    for candidate in (shutil.which('codex'),
                      '/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex',
                      '/Applications/Codex.app/Contents/Resources/codex'):
        if candidate and os.access(candidate, os.X_OK):
            return candidate
    raise RuntimeError('未找到 Codex CLI，请先安装或更新 Codex。')


def matching_source(info):
    source = info.get('source', '').removesuffix('.git').rstrip('/').lower()
    return (info.get('sourceType') == 'git'
            and source in (REPO.lower(), 'https://github.com/' + REPO.lower(),
                           'git@github.com:' + REPO.lower(), 'ssh://git@github.com/' + REPO.lower())
            and info.get('ref') in (None, '', 'main'))


def main():
    cli = find_cli()

    def plugin(*args):
        result = subprocess.run([cli, 'plugin', *args, '--json'], capture_output=True, timeout=150)
        if result.returncode:
            raise RuntimeError('Codex 未完成 ' + ' '.join(args[:2]) + '，请检查 CLI 版本、GitHub 连接和插件设置。')
        return json.loads(result.stdout)

    markets = plugin('marketplace', 'list')['marketplaces']
    existing = next((item for item in markets if item['name'] == MARKET), None)
    if existing and not matching_source(existing['marketplaceSource']):
        raise RuntimeError('已有同名市场使用其他来源或分支，请先核对 Codex 插件市场设置。')
    home = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex'))
    config = home / 'config.toml'
    previous = config.read_bytes() if config.exists() else b''
    before = tomllib.loads(previous.decode())
    if previous:
        backup = home / 'backups/project-keys-plugin' / (str(time.time_ns()) + '.toml')
        backup.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with os.fdopen(os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as file:
            file.write(previous)
    if existing:
        plugin('marketplace', 'upgrade', MARKET)
    else:
        plugin('marketplace', 'add', REPO, '--ref', 'main')
    plugin('add', PLUGIN)
    after = tomllib.loads(config.read_text())
    for field in ('model_provider', 'model', 'model_providers', 'hooks', 'mcp_servers'):
        if before.get(field) != after.get(field):
            raise RuntimeError('安装期间连接配置有变化，请核对 Codex 设置和原配置备份。')
    if not after.get('plugins', {}).get(PLUGIN, {}).get('enabled'):
        raise RuntimeError('插件未启用，请检查 Codex 插件列表。')
    print('已安装“项目 Key 管理”。请新建本机对话，输入 $project-keys 打开管理窗口。')


if __name__ == '__main__':
    try:
        main()
    except RuntimeError as error:
        sys.exit(str(error))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        sys.exit('安装未完成，请检查 Codex 配置、CLI 版本、目录权限和 GitHub 连接。')
