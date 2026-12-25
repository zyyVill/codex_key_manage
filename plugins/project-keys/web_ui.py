"""Authenticated loopback UI for Codex's built-in browser panel."""
import argparse
import fcntl
import hmac
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import build_opener, ProxyHandler, Request

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent


def paths():
    from manager.build import ensure_app
    app = ensure_app()
    return {'app': str(app), 'source': str(app / 'Contents/Resources/source')}


def data_directory():
    return Path(os.environ.get('CPK_DATA_DIR', str(Path.home() / 'Library/Application Support/CodexProjectKeys')))


class PanelServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, source, dispatch, token):
        self.source, self.dispatch, self.token = Path(source), dispatch, token
        super().__init__(address, PanelHandler)


class PanelHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body, content_type='application/json; charset=utf-8'):
        if isinstance(body, dict):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def same_site(self):
        host = '127.0.0.1:' + str(self.server.server_port)
        return (self.headers.get('Host') == host
                and self.headers.get('Origin', 'http://' + host) == 'http://' + host
                and self.headers.get('Sec-Fetch-Site', 'none') in ('none', 'same-origin'))

    def authorized(self):
        expected = 'Bearer ' + self.server.token
        return self.same_site() and hmac.compare_digest(self.headers.get('Authorization', '').encode(), expected.encode())

    def do_GET(self):
        if not self.same_site():
            self.reply(403, {'ok': False}); return
        if self.path == '/health':
            if not self.authorized():
                self.reply(401, {'ok': False}); return
            self.reply(200, {'service': 'codex-project-keys-panel', 'version': 1}); return
        assets = {'/': ('index.html', 'text/html; charset=utf-8'),
                  '/index.html': ('index.html', 'text/html; charset=utf-8'),
                  '/app.js': ('app.js', 'application/javascript; charset=utf-8'),
                  '/style.css': ('style.css', 'text/css; charset=utf-8')}
        if self.path not in assets:
            self.reply(404, {'ok': False}); return
        name, content_type = assets[self.path]
        self.reply(200, (self.server.source / name).read_bytes(), content_type)

    def do_POST(self):
        if not self.authorized():
            self.reply(403, {'ok': False, 'error': '页面连接无效，请从 Codex 插件重新打开。'}); return
        if self.path != '/api' or self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
            self.reply(400, {'ok': False}); return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 65536:
                raise ValueError()
            request = json.loads(self.rfile.read(length))
            if not isinstance(request, dict) or request.get('action') not in ('snapshot', 'setup_hosts', 'verify_host', 'mark_ssh_notice_seen', 'inspect', 'diagnose', 'models', 'repair', 'initialize', 'test', 'save', 'reset'):
                raise ValueError()
        except (ValueError, TypeError):
            self.reply(400, {'ok': False, 'error': '请求格式无效。'}); return
        try:
            self.reply(200, {'ok': True, 'result': self.server.dispatch(request)})
        except Exception as error:
            # Only intentionally public UserError messages may reach the page.
            message = str(error) if type(error).__name__ == 'UserError' else '操作未完成，请检查配置与访问权限后重试。'
            self.reply(200, {'ok': False, 'error': message})


def healthy(record):
    try:
        port, token = record['port'], record['token']
        if not isinstance(port, int) or not 1 <= port <= 65535 or not isinstance(token, str):
            return False
        request = Request('http://127.0.0.1:' + str(port) + '/health', headers={'Authorization': 'Bearer ' + token})
        with build_opener(ProxyHandler({})).open(request, timeout=.8) as response:
            return json.load(response).get('service') == 'codex-project-keys-panel'
    except (OSError, ValueError, KeyError, TypeError):
        return False


def ensure_started():
    directory = data_directory()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.chmod(0o700)
    state = directory / 'web-ui.json'
    with (directory / 'web-ui-start.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            record = json.loads(state.read_text())
        except (OSError, ValueError):
            record = {}
        if not healthy(record):
            paths()  # Finish first-run compilation before starting the short health check.
            # The child binds its own available port, then atomically publishes it.
            with (directory / 'web-ui.log').open('ab') as log:
                process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--serve'],
                    env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'},
                    stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
            for _ in range(60):
                if process.poll() is not None:
                    raise RuntimeError('配置页面服务未启动。')
                try:
                    record = json.loads(state.read_text())
                except (OSError, ValueError):
                    record = {}
                if healthy(record):
                    break
                time.sleep(.1)
            else:
                raise RuntimeError('配置页面服务启动超时。')
    return 'http://127.0.0.1:' + str(record['port']) + '/#' + record['token']


def serve():
    manager = paths()
    os.environ['CPK_EXECUTABLE'] = str(Path(manager['app']) / 'Contents/MacOS/ProjectKeys')
    sys.path.insert(0, manager['source'])
    import backend
    from config_core import atomic_write
    server = PanelServer(('127.0.0.1', 0), manager['source'], backend.dispatch, secrets.token_urlsafe(40))
    record = {'port': server.server_port, 'token': server.token, 'pid': os.getpid()}
    atomic_write(data_directory() / 'web-ui.json', json.dumps(record))
    server.serve_forever()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--serve', action='store_true')
    args = parser.parse_args()
    if args.serve:
        serve()
