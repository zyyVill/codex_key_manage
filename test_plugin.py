import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'plugins/project-keys'))
spec = importlib.util.spec_from_file_location('project_keys_plugin', ROOT / 'plugins/project-keys/server.py')
bridge = importlib.util.module_from_spec(spec); spec.loader.exec_module(bridge)


class PluginTests(unittest.TestCase):
    def test_stdio_handshake_notification_and_tool_list(self):
        requests = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-11-25'}},
                    {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                    {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}]
        result = subprocess.run([sys.executable, str(ROOT / 'plugins/project-keys/server.py')],
                                input=''.join(json.dumps(r) + '\n' for r in requests), capture_output=True, text=True, timeout=5, check=True)
        responses = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(len(responses), 2)
        self.assertEqual(responses[0]['result']['protocolVersion'], '2025-11-25')
        self.assertEqual({t['name'] for t in responses[1]['result']['tools']}, {'open_manager', 'list_projects', 'connection_status'})

    def test_public_tools_use_allowlist_and_strip_url_credentials(self):
        fixture = {'default': {'auth_source': 'CC Switch · test', 'base_url': 'https://user:secret@example.test/v1?key=secret', 'key': 'secret'},
                   'projects': [{'id': 'a', 'name': 'A', 'path': '/tmp/a', 'remote': False, 'host_name': '本机',
                                 'config': {'managed': True, 'has_key': True, 'key': 'secret', 'token': 'secret'}}]}
        with patch.object(bridge, 'snapshot', return_value=fixture):
            for tool in ('list_projects', 'connection_status'):
                result = bridge.call_tool(tool, {})
                self.assertNotIn('secret', json.dumps(result))
                self.assertNotIn('token', json.dumps(result))

    def test_reject_secret_arguments_without_echoing_them(self):
        with patch.object(bridge, 'snapshot') as snapshot:
            result = bridge.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'list_projects', 'arguments': {'key': 'secret-value'}}})
            self.assertTrue(result['result']['isError'])
            self.assertNotIn('secret-value', json.dumps(result))
            snapshot.assert_not_called()

    def test_open_launches_fixed_native_manager(self):
        app = Path('/tmp/test manager/Project Keys.app')
        with patch.object(bridge, 'ensure_app', return_value=app), \
             patch.object(bridge.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as run:
            result = bridge.call_tool('open_manager', {})
            self.assertTrue(result['opened'])
            self.assertEqual(result['window'], 'standalone-right')
            self.assertEqual(run.call_args.args[0], ['/usr/bin/open', str(app)])


if __name__ == '__main__':
    unittest.main()
