import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, ProxyHandler, build_opener

import gateway
import validation
from config_core import UserError


class MockRelay(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.server.requests.append((self.path, self.headers.get('Authorization'),
                                     self.rfile.read(int(self.headers['Content-Length']))))
        status, content_type, body = self.server.result
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('X-Request-Id', 'test-request-id')
        self.end_headers()
        self.wfile.write(body)


class ValidationTests(unittest.TestCase):
    missing = (404, 'application/json',
               b'{"error":{"code":"DeploymentNotFound","message":"upstream-private"}}')
    delta = b'data: {"type":"response.output_text.delta","delta":"OK"}\n\n'
    done = b'data: {"type":"response.completed","response":{"status":"completed"}}\n\n'

    def serve(self, server):
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return 'http://127.0.0.1:' + str(server.server_port) + '/v1'

    def setUp(self):
        self.relay = ThreadingHTTPServer(('127.0.0.1', 0), MockRelay)
        self.relay.requests = []
        self.relay.result = self.missing
        self.base = self.serve(self.relay)

    def check(self):
        return validation.check_model('tactile', 'test-model', self.base, 'new-key', {}, 'auto')

    def test_requires_completed_stream_with_text_and_synthetic_body(self):
        self.relay.result = (200, 'text/event-stream', self.delta + self.done)
        self.check()
        self.assertEqual(len(self.relay.requests), 1)
        path, auth, body = self.relay.requests[0]
        self.assertEqual(path, '/v1/responses')
        self.assertEqual(auth, 'Bearer new-key')
        data = json.loads(body)
        self.assertTrue(data['stream'])
        self.assertFalse(data['store'])
        self.assertEqual(data['model'], 'test-model')
        self.assertEqual(data['input'][0]['content'][0]['text'], 'Reply only OK')

    def test_http_success_without_completion_is_rejected(self):
        for value in (self.delta, self.done, self.delta + b'data: [DONE]\n\n',
                      self.delta + b'data: {"type":"response.failed"}\n\n',
                      self.delta + b'data: {"type":"response.completed","response":{"status":"failed"}}\n\n',
                      b'data: {}\n\n', b'data: ???', b''):
            with self.subTest(value=value), self.assertRaises(UserError):
                self.relay.result = (200, 'text/event-stream', value)
                self.check()

    def test_no_upstream_body_or_key_in_error(self):
        with self.assertRaisesRegex(UserError, 'tactile.*test-model.*DeploymentNotFound') as caught:
            self.check()
        self.assertNotIn('upstream-private', str(caught.exception))
        for status in (401, 403, 404, 429, 503):
            self.relay.result = (status, 'text/plain', b'Bearer new-key')
            with self.assertRaisesRegex(UserError, str(status)) as caught:
                self.check()
            self.assertNotIn('new-key', str(caught.exception))
        with patch.object(validation, 'upstream_request', side_effect=TimeoutError('new-key')):
            with self.assertRaisesRegex(UserError, '超时') as caught:
                self.check()
            self.assertNotIn('new-key', str(caught.exception))

    def test_proxy_and_direct_do_not_change_url_or_key(self):
        with patch.dict(os.environ, {'NO_PROXY': '*', 'HTTPS_PROXY': 'http://invalid.test:9999'}), \
                patch.object(gateway, 'build_opener') as op:
            for mode, host in (('proxy7897', '127.0.0.1:7897'), ('direct', 'relay.test')):
                gateway.upstream_request('https://relay.test/v1', '/responses', 'fake', {}, mode, b'{}', {}, 1)
                req = op.return_value.open.call_args.args[0]
                self.assertEqual(req.host, host)
                self.assertEqual(req.get_header('Host'), 'relay.test')
                self.assertEqual(req.selector, '/v1/responses')
                self.assertEqual(req._tunnel_host, 'relay.test' if mode == 'proxy7897' else None)
                self.assertEqual(req.full_url, 'https://relay.test/v1/responses')
                self.assertEqual(req.get_header('Authorization'), 'Bearer fake')
                self.assertFalse(op.call_args.args[0].proxies)
            gateway.upstream_request(self.base, '/responses', 'fake', {}, 'proxy7897', b'{}', {}, 1)
            self.assertEqual(op.return_value.open.call_args.args[0].host, self.base.split('/')[2])

    def test_proxy_port_can_be_isolated_per_remote_mac(self):
        with patch.object(gateway, 'build_opener') as op:
            gateway.upstream_request('https://relay.test/v1', '/responses', 'fake', {},
                                     'proxy7897', b'{}', {}, 1, proxy_port=28765)
            req = op.return_value.open.call_args.args[0]
            self.assertEqual(req.host, '127.0.0.1:28765')
            self.assertEqual(req.get_header('Host'), 'relay.test')
            self.assertEqual(req.full_url, 'https://relay.test/v1/responses')

    def test_gateway_annotates_specific_404_only_and_preserves_request_id(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            project = {'name': 'tactile', 'path': str(root/'p'), 'has_key': True,
                       'base_url': self.base, 'network': 'direct'}
            codex = root/'codex'
            codex.mkdir()
            (codex/'config.toml').write_text('model="test-model"\n')
            (root/'settings.json').write_text(json.dumps({'token':'loopback', 'projects':{'p':project}}))
            addr = self.serve(gateway.Router(('127.0.0.1', 0), root, codex, key_lookup=lambda _: 'new-key'))
            test_input = b'{"model":"test-model","input":"do-not-repeat"}'
            req = Request(addr + '/responses', data=test_input, headers={'Authorization':'Bearer loopback',
                          'X-Codex-Turn-Metadata':json.dumps({'workspaces':{project['path']:{}}})})
            op = build_opener(ProxyHandler({}))
            for body in (self.missing[2], b'some unrelated 404', b'a'*100000):
                self.relay.result = (404, 'application/json', body)
                with self.assertRaises(HTTPError) as caught:
                    op.open(req, timeout=5)
                with caught.exception as result:
                    self.assertEqual(result.status, 404)
                    self.assertEqual(result.headers['X-Request-Id'], 'test-request-id')
                    reply = result.read()
                    self.assertEqual(len(reply), int(result.headers['Content-Length']))
                    if body == self.missing[2]:
                        error = json.loads(reply)['error']
                        self.assertEqual(error['code'], 'DeploymentNotFound')
                        self.assertRegex(error['message'], 'tactile.*test-model')
                        for hidden in (b'do-not-repeat', b'new-key', b'upstream-private'):
                            self.assertNotIn(hidden, reply)
                    else:
                        self.assertEqual(reply, body)
            self.assertEqual(self.relay.requests, [('/v1/responses', 'Bearer new-key', test_input)] * 3)


if __name__ == '__main__':
    unittest.main()
