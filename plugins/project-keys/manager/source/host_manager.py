"""Shared host-level setup for native Mac and SSH remote workers."""
import fcntl
import json
import os
from http.client import HTTPException
from pathlib import Path
import plistlib
import secrets
import shlex
import shutil
import sqlite3
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler
from config_core import *
from gateway import (NETWORKS, effective_base, original_key, read_settings,
                     default_connection, resolve_connection, upstream_request)
from validation import check_model


# The upstream model catalogue is intentionally reduced to model IDs before it
# leaves this process.  Keep the same conservative alphabet used for model
# overrides so a hostile or malformed catalogue cannot turn into HTML/JSON in
# the manager UI.  Some gateways use a slash, colon, or @ in an ID, hence those
# characters remain allowed.
MODEL_ID_RE = re.compile(r'[\w./:@+-]{1,128}', re.UNICODE)
MODEL_LIST_LIMIT = 2 * 1024 * 1024


def provider_base(connection):
    return connection['provider'].get('base_url') or (
        'https://api.openai.com/v1' if connection['name'] == 'openai' else '')


def catalogue_error(status):
    reason = {401: '认证失败，请核对 API Key 和 Base URL 是否匹配。',
              403: '当前 Key 无权读取模型列表，可核对权限或手动输入模型名。',
              404: '找不到模型列表接口，请核对 Base URL 是否需要包含 /v1，或手动输入模型名。'}
    return UserError(f'中转站返回 HTTP {status}，' + reason.get(status, '无法读取模型列表。'))


def available_models(project, codex, directory, get_key, request=None, mac=False):
    """Fetch a safe list of model IDs from the selected project's upstream.

    ``request`` contains transient form values.  They are used only for this
    read and never persisted.  This lets a user enter a new Key/Base URL and
    click "读取模型" before saving the project.  Only the resulting IDs are
    returned, never response bodies or credentials.
    """
    request = request or {}
    settings = read_settings(directory)
    record = {} if project.get('is_default') else settings.get('projects', {}).get(project.get('id'), {})
    # Match apply()/the gateway's route selection while allowing unsaved form
    # values to be checked. A paused project follows the default route.
    network = request.get('network', record.get('network', 'auto'))
    if network not in NETWORKS:
        raise UserError('未知的网络路径。')
    version = str(settings.get('version', 0))
    if request.get('expected_hash', version) != version:
        raise UserError('项目配置已更改。请刷新并确认地址和 Key 后再读取。')
    key_action = request.get('key_action', 'keep')
    if key_action not in ('replace', 'keep', 'pause', 'resume', 'default'):
        raise UserError('无效的 Key 操作。')
    if key_action == 'resume' and not record.get('key_paused'):
        raise UserError('没有已暂停的项目 Key。请刷新后重试。')
    paused = key_action == 'pause' or (key_action == 'keep' and bool(record.get('key_paused')))
    use_saved = key_action == 'resume' or (key_action == 'keep' and record.get('has_key') and not paused)
    supplied_base = request.get('base_url')
    if supplied_base is None:
        supplied_base = record.get('base_url', '')
    override = '' if paused else validate_url(supplied_base or '')
    connection = default_connection(codex)
    default_base = provider_base(connection)
    # Do not send a draft Key to a different default after CC Switch changes.
    uses_default_key = key_action != 'replace' and not use_saved
    if (not override or uses_default_key) and request.get('expected_default', default_base) != default_base:
        raise UserError('默认接口已更改。请刷新并确认地址后再读取模型。')
    if not override and not default_base:
        if not mac:
            raise UserError('当前服务器没有默认 Base URL。请先填写 Base URL，若没有默认认证也请填写 API Key，再点“读取模型”。')
        raise UserError('本机没有默认 Base URL。请填写接口地址后再读取模型。')
    base = effective_base(connection, {'base_url': override}, settings.get('port'))
    if key_action == 'replace':
        credential = str(request.get('key', '') or '').strip()
        if not credential or any(c.isspace() for c in credential):
            raise UserError('Key 不能为空或包含空白字符。')
    elif use_saved:
        credential = get_key(project['id'])
    else:
        try:
            credential = original_key(codex, connection)
        except UserError:
            if mac:
                raise
            if override:
                raise UserError('当前服务器没有可用的默认 API Key。请在上方填写 API Key 后重试，无需先保存。') from None
            raise UserError('当前服务器没有可用的默认认证。请填写 API Key，使用中转站时请同时填写 Base URL，再点“读取模型”。') from None
    if not credential:
        raise UserError('未找到可读取的项目 API Key，请重新输入。')
    proxy_port = project.get('proxy_port') or record.get('proxy_port') or 7897

    # ``upstream_request`` applies the provider's extra headers and the same
    # network path as chat/model validation.  GET /models has no request body.
    try:
        with upstream_request(base, '/models', credential, connection['provider'],
                              network, None, {'Accept': 'application/json'}, 12,
                              proxy_port=int(proxy_port)) as response:
            if response.status != 200:
                # Drain a small amount to release the connection, while never
                # including the upstream body in a user-visible error.
                try:
                    response.read(4096)
                except (OSError, ValueError):
                    pass
                raise catalogue_error(response.status)
            raw = response.read(MODEL_LIST_LIMIT + 1)
            if len(raw) > MODEL_LIST_LIMIT:
                raise UserError('中转站模型列表过大，未返回模型。')
    except HTTPError as exc:
        # HTTPError is also a file-like response.  Do not expose its body,
        # which may contain upstream diagnostics or reflected credentials.
        try:
            exc.close()
        except (OSError, AttributeError):
            pass
        raise catalogue_error(exc.code) from None
    except UserError:
        raise
    except (OSError, HTTPException, ValueError, TypeError, RecursionError):
        raise UserError('读取模型列表失败，请检查 Base URL、网络路径及 Key。') from None

    try:
        payload = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        raise UserError('中转站返回的模型列表格式无效。') from None
    entries = payload.get('data') if isinstance(payload, dict) else payload
    if not isinstance(entries, list):
        raise UserError('中转站返回的模型列表格式无效。')
    models = []
    seen = set()
    for entry in entries:
        model_id = entry.get('id') if isinstance(entry, dict) else entry
        if not isinstance(model_id, str) or not MODEL_ID_RE.fullmatch(model_id):
            continue
        if model_id in seen:
            continue
        seen.add(model_id)
        models.append(model_id)
        if len(models) >= 2000:
            break
    if not models:
        raise UserError('中转站没有返回可用的模型。')
    return {'models': models}


def service_version(directory):
    settings = read_settings(directory)
    if not settings.get('port'):
        return 0
    try:
        with build_opener(ProxyHandler({})).open('http://127.0.0.1:' + str(settings['port']) + '/health', timeout=.6) as r:
            info = json.load(r)
            return int(info.get('version', 1)) if info.get('service') == 'codex-project-keys' else 0
    except (OSError, ValueError, TypeError, AttributeError):
        return 0


def is_running(directory):
    return bool(service_version(directory))


def _systemd_user_service(directory, codex, source):
    """Install and start a user service when the remote host supports systemd."""
    systemctl = shutil.which('systemctl')
    if sys.platform == 'darwin' or not systemctl:
        return False
    try:
        probe = subprocess.run([systemctl, '--user', 'show-environment'],
                               capture_output=True, timeout=5)
        if probe.returncode:
            return False
    except (OSError, subprocess.TimeoutExpired):
        return False
    unit_dir = Path.home() / '.config/systemd/user'
    unit = unit_dir / 'codex-project-keys.service'
    command = ' '.join(shlex.quote(str(x)) for x in
                       [sys.executable, Path(source) / 'gateway.py', '--data', directory, '--codex', codex])
    text = ('[Unit]\nDescription=Codex Project Keys routing service\n'
            'After=network-online.target\n\n[Service]\nType=simple\n'
            f'ExecStart={command}\nWorkingDirectory={source}\nRestart=always\nRestartSec=3\n'
            'NoNewPrivileges=true\n\n[Install]\nWantedBy=default.target\n')
    try:
        unit_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write(unit, text, mode=0o600)
        subprocess.run([systemctl, '--user', 'daemon-reload'], check=True,
                       capture_output=True, timeout=10)
        subprocess.run([systemctl, '--user', 'enable', '--now', unit.name], check=True,
                       capture_output=True, timeout=15)
        return is_running(directory)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return False


def public_defaults(codex, directory):
    connection = default_connection(codex)
    data, name = connection['data'], connection['name']
    settings = read_settings(directory)
    text, actual = read_config(Path(codex) / 'config.toml')
    enabled = actual.get('model_provider') == 'cpk_router' or HOST_BEGIN in text
    return {'base_url': '', 'has_key': False,
            'default_base_url': provider_base(connection),
            'effective_base_url': provider_base(connection),
            'default_provider': name, 'default_source': connection['source'],
            'model': data.get('model', ''), 'default_model': data.get('model', ''),
            'enabled': enabled,
            'service_running': is_running(directory), 'loaded': True, 'exists': True,
            'managed': False,
            'version': settings.get('version', 0), 'config_hash': str(settings.get('version', 0))}


def public_project(project, codex, directory, defaults=None, settings=None):
    defaults = public_defaults(codex, directory) if defaults is None else defaults
    settings = read_settings(directory) if settings is None else settings
    record = settings.get('projects', {}).get(project['id'], {})
    paused = bool(record.get('key_paused'))
    model_override = record.get('model', '')
    return {**defaults, 'managed': bool(record), 'model': model_override or defaults['model'],
            'model_override': model_override, 'default_model': defaults['model'],
            'base_url': record.get('base_url', ''),
            'effective_base_url': (not paused and record.get('base_url')) or defaults['default_base_url'],
            'key_paused': paused, 'network': record.get('network', 'auto'),
            'has_key': bool(record.get('has_key')), 'exists': Path(project['path']).is_dir(),
            'config_hash': str(settings.get('version', 0)), 'current_provider': None}


def probe_gateway_models(project, settings):
    """Check the saved route through the gateway without invoking a model."""
    headers = {'Authorization': 'Bearer ' + settings['token']}
    path = project.get('path')
    if path and not project.get('is_default'):
        headers['X-Codex-Turn-Metadata'] = json.dumps({'workspaces': {str(Path(path).resolve()): {}}})
    request = Request(f"http://127.0.0.1:{settings['port']}/v1/models", headers=headers)
    try:
        with build_opener(ProxyHandler({})).open(request, timeout=12) as response:
            if response.status == 200:
                return True, '网关已成功转发模型列表'
            return False, f'网关返回 HTTP {response.status}'
    except HTTPError as exc:
        exc.close()
        return False, f'网关返回 HTTP {exc.code}'
    except (OSError, HTTPException, ValueError, TypeError):
        return False, '网关转发请求失败或连接中断'


def diagnose_project(project, codex, directory, get_key, mac=False):
    """Return safe, stage-level connection diagnostics without exposing credentials."""
    stages = []

    def stage(stage_id, label, status, detail):
        stages.append({'id': stage_id, 'label': label, 'status': status, 'detail': detail})
        return status == 'passed'

    runtime_ok = sys.version_info >= (3, 11) or 'tomli' in sys.modules
    stage('runtime', '运行环境', 'passed' if runtime_ok else 'failed',
          f'Python {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}'
          if runtime_ok else '需要 Python 3.11 以上，或安装 tomli')
    settings = read_settings(directory)
    record = {} if project.get('is_default') else settings.get('projects', {}).get(project.get('id'), {})
    path = project.get('path', '')
    if project.get('is_default') or not path:
        stage('project', '项目目录', 'passed', '默认连接')
    else:
        stage('project', '项目目录', 'passed' if Path(path).is_dir() else 'failed',
              '目录可访问' if Path(path).is_dir() else '目录不存在或磁盘未挂载')

    port = settings.get('port')
    running = bool(port and service_version(directory))
    stage('gateway', '项目网关', 'passed' if running else 'failed',
          f'127.0.0.1:{port}' if running else '网关未启动或健康检查失败')

    if running and settings.get('token'):
        gateway_ok, detail = probe_gateway_models(project, settings)
        stage('gateway_route', '网关实际转发', 'passed' if gateway_ok else 'failed', detail)
    else:
        stage('gateway_route', '网关实际转发', 'failed', '网关未运行或缺少内部认证配置')

    network = record.get('network', 'auto')
    if network == 'proxy7897':
        proxy_port = int(record.get('proxy_port', 7897) or 7897)
        proxy_ok = proxy_listener(proxy_port) == 'open'
        detail = f'127.0.0.1:{proxy_port} 可连接' if proxy_ok else f'127.0.0.1:{proxy_port} 无法连接'
        if not proxy_ok and not mac and project.get('proxy_port') not in (None, proxy_port):
            detail += f"。这台 Mac 的隧道端口为 {project['proxy_port']}。"
            detail += '可自动修复旧端口。' if proxy_port == 7897 else '请核对共用账号的 Mac 和隧道。'
        stage('proxy', '代理端口', 'passed' if proxy_ok else 'failed', detail)
    elif network == 'direct':
        stage('proxy', '网络路径', 'passed', '使用直连')
    else:
        stage('proxy', '网络路径', 'passed', '跟随服务代理配置')

    model = ''
    try:
        connection = default_connection(codex)
        default_model = connection['data'].get('model', '')
        model_override = record.get('model', '')
        model = model_override or default_model
        target_route = resolve_connection(codex, record, port, network=network)
        base = target_route['base_url']
        credential = get_key(project['id']) if record.get('has_key') else original_key(codex, connection)
        check_model(project.get('name', '项目'), model, base, credential, connection['provider'], network,
                    proxy_port=int(record.get('proxy_port', 7897) or 7897))
        stage('upstream', '中转站与模型', 'passed', f'{model} 已完成流式验证')
    except Exception as exc:
        detail = str(exc) if isinstance(exc, UserError) else '请求未完成，请检查上游连接'
        stage('upstream', '中转站与模型', 'failed', detail)
    return {'ok': all(item['status'] == 'passed' for item in stages), 'stages': stages,
        'model': model, 'model_override': model_override, 'default_model': default_model,
        'network': network, 'config_hash': str(settings.get('version', 0))}


def managed_global(text, port, token, codex):
    clean = restored(text, codex)
    data = tomllib.loads(clean)
    provider_id = data.get('model_provider', 'openai')
    provider = data.get('model_providers', {}).get(provider_id)
    if provider is None:
        # A built-in provider has no user table to preserve; use a separate
        # provider and explicitly require one reconnect on first activation.
        value = overlay(clean, 'router', 'http://127.0.0.1:' + str(port) + '/v1', '/bin/false', [], str(Path.home()), codex)
        at = value.index('[model_providers.cpk_router.auth]')
        return value[:at] + 'experimental_bearer_token = ' + quote(token) + '\n' + PEND
    headers = list(re.finditer(r'^\[[^\n]+\][ \t]*(?:#[^\n]*)?(?:\n|$)', clean, re.M))
    segments = []
    for index, header in enumerate(headers):
        try:
            parsed = tomllib.loads(header[0] + '\n__cpk_probe = true\n')
        except tomllib.TOMLDecodeError:
            continue
        if provider_id in parsed.get('model_providers', {}):
            end = headers[index + 1].start() if index + 1 < len(headers) else len(clean)
            segments.append((header.start(), end))
    if not segments or any(a[1] != b[0] for a, b in zip(segments, segments[1:])):
        raise UserError('原 provider 配置分散在多处，请先将该 provider 的表项放在一起。原文件未修改。')
    start, end = segments[0][0], segments[-1][1]
    original = clean[start:end]
    block = HOST_BEGIN + '# original-ref: ' + provider_backup(codex, content=original) + '\n'
    block += ('[model_providers.' + quote(provider_id) + ']\n'
              + 'name = ' + quote(provider.get('name') or provider_id) + '\n'
              + 'base_url = ' + quote('http://127.0.0.1:' + str(port) + '/v1') + '\n'
              + 'wire_api = "responses"\nrequires_openai_auth = false\nsupports_websockets = false\n'
              + 'experimental_bearer_token = ' + quote(token) + '\n' + HOST_END)
    value = clean[:start] + block + clean[end:]
    tomllib.loads(value)
    return value


def save_snapshot(directory, text):
    folder = Path(directory) / 'backups'
    # v1.3 created this dedicated folder with the user's umask.
    if folder.exists() and not folder.is_symlink() and folder.is_dir() and folder.stat().st_uid == os.getuid():
        folder.chmod(0o700)
    private_folder(folder, create=True)
    atomic_write(folder / (str(time.time_ns()) + '.toml'), text)


def follow_cc_switch(directory, codex):
    """Reapply saved project routing after CC Switch exports its selection."""
    import cc_switch
    directory, codex = Path(directory), Path(codex)
    with (directory / 'settings.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        settings = read_settings(directory)
        if not settings.get('projects') or not settings.get('port') or not settings.get('token'):
            return False
        text, data = read_config(codex / 'config.toml')
        if HOST_BEGIN in text or data.get('model_provider') == 'cpk_router':
            return False
        selected = cc_switch.current(codex)
        if selected is None:
            return False
        name = data.get('model_provider', 'openai')
        provider = data.get('model_providers', {}).get(name, {})
        # Only repair an export matching the current CC Switch provider.
        # Leave unrelated manual provider edits alone.
        if name != selected['name'] or provider != selected['provider']:
            return False
        generated = managed_global(text, settings['port'], settings['token'], codex)
        if (codex / 'config.toml').read_text() != text:
            return False
        save_snapshot(directory, text)
        atomic_write(codex / 'config.toml', generated)
        return True


def inherit_proxy(source):
    """SSH logins do not normally have the network settings used by Codex."""
    if sys.platform == 'darwin':
        return
    allowed = {'HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 'NO_PROXY', 'no_proxy'}
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            args = (proc / 'cmdline').read_bytes().split(b'\0')
            match = str(Path(source) / 'gateway.py').encode() in args
            if not match and (b'app-server' not in args or b'proxy' in args):
                continue
            values = dict(x.split('=', 1) for x in (proc / 'environ').read_text().split('\0')
                          if '=' in x and x.split('=', 1)[0] in allowed)
            if match:
                for name in allowed:
                    os.environ.pop(name, None)
                os.environ.update(values)
                return
            os.environ.update(values)
        except (OSError, ValueError):
            continue


def start_service(directory, codex, source, mac):
    _start_service(directory, codex, source, mac)
    if service_version(directory) < 3:
        raise UserError('新版网关尚未就绪，已停止写入默认配置。')


def _start_service(directory, codex, source, mac):
    directory, codex, source = Path(directory), Path(codex), Path(source)
    version = service_version(directory)
    if version:
        if version < 3:
            # Older processes cannot read the new external provider references.
            if mac:
                try:
                    subprocess.run(['/bin/launchctl', 'kickstart', '-k',
                                    'gui/' + str(os.getuid()) + '/local.codex-project-keys'],
                                   capture_output=True, timeout=15)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            else:
                restart_service(directory)
            for _ in range(30):
                if service_version(directory) >= 3:
                    return
                time.sleep(.1)
            if service_version(directory):
                raise UserError('网关版本过旧，请重启新版网关后重试。')
        else:
            return
    command = [sys.executable, str(source / 'gateway.py'), '--data', str(directory), '--codex', str(codex)]
    if mac:
        command[1:1] = ['-E', '-s', '-B']  # Keep the signed app free of bytecode.
        agents = Path.home() / 'Library/LaunchAgents'
        agents.mkdir(parents=True, exist_ok=True)
        agent = agents / 'local.codex-project-keys.plist'
        value = {'Label': 'local.codex-project-keys', 'ProgramArguments': command, 'RunAtLoad': True,
                 'KeepAlive': True, 'ProcessType': 'Background', 'WorkingDirectory': str(source),
                 'StandardOutPath': str(directory / 'service.log'), 'StandardErrorPath': str(directory / 'service.log')}
        with agent.open('wb') as f:
            plistlib.dump(value, f)
        agent.chmod(0o600)
        subprocess.run(['/bin/launchctl', 'bootstrap', 'gui/' + str(os.getuid()), str(agent)], capture_output=True, timeout=10)
        for _ in range(15):
            if is_running(directory):
                return
            time.sleep(.1)
    if not mac:
        inherit_proxy(source)
        if _systemd_user_service(directory, codex, source):
            return
    env = dict(os.environ)
    with (directory / 'service.log').open('ab') as log:
        subprocess.Popen(command, env=env, cwd=str(source), stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    for _ in range(30):
        if is_running(directory):
            return
        time.sleep(.1)
    raise UserError('本机凭据分配服务没有启动，未改变 Codex 默认连接。')


def restart_service(directory):
    """Restart a running remote gateway after its source files are upgraded."""
    directory = Path(directory)
    systemctl = shutil.which('systemctl')
    if sys.platform != 'darwin' and systemctl:
        try:
            result = subprocess.run([systemctl, '--user', 'restart', 'codex-project-keys.service'],
                                    capture_output=True, timeout=20)
            if result.returncode == 0:
                for _ in range(30):
                    if is_running(directory):
                        return True
                    time.sleep(.1)
        except (OSError, subprocess.TimeoutExpired):
            pass
    pattern = str(directory / 'gateway.py').encode()
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            if proc.stat().st_uid != os.getuid() or pattern not in (proc / 'cmdline').read_bytes():
                continue
            os.kill(int(proc.name), 15)
        except (OSError, ValueError):
            continue
    time.sleep(.4)
    return False


def restart_gateway_service(directory, codex, source, mac):
    """Restart only the local routing service, without changing connection settings.

    ``restart_service`` is used by the Linux/systemd worker and by the
    fallback process killer.  macOS keeps the gateway under launchd, so use
    ``kickstart`` there.  If a restart leaves the service stopped, start_service
    recreates the existing launch agent or user service from the current
    settings.  This helper deliberately never edits settings.json/config.toml
    and never touches credentials.
    """
    directory, codex, source = Path(directory), Path(codex), Path(source)
    restarted = False
    if mac:
        label = 'gui/' + str(os.getuid()) + '/local.codex-project-keys'
        try:
            result = subprocess.run(['/bin/launchctl', 'kickstart', '-k', label],
                                    capture_output=True, timeout=15)
            restarted = result.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            restarted = False
    else:
        restarted = bool(restart_service(directory))
    if restarted:
        for _ in range(30):
            if is_running(directory):
                return True
            time.sleep(.1)
    try:
        start_service(directory, codex, source, mac)
    except (OSError, UserError):
        return False
    return bool(is_running(directory))


def proxy_listener(port):
    if not isinstance(port, int) or not 1024 <= port <= 65535:
        return 'invalid'
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=2):
            return 'open'
    except ConnectionRefusedError:
        return 'refused'
    except OSError:
        return 'unavailable'


def repair_legacy_port(project, settings, directory, candidate):
    """Caller verified that the legacy 7897 listener refused the connection."""
    with (directory / 'settings.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise UserError('另一项设置正在验证，请稍后再试。') from None
        target = directory / 'settings.json'
        before = target.read_text()
        if json.loads(before) != settings:
            raise UserError('项目配置已更改，请刷新后再修复。')
        # Other Macs may share this account. Update only the selected project,
        # never a different Mac's explicitly assigned dynamic port.
        projects = settings['projects'].copy()
        pid = project['id']
        projects[pid] = {**projects[pid], 'proxy_port': candidate}
        updated = {**settings, 'projects': projects, 'version': int(settings.get('version', 0)) + 1}
        atomic_write(target, json.dumps(updated, ensure_ascii=False, indent=2))
        ok = False
        try:
            ok, detail = probe_gateway_models(project, updated)
            return (updated if ok else settings), (ok, detail)
        finally:
            if not ok and read_settings(directory) == updated:
                atomic_write(target, before)


def repair_project(project, codex, directory, source, mac=False, force=False,
                   verify_route=False, expected_hash=None):
    """Repair reversible local gateway failures and return safe step results.

    This is intentionally narrower than diagnose_project.  It can start or
    restart the project gateway when its health endpoint is unavailable.  It
    does not alter a project Key, Base URL, model, network selection, or the
    Codex global config.  Upstream HTTP 4xx/5xx and missing proxy software are
    reported for manual handling instead of being silently changed.
    """
    directory, codex, source = Path(directory), Path(codex), Path(source)
    steps = []

    def step(step_id, label, status, detail):
        steps.append({'id': step_id, 'label': label, 'status': status, 'detail': detail})

    settings = read_settings(directory)
    if project.get('is_default'):
        step('gateway', '项目网关', 'skipped', '默认连接不由项目网关管理。')
        return {'ok': True, 'steps': steps, 'service_running': False,
                'config_hash': str(settings.get('version', 0))}
    if not settings.get('projects') or not settings.get('port') or not settings.get('token'):
        step('gateway', '项目网关', 'failed', '没有可修复的项目网关配置，请先保存项目设置。')
        return {'ok': False, 'steps': steps, 'service_running': False,
                'config_hash': str(settings.get('version', 0))}

    if expected_hash is not None and expected_hash != str(settings.get('version', 0)):
        raise UserError('配置已更改，请刷新后再修复。')
    record = settings['projects'].get(project.get('id'), {})
    network = record.get('network', 'auto')
    candidate = project.get('proxy_port')
    legacy = (not mac and verify_route and network == 'proxy7897'
              and record.get('path') == project.get('path') and project.get('path')
              and record.get('proxy_port', 7897) == 7897
              and isinstance(candidate, int) and 20000 <= candidate < 40000)
    running = bool(service_version(directory))
    if running and (not force or legacy):
        step('gateway', '项目网关', 'passed', f"127.0.0.1:{settings['port']} 已运行，无需重启。")
    else:
        detail = '网关未启动，正在启动。' if not running else '按链路诊断结果重启网关。'
        repaired = restart_gateway_service(directory, codex, source, mac)
        if repaired:
            step('gateway', '项目网关', 'passed', f"127.0.0.1:{settings['port']} 已恢复。")
        else:
            step('gateway', '项目网关', 'failed', detail + '启动或健康检查仍未通过。')

    service_running = bool(service_version(directory))
    route_check = None
    if network == 'proxy7897':
        # Test the port the gateway actually uses, not just the new Mac tunnel.
        proxy_port = record.get('proxy_port', 7897)
        state = proxy_listener(proxy_port)
        if state == 'open':
            step('proxy', '代理端口', 'passed', f'127.0.0.1:{proxy_port} 可连接。')
        elif state == 'invalid':
            step('proxy', '代理端口', 'failed', '反向代理端口无效，请重新初始化本机。')
        elif legacy and service_running and state == 'refused':
            if proxy_listener(candidate) != 'open':
                step('proxy', '代理端口', 'failed', f'旧端口和当前隧道 {candidate} 均不可用，配置未变。')
            else:
                settings, route_check = repair_legacy_port(project, settings, directory, candidate)
                if route_check[0]:
                    step('proxy', '代理端口', 'passed', f'已将本项目的旧端口 7897 更新为 {candidate}。')
                else:
                    step('proxy', '代理端口', 'failed', f'隧道 {candidate} 转发验证失败，已恢复原配置。')
        else:
            step('proxy', '代理端口', 'failed', f'127.0.0.1:{proxy_port} 无法连接，请检查该项目使用的隧道。')

    if verify_route and service_running and settings.get('token'):
        route_ok, detail = route_check or probe_gateway_models(project, settings)
        step('gateway_route', '网关实际转发', 'passed' if route_ok else 'failed', detail)
    elif verify_route:
        step('gateway_route', '网关实际转发', 'failed', '网关未运行或缺少内部认证配置。')
    return {'ok': all(item['status'] in ('passed', 'skipped') for item in steps),
            'steps': steps, 'service_running': service_running,
            'config_hash': str(settings.get('version', 0))}


def _probe_codex_storage(codex):
    """Return a safe read-only probe of the Codex config and state database."""
    codex = Path(codex)
    config = codex / 'config.toml'
    if not config.is_file():
        return False, '未找到 Codex config.toml。请先启动 Codex 完成初始化。'
    try:
        read_config(config)
    except UserError as exc:
        return False, str(exc)
    databases = []
    global_state = codex / '.codex-global-state.sqlite'
    if global_state.is_file():
        databases.append(global_state)
    databases.extend(sorted(codex.glob('state_*.sqlite'),
                            key=lambda p: p.stat().st_mtime, reverse=True))
    if not databases:
        # Older Codex builds keep discovery in JSON. It is still a valid
        # initialized installation, even though there is no SQLite state yet.
        legacy = codex / '.codex-global-state.json'
        if legacy.is_file():
            try:
                json.loads(legacy.read_text())
            except (OSError, ValueError, TypeError):
                return False, 'Codex 状态文件无法读取。'
            return True, 'Codex 配置可用，使用旧版 JSON 状态文件。'
        return False, '未找到 Codex 状态数据库，请先启动 Codex 并打开一个项目。'
    path = databases[0]
    try:
        with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2) as conn:
            conn.execute('SELECT name FROM sqlite_master LIMIT 1').fetchone()
    except (OSError, sqlite3.Error, ValueError):
        return False, 'Codex 状态数据库无法以只读方式打开。'
    return True, 'Codex 配置和状态数据库可读。'


def _probe_proxy_ports(preferred=7897):
    """Find common local HTTP proxy ports without reading proxy credentials."""
    candidates = []
    for port in (preferred, 7890, 1080, 8080, 3128):
        try:
            port = int(port)
        except (TypeError, ValueError):
            continue
        if 1 <= port <= 65535 and port not in candidates:
            candidates.append(port)
    available = []
    for port in candidates:
        try:
            with socket.create_connection(('127.0.0.1', port), timeout=.35):
                available.append(port)
        except OSError:
            pass
    return available


def initialize_host(project, codex, directory, source, mac=False, network=None):
    """Check a new machine and provision the project gateway when possible.

    Initialization is deliberately idempotent and conservative. It never
    reads or changes credentials. With no project overrides it creates only a
    dormant local gateway and leaves Codex's default configuration untouched.
    """
    directory, codex, source = Path(directory), Path(codex), Path(source)
    stages = []

    def stage(step_id, label, status, detail):
        stages.append({'id': step_id, 'label': label,
                       'status': status, 'detail': detail})

    runtime_ok = sys.version_info >= (3, 11) or 'tomli' in sys.modules
    stage('runtime', '运行环境', 'passed' if runtime_ok else 'failed',
          f'Python {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}'
          if runtime_ok else '需要 Python 3.11 以上，或安装 tomli。')

    storage_ok, storage_detail = _probe_codex_storage(codex)
    stage('codex', 'Codex 配置与数据库', 'passed' if storage_ok else 'failed', storage_detail)

    settings = read_settings(directory)
    record = {} if project.get('is_default') else settings.get('projects', {}).get(project.get('id'), {})
    selected_network = network or record.get('network', 'auto')
    if selected_network == 'proxy7897':
        try:
            proxy_port = int(project.get('proxy_port') or record.get('proxy_port') or 7897)
        except (TypeError, ValueError):
            proxy_port = 7897
        ports = _probe_proxy_ports(proxy_port)
        if proxy_port in ports:
            stage('proxy', '代理端口', 'passed', f'127.0.0.1:{proxy_port} 可连接。')
        elif ports:
            stage('proxy', '代理端口', 'failed',
                  f'未发现 {proxy_port}，但检测到本机代理端口 ' + ', '.join(map(str, ports)) +
                  f'。所选代理端口 {proxy_port} 尚不可用。')
        else:
            stage('proxy', '代理端口', 'failed',
                  '未发现可连接的本机代理端口，请先启动 Clash 或其他代理。')
    else:
        ports = _probe_proxy_ports(7897)
        detail = '已检查常用端口。'
        if ports:
            detail += ' 检测到可用端口 ' + ', '.join(map(str, ports)) + '。'
        stage('proxy', '代理端口', 'passed', detail)

    if not storage_ok:
        stage('gateway', '项目网关', 'failed',
              'Codex 配置或状态数据库不可读，暂不创建网关。')
        if not mac:
            stage('multi_mac', '多台 Mac 共用服务器', 'skipped', '请先完成服务器上的 Codex 初始化。')
        return {'ok': False, 'stages': stages, 'created': False,
                'service_running': False, 'config_hash': str(settings.get('version', 0))}

    # A remote Mac supplies its stable per-host reverse-tunnel port. Persist
    # that routing detail with the existing project so the server gateway
    # uses the same endpoint after initialization. It never contains a Key.
    if selected_network == 'proxy7897' and project.get('proxy_port') and record:
        try:
            proxy_port = int(project['proxy_port'])
        except (TypeError, ValueError):
            proxy_port = 0
        if not 1024 <= proxy_port <= 65535:
            stage('proxy', '代理端口', 'failed', '反向代理端口无效，请重新初始化本机。')
            return {'ok': False, 'stages': stages, 'created': False,
                    'service_running': False, 'config_hash': str(settings.get('version', 0))}
        if record.get('proxy_port') != proxy_port:
            record = {**record, 'proxy_port': proxy_port}
            settings.setdefault('projects', {})[project['id']] = record
            settings['version'] = int(settings.get('version', 0)) + 1
            atomic_write(directory / 'settings.json', json.dumps(settings, ensure_ascii=False, indent=2))

    # Existing project records are sufficient to provision the gateway. Fill
    # only missing runtime metadata, preserving every project field and key.
    changed = False
    if not isinstance(settings.get('port'), int) or not 1 <= settings.get('port', 0) <= 65535:
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            settings['port'] = sock.getsockname()[1]
        changed = True
    if not isinstance(settings.get('token'), str) or len(settings.get('token', '')) < 24:
        settings['token'] = secrets.token_urlsafe(40)
        changed = True
    if mac and settings.get('executable') != os.environ.get('CPK_EXECUTABLE', str(source.parents[1] / 'MacOS/ProjectKeys')):
        settings['executable'] = os.environ.get('CPK_EXECUTABLE') or str(source.parents[1] / 'MacOS/ProjectKeys')
        changed = True
    if changed:
        settings['version'] = int(settings.get('version', 0)) + 1
        atomic_write(directory / 'settings.json', json.dumps(settings, ensure_ascii=False, indent=2))

    try:
        existing, _ = read_config(codex / 'config.toml')
        # With no project overrides the service is only a prepared local
        # gateway. Keep Codex's original config untouched until the first
        # project is saved, so initialization never takes over the default
        # connection by itself.
        generated = managed_global(existing, settings['port'], settings['token'], codex) \
            if settings.get('projects') else existing
        start_service(directory, codex, source, mac)
        running = bool(service_version(directory))
        if running and generated != existing:
            if read_config(codex / 'config.toml')[0] != existing:
                raise UserError('初始化时默认配置已更改，请刷新后重试。')
            save_snapshot(directory, existing)
            atomic_write(codex / 'config.toml', generated)
        stage('gateway', '项目网关', 'passed' if running else 'failed',
              (f"127.0.0.1:{settings['port']} 已创建并启动。" if settings.get('projects')
               else f"127.0.0.1:{settings['port']} 基础网关已创建并启动，保存项目后启用路由。") if running
              else '网关创建后健康检查未通过。')
    except (OSError, UserError, ValueError, TypeError) as exc:
        running = False
        stage('gateway', '项目网关', 'failed',
              str(exc) if isinstance(exc, UserError) else '网关创建或启动失败。')

    if not mac:
        stage('multi_mac', '多台 Mac 共用服务器', 'warning',
              '同一 SSH 账号下的项目配置和凭据会共享。各台 Mac 的代理隧道使用独立端口。')
    return {'ok': all(x['status'] in ('passed', 'skipped', 'warning') for x in stages),
            'stages': stages, 'created': bool(running),
            'service_running': bool(running),
            'config_hash': str(settings.get('version', 0))}


def apply(project, request, codex, directory, source, get_key, put_key, delete_key, mac):
    if project.get('is_default'):
        raise UserError('默认连接由 CC Switch / Codex 管理，请在该工具中修改；这里只保存项目独立设置。')
    directory, codex, source = Path(directory), Path(codex), Path(source)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700); directory.chmod(0o700)
    with (directory / 'settings.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise UserError('另一项连接设置正在验证，请稍后再试。') from None
        settings = read_settings(directory)
        expected = request.get('expected_hash')
        if expected is not None and expected != str(settings.get('version', 0)):
            raise UserError('配置刚被修改，请刷新后重试。')
        account = project['id']
        old = settings.get('projects', {}).get(account, {})
        action = request.get('key_action', 'keep')
        token = request.get('key', '').strip()
        if action == 'replace' and (not token or any(c.isspace() for c in token)):
            raise UserError('Key 不能为空或包含空白字符。')
        if action not in ('keep', 'replace', 'default', 'pause', 'resume'):
            raise UserError('无效的 Key 操作。')
        saved = bool(old.get('has_key') or old.get('key_paused'))
        if action == 'pause' and not old.get('has_key'):
            raise UserError('没有可暂停的项目 Key。')
        if action == 'resume' and not old.get('key_paused'):
            raise UserError('没有已暂停的项目 Key。')
        paused = action == 'pause' or (action == 'keep' and bool(old.get('key_paused')))
        has_key = action in ('replace', 'resume') or (action == 'keep' and bool(old.get('has_key')))
        base = validate_url(request.get('base_url', old.get('base_url', '')))
        network = request.get('network', old.get('network', 'auto'))
        if network not in NETWORKS:
            raise UserError('未知的网络路径。')
        if paused:
            base = old.get('base_url', '')
        if request['action'] == 'reset':
            has_key = paused = False
            base, action, network = '', 'default', 'auto'
        if not Path(project['path']).is_dir():
            raise UserError('项目目录不存在或磁盘未挂载。')
        connection = default_connection(codex)
        default_model = connection['data'].get('model', '')
        model_override = str(request.get('model', old.get('model', '')) or '').strip()
        if request['action'] == 'reset':
            model_override = ''
        if model_override and not re.fullmatch(r'[\w./:@+-]{1,128}', model_override):
            raise UserError('项目模型名称无效。')
        model = model_override or default_model
        previous = get_key(account) if saved else ''
        old_settings = json.loads(json.dumps(settings))
        record = {'has_key': has_key, 'base_url': base}
        if network == 'proxy7897' and project.get('proxy_port'):
            try:
                proxy_port = int(project['proxy_port'])
            except (TypeError, ValueError):
                raise UserError('反向代理端口无效，请重新初始化本机。') from None
            if not 1024 <= proxy_port <= 65535:
                raise UserError('反向代理端口无效，请重新初始化本机。')
            record['proxy_port'] = proxy_port
        if model_override:
            record['model'] = model_override
        if paused:
            record['key_paused'] = True
        if network != 'auto':
            record['network'] = network
        if request['action'] != 'reset':
            old_effective_model = str(old.get('model', '') or '') or default_model
            if request.get('expected_model', old_effective_model) != old_effective_model:
                raise UserError('项目模型已改变，请刷新后重新验证。')
            if request.get('expected_default_model', default_model) != default_model:
                raise UserError('主机默认模型已改变，请刷新后重新验证。')
            default_base = provider_base(connection)
            if request.get('expected_default', default_base) != default_base:
                raise UserError('默认接口已改变，请刷新后重新验证。')
            if request['action'] == 'save' and service_version(directory) == 1 and (
                    network != 'auto' or (paused and base and base != default_base)):
                raise UserError('当前分配服务需要更新后才能单独选择网络路径，原配置未变。')
            target = effective_base(connection, record, settings.get('port'))
            credential = (token if action == 'replace' else previous) if has_key else original_key(codex, connection)
            if not mac and network == 'auto':
                inherit_proxy(source)
            check_model(project['name'], model, target, credential, connection['provider'], network,
                        proxy_port=int(record.get('proxy_port', 7897) or 7897))
            if default_connection(codex) != connection or read_settings(directory) != old_settings:
                raise UserError('验证期间主机配置已变更，请刷新后重试。')
            if request['action'] == 'test':
                return {'verified_model': model, 'network': network, 'has_key': has_key}
        settings.setdefault('projects', {})
        if has_key or base or paused or network != 'auto' or model_override:
            settings['projects'][account] = {**record, 'path': project['path'], 'name': project['name']}
        else:
            settings['projects'].pop(account, None)
        settings['version'] = settings.get('version', 0) + 1
        if not settings.get('port'):
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0)); settings['port'] = sock.getsockname()[1]
        settings.setdefault('token', secrets.token_urlsafe(40))
        if mac:
            settings['executable'] = os.environ.get('CPK_EXECUTABLE') or str(source.parents[1] / 'MacOS/ProjectKeys')
        existing, _ = read_config(codex / 'config.toml')
        # Validate before any global write. Only our managed selector/provider
        # changes; models, hooks, plugins and the original provider are retained.
        enable = bool(settings.get('projects'))
        generated = managed_global(existing, settings['port'], settings['token'], codex) if enable else restored(existing, codex)
        try:
            if action == 'replace':
                put_key(account, token)
            elif action == 'default' and saved:
                delete_key(account)
            atomic_write(directory / 'settings.json', json.dumps(settings, ensure_ascii=False, indent=2))
            if enable:
                start_service(directory, codex, source, mac)
            if existing != generated:
                save_snapshot(directory, existing)
                # Guard CC Switch or Codex changing the file while service starts.
                if (codex / 'config.toml').read_text() != existing:
                    raise UserError('Codex 默认配置刚被其他程序修改，请刷新后重试。')
                atomic_write(codex / 'config.toml', generated)
        except Exception:
            atomic_write(directory / 'settings.json', json.dumps(old_settings, ensure_ascii=False))
            if action in ('replace', 'default'):
                if previous:
                    put_key(account, previous)
                elif action == 'replace':
                    delete_key(account)
            raise
        result = public_project(project, codex, directory)
        if request['action'] != 'reset':
            result['verified_model'] = model
        return result
