import hashlib
import importlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import config_core as core
import backend


class ConfigTests(unittest.TestCase):
    def test_ssh_notice_is_local_and_persistent(self):
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(backend, 'DATA', Path(temp) / 'preferences'), \
             patch.object(backend, 'state_values', return_value={}), \
             patch.object(backend, 'all_projects', return_value=[]), \
             patch.object(backend, 'public_defaults', return_value={
                 'effective_base_url': '', 'default_provider': '', 'default_source': ''}), \
             patch.object(backend, 'remote_call') as remote:
            self.assertFalse(backend.snapshot()['ssh_notice_seen'])
            backend.dispatch({'action': 'mark_ssh_notice_seen'})
            self.assertTrue(backend.snapshot()['ssh_notice_seen'])
            self.assertTrue(backend.snapshot()['first_setup'])
            remote.assert_not_called()

    def test_host_route_preserves_provider_id_and_restores_original_settings(self):
        from host_manager import managed_global
        original = '# settings\nmodel_provider="custom"\n[model_providers.custom]\nname="Existing"\nbase_url="https://example.test/v1"\nrequires_openai_auth=true\n[features]\nkeep=true\n'
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        updated = managed_global(original, 12345, 'dummy-local-token', temp.name)
        parsed = core.tomllib.loads(updated)
        self.assertEqual(parsed['model_provider'],'custom')
        self.assertEqual(parsed['model_providers']['custom']['base_url'],'http://127.0.0.1:12345/v1')
        self.assertEqual(core.restored(updated, temp.name),original)
        self.assertEqual(managed_global(updated,12345,'dummy-local-token',temp.name),updated)

    def test_gateway_upgrade_must_finish_before_new_config_can_be_used(self):
        import host_manager
        with patch.object(host_manager, 'service_version', return_value=2), \
             patch.object(host_manager, 'restart_service') as restart, \
             patch.object(host_manager.time, 'sleep'):
            with self.assertRaises(core.UserError):
                host_manager.start_service('.', '.', '.', False)
            restart.assert_called_once()

    def test_round_trip_and_idempotent_overlay(self):
        originals = ['', 'model = "demo"', '# user\nmodel_provider = "custom" # keep this\nmodel = "gpt"\n\n[features]\nx = true\n',
                     '[model_providers.other]\nmodel_provider = "value in a table"\nbase_url = "https://old.example/v1"\n']
        for original in originals:
            with self.subTest(original=original):
                managed = core.overlay(original, 'abc', 'https://one.example/v1', '/usr/bin/python3', ['/helper', 'abc'], '/tmp')
                self.assertEqual(core.restored(managed), original)
                self.assertEqual(core.overlay(managed, 'abc', 'https://one.example/v1', '/usr/bin/python3', ['/helper', 'abc'], '/tmp'), managed)
                changed = core.overlay(managed, 'abc', 'https://two.example/v1', '/usr/bin/python3', ['/helper', 'abc'], '/tmp')
                self.assertEqual(core.restored(changed), original)
                self.assertEqual(core.tomllib.loads(changed)['model_providers']['cpk_abc']['base_url'], 'https://two.example/v1')

    def test_keeps_unrelated_edits_on_reset(self):
        original = 'model_provider = "custom"\n[features]\nx = true\n'
        managed = core.overlay(original, 'abc', 'https://one.example/v1', '/usr/bin/python3', ['h'], '/tmp')
        managed = managed.replace('x = true', 'x = false')
        self.assertEqual(core.restored(managed), original.replace('x = true', 'x = false'))

    def test_corrupt_markers_and_urls_rejected(self):
        for value in ['not-a-url', 'https://key:password@example.com/v1', 'https://example.com/v1?key=secret', 'http://remote.example/v1']:
            with self.assertRaises(core.UserError):
                core.validate_url(value)
        self.assertEqual(core.validate_url('http://127.0.0.1:15721/v1/'), 'http://127.0.0.1:15721/v1')
        with self.assertRaises(core.UserError):
            core.overlay(core.BEGIN + 'bad', 'id', 'https://example.com/v1', '/bin/x', [], '/tmp')

    def test_concurrent_write_and_symlink_are_not_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with self.assertRaises(core.UserError):
                core.write_project(root, 'new', 'stale-hash', root / 'backups')
            (root / 'elsewhere').mkdir()
            (root / '.codex').symlink_to(root / 'elsewhere', target_is_directory=True)
            with self.assertRaises(core.UserError):
                core.write_project(root, 'new', hashlib.sha256(b'').hexdigest(), root / 'backups')


if __name__ == '__main__':
    unittest.main()
