import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import gateway
import host_manager
from config_core import UserError


class CCSwitchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.codex = self.root / 'codex'; self.codex.mkdir()
        (self.codex / 'config.toml').write_text('model_provider="custom"\n[model_providers.custom]\nbase_url="https://old.test/v1"\nrequires_openai_auth=true\n')
        (self.codex / 'auth.json').write_text('{"OPENAI_API_KEY":"old-key"}')
        self.database = self.root / 'cc-switch.db'
        with sqlite3.connect(self.database) as c:
            c.execute('CREATE TABLE providers(name TEXT,app_type TEXT,is_current INTEGER,settings_config TEXT)')
        self.environment = patch.dict(os.environ, {'CPK_CC_SWITCH_DB': str(self.database)})
        self.environment.start()
        self.select('First', 'first-key', 'https://first.test/v1')

    def tearDown(self):
        self.environment.stop(); self.temp.cleanup()

    def select(self, name, key, base):
        value = {'auth': {'OPENAI_API_KEY': key}, 'config': 'model_provider="custom"\n[model_providers.custom]\nbase_url="' + base + '"\nrequires_openai_auth=true\n'}
        with sqlite3.connect(self.database) as c:
            c.execute('UPDATE providers SET is_current=0')
            c.execute('INSERT INTO providers VALUES(?,?,?,?)', (name, 'codex', 1, json.dumps(value)))

    def test_models_use_current_defaults_and_guard_changed_destination(self):
        project = {'id': 'fresh'}
        data = self.root / 'data'
        request = {'expected_default': 'https://first.test/v1', 'base_url': '', 'key_action': 'default'}
        with patch.object(host_manager, 'upstream_request') as upstream:
            response = upstream.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"data":[{"id":"example-model"}]}'
            host_manager.available_models(project, self.codex, data, None, request, mac=True)
            self.assertEqual(upstream.call_args.args[:3], ('https://first.test/v1', '/models', 'first-key'))
            self.select('Second', 'second-key', 'https://second.test/v1')
            request.update(key_action='replace', key='dummy-draft')
            with self.assertRaisesRegex(UserError, '默认接口已更改'):
                host_manager.available_models(project, self.codex, data, None, request, mac=True)
            upstream.assert_called_once()
            request['base_url'] = 'https://draft.test/v1'
            host_manager.available_models(project, self.codex, data, None, request, mac=True)
            self.assertEqual(upstream.call_args.args[:3], ('https://draft.test/v1', '/models', 'dummy-draft'))
            self.assertFalse(data.exists())

    def test_default_tracks_selected_provider_and_public_state_has_no_key(self):
        self.assertEqual(gateway.original_key(self.codex), 'first-key')
        self.select('Second', 'second-key', 'https://second.test/v1')
        self.assertEqual(gateway.original_key(self.codex), 'second-key')
        public = host_manager.public_defaults(self.codex, self.root / 'data')
        self.assertEqual(public['default_source'], 'CC Switch · Second')
        self.assertEqual(public['effective_base_url'], 'https://second.test/v1')
        self.assertNotIn('second-key', json.dumps(public))
        self.assertNotIn('first-key', json.dumps(public))

    def test_missing_selected_key_or_broken_database_never_uses_old_key(self):
        self.select('No key', '', 'https://none.test/v1')
        with self.assertRaises(UserError):
            gateway.original_key(self.codex)
        with sqlite3.connect(self.database) as c:
            c.execute("UPDATE providers SET settings_config='broken' WHERE is_current=1")
        with self.assertRaises(UserError):
            gateway.original_key(self.codex)

    def test_cc_switch_export_restores_project_routing_and_keeps_current_settings(self):
        data = self.root / 'data'; data.mkdir()
        (data / 'settings.json').write_text(json.dumps({'token': 'test-token', 'port': 12345, 'projects': {'a': {'path': str(self.root / 'a'), 'has_key': True}}}))
        text = gateway.default_connection(self.codex)['data']
        self.assertEqual(text['model_provider'], 'custom')
        exported = 'model_provider="custom"\nmodel="new-model"\n[model_providers.custom]\nbase_url="https://first.test/v1"\nrequires_openai_auth=true\n[features]\nhooks=true\n'
        (self.codex / 'config.toml').write_text(exported)
        self.assertTrue(host_manager.follow_cc_switch(data, self.codex))
        from config_core import restored
        self.assertEqual(restored((self.codex / 'config.toml').read_text(), self.codex), exported)
        self.assertFalse(host_manager.follow_cc_switch(data, self.codex))
        # No saved overrides: do not take over CC Switch's config.
        (data / 'settings.json').write_text('{"projects": {}}')
        (self.codex / 'config.toml').write_text(exported)
        self.assertFalse(host_manager.follow_cc_switch(data, self.codex))
        self.assertEqual((self.codex / 'config.toml').read_text(), exported)

    def test_router_uses_cc_default_but_keeps_project_override(self):
        data = self.root / 'data'; data.mkdir()
        (data / 'settings.json').write_text(json.dumps({'token': 'test-token', 'projects': {'a': {'path': str(self.root / 'a'), 'has_key': True}}, 'default': {}}))
        router = gateway.Router(('127.0.0.1', 0), data, self.codex, key_lookup=lambda k: 'project-key')
        try:
            with patch.object(gateway, 'thread_cwd', return_value=str(self.root / 'a')):
                base, key, _, _ = router.credentials({'Authorization': 'Bearer test-token', 'Thread-Id': 'a'}, True)
                self.assertEqual((base, key), ('https://first.test/v1', 'project-key'))
            with patch.object(gateway, 'thread_cwd', return_value=str(self.root / 'b')):
                base, key, _, _ = router.credentials({'Authorization': 'Bearer test-token', 'Thread-Id': 'b'}, True)
                self.assertEqual((base, key), ('https://first.test/v1', 'first-key'))
                self.select('Second', 'second-key', 'https://second.test/v1')
                base, key, _, _ = router.credentials({'Authorization': 'Bearer test-token', 'Thread-Id': 'b'}, True)
                self.assertEqual((base, key), ('https://second.test/v1', 'second-key'))
        finally:
            router.server_close()


if __name__ == '__main__':
    unittest.main()
