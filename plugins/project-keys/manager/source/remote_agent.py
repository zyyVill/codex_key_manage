"""SSH worker: settings remain on the selected host, never in project files."""
import json
from pathlib import Path
import sys
from config_core import *
from gateway import read_settings
from host_manager import (apply, available_models, diagnose_project, repair_project,
                          initialize_host,
                          public_defaults, public_project, is_running, restart_service,
                          start_service)


def directory():
    return Path.home() / '.local/share/codex-project-keys'


def get_secret(account):
    path = directory() / 'secrets.json'
    values = json.loads(path.read_text()) if path.exists() else {}
    return values.get(account, '')


def change_secret(account, value=None):
    path = directory() / 'secrets.json'
    values = json.loads(path.read_text()) if path.exists() else {}
    if value is None:
        values.pop(account, None)
    else:
        values[account] = value
    atomic_write(path, json.dumps(values, ensure_ascii=False))


def handle_remote(payload):
    p = payload['project']
    if not p.get('is_default') and not p.get('path','').startswith('/'):
        raise UserError('项目路径无效。')
    data = directory()
    codex = Path.home() / '.codex'
    if payload['action'] == 'verify_host':
        # Only check the existing gateway. Never bootstrap or restart a service here.
        if not is_running(data):
            raise UserError('未检测到运行中的项目网关。如需部署或启动，请点“开始初始化”。')
        return {'ok': True, 'service_running': True}
    if payload['action'] == 'inspect':
        _, config = read_config(codex / 'config.toml')
        current_text, _ = read_config(codex / 'config.toml')
        if (config.get('model_provider') == 'cpk_router' or HOST_BEGIN in current_text) and not is_running(data):
            start_service(data, codex, data, False)
        return public_defaults(codex, data) if p.get('is_default') else public_project(p, codex, data)
    if payload['action'] == 'diagnose':
        return diagnose_project(p, codex, data, get_secret, mac=False)
    if payload['action'] == 'models':
        # The current modules are already bootstrapped over SSH for this
        # read-only request. Do not rewrite the remote service on every model
        # catalogue refresh. Source deployment remains part of save/reset.
        return available_models(p, codex, data, get_secret, payload, mac=False)
    if payload['action'] == 'repair':
        # Restart/start only the remote project gateway.  The project record,
        # credentials, Base URL, model and selected network path stay intact.
        return repair_project(p, codex, data, data, mac=False,
                              force=bool(payload.get('force', True)), verify_route=True)
    if payload['action'] == 'initialize':
        # A new server may not have the worker source files yet. Deploy the
        # current, non-secret modules before initialize_host starts a service.
        data.mkdir(parents=True, exist_ok=True, mode=0o700)
        data.chmod(0o700)
        source_changed = False
        for name, value in payload.get('sources', {}).items():
            target = data / ('agent.py' if name == 'remote_agent' else name + '.py')
            if not target.exists() or target.read_text() != value:
                atomic_write(target, value)
                source_changed = True
        # initialize_host intentionally reuses a healthy service. Restart it
        # first when the bootstrap just upgraded the worker files, otherwise
        # the server could keep executing the previous gateway implementation.
        if source_changed and is_running(data):
            restart_service(data)
        return initialize_host(p, codex, data, data, mac=False,
                               network=payload.get('network'))
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    data.chmod(0o700)
    if payload['action'] not in ('save', 'test', 'reset', 'initialize'):
        raise UserError('不支持此操作。')
    source_changed = False
    if payload['action'] != 'test':
        for name, value in payload['sources'].items():
            target = data / ('agent.py' if name == 'remote_agent' else name + '.py')
            if not target.exists() or target.read_text() != value:
                atomic_write(target, value)
                source_changed = True
        if source_changed and is_running(data):
            restart_service(data)
    return apply(p, payload, codex, data, data, get_secret,
                 lambda key, value: change_secret(key, value), lambda key: change_secret(key), mac=False)


if __name__ == '__main__':
    try:
        print(json.dumps({'ok':True,'result':handle_remote(json.load(sys.stdin))},ensure_ascii=False))
    except Exception as e:
        print(json.dumps({'ok':False,'error':str(e) if isinstance(e,UserError) else '远程操作未完成，请刷新状态后重试。'},ensure_ascii=False))
