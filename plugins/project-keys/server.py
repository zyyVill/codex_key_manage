#!/usr/bin/env python3
"""Small stdio MCP bridge for the standalone project manager window."""
import json
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit, urlunsplit

# Reading the signed app's backend must not add cache files to its bundle.
sys.dont_write_bytecode = True


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from manager.build import ensure_app, SetupError, VERSION, check_runtime


def snapshot():
    check_runtime()
    sys.path.insert(0, str(ROOT / 'manager/source'))
    import backend
    return backend.snapshot()


def safe_url(value):
    if not value:
        return ''
    parsed = urlsplit(value)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return '地址含认证参数，请在管理窗口查看'
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, '', ''))


def public_config(config):
    fields = ('loaded', 'exists', 'managed', 'has_key', 'enabled', 'service_running', 'default_provider', 'default_source', 'model')
    value = {k: config[k] for k in fields if k in config}
    for field in ('base_url', 'effective_base_url'):
        if field in config:
            value[field] = safe_url(config[field])
    return value


def call_tool(name, arguments):
    if arguments:
        raise ValueError('此工具不接受参数。请在管理窗口中填写 Key。')
    if name == 'open_manager':
        app = ensure_app()
        result = subprocess.run(['/usr/bin/open', str(app)], capture_output=True, timeout=10)
        if result.returncode:
            raise SetupError('未能打开 macOS 管理窗口，请确认当前是本机桌面会话。')
        return {'opened': True, 'window': 'standalone-right',
                'message': '已在屏幕右侧打开项目 Key 管理窗口。默认连接交给 CC Switch；请只在窗口中填写项目 Key。'}
    if name not in ('list_projects', 'connection_status'):
        raise ValueError('未知工具。')
    data = snapshot()
    if name == 'list_projects':
        return {'projects': [{**{k: p[k] for k in ('id', 'name', 'path', 'remote', 'host_name')},
                              'connection': public_config(p.get('config', {})) if 'config' in p else {'loaded': False}}
                             for p in data['projects']]}
    default = data['default']
    return {'local_default': {'source': default.get('auth_source', ''), 'provider': default.get('provider', ''),
                              'model': default.get('model', ''), 'base_url': safe_url(default.get('base_url', '')),
                              'project_routing_enabled': default.get('enabled', False),
                              'service_running': default.get('service_running', False)},
            'project_count': len(data['projects']),
            'local_overrides': sum(bool(p.get('config', {}).get('managed')) for p in data['projects'] if not p['remote']),
            'remote_status': '远程状态请在管理窗口选择项目读取。服务器默认连接独立于 Mac。',
            'priority': '项目填写的选项优先；本机留空继承 CC Switch；不维护单独的默认 Key。'}


TOOLS = [
    {'name': 'open_manager', 'description': '在屏幕右侧打开独立的项目 Key 管理窗口。Key 只在窗口内输入，项目留空继承 CC Switch。',
     'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False},
     'annotations': {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False}},
    *[{'name': name, 'description': description,
       'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False},
       'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False}}
      for name, description in [('list_projects', '只读列出 Codex 项目及本机独立设置状态。不返回 Key，不连接远程服务器。'),
                                ('connection_status', '查看本机 CC Switch 默认来源、项目数量与分配服务状态。不返回 Key。')]]
]


def handle(request):
    if not isinstance(request, dict) or 'id' not in request:
        return None
    request_id = request['id']
    method, params = request.get('method'), request.get('params') or {}
    if method == 'initialize':
        versions = ('2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25', '2026-07-28')
        requested = params.get('protocolVersion')
        result = {'protocolVersion': requested if requested in versions else '2025-11-25',
                  'capabilities': {'tools': {}}, 'serverInfo': {'name': 'project-keys', 'version': VERSION},
                  'instructions': 'open_manager 会在屏幕右侧打开独立管理窗口。Key 只在窗口输入。'}
    elif method == 'ping':
        result = {}
    elif method == 'tools/list':
        result = {'tools': TOOLS}
    elif method == 'tools/call':
        try:
            arguments = params.get('arguments') or {}
            if not isinstance(arguments, dict):
                raise ValueError('参数格式无效。')
            value = call_tool(params.get('name'), arguments)
            result = {'content': [{'type': 'text', 'text': json.dumps(value, ensure_ascii=False)}]}
        except SetupError as error:
            result = {'isError': True, 'content': [{'type': 'text', 'text': str(error)}]}
        except Exception:
            # Never echo exception details, raw configs, or caller arguments.
            result = {'isError': True, 'content': [{'type': 'text', 'text': '操作未完成，请检查本机管理窗口；不要在聊天中发送 Key。'}]}
    else:
        return {'jsonrpc': '2.0', 'id': request_id, 'error': {'code': -32601, 'message': 'Method not found'}}
    return {'jsonrpc': '2.0', 'id': request_id, 'result': result}


def main():
    for line in sys.stdin.buffer:
        try:
            request = json.loads(line) if len(line) <= 1048576 else None
            response = handle(request)
        except Exception:
            response = {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Invalid request'}}
        if response is not None:
            print(json.dumps(response, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    if sys.argv[1:] == ['--open']:
        try:
            call_tool('open_manager', {})
        except SetupError as error:
            sys.exit(str(error))
    else:
        main()
