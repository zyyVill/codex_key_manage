import json
from pathlib import Path
import sys
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'plugins/project-keys'))
import web_ui


class PanelTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        def dispatch(request):
            self.calls.append(request)
            if request['action'] == 'save':
                return {'has_key': True, 'base_url': ''}
            if request['action'] == 'inspect':
                raise RuntimeError('private-key-must-not-leak')
            return {'projects': []}
        self.server = web_ui.PanelServer(('127.0.0.1', 0), ROOT / 'plugins/project-keys/manager/source', dispatch, 'panel-test-token')
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True); self.thread.start()
        self.base = 'http://127.0.0.1:' + str(self.server.server_port)

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join()

    def request(self, action=None, headers=None, path='/api', token='panel-test-token'):
        defaults = {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token}
        request = Request(self.base + path, data=json.dumps(action).encode() if action else None, headers={**defaults, **(headers or {})})
        return build_opener(ProxyHandler({})).open(request, timeout=3)

    def test_authenticated_page_load_and_no_file_traversal(self):
        with self.request(path='/') as response:
            self.assertIn(b'API Key', response.read())
            self.assertIn("connect-src 'self'", response.headers['Content-Security-Policy'])
        for path in ('/manager.json', '/../../auth.json', '/web_ui.py'):
            with self.assertRaises(HTTPError) as error:
                self.request(path=path)
            self.assertEqual(error.exception.code, 404)

    def test_reject_wrong_token_cross_origin_and_wrong_host_before_dispatch(self):
        attempts = [({'token': 'bad-token'}), ({'headers': {'Origin': 'https://untrusted.example'}}),
                    ({'headers': {'Host': 'untrusted.example'}}), ({'headers': {'Sec-Fetch-Site': 'cross-site'}})]
        for extra in attempts:
            with self.assertRaises(HTTPError) as error:
                self.request({'action': 'snapshot'}, **extra)
            self.assertEqual(error.exception.code, 403)
        self.assertEqual(self.calls, [])

    def test_save_reaches_backend_without_secret_in_reply_and_errors_are_redacted(self):
        with self.request({'action': 'save', 'id': 'a', 'key': 'dummy-project-key'}) as response:
            data = response.read()
        self.assertTrue(json.loads(data)['result']['has_key'])
        self.assertNotIn(b'dummy-project-key', data)
        self.assertEqual(self.calls[-1]['key'], 'dummy-project-key')
        with self.request({'action': 'inspect', 'id': 'a'}) as response:
            data = response.read()
        self.assertFalse(json.loads(data)['ok'])
        self.assertNotIn(b'private-key', data)


if __name__ == '__main__':
    unittest.main()
