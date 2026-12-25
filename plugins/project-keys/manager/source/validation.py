"""Small streaming Responses check. Never include bodies or credentials in errors."""
import json
import re
import time
from http.client import HTTPException
from urllib.error import HTTPError
from config_core import UserError
from gateway import NETWORKS, deployment_message, deployment_missing, upstream_request


def complete_stream(response):
    if response.headers.get_content_type() != 'text/event-stream':
        return False
    deadline = time.monotonic() + 24
    remaining = 512 * 1024
    output = False
    while remaining > 0 and time.monotonic() < deadline:
        line = response.readline(remaining)
        if not line:
            break
        remaining -= len(line)
        if not line.startswith(b'data:'):
            continue
        payload = line[5:].strip()
        if not payload or payload == b'[DONE]':
            break
        event = json.loads(payload)
        kind = event.get('type')
        if kind in ('error', 'response.failed', 'response.incomplete'):
            return False
        if kind == 'response.output_text.delta' and str(event.get('delta') or '').strip():
            output = True
        if kind == 'response.completed':
            item = event.get('response') or {}
            if item.get('error') or item.get('status', 'completed') != 'completed':
                return False
            return output or any(
                part.get('type') == 'output_text' and (part.get('text') or '').strip()
                for obj in item.get('output', []) for part in obj.get('content', []))
    return False


def check_model(label, model, base, key, provider, network, proxy_port=7897):
    if not model or not isinstance(model, str) or not re.fullmatch(r'[\w./:@+-]{1,128}', model):
        raise UserError('未找到可验证的 Codex 模型，请先设置当前主机的默认模型。')
    if not key:
        raise UserError('未找到保存的项目 Key。请重新输入。')
    body = json.dumps({'model': model, 'store': False, 'stream': True,
                       'input': [{'role': 'user', 'content': [
                           {'type': 'input_text', 'text': 'Reply only OK'}]}]}).encode()
    headers = {'Content-Type': 'application/json', 'Accept': 'text/event-stream'}
    route = NETWORKS[network]
    try:
        with upstream_request(base, '/responses', key, provider, network, body, headers, 24,
                              proxy_port=proxy_port) as r:
            if r.status == 200 and complete_stream(r):
                return
        issue = '未收到有效的流式文本和完成事件'
    except HTTPError as exc:
        with exc:
            try:
                raw = exc.read(65536)
            except (OSError, HTTPException):
                raw = b''
            code = exc.code
            if code == 404 and deployment_missing(raw):
                raise UserError(f'HTTP 404 · {route} · ' + deployment_message(label, model)
                                + ' 原连接未变。') from None
            reason = {401: '认证失败', 403: '无访问权限', 404: '请核对 Base URL 和 Responses 路径',
                      429: '请检查调用限额', 503: '请检查模型分组及可用通道'}.get(code, '中转服务拒绝了测试请求')
            issue = f'HTTP {code}，{reason}'
    except (OSError, HTTPException):
        issue = '连接超时或中断，请检查网络路径和中转站'
    except (ValueError, AttributeError, RecursionError, TypeError):
        issue = '流式响应格式异常'
    raise UserError(f'项目「{label}」· {model} · {route} · {issue}。原连接未变。')
