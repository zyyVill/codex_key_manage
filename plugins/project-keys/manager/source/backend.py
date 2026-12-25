#!/usr/bin/env python3
"""Codex project discovery + configuration backend. JSON stdin/stdout only."""
import json
from collections import Counter
import hashlib
import os
from pathlib import Path
import plistlib
import secrets
import shlex
import socket
import sqlite3
import subprocess
import sys
import time
from config_core import *

SOURCE = Path(__file__).resolve().parent
CODEX = Path(os.environ.get('CPK_CODEX_DIR', str(Path.home() / '.codex')))
DATA = Path(os.environ.get('CPK_DATA_DIR', str(Path.home() / 'Library/Application Support/CodexProjectKeys')))


def state_values():
    database = CODEX / '.codex-global-state.sqlite'
    if database.exists():
        try:
            with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True, timeout=2) as c:
                # Only global discovery settings are read. Do not modify Codex DBs.
                rows = c.execute("SELECT key,value FROM settings WHERE scope='global' AND key IN ('remote-projects','local-projects','codex-managed-remote-connections','project-order')").fetchall()
            values = {}
            for key, raw in rows:
                try:
                    values[key] = json.loads(raw)
                except (TypeError, ValueError, RecursionError):
                    # A malformed optional discovery value must not prevent
                    # the manager from loading the remaining projects.
                    continue
            return values
        except (OSError, sqlite3.Error, ValueError):
            # Older/newer Codex builds can change the global-state schema.
            # Fall back to the legacy discovery file when available.
            pass
    path = CODEX / '.codex-global-state.json'
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError, RecursionError):
        return {}


def managed_hosts(settings):
    """Index saved Codex SSH connections independently of project membership."""
    hosts = {}
    entries = settings.get('codex-managed-remote-connections')
    for host in entries if isinstance(entries, list) else []:
        host_id = host.get('hostId') if isinstance(host, dict) else None
        if isinstance(host_id, str) and host_id.strip() and host_id != 'local':
            hosts[host_id] = host
    return hosts


def ssh_destination(host):
    address = host.get('hostname') or host.get('alias') or ''
    user = host.get('user') or host.get('username')
    if not isinstance(address, str) or not address.strip():
        return ''
    if user and '@' not in address:
        address = f'{user}@{address}'
    if address.startswith('-') or any(ch.isspace() or ch == '\0' for ch in address):
        return ''
    return address


def host_name(host):
    label = host.get('displayName')
    if isinstance(label, str) and label.strip():
        return label.strip()
    return ssh_destination(host) or '未命名连接'


def connection_revision(host):
    fields = [ssh_destination(host), host.get('sshPort'), host.get('identity')]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()[:24]


def registration_path(host_id):
    # Keep host IDs and addresses out of file names. One file per connection
    # allows independent windows to register different servers concurrently.
    return DATA / 'initialized-hosts' / hashlib.sha256(host_id.encode()).hexdigest()


def is_initialized(host_id, host):
    try:
        return registration_path(host_id).read_text().strip() == connection_revision(host)
    except (OSError, UnicodeError):
        return False


def register_result(project, result):
    if isinstance(result, dict) and result.get('ok') is True:
        path = registration_path(project['host'])
        try:
            DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.parent.mkdir(mode=0o700, exist_ok=True)
            atomic_write(path, connection_revision(project['connection']) + '\n')
        except OSError:
            raise UserError('服务器已就绪，但本机未能保存记录。请检查目录权限后验证已有网关。') from None
    return result


def remote_entries(settings, hosts):
    entries = {}
    remote = settings.get('remote-projects')
    for p in remote if isinstance(remote, list) else []:
        if not isinstance(p, dict) or not isinstance(p.get('hostId'), str) or not p.get('id'):
            continue
        path = p.get('remotePath')
        if isinstance(path, str) and path and p['hostId'] in hosts:
            entries.setdefault((p['hostId'], path), p)
    return entries


def setup_connections(settings):
    hosts = managed_hosts(settings)
    counts = Counter(host_id for host_id, path in remote_entries(settings, hosts))
    # Only send picker metadata to the UI. Keep identity paths in the backend.
    names = Counter(host_name(h) for h in hosts.values())
    result, used = [], set()
    for host_id, host in hosts.items():
        name = host_name(host)
        address = ssh_destination(host)
        if names[name] > 1 and address:
            suffix = address + (f":{host['sshPort']}" if host.get('sshPort') else '')
            if suffix != name:
                name += ' · ' + suffix
        label, index = name, 1
        while label in used:
            index += 1
            label = f'{name} · {index}'
        used.add(label)
        result.append({'id': host_id, 'name': label, 'revision': connection_revision(host),
                       'count': counts[host_id], 'initialized': is_initialized(host_id, host)})
    return result


def projects(settings=None):
    settings = state_values() if settings is None else settings
    hosts = {key: host for key, host in managed_hosts(settings).items() if is_initialized(key, host)}
    order = settings.get('project-order', [])
    result = []
    # Current app-server projects supersede the pre-migration local JSON list.
    databases = sorted(CODEX.glob('state_*.sqlite'), key=lambda p: p.stat().st_mtime, reverse=True)
    for database in databases:
        try:
            with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True, timeout=2) as c:
                tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {'projects', 'project_roots'} <= tables:
                    continue
                # Fetch the outer rows before querying roots. Reusing the
                # same cursor inside the loop can otherwise truncate a
                # multi-project result set on sqlite.
                project_rows = c.execute('SELECT id,name FROM projects ORDER BY position').fetchall()
                for pid, name in project_rows:
                    roots = [r[0] for r in c.execute(
                        'SELECT path FROM project_roots WHERE project_id=? ORDER BY position', (pid,)).fetchall()]
                    if roots:
                        result.append({'codex_id': pid, 'name': name, 'path': roots[0], 'roots': roots, 'host': 'local', 'host_name': '本机', 'remote': False})
        except (OSError, sqlite3.Error, ValueError):
            continue
    if not result:
        for p in settings.get('local-projects', {}).values():
            roots = p.get('rootPaths', [])
            if roots:
                result.append({'codex_id': p['id'], 'name': p['name'], 'path': roots[0], 'roots': roots, 'host': 'local', 'host_name': '本机', 'remote': False})
    for (host_id, path), p in remote_entries(settings, hosts).items():
        host = hosts[host_id]
        result.append({'codex_id': p['id'], 'name': p.get('label') or Path(path).name,
                       'path': path, 'roots': [path], 'host': host_id,
                       'host_name': host_name(host), 'remote': True, 'connection': host})
    seen = set()
    for p in result:
        p['id'] = identity(p['host'], p['path'])
    result = [p for p in result if not (p['id'] in seen or seen.add(p['id']))]
    # Honor the sidebar's stored order when IDs are available.
    result.sort(key=lambda p: order.index(p['codex_id']) if p['codex_id'] in order else len(order))
    return result


def records():
    path = DATA / 'projects.json'
    return json.loads(path.read_text()) if path.exists() else {}


def store_records(value):
    DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    DATA.chmod(0o700)
    atomic_write(DATA / 'projects.json', json.dumps(value, ensure_ascii=False, indent=2))


def machine_id():
    """Return a per-Mac opaque ID used to isolate reverse tunnels."""
    path = DATA / '.machine-id'
    try:
        value = path.read_text(encoding='utf-8').strip()
        if value and len(value) >= 16:
            return value
    except OSError:
        pass
    value = secrets.token_hex(16)
    try:
        DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write(path, value + '\n', mode=0o600)
    except OSError:
        # A stable fallback is sufficient for this process if the data folder
        # is temporarily read-only. It never contains a credential.
        value = hashlib.sha256((os.uname().nodename + '\0' + str(Path.home())).encode()).hexdigest()[:32]
    return value


def remote_proxy_port(project):
    """Choose a stable remote loopback port for this Mac/server pair."""
    host = project.get('connection') or {}
    destination = host.get('hostname') or host.get('alias') or ''
    seed = '\0'.join((machine_id(), str(destination), str(host.get('sshPort', '')),
                      str(host.get('identity', '')), str(host.get('user', '') or host.get('username', ''))))
    return 20000 + int(hashlib.sha256(seed.encode()).hexdigest()[:8], 16) % 20000


def executable():
    return os.environ.get('CPK_EXECUTABLE') or str(SOURCE.parents[1] / 'MacOS/ProjectKeys')


def keychain(action, project_id, value=''):
    result = subprocess.run([executable(), '--keychain-' + action, project_id],
                            input=value.encode(), capture_output=True, timeout=20)
    if result.returncode == 44 and action == 'get':
        return ''
    if result.returncode:
        raise UserError('钥匙串操作未完成，请允许此工具访问钥匙串后重试。')
    return result.stdout.decode().strip() if action == 'get' else ''


def ensure_reverse_tunnel(project):
    """Ensure a server proxy7897 project has a persistent SSH reverse tunnel."""
    if project.get('remote') is not True:
        return {'enabled': False}
    host = project.get('connection') or {}
    destination = ssh_destination(host)
    if not destination:
        raise UserError('该主机没有可用的 SSH 地址。')
    try:
        with socket.create_connection(('127.0.0.1', 7897), timeout=1):
            pass
    except OSError:
        raise UserError('本机代理 127.0.0.1:7897 无法连接，请先启动 Clash 或其他代理。') from None
    proxy_port = int(project.get('proxy_port') or remote_proxy_port(project))
    if not 1024 <= proxy_port <= 65535:
        raise UserError('反向代理端口无效，请重新初始化本机。')
    marker = f' -R 127.0.0.1:{proxy_port}:127.0.0.1:7897 '
    try:
        processes = subprocess.run(['/bin/ps', '-axo', 'command='], capture_output=True,
                                   text=True, timeout=3, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        processes = ''
    if marker in processes and destination in processes:
        return {'enabled': True, 'reused': True}
    args = ['/usr/bin/ssh', '-NT', '-o', 'ExitOnForwardFailure=yes',
            '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3',
            '-o', 'ConnectTimeout=8']
    if host.get('identity'):
        args += ['-i', str(host['identity']), '-o', 'IdentitiesOnly=yes']
    if host.get('sshPort'):
        args += ['-p', str(host['sshPort'])]
    args += ['-R', f'127.0.0.1:{proxy_port}:127.0.0.1:7897', str(destination)]
    tunnel_id = hashlib.sha256((machine_id() + '\0' + str(destination) + '\0'
                                + str(host.get('sshPort', '')) + '\0'
                                + str(host.get('identity', '')) + '\0' + str(proxy_port)).encode()).hexdigest()[:16]
    if sys.platform == 'darwin':
        label = 'local.codex-project-keys.tunnel.' + tunnel_id
        agent = Path.home() / 'Library/LaunchAgents' / (label + '.plist')
        value = {'Label': label, 'ProgramArguments': args, 'RunAtLoad': True,
                 'KeepAlive': True, 'ProcessType': 'Background',
                 'StandardOutPath': str(DATA / ('tunnel-' + tunnel_id + '.log')),
                 'StandardErrorPath': str(DATA / ('tunnel-' + tunnel_id + '.log'))}
        try:
            agent.parent.mkdir(parents=True, exist_ok=True)
            DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
            atomic_write(agent, plistlib.dumps(value).decode(), mode=0o600)
            result = subprocess.run(['/bin/launchctl', 'bootstrap', 'gui/' + str(os.getuid()), str(agent)],
                                    capture_output=True, timeout=10)
            if result.returncode == 0:
                return {'enabled': True, 'reused': False, 'label': label}
            # A loaded agent may already be healthy even when bootstrap reports a duplicate.
            check = subprocess.run(['/bin/launchctl', 'print', 'gui/' + str(os.getuid()) + '/' + label],
                                   capture_output=True, timeout=5)
            if check.returncode == 0:
                return {'enabled': True, 'reused': True, 'label': label}
        except (OSError, subprocess.TimeoutExpired):
            pass
    log = DATA / ('tunnel-' + tunnel_id + '.log')
    DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    with log.open('ab') as stream:
        process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream,
                                   start_new_session=True)
    time.sleep(.6)
    if process.poll() is not None:
        raise UserError('SSH 反向隧道未建立，请检查主机 SSH 密钥和网络。')
    return {'enabled': True, 'reused': False, 'pid': process.pid}


from gateway import original_defaults, read_settings
from host_manager import (public_defaults, public_project, apply, diagnose_project,
                          available_models, repair_project, initialize_host, start_service)


def all_projects(settings=None):
    return projects(settings)


def remote_call(project, payload):
    host = project['connection']
    destination = ssh_destination(host)
    if not destination:
        raise UserError('该主机没有可用的 SSH 地址。')
    remote_project = dict(project)
    if payload.get('network') == 'proxy7897' and payload.get('action') in ('save', 'test', 'diagnose', 'models', 'repair', 'initialize'):
        remote_project['proxy_port'] = remote_proxy_port(project)
        ensure_reverse_tunnel(remote_project)
    args = ['/usr/bin/ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=6']
    if host.get('identity'):
        args += ['-i', host['identity'], '-o', 'IdentitiesOnly=yes']
    if host.get('sshPort'):
        args += ['-p', str(host['sshPort'])]
    names = ['config_core', 'cc_switch', 'gateway', 'validation', 'host_manager']
    sources = {name: (SOURCE / (name + '.py')).read_text() for name in names + ['remote_agent']}
    bootstrap = 'import types,sys;'
    for name in names:
        bootstrap += 'm=types.ModuleType(' + repr(name) + ');sys.modules[' + repr(name) + ']=m;exec(' + repr(sources[name]) + ',m.__dict__);'
    bootstrap += 'exec(' + repr(sources['remote_agent']) + ')'
    payload = {**payload, 'project': {k: v for k, v in remote_project.items() if k != 'connection'}}
    if payload['action'] in ('save', 'reset', 'initialize'):
        payload['sources'] = sources
    try:
        response = subprocess.run(args + [destination, 'python3 -c ' + shlex.quote(bootstrap)],
                                  input=json.dumps(payload, ensure_ascii=False).encode(), capture_output=True,
                                  timeout=60 if payload['action'] == 'initialize' else 40)
    except subprocess.TimeoutExpired:
        raise UserError('服务器操作超时，请确认 SSH 连接后刷新状态。')
    if response.returncode:
        raise UserError('无法读取远程配置。请确认 SSH 密钥可用且服务器 Python ≥3.11。')
    try:
        result = json.loads(response.stdout)
    except ValueError:
        raise UserError('服务器未返回有效结果，未修改本机默认连接。')
    if not result.get('ok'):
        raise UserError(result.get('error', '远程操作失败。'))
    return result['result']


def get_project(project_id):
    for p in all_projects():
        if p['id'] == project_id:
            return p
    raise UserError('项目已从 Codex 移除，请刷新项目列表。')


def inspect(project):
    if project['remote']:
        return remote_call(project, {'action': 'inspect'})
    return public_project(project, CODEX, DATA)


def snapshot():
    discovery = state_values()
    listing = all_projects(discovery)
    active_hosts = {p['host'] for p in listing if p['remote']}
    empty_hosts = [{'id': key, 'name': host_name(host)}
                   for key, host in managed_hosts(discovery).items()
                   if key not in active_hosts and is_initialized(key, host)]
    defaults = public_defaults(CODEX, DATA)
    settings = read_settings(DATA)
    active_ids = {p['id'] for p in listing}
    orphaned = []
    for project_id, record in (settings.get('projects') or {}).items():
        if project_id in active_ids or not isinstance(record, dict):
            continue
        # Audit only. Never return a credential or remove an orphan silently.
        orphaned.append({
            'id': str(project_id),
            'name': str(record.get('name') or '未命名项目'),
            'path': str(record.get('path') or ''),
            'has_key': bool(record.get('has_key') or record.get('key_paused')),
            'key_paused': bool(record.get('key_paused')),
        })
    orphaned.sort(key=lambda item: (item['name'], item['path'], item['id']))
    for p in listing:
        if not p['remote']:
            try:
                p['config'] = public_project(p, CODEX, DATA, defaults, settings)
            except UserError as e:
                p['config'] = {'loaded': False, 'error': str(e)}
        p.pop('connection', None)
    return {'projects': listing, 'orphaned_projects': orphaned, 'host_initialization': True,
            'empty_hosts': empty_hosts,
            'ssh_notice_seen': (DATA / '.ssh-notice-seen').is_file(),
            'first_setup': not (DATA / 'settings.json').exists(),
            'default': {**defaults, 'base_url': defaults['effective_base_url'],
            'provider': defaults['default_provider'], 'auth_source': defaults['default_source']},
            'updated_at': time.time()}


def dispatch(request):
    action = request.get('action')
    if action == 'snapshot':
        return snapshot()
    if action == 'setup_hosts':
        return setup_connections(state_values())
    if action == 'mark_ssh_notice_seen':
        DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(DATA / '.ssh-notice-seen', '1\n')
        return {'seen': True}
    if action in ('initialize', 'verify_host'):
        if action == 'verify_host' and 'host_id' not in request:
            raise UserError('请选择要验证的服务器。')
        # Resolve a trusted host from Codex, never from the editor draft.
        if 'host_id' in request:
            host_id = request['host_id']
            connections = managed_hosts(state_values())
            connection = connections.get(host_id) if isinstance(host_id, str) else None
            if not connection:
                raise UserError('该连接已从 Codex 移除，请重新选择主机。')
            if 'host_revision' in request and request['host_revision'] != connection_revision(connection):
                raise UserError('该连接的 SSH 设置已更改，请重新选择主机。')
            host = {'id': 'default:' + host_id, 'host': host_id, 'is_default': True,
                    'name': host_name(connection), 'remote': True, 'path': '',
                    'connection': connection}
            payload = {'action': action}
            if action == 'initialize':
                payload['network'] = 'proxy7897' if request.get('network') == 'proxy7897' else 'auto'
            return register_result(host, remote_call(host, payload))
        # Older manager windows may still send a project id.
        if request.get('id'):
            project = get_project(request.get('id'))
            if project['remote']:
                return register_result(project, remote_call(project, request))
        else:
            project = {'id': 'default:local', 'name': '本机', 'path': '',
                       'is_default': True, 'remote': False}
        return initialize_host(project, CODEX, DATA, SOURCE, mac=True,
                               network=request.get('network'))
    project = get_project(request.get('id'))
    if action == 'inspect':
        return inspect(project)
    if action == 'diagnose':
        if project['remote']:
            return remote_call(project, request)
        return diagnose_project(project, CODEX, DATA, lambda key: keychain('get', key), mac=True)
    if action == 'models':
        if project['remote']:
            return remote_call(project, request)
        return available_models(project, CODEX, DATA, lambda key: keychain('get', key), request, mac=True)
    if action == 'repair':
        if project['remote']:
            return remote_call(project, request)
        return repair_project(project, CODEX, DATA, SOURCE, mac=True,
                              force=bool(request.get('force', True)), verify_route=True)
    if action not in ('save', 'reset', 'test'):
        raise UserError('未知操作。')
    if project['remote']:
        return remote_call(project, request)
    return apply(project, request, CODEX, DATA, SOURCE,
                 lambda key: keychain('get', key), lambda key, value: keychain('put', key, value),
                 lambda key: keychain('delete', key), mac=True)


if __name__ == '__main__':
    try:
        result = dispatch(json.load(sys.stdin))
        print(json.dumps({'ok': True, 'result': result}, ensure_ascii=False))
    except Exception as e:
        print(json.dumps({'ok': False, 'error': str(e) if isinstance(e, UserError) else '操作未完成，请检查配置与访问权限后重试。'}, ensure_ascii=False))
