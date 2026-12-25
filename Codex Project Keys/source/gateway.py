"""Loopback-only Responses router; project identity comes from Codex SQLite."""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request, ProxyHandler, HTTPRedirectHandler, build_opener
from config_core import *
import cc_switch


def read_settings(directory):
    path = Path(directory) / 'settings.json'
    return json.loads(path.read_text()) if path.exists() else {'projects': {}, 'default': {}}


def original_defaults(codex):
    text, _ = read_config(Path(codex) / 'config.toml')
    data = tomllib.loads(restored(text, codex))
    name = data.get('model_provider', 'openai')
    return data, data.get('model_providers', {}).get(name, {}), name


def default_connection(codex):
    selected = cc_switch.current(codex)
    if selected is not None:
        return selected
    data, provider, name = original_defaults(codex)
    return {'data': data, 'provider': provider, 'name': name, 'source': 'Codex 原始配置'}


def original_key(codex, connection=None):
    connection = default_connection(codex) if connection is None else connection
    p, name = connection['provider'], connection['name']
    if 'cc_key' in connection:
        if connection['cc_key']:
            return connection['cc_key']
        variable = p.get('env_key')
        if variable and os.environ.get(variable):
            return os.environ[variable]
        raise UserError('CC Switch 当前 Codex 配置没有可用的 API Key，请在 CC Switch 中补全；未改用旧 Key。')
    if p.get('experimental_bearer_token'):
        return p['experimental_bearer_token']
    env_key = p.get('env_key', 'OPENAI_API_KEY')
    if os.environ.get(env_key):
        return os.environ[env_key]
    try:
        key = json.loads((Path(codex) / 'auth.json').read_text()).get('OPENAI_API_KEY')
        if key and (name == 'openai' or p.get('requires_openai_auth')):
            return key
    except (OSError, ValueError):
        pass
    if sys.platform != 'darwin':
        for proc in Path('/proc').glob('[0-9]*'):
            try:
                args = (proc / 'cmdline').read_bytes().split(b'\0')
                if proc.stat().st_uid != os.getuid() or b'app-server' not in args or b'proxy' in args:
                    continue
                env = dict(x.split('=', 1) for x in (proc / 'environ').read_text().split('\0') if '=' in x)
                if env.get(env_key):
                    return env[env_key]
            except (OSError, ValueError):
                pass
    raise UserError('默认 API Key 不可读取，请在默认配置中填写 Key。')


def thread_cwd(codex, thread_id):
    if not thread_id or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', thread_id):
        return None
    databases = sorted(Path(codex).glob('state_*.sqlite'), key=lambda p: p.stat().st_mtime, reverse=True)
    for database in databases:
        try:
            with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True, timeout=2) as c:
                row = c.execute('SELECT cwd FROM threads WHERE id=?', (thread_id,)).fetchone()
                if row:
                    return str(Path(row[0]).resolve())
        except sqlite3.Error:
            continue
    return None


def known_roots(codex):
    for database in sorted(Path(codex).glob('state_*.sqlite'), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True, timeout=2) as c:
                return [row[0] for row in c.execute('SELECT path FROM project_roots WHERE position=0')]
        except sqlite3.Error:
            pass
    return []


def route_for_cwd(settings, cwd, project_roots=()):
    if not cwd:
        return None, None
    path = Path(cwd).resolve()
    candidates = []
    for key, record in settings.get('projects', {}).items():
        root = Path(record['path']).resolve()
        if path == root or root in path.parents:
            candidates.append((len(root.parts), key, record))
    # A named child project that has no override uses defaults; it must not
    # accidentally inherit the saved key of a broad parent/home project.
    for item in project_roots:
        root = Path(item).resolve()
        if (path == root or root in path.parents) and not any(c[2]['path'] == item for c in candidates):
            candidates.append((len(root.parts), None, {}))
    if not candidates:
        return None, None
    _, key, record = max(candidates, key=lambda row: row[0])
    return key, record


def metadata_cwd(codex, settings, headers):
    """Codex auxiliary/ephemeral requests have no persisted thread row.

    Accept only an unambiguous registered workspace from the authenticated
    Codex metadata header. Never infer from input text or assistant output.
    """
    raw = headers.get('X-Codex-Turn-Metadata', '')
    if not raw or len(raw) > 65536:
        return None
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(value, dict):
        return None
    workspaces = value.get('workspaces', {})
    if not isinstance(workspaces, dict):
        return None
    registered = {str(Path(p).resolve()) for p in known_roots(codex)}
    registered.update(str(Path(p['path']).resolve()) for p in settings.get('projects', {}).values())
    matches = {}
    for path in workspaces:
        if not isinstance(path, str) or not Path(path).is_absolute():
            continue
        candidate = Path(path).resolve()
        codex_path = Path(codex).resolve()
        if candidate == codex_path or codex_path in candidate.parents:
            continue
        roots = [Path(root) for root in registered if candidate == Path(root) or Path(root) in candidate.parents]
        if roots:
            root = max(roots, key=lambda p: len(p.parts))
            matches[str(root)] = str(candidate)
    return next(iter(matches.values())) if len(matches) == 1 else None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


LOOPBACK = ('127.0.0.1', 'localhost', '::1')
NETWORKS = {'auto': '跟随服务', 'direct': '直连', 'proxy7897': '本机代理 7897'}
# Only protocol and provider-selection headers are forwarded upstream. Codex
# routing headers can contain local workspace paths and thread identifiers.
UPSTREAM_REQUEST_HEADERS = {
    'accept', 'content-type', 'user-agent', 'openai-beta',
    'openai-organization', 'openai-project', 'idempotency-key'
}


def resolve_connection(codex, project=None, port=None, *, base_url=None, network=None):
    """Resolve the effective upstream route shared by chat and manager calls.

    ``project`` and the optional form values are transient. This helper never
    reads or returns credentials, so it is safe to reuse for previews,
    ``/models`` and the live gateway.
    """
    project = dict(project or {})
    connection = default_connection(codex)
    if base_url is not None:
        project['base_url'] = base_url
    if network is None:
        network = project.get('network', 'auto')
    if network not in NETWORKS:
        raise UserError('未知的网络路径。')
    return {
        'connection': connection,
        'provider': connection['provider'],
        'base_url': effective_base(connection, project, port),
        'network': network,
    }


def effective_base(connection, project, port):
    provider = connection['provider']
    override = '' if project.get('key_paused') else project.get('base_url')
    base = validate_url(override or provider.get('base_url') or
                        ('https://api.openai.com/v1' if connection['name'] == 'openai' else ''))
    if not base:
        raise UserError('未找到默认 Base URL，请填写接口地址。')
    upstream = urlsplit(base)
    if upstream.hostname in LOOPBACK and upstream.port == port and port:
        raise UserError('上游 Base URL 不能指向项目分配服务自身。')
    return base


def upstream_request(base, suffix, key, provider, network, body, headers, timeout, proxy_port=7897):
    """Use the same endpoint, auth, proxy and redirect policy for checks and chats."""
    if network not in NETWORKS:
        raise UserError('未知的网络路径。')
    common = dict(provider.get('http_headers', {}))
    for name, variable in provider.get('env_http_headers', {}).items():
        if os.environ.get(variable):
            common[name] = os.environ[variable]
    common.update({'Authorization': 'Bearer ' + key, 'Accept-Encoding': 'identity',
                   'Host': urlsplit(base).netloc})
    req = Request(base.rstrip('/') + suffix, data=body, headers={**headers, **common})
    local = urlsplit(base).hostname in LOOPBACK
    handler = ProxyHandler() if network == 'auto' and not local else ProxyHandler({})
    if network == 'proxy7897' and not local:
        # Keep the origin Host above. set_proxy changes req.host before
        # urllib would normally derive the HTTP Host for a CONNECT tunnel.
        req.set_proxy('127.0.0.1:' + str(proxy_port), 'http')
    return build_opener(handler, NoRedirect()).open(req, timeout=timeout)


def upstream_request_with_retry(base, suffix, key, provider, network, body,
                                headers, timeout, attempts=2, proxy_port=7897):
    """Retry only transport failures before returning a gateway 502.

    HTTP responses, including upstream 4xx/5xx model errors, are returned
    unchanged. A single bounded retry helps recover from a stale proxy tunnel
    or transient TLS connect timeout without changing credentials or routing.
    """
    last = None
    for attempt in range(max(1, int(attempts))):
        try:
            return upstream_request(base, suffix, key, provider, network,
                                    body, headers, timeout, proxy_port=proxy_port)
        except HTTPError:
            raise
        except (URLError, TimeoutError, OSError) as exc:
            last = exc
            if attempt + 1 >= max(1, int(attempts)):
                raise
            time.sleep(.25)
    raise last


def deployment_missing(body):
    try:
        error = json.loads(body)['error']
        return isinstance(error, dict) and error.get('code') == 'DeploymentNotFound'
    except (ValueError, TypeError, KeyError, RecursionError):
        return False


def deployment_message(label, model):
    return f'项目「{label}」的上游找不到模型 {model} 的部署（DeploymentNotFound）。请在项目 Key 管理中验证该模型、接口和分组。'


def apply_model_override(body, model):
    """Set a project model without exposing or altering any other request fields."""
    if not body or not model:
        return body
    try:
        payload = json.loads(body)
    except (ValueError, TypeError, RecursionError):
        return body
    if not isinstance(payload, dict):
        return body
    payload['model'] = model
    return json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()


class Router(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, directory, codex, key_lookup=None):
        self.directory = Path(directory)
        self.codex = Path(codex)
        self.key_lookup = key_lookup or self.secret
        super().__init__(address, Handler)

    def secret(self, account):
        if sys.platform == 'darwin':
            executable = read_settings(self.directory).get('executable')
            if not executable:
                raise UserError('凭据工具路径未配置。')
            result = subprocess.run([executable, '--keychain-get', account], capture_output=True, timeout=20)
            if result.returncode:
                raise UserError('无法读取钥匙串，请在管理工具中重新保存 Key。')
            return result.stdout.decode().strip()
        secrets_path = self.directory / 'secrets.json'
        secrets = json.loads(secrets_path.read_text()) if secrets_path.exists() else {}
        if not secrets.get(account):
            raise UserError('项目凭据不存在，请重新保存 Key。')
        return secrets[account]

    def credentials(self, headers, require_project, *, settings=None):
        if settings is None:
            settings = read_settings(self.directory)
        supplied = headers.get('Authorization', '')
        expected = 'Bearer ' + settings.get('token', '')
        if not settings.get('token') or not hmac.compare_digest(supplied.encode(), expected.encode()):
            raise PermissionError('本机路由认证失败。')
        cwd = None
        for session in (headers.get('Thread-Id'), headers.get('Session-Id')):
            cwd = thread_cwd(self.codex, session)
            if cwd:
                break
        if not cwd:
            cwd = metadata_cwd(self.codex, settings, headers)
        if require_project and settings.get('projects') and not cwd:
            raise UserError('无法确认此次请求所属项目，已停止转发以免使用错误 Key。请使用已保存的普通 Codex 对话。')
        project_id, project = route_for_cwd(settings, cwd, known_roots(self.codex))
        project = project or {}
        route = resolve_connection(self.codex, project, self.server_port)
        connection = route['connection']
        provider = route['provider']
        base = route['base_url']
        if project.get('key_paused') and project.get('has_key'):
            raise UserError('项目 Key 状态冲突，请在管理窗口刷新。')
        if project.get('has_key'):
            key = self.key_lookup(project_id)
        else:
            key = original_key(self.codex, connection)
        return base, key, provider, project_id


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass  # Never log headers, payloads, prompts, responses, or credentials.

    def error(self, code, message):
        body = json.dumps({'error': {'type': 'project_routing_error', 'message': message}}, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_GET(self):
        if self.path == '/health':
            data = b'{"service":"codex-project-keys","version":3}'
            self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)
            return
        self.forward(False)

    def do_POST(self):
        self.forward(True)

    def forward(self, has_body):
        started = False
        if self.headers.get('Origin'):
            self.error(403, '不接受浏览器发来的模型请求。')
            return
        path = self.path.split('?', 1)[0]
        allowed = {'/v1/responses', '/v1/responses/compact', '/v1/models', '/v1/chat/completions'}
        if path not in allowed:
            self.error(404, '此接口不在允许转发的列表中。'); return
        try:
            settings = read_settings(self.server.directory)
            base, key, provider, project_id = self.server.credentials(
                self.headers, has_body, settings=settings)
            project = settings.get('projects', {}).get(project_id, {})
            length = int(self.headers.get('Content-Length', '0'))
            if has_body and (length <= 0 or length > 128 * 1024 * 1024):
                raise UserError('请求大小无效或超出 128 MB。')
            body = self.rfile.read(length) if has_body else None
            if has_body and project.get('model'):
                body = apply_model_override(body, project['model'])
            network = project.get('network', 'auto')
            # Never accept caller-selected URLs. Routing is fixed in private settings.
            headers = {k: v for k, v in self.headers.items()
                       if k.lower() in UPSTREAM_REQUEST_HEADERS}
            # A GET /models request can be retried safely. A streamed Responses
            # POST may already have been accepted and billed upstream, so only
            # retry it when the caller supplied an idempotency key.
            retry_attempts = 2 if (not has_body or self.headers.get('Idempotency-Key')) else 1
            try:
                response = upstream_request_with_retry(
                    base, path[len('/v1'):], key, provider, network, body,
                    headers, 600, attempts=retry_attempts,
                    proxy_port=project.get('proxy_port', 7897))
            except HTTPError as e:
                response = e
            with response:
                prefix = b''
                replacement = None
                if response.status == 404 and has_body and path == '/v1/responses':
                    prefix = response.read(65537)
                    if len(prefix) <= 65536 and deployment_missing(prefix):
                        model = None
                        if len(body) < 2 * 1024 * 1024:
                            try:
                                model = json.loads(body)['model']
                            except (ValueError, TypeError, KeyError, RecursionError):
                                pass
                        if not isinstance(model, str) or not re.fullmatch(r'[\w./:@+-]{1,96}', model):
                            model = '（当前选择）'
                        label = project.get('name') or '默认连接'
                        obj = json.loads(prefix)
                        obj['error']['message'] = deployment_message(label, model)
                        replacement = json.dumps(obj, ensure_ascii=False).encode()
                self.send_response(response.status)
                for name, value in response.headers.items():
                    if replacement and name.lower() in {'content-encoding', 'etag', 'content-type', 'content-md5'}:
                        continue
                    if name.lower() not in {'connection', 'transfer-encoding', 'content-length', 'server', 'date', 'set-cookie'}:
                        self.send_header(name, value)
                if replacement:
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(replacement)))
                elif response.headers.get('Content-Length'):
                    self.send_header('Content-Length', response.headers['Content-Length'])
                self.send_header('Connection', 'close')
                self.end_headers()
                started = True
                if prefix:
                    self.wfile.write(replacement or prefix)
                while True:
                    chunk = response.read1(16384)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
                self.close_connection = True
        except PermissionError as e:
            self.error(401, str(e))
        except UserError as e:
            self.error(409, str(e))
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:
            if started:
                self.close_connection = True
            else:
                self.error(502, '上游连接失败。请检查 Base URL、网络代理及 Key；未尝试切换到其他项目 Key。')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data', required=True)
    parser.add_argument('--codex', required=True)
    args = parser.parse_args()
    settings = read_settings(args.data)
    server = Router(('127.0.0.1', settings['port']), args.data, args.codex)
    if sys.platform == 'darwin':
        def follow_selection():
            from host_manager import follow_cc_switch
            while True:
                time.sleep(1)
                try:
                    follow_cc_switch(args.data, args.codex)
                except Exception:
                    pass  # Do not log configuration/credential-bearing exceptions.
        threading.Thread(target=follow_selection, daemon=True).start()
    server.serve_forever()


if __name__ == '__main__':
    main()
