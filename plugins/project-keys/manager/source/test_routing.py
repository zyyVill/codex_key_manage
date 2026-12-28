import hashlib
import json
import os
from pathlib import Path
import plistlib
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock, patch
from urllib.request import build_opener, ProxyHandler, Request
from urllib.error import HTTPError
import config_core as core
import backend
import gateway
import host_manager
import remote_agent


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.codex = self.root / 'codex'; self.codex.mkdir()
        self.data = self.root / 'settings'
        self.project = self.root / 'project'; self.project.mkdir()
        self.original = '# unchanged user settings\nmodel_provider = "custom"\nmodel="gpt-test"\n[model_providers.custom]\nname="Original"\nbase_url="https://original.example/v1"\nrequires_openai_auth=true\n[features]\nkeep=true\n'
        (self.codex / 'config.toml').write_text(self.original)
        (self.codex / 'auth.json').write_text(json.dumps({'OPENAI_API_KEY': 'original-test-key'}))
        self.p = {'id': 'project-one', 'name': '项目', 'path': str(self.project)}
        self.keys = {}
        self.start = patch.object(host_manager, 'start_service'); self.start_mock = self.start.start()
        self.check = patch.object(host_manager, 'check_model')
        self.verify = self.check.start()
        self.addCleanup(self.check.stop)

    def tearDown(self):
        self.start.stop(); self.temp.cleanup()

    def test_remote_proxy_port_is_stable_and_machine_specific(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp)
            project = {'connection': {'hostname': 'shared.example', 'sshPort': 22}}
            with patch.object(backend, 'DATA', data):
                first = backend.remote_proxy_port(project)
                self.assertEqual(first, backend.remote_proxy_port(project))
                self.assertGreaterEqual(first, 20000)
                self.assertLessEqual(first, 39999)
                (data / '.machine-id').write_text('different-mac-id-0000000000000000')
                second = backend.remote_proxy_port(project)
                self.assertNotEqual(first, second)

    def run_apply(self, **changes):
        request = {'action': 'save', 'key_action': 'default', 'base_url': '',
                   'expected_hash': str(gateway.read_settings(self.data).get('version', 0)), **changes}
        return host_manager.apply(self.p, request, self.codex, self.data, Path(__file__).parent,
                                  lambda k: self.keys.get(k,''), lambda k,v: self.keys.update({k:v}),
                                  lambda k: self.keys.pop(k,None), False)

    def test_provider_backup_migrates_legacy_marker_and_restores_exact_text(self):
        fragment = '[model_providers.custom]\nexperimental_bearer_token="mock-private"\nbase_url="https://example.test/v1"\n'
        head = 'model_provider="custom"\nmodel="test"\n'
        tail = '[features]\nkeep=true\n'
        encoded = core.base64.b64encode(fragment.encode()).decode()
        legacy = head + core.HOST_BEGIN + '# original: ' + encoded + '\n[model_providers.custom]\nname="local"\n' + core.HOST_END + tail
        original = head + fragment + tail
        self.assertEqual(core.restored(legacy, self.codex), original)
        self.assertFalse((self.codex / '.cpk-backups').exists())
        managed = host_manager.managed_global(legacy, 11111, 'dummy-router', self.codex)
        self.assertNotIn('mock-private', managed)
        self.assertNotIn(encoded, managed)
        self.assertIn('# original-ref: ', managed)
        folder = self.codex / '.cpk-backups'
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        backup, = folder.iterdir()
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(backup.read_text(), fragment)
        self.assertEqual(core.restored(managed, self.codex), original)
        self.assertEqual(host_manager.managed_global(managed, 11111, 'dummy-router', self.codex), managed)
        self.assertEqual(len(list(folder.iterdir())), 1)
        self.assertEqual(core.restored(managed.replace('keep=true', 'keep=false'), self.codex),
                         original.replace('keep=true', 'keep=false'))

    def test_private_backup_missing_damaged_or_unsafe_stops_save(self):
        self.run_apply(key_action='replace', key='dummy-one')
        current = (self.codex / 'config.toml').read_text()
        backup, = (self.codex / '.cpk-backups').iterdir()
        original = backup.read_bytes()
        backup.chmod(0o644)
        with self.assertRaises(core.UserError):
            core.restored(current, self.codex)
        backup.chmod(0o600)
        backup.write_text('changed=true')
        with self.assertRaises(core.UserError):
            self.run_apply(action='reset')
        backup.unlink()
        with self.assertRaises(core.UserError):
            self.run_apply(action='reset')
        target = self.root / 'elsewhere'
        target.write_bytes(original)
        target.chmod(0o600)
        backup.symlink_to(target)
        with self.assertRaises(core.UserError):
            core.restored(current, self.codex)
        self.assertEqual(self.keys, {'project-one': 'dummy-one'})
        self.assertEqual((self.codex / 'config.toml').read_text(), current)
        self.assertEqual((self.data / 'backups').stat().st_mode & 0o777, 0o700)

    def test_builtin_selector_private_roundtrip(self):
        for original in ('model="test"\n', 'model_provider="openai" # private-note\nmodel="test"\n'):
            text = host_manager.managed_global(original, 11111, 'dummy', self.codex)
            self.assertEqual(core.restored(text, self.codex), original)
            self.assertNotIn(core.base64.b64encode(original.splitlines(True)[0].encode()).decode(), text)

    def test_new_ssh_project_missing_defaults_then_read_with_unsaved_pair(self):
        project = {**self.p, 'remote': True}
        request = {'action': 'models', 'project': project, 'key_action': 'default',
                   'base_url': '', 'key': '', 'network': 'direct', 'expected_hash': '0'}
        home = self.root / 'ssh-home'
        home.mkdir()
        (home / '.codex').symlink_to(self.codex, target_is_directory=True)
        with patch.object(remote_agent.Path, 'home', return_value=home), \
             patch.object(remote_agent, 'directory', return_value=self.data), \
             patch.object(host_manager, 'original_key', side_effect=core.UserError('missing')) as default_key, \
             patch.object(remote_agent, 'get_secret') as saved_key, \
             patch.object(host_manager, 'upstream_request') as upstream:
            with self.assertRaisesRegex(core.UserError, '服务器.*API Key.*Base URL'):
                remote_agent.handle_remote(request)
            request['base_url'] = 'https://draft.example/v1'
            with self.assertRaisesRegex(core.UserError, '服务器.*API Key'):
                remote_agent.handle_remote(request)
            upstream.assert_not_called()
            response = upstream.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"data":[{"id":"new-model"}]}'
            request.update(key_action='replace', key='dummy-draft')
            result = remote_agent.handle_remote(request)
            self.assertEqual(result, {'models': ['new-model']})
            self.assertEqual(upstream.call_args.args[:3], ('https://draft.example/v1', '/models', 'dummy-draft'))
            self.assertEqual(upstream.call_args.args[4], 'direct')
            self.assertEqual(default_key.call_count, 2)
            saved_key.assert_not_called()
            self.assertFalse(self.data.exists())
            self.assertEqual((self.codex / 'config.toml').read_text(), self.original)

    def test_models_missing_server_url_and_stale_version_stop_before_request(self):
        connection = {'provider': {}, 'name': 'custom', 'data': {}}
        with patch.object(host_manager, 'default_connection', return_value=connection), \
             patch.object(host_manager, 'upstream_request') as upstream:
            with self.assertRaisesRegex(core.UserError, '服务器.*Base URL'):
                host_manager.available_models(self.p, self.codex, self.data, None, {'key_action': 'default'})
            with self.assertRaisesRegex(core.UserError, '项目配置已更改'):
                host_manager.available_models(self.p, self.codex, self.data, None, {'expected_hash': '7'})
            upstream.assert_not_called()

    def test_saved_key_and_catalogue_http_error_do_not_fall_back(self):
        core.atomic_write(self.data / 'settings.json', json.dumps({'projects': {
            self.p['id']: {'has_key': True, 'base_url': 'https://saved.example/v1'}}}))
        with patch.object(host_manager, 'original_key') as default_key, \
             patch.object(host_manager, 'upstream_request') as upstream:
            upstream.side_effect = HTTPError('https://saved.example/v1/models', 401, 'secret-msg', {}, None)
            with self.assertRaisesRegex(core.UserError, '401.*API Key') as error:
                host_manager.available_models(self.p, self.codex, self.data, lambda _: 'dummy-saved')
            self.assertNotIn('secret-msg', str(error.exception))
            self.assertEqual(upstream.call_args.args[:3], ('https://saved.example/v1', '/models', 'dummy-saved'))
            default_key.assert_not_called()
            upstream.assert_called_once()

    def test_models_follow_pending_resume_and_replacement_url(self):
        core.atomic_write(self.data / 'settings.json', json.dumps({'projects': {
            self.p['id']: {'key_paused': True, 'base_url': 'https://project.example/v1'}}}))
        with patch.object(host_manager, 'upstream_request') as upstream:
            result = upstream.return_value.__enter__.return_value
            result.status = 200
            result.read.return_value = b'{"data":[{"id":"demo"}]}'
            for action, expected, key in [('keep', 'original', 'original-test-key'),
                                           ('resume', 'project', 'mock-saved'),
                                           ('replace', 'project', 'mock-new')]:
                payload = {'key_action': action, 'key': 'mock-new'}
                host_manager.available_models(self.p, self.codex, self.data, lambda _: 'mock-saved', payload)
                self.assertEqual(upstream.call_args.args[:3], (f'https://{expected}.example/v1', '/models', key))

    def test_unmatched_projects_snapshot_only_returns_display_metadata(self):
        core.atomic_write(self.data / 'settings.json', json.dumps({'projects': {
            'gone': {'name': '旧项目', 'path': '/old', 'key_paused': True, 'token': 'hidden'},
            'active': {'path': '/active'}}}))
        with patch.object(backend, 'CODEX', self.codex), patch.object(backend, 'DATA', self.data), \
             patch.object(backend, 'all_projects', return_value=[{'id': 'active', 'remote': False, 'path': '/active'}]), \
             patch.object(backend, 'keychain') as keychain:
            result = backend.snapshot()
            keychain.assert_not_called()
        self.assertNotIn('hidden', json.dumps(result))
        self.assertEqual([r['name'] for r in result['orphaned_projects']], ['旧项目'])
        self.assertTrue(result['orphaned_projects'][0]['has_key'])

    def test_project_isolation_defaults_and_reset(self):
        self.run_apply(key_action='replace', key='project-key')
        self.assertFalse((self.project / '.codex').exists())
        self.assertEqual(self.keys['project-one'], 'project-key')
        global_text = (self.codex / 'config.toml').read_text()
        self.assertNotIn('project-key', global_text)
        self.assertEqual(core.tomllib.loads(global_text)['model_provider'], 'custom')
        self.assertIn(core.HOST_BEGIN, global_text)
        settings = gateway.read_settings(self.data)
        self.assertNotIn('project-key', json.dumps(settings))
        self.assertEqual(gateway.original_defaults(self.codex)[2], 'custom')
        self.assertEqual(gateway.original_key(self.codex), 'original-test-key')
        self.run_apply(action='reset')
        self.assertEqual((self.codex / 'config.toml').read_text(), self.original)
        self.assertFalse(self.keys)

    def test_default_connection_is_read_only(self):
        self.p = {'id': 'default:local', 'name': '默认配置', 'path': '', 'is_default': True}
        with self.assertRaises(core.UserError):
            self.run_apply(key_action='replace', key='default-override', base_url='https://new.example/v1')
        defaults = host_manager.public_defaults(self.codex, self.data)
        self.assertFalse(defaults['has_key'])
        self.assertEqual(defaults['effective_base_url'], 'https://original.example/v1')
        self.assertEqual(self.keys, {})
        self.assertEqual((self.codex / 'config.toml').read_text(), self.original)

    def test_stale_edit_rejected_without_touching_credentials(self):
        self.run_apply(key_action='replace', key='old-key')
        with self.assertRaises(core.UserError):
            self.run_apply(key_action='replace', key='new-key', expected_hash='0')
        self.assertEqual(self.keys['project-one'], 'old-key')

    def test_pause_and_failed_resume_keep_original_account_and_default_address(self):
        self.run_apply(key_action='replace', key='project-key', base_url='https://project.test/v1')
        result = self.run_apply(key_action='pause', network='proxy7897')
        self.assertTrue(result['key_paused'])
        self.assertFalse(result['has_key'])
        self.assertEqual(result['base_url'], 'https://project.test/v1')
        self.assertEqual(result['effective_base_url'], 'https://original.example/v1')
        self.assertEqual(self.verify.call_args.args[2:4], ('https://original.example/v1', 'original-test-key'))
        self.assertEqual(self.verify.call_args.args[-1], 'proxy7897')
        before = (self.data/'settings.json').read_bytes()
        self.verify.side_effect = core.UserError('DeploymentNotFound')
        with self.assertRaisesRegex(core.UserError, 'DeploymentNotFound'):
            self.run_apply(key_action='resume', base_url=result['base_url'])
        self.assertEqual(self.verify.call_args.args[2:4], ('https://project.test/v1', 'project-key'))
        self.assertEqual((self.data/'settings.json').read_bytes(), before)
        self.assertEqual(self.keys, {'project-one': 'project-key'})
        self.verify.side_effect = None
        result = self.run_apply(key_action='resume', base_url=result['base_url'])
        self.assertTrue(result['has_key'])
        self.assertFalse(result['key_paused'])
        self.assertEqual(result['effective_base_url'], 'https://project.test/v1')

    def test_check_only_and_failed_replace_preserve_live_settings(self):
        self.run_apply(key_action='replace', key='project-key')
        s = (self.data/'settings.json').read_bytes()
        c = (self.codex/'config.toml').read_bytes()
        result = self.run_apply(action='test', key_action='replace', key='new-key')
        self.assertEqual(result['verified_model'], 'gpt-test')
        self.assertEqual(self.verify.call_args.args[3], 'new-key')
        self.verify.side_effect = core.UserError('断流')
        with self.assertRaisesRegex(core.UserError, '断流'):
            self.run_apply(key_action='replace', key='bad-key')
        self.assertEqual((self.data/'settings.json').read_bytes(), s)
        self.assertEqual((self.codex/'config.toml').read_bytes(), c)
        self.assertEqual(self.keys, {'project-one': 'project-key'})

    def test_test_rejects_invalid_routes_and_stale_model_before_network(self):
        for options in ({'network':'custom-proxy'}, {'expected_model':'new-model'},
                        {'expected_default':'https://other.test/v1'}, {'key_action':'resume'},
                        {'base_url':'https://original.example:555555/v1'}):
            with self.subTest(options=options), self.assertRaises(core.UserError):
                self.run_apply(action='test', **options)
        self.verify.assert_not_called()

    def test_reset_of_paused_key_is_explicit_and_leaves_no_stored_secret(self):
        self.run_apply(key_action='replace', key='project-key')
        self.run_apply(key_action='pause')
        self.run_apply(action='reset')
        self.assertFalse(self.keys)
        self.assertEqual((self.codex / 'config.toml').read_text(), self.original)

    def test_diagnose_reports_safe_stage_results_without_credentials(self):
        core.atomic_write(self.data / 'settings.json', json.dumps({
            'version': 3, 'port': 45678, 'token': 'internal-test-token', 'projects': {
                'project-one': {'path': str(self.project), 'name': '项目',
                                'has_key': True, 'network': 'direct', 'base_url': ''}
            }, 'default': {}}))
        self.keys['project-one'] = 'diagnostic-secret'
        with patch.object(host_manager, 'service_version', return_value=2), \
             patch.object(host_manager, 'check_model') as check, \
             patch.object(host_manager, 'build_opener') as opener:
            response = MagicMock(status=200)
            response.__enter__.return_value = response
            response.__exit__.return_value = False
            opener.return_value.open.return_value = response
            result = host_manager.diagnose_project(
                self.p, self.codex, self.data, lambda key: self.keys[key], mac=False)
        self.assertTrue(result['ok'])
        self.assertEqual([x['id'] for x in result['stages']],
                         ['runtime', 'project', 'gateway', 'gateway_route', 'proxy', 'upstream'])
        self.assertTrue(all(x['status'] == 'passed' for x in result['stages']))
        self.assertNotIn('diagnostic-secret', json.dumps(result))
        check.assert_called_once()

    def test_host_initialization_resolves_remote_once_without_project_fields(self):
        host = {'hostId': 'test', 'displayName': '127', 'hostname': 'test.example'}
        state = {'codex-managed-remote-connections': [host], 'remote-projects': []}
        with patch.object(backend, 'state_values', return_value=state), \
             patch.object(backend, 'all_projects', side_effect=AssertionError), \
             patch.object(backend, 'remote_call') as remote, patch.object(backend, 'initialize_host') as local:
            backend.dispatch({'action': 'initialize', 'host_id': 'test', 'key': 'ignored', 'model': 'ignored'})
            remote.assert_called_once()
            target, payload = remote.call_args.args
            self.assertEqual(target['connection'], host)
            self.assertTrue(target['is_default'])
            self.assertEqual(target['path'], '')
            self.assertEqual(payload, {'action': 'initialize', 'network': 'auto'})
            with self.assertRaises(core.UserError):
                backend.dispatch({'action': 'initialize', 'host_id': 'missing'})
            local.assert_not_called()

    def test_independent_connection_list_and_stale_targets(self):
        hosts = [
            {'hostId': 'team', 'displayName': '开发', 'hostname': 'dev.test', 'user': 'alice'},
            {'hostId': 'ops', 'displayName': '开发', 'hostname': 'dev.test', 'username': 'bob',
             'identity': '/private/test-identity', 'sshPort': 2222},
            {'hostId': 'alias', 'alias': 'other-server', 'hostname': None},
        ]
        state = {'codex-managed-remote-connections': hosts + [None, {}, hosts[0]],
                 'remote-projects': [{'id': 'one', 'hostId': 'team', 'remotePath': '/one'},
                                     {'id': 'two', 'hostId': 'deleted', 'remotePath': '/two'}]}
        with patch.object(backend, 'CODEX', self.codex), patch.object(backend, 'DATA', self.data), \
             patch.object(backend, 'state_values', return_value=state), \
             patch.object(backend, 'remote_call') as remote, patch.object(backend, 'initialize_host') as local:
            data = backend.snapshot()
            remote.assert_not_called()
            self.assertEqual(data['projects'], [])
            self.assertNotIn('setup_hosts', data)
            data['setup_hosts'] = backend.dispatch({'action': 'setup_hosts'})
            self.assertEqual([h['count'] for h in data['setup_hosts']], [1, 0, 0])
            self.assertEqual([h['id'] for h in data['setup_hosts']], ['team', 'ops', 'alias'])
            self.assertEqual([h['name'] for h in data['setup_hosts']],
                             ['开发 · alice@dev.test', '开发 · bob@dev.test:2222', 'other-server'])
            self.assertNotIn('test-identity', json.dumps(data))
            revision = data['setup_hosts'][1]['revision']
            request = {'action': 'initialize', 'host_id': 'ops', 'host_revision': revision,
                       'connection': {'hostname': 'ignored.invalid'}, 'network': 'proxy7897'}
            backend.dispatch(request)
            target, action = remote.call_args.args
            self.assertEqual(backend.ssh_destination(target['connection']), 'bob@dev.test')
            self.assertEqual(action, {'action': 'initialize', 'network': 'proxy7897'})
            hosts[1]['username'] = 'changed'
            with self.assertRaises(core.UserError):
                backend.dispatch(request)
            state['codex-managed-remote-connections'] = []
            self.assertFalse(backend.dispatch({'action': 'setup_hosts'}))
            for invalid in ('ops', '', 'local', None, []):
                with self.assertRaises(core.UserError):
                    backend.dispatch({**request, 'host_id': invalid})
            remote.assert_called_once()
            local.assert_not_called()

    def test_management_requires_success_for_this_connection(self):
        host = {'hostId': 'one', 'hostname': 'alice@test', 'identity': '/tmp/test-key'}
        second = {'hostId': 'two', 'hostname': 'bob@test'}
        state = {'codex-managed-remote-connections': [host, second],
                 'remote-projects': [{'id': 'a', 'hostId': 'one', 'remotePath': '/a'},
                                     {'id': 'b', 'hostId': 'two', 'remotePath': '/b'}]}
        request = {'action': 'initialize', 'host_id': 'one'}
        with patch.object(backend, 'CODEX', self.codex), patch.object(backend, 'DATA', self.data), \
             patch.object(backend, 'state_values', return_value=state), \
             patch.object(backend, 'remote_call') as remote:
            self.assertEqual(backend.snapshot()['projects'], [])
            self.assertEqual(backend.snapshot()['empty_hosts'], [])
            with self.assertRaises(core.UserError):
                backend.dispatch({'action': 'inspect', 'id': core.identity('one', '/a')})
            remote.assert_not_called()
            remote.return_value = {'ok': False}
            backend.dispatch(request)
            self.assertEqual(backend.snapshot()['projects'], [])
            remote.return_value = {'ok': True, 'service_running': True}
            backend.dispatch(request)
            self.assertEqual([p['path'] for p in backend.snapshot()['projects']], ['/a'])
            self.assertTrue(backend.dispatch({'action': 'setup_hosts'})[0]['initialized'])
            self.assertEqual(backend.registration_path('one').stat().st_mode & 0o777, 0o600)
            host['displayName'] = 'Renamed'
            state['remote-projects'] = []
            self.assertEqual(backend.snapshot()['empty_hosts'], [{'id': 'one', 'name': 'Renamed'}])
            state['remote-projects'] = [{'id': 'new', 'hostId': 'one', 'remotePath': '/new'}]
            self.assertEqual([p['path'] for p in backend.snapshot()['projects']], ['/new'])
            host['hostname'] = 'different@test'
            self.assertEqual(backend.snapshot()['projects'], [])
            self.assertEqual(remote.call_count, 2)
            backend.dispatch({'action': 'verify_host', 'host_id': 'one', 'network': 'proxy7897'})
            self.assertEqual(remote.call_args.args[1], {'action': 'verify_host'})
            self.assertEqual(len(backend.snapshot()['projects']), 1)
            state['codex-managed-remote-connections'] = []
            self.assertEqual(backend.snapshot()['projects'], [])
            self.assertEqual(backend.snapshot()['empty_hosts'], [])

    def test_verify_existing_gateway_never_deploys_or_starts(self):
        host = {'id': 'default:test', 'is_default': True, 'remote': True, 'path': ''}
        request = {'action': 'verify_host', 'project': host}
        with patch.object(remote_agent, 'directory', return_value=self.data), \
             patch.object(remote_agent, 'is_running', side_effect=[False, True]), \
             patch.object(remote_agent, 'start_service') as start, \
             patch.object(remote_agent, 'restart_service') as restart:
            with self.assertRaises(core.UserError):
                remote_agent.handle_remote(request)
            self.assertTrue(remote_agent.handle_remote(request)['ok'])
            start.assert_not_called()
            restart.assert_not_called()
            self.assertFalse(self.data.exists())

    def test_zero_project_remote_worker_can_initialize(self):
        host = {'id': 'default:test', 'is_default': True, 'remote': True, 'path': ''}
        (self.codex / 'state_1.sqlite').touch()
        home = self.root / 'remote-home'
        home.mkdir()
        (home / '.codex').symlink_to(self.codex, target_is_directory=True)
        with patch.object(remote_agent.Path, 'home', return_value=home), \
             patch.object(host_manager, '_probe_proxy_ports', return_value=[]), \
             patch.object(host_manager, 'service_version', return_value=3):
            result = remote_agent.handle_remote({'action': 'initialize', 'project': host,
                                                 'sources': {}, 'network': 'auto'})
        self.assertTrue(result['ok'], result)
        self.start_mock.assert_called_once()
        self.assertEqual((self.codex / 'config.toml').read_text(), self.original)

    def test_host_initialization_keeps_project_ports_and_models(self):
        (self.codex / '.codex-global-state.sqlite').touch()
        projects = {'old': {'network': 'proxy7897', 'proxy_port': 22222, 'model': 'custom'}}
        core.atomic_write(self.data / 'settings.json', json.dumps({'projects': projects}))
        with patch.object(host_manager, 'service_version', return_value=3), \
             patch.object(host_manager, '_probe_proxy_ports', return_value=[30001]):
            result = host_manager.initialize_host(
                {'id': 'default:test', 'is_default': True, 'proxy_port': 30001},
                self.codex, self.data, Path(__file__).parent, mac=False, network='proxy7897')
        self.assertTrue(result['ok'])
        self.assertEqual(gateway.read_settings(self.data)['projects'], projects)

    def test_initialize_without_saved_projects_prepares_base_gateway(self):
        (self.codex / '.codex-global-state.sqlite').touch()
        with patch.object(host_manager, 'service_version', return_value=2):
            result = host_manager.initialize_host(
                {'id': 'default:local', 'name': '本机', 'path': '', 'is_default': True},
                self.codex, self.data, Path(__file__).parent, mac=False, network='direct')
        self.assertTrue(result['created'])
        self.assertTrue(any(step['id'] == 'codex' for step in result['stages']))
        gateway_step = next(step for step in result['stages'] if step['id'] == 'gateway')
        self.assertEqual(gateway_step['status'], 'passed')
        self.assertIn('基础网关', gateway_step['detail'])
        self.assertNotIn('token', json.dumps(result))

    def test_initialize_provisions_existing_project_gateway_without_key_output(self):
        (self.codex / '.codex-global-state.sqlite').touch()
        core.atomic_write(self.data / 'settings.json', json.dumps({
            'version': 1, 'projects': {
                'project-one': {'path': str(self.project), 'name': '项目',
                                'has_key': False, 'network': 'direct'}
            }}))
        with patch.object(host_manager, 'service_version', return_value=2):
            result = host_manager.initialize_host(
                {'id': 'default:local', 'name': '本机', 'path': '', 'is_default': True},
                self.codex, self.data, Path(__file__).parent, mac=False, network='direct')
        self.assertTrue(result['created'])
        self.assertTrue(any(step['id'] == 'gateway' and step['status'] == 'passed'
                            for step in result['stages']))
        self.assertNotIn('token', json.dumps(result))

    def test_projects_reads_all_valid_state_databases_and_multiple_projects(self):
        with tempfile.TemporaryDirectory() as temp:
            codex = Path(temp)
            older = codex / 'state_old.sqlite'
            with sqlite3.connect(older) as conn:
                conn.executescript('''
                    CREATE TABLE projects(id TEXT, name TEXT, position INTEGER);
                    CREATE TABLE project_roots(project_id TEXT, path TEXT, position INTEGER);
                    INSERT INTO projects VALUES ('a', '项目 A', 0);
                    INSERT INTO projects VALUES ('b', '项目 B', 1);
                    INSERT INTO project_roots VALUES ('a', '/tmp/project-a', 0);
                    INSERT INTO project_roots VALUES ('b', '/tmp/project-b', 0);
                ''')
            # A newer unrelated state database must not hide the valid one.
            newer = codex / 'state_new.sqlite'
            with sqlite3.connect(newer) as conn:
                conn.execute('CREATE TABLE unrelated(value TEXT)')
            with patch.object(backend, 'CODEX', codex):
                projects = backend.projects()
            self.assertEqual({item['name'] for item in projects}, {'项目 A', '项目 B'})

    def test_remote_initialize_restarts_service_after_source_upgrade(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp) / 'data'
            project = {'id': 'remote-one', 'path': '/tmp/remote-one', 'name': '远程项目'}
            with patch.object(remote_agent, 'directory', return_value=data), \
                 patch.object(remote_agent, 'is_running', return_value=True), \
                 patch.object(remote_agent, 'restart_service') as restart, \
                 patch.object(remote_agent, 'initialize_host', return_value={'ok': True, 'stages': []}) as init:
                result = remote_agent.handle_remote({'action': 'initialize', 'project': project,
                                                     'sources': {'gateway': '# updated gateway'}})
            self.assertTrue(result['ok'])
            restart.assert_called_once_with(data)
            init.assert_called_once()

    def test_malformed_global_state_value_does_not_break_project_discovery(self):
        with tempfile.TemporaryDirectory() as temp:
            codex = Path(temp)
            with sqlite3.connect(codex / '.codex-global-state.sqlite') as conn:
                conn.executescript('CREATE TABLE settings(scope TEXT, key TEXT, value TEXT);')
                conn.execute("INSERT INTO settings VALUES ('global', 'project-order', 'not-json')")
            with patch.object(backend, 'CODEX', codex):
                self.assertEqual(backend.state_values(), {})

    def test_linux_service_unit_requests_keepalive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.object(host_manager.sys, 'platform', 'linux'), \
                 patch.object(host_manager.shutil, 'which', return_value='/usr/bin/systemctl'), \
                 patch.object(host_manager.Path, 'home', return_value=root), \
                 patch.object(host_manager.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)), \
                 patch.object(host_manager, 'service_version', return_value=2):
                self.assertTrue(host_manager._systemd_user_service(root / 'data', root / 'codex', root / 'source'))
            unit = root / '.config/systemd/user/codex-project-keys.service'
            text = unit.read_text()
            self.assertIn('Restart=always', text)
            self.assertIn('gateway.py', text)

    def test_repair_starts_missing_gateway_without_changing_settings(self):
        settings = {'version': 3, 'port': 45678, 'token': 'internal-test-token',
                    'projects': {'project-one': {'path': str(self.project), 'name': '项目'}},
                    'default': {}}
        core.atomic_write(self.data / 'settings.json', json.dumps(settings))
        before = (self.data / 'settings.json').read_bytes()
        states = iter((0, 2))
        with patch.object(host_manager, 'service_version', side_effect=lambda _: next(states, 2)), \
             patch.object(host_manager, 'restart_service', return_value=False), \
             patch.object(host_manager, 'start_service') as start:
            result = host_manager.repair_project(self.p, self.codex, self.data,
                                                 Path(__file__).parent, mac=False)
        self.assertTrue(result['ok'])
        self.assertEqual(result['steps'][0]['id'], 'gateway')
        self.assertEqual(result['steps'][0]['status'], 'passed')
        start.assert_called_once()
        self.assertEqual((self.data / 'settings.json').read_bytes(), before)

    def test_repair_force_restarts_running_gateway_without_touching_config(self):
        settings = {'version': 4, 'port': 45678, 'token': 'internal-test-token',
                    'projects': {'project-one': {'path': str(self.project), 'name': '项目'}},
                    'default': {}}
        core.atomic_write(self.data / 'settings.json', json.dumps(settings))
        with patch.object(host_manager, 'service_version', return_value=2), \
             patch.object(host_manager, 'restart_service', return_value=True) as restart, \
             patch.object(host_manager, 'start_service') as start:
            result = host_manager.repair_project(self.p, self.codex, self.data,
                                                 Path(__file__).parent, mac=False, force=True)
        self.assertTrue(result['ok'])
        restart.assert_called_once_with(self.data)
        start.assert_not_called()

    def test_repair_uses_dynamic_remote_proxy_port(self):
        settings = {'version': 4, 'port': 45678, 'token': 'internal-test-token',
                    'projects': {'project-one': {'path': str(self.project), 'name': '项目',
                                                  'network': 'proxy7897', 'proxy_port': 28765}},
                    'default': {}}
        core.atomic_write(self.data / 'settings.json', json.dumps(settings))
        socket_mock = MagicMock()
        socket_mock.__enter__.return_value = socket_mock
        socket_mock.__exit__.return_value = False
        with patch.object(host_manager, 'service_version', return_value=2), \
             patch.object(host_manager, 'restart_service', return_value=True), \
             patch.object(host_manager.socket, 'create_connection', return_value=socket_mock) as connect:
            result = host_manager.repair_project(
                {**self.p, 'network': 'proxy7897', 'proxy_port': 28765},
                self.codex, self.data, Path(__file__).parent, mac=False, force=True)
        self.assertTrue(result['ok'])
        self.assertEqual(connect.call_args.args[0], ('127.0.0.1', 28765))

    def legacy_settings(self, **overrides):
        project = {**self.p, 'network': 'proxy7897', 'has_key': True, **overrides}
        settings = {'version': 4, 'port': 45678, 'token': 'internal-test-token',
                    'projects': {self.p['id']: project, 'other': {'proxy_port': 27001}}}
        core.atomic_write(self.data / 'settings.json', json.dumps(settings))
        return settings

    def repair_tunnel(self, listeners, status=200, expected='4'):
        project = {**self.p, 'remote': True, 'proxy_port': 28001}
        with (patch.object(remote_agent, 'directory', return_value=self.data),
              patch.object(host_manager, 'service_version', return_value=3),
              patch.object(host_manager, 'restart_gateway_service') as restart,
              patch.object(host_manager.socket, 'create_connection', side_effect=listeners),
              patch.object(host_manager, 'build_opener') as opener):
            if status == 200:
                opener.return_value.open.return_value.__enter__.return_value.status = 200
            else:
                opener.return_value.open.side_effect = HTTPError('http://localhost', status, '', {}, None)
            result = remote_agent.handle_remote({'action': 'repair', 'project': project,
                                                 'expected_hash': expected})
            opener.return_value.open.assert_called_once()
            self.assertTrue(opener.return_value.open.call_args.args[0].full_url.endswith('/v1/models'))
            return result, restart.called

    def test_repair_missing_remote_port_only_after_gateway_probe(self):
        settings = self.legacy_settings()
        result, restarted = self.repair_tunnel([ConnectionRefusedError(), MagicMock()])
        self.assertFalse(restarted)
        self.assertTrue(result['ok'])
        self.assertEqual(result['config_hash'], '5')
        settings['version'] = 5
        settings['projects'][self.p['id']]['proxy_port'] = 28001
        self.assertEqual(gateway.read_settings(self.data), settings)
        self.verify.assert_not_called()

    def test_repair_rolls_back_legacy_port_when_gateway_still_returns_502(self):
        self.legacy_settings(proxy_port=7897)
        before = (self.data / 'settings.json').read_bytes()
        result, _ = self.repair_tunnel([ConnectionRefusedError(), MagicMock()], status=502)
        self.assertFalse(result['ok'])
        self.assertEqual(result['config_hash'], '4')
        self.assertIn('502', result['steps'][-1]['detail'])
        self.assertEqual((self.data / 'settings.json').read_bytes(), before)

    def test_repair_keeps_active_legacy_port_or_other_mac_assignment(self):
        for saved, listeners, ok in [(7897, [MagicMock()], True),
                                     (27002, [ConnectionRefusedError()], False),
                                     (7897, [ConnectionRefusedError(), TimeoutError()], False)]:
            with self.subTest(saved=saved, ok=ok):
                settings = self.legacy_settings(proxy_port=saved)
                result, _ = self.repair_tunnel(listeners)
                self.assertEqual(result['ok'], ok)
                self.assertEqual(gateway.read_settings(self.data), settings)

    def test_repair_rejects_stale_editor(self):
        settings = self.legacy_settings()
        with self.assertRaisesRegex(core.UserError, '刷新'):
            self.repair_tunnel([], expected='3')
        self.assertEqual(gateway.read_settings(self.data), settings)

    def test_repair_without_project_configuration_is_safe_failure(self):
        with patch.object(host_manager, 'start_service') as start:
            result = host_manager.repair_project(self.p, self.codex, self.data,
                                                 Path(__file__).parent, mac=False)
        self.assertFalse(result['ok'])
        self.assertEqual(result['steps'][0]['status'], 'failed')
        start.assert_not_called()

    def test_project_model_override_is_validated_saved_and_reset(self):
        self.run_apply(model='gpt-6.3-astra')
        settings = gateway.read_settings(self.data)
        self.assertEqual(settings['projects']['project-one']['model'], 'gpt-6.3-astra')
        public = host_manager.public_project(self.p, self.codex, self.data)
        self.assertEqual(public['model'], 'gpt-6.3-astra')
        self.assertEqual(public['model_override'], 'gpt-6.3-astra')
        self.assertEqual(self.verify.call_args.args[1], 'gpt-6.3-astra')
        self.run_apply(action='reset')
        self.assertNotIn('project-one', gateway.read_settings(self.data).get('projects', {}))

    def test_invalid_project_model_does_not_touch_settings(self):
        before = (self.data / 'settings.json').read_bytes() if (self.data / 'settings.json').exists() else None
        with self.assertRaises(core.UserError):
            self.run_apply(model='gpt 6.3 astra')
        after = (self.data / 'settings.json').read_bytes() if (self.data / 'settings.json').exists() else None
        self.assertEqual(before, after)

    def test_proxy_project_creates_keepalive_launch_agent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            socket_mock = MagicMock()
            socket_mock.__enter__.return_value = socket_mock
            socket_mock.__exit__.return_value = False
            def run(args, **kwargs):
                if args[:3] == ['/bin/ps', '-axo', 'command=']:
                    return subprocess.CompletedProcess(args, 0, stdout='', stderr='')
                return subprocess.CompletedProcess(args, 0, stdout='', stderr='')
            project = {'remote': True, 'connection': {'hostname': 'server.test', 'identity': '/tmp/id'}}
            with patch.object(backend.socket, 'create_connection', return_value=socket_mock), \
                 patch.object(backend.sys, 'platform', 'darwin'), \
                 patch.object(backend.Path, 'home', return_value=root), \
                 patch.object(backend, 'DATA', root / 'data'), \
                 patch.object(backend.subprocess, 'run', side_effect=run):
                result = backend.ensure_reverse_tunnel(project)
            self.assertTrue(result['enabled'])
            agents = list((root / 'Library/LaunchAgents').glob('*.plist'))
            self.assertEqual(len(agents), 1)
            plist = plistlib.loads(agents[0].read_bytes())
            self.assertTrue(plist['KeepAlive'])
            forwards = [arg for arg in plist['ProgramArguments'] if ':127.0.0.1:7897' in str(arg)]
            self.assertEqual(len(forwards), 1)
            self.assertRegex(forwards[0], r'^127\.0\.0\.1:[0-9]{4,5}:127\.0\.0\.1:7897$')

    def test_config_write_failure_rolls_back_key_and_settings(self):
        self.run_apply(key_action='replace', key='old-key')
        original = (self.codex / 'config.toml').read_text()
        real_write = host_manager.atomic_write
        def fail(path, value, mode=0o600):
            if Path(path) == self.codex / 'config.toml': raise OSError('simulated conflict')
            return real_write(path,value,mode)
        # A different routing port forces an actual global write.
        settings = gateway.read_settings(self.data); settings['port'] += 1
        core.atomic_write(self.data / 'settings.json', json.dumps(settings))
        with patch.object(host_manager,'atomic_write',side_effect=fail):
            with self.assertRaises(OSError): self.run_apply(key_action='replace',key='new-key')
        self.assertEqual(self.keys['project-one'],'old-key')
        self.assertEqual((self.codex/'config.toml').read_text(),original)


class RouteTests(unittest.TestCase):
    def test_model_override_rewrites_only_json_model_field(self):
        body = b'{"model":"gpt-6.2-astra","input":"keep this"}'
        rewritten = gateway.apply_model_override(body, 'gpt-6.3-astra')
        self.assertEqual(json.loads(rewritten), {'model': 'gpt-6.3-astra', 'input': 'keep this'})
        self.assertEqual(gateway.apply_model_override(b'not-json', 'gpt-6.3-astra'), b'not-json')

    def test_authenticated_metadata_resolves_auxiliary_workspaces_only_when_unambiguous(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            settings = {'projects': {'a': {'path': str(root/'a')}, 'b': {'path': str(root/'b')}}}
            def metadata(paths):
                return {'X-Codex-Turn-Metadata':json.dumps({'workspaces':{str(p):{} for p in paths}})}
            with patch.object(gateway, 'known_roots', return_value=[]):
                self.assertEqual(gateway.metadata_cwd(root/'codex', settings, metadata([root/'a',root/'codex/visualizations/task'])), str((root/'a').resolve()))
                self.assertIsNone(gateway.metadata_cwd(root/'codex',settings,metadata([root/'a',root/'b'])))
                self.assertIsNone(gateway.metadata_cwd(root/'codex',settings,metadata([root/'unknown'])))
                self.assertIsNone(gateway.metadata_cwd(root/'codex',settings,{'X-Codex-Turn-Metadata':'not json'}))

    def test_nested_projects_with_blank_override_use_default(self):
        settings = {'projects': {'home': {'path': '/tmp/user','has_key':True}}}
        self.assertEqual(gateway.route_for_cwd(settings,'/tmp/user/child',['/tmp/user','/tmp/user/child']), (None,{}))
        self.assertEqual(gateway.route_for_cwd(settings,'/tmp/user/subdir',['/tmp/user'])[0], 'home')

    def test_concurrent_projects_and_default_real_http_stream(self):
        received=[]; forwarded_headers=[]
        class Upstream(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                payload=self.rfile.read(int(self.headers['Content-Length']))
                received.append((self.server.server_port,self.headers.get('Authorization'),payload))
                forwarded_headers.append({key.lower(): value for key, value in self.headers.items()})
                data=b'event: response.completed\ndata: {"type":"response.completed"}\n\n'
                self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
        upstreams=[ThreadingHTTPServer(('127.0.0.1',0),Upstream) for _ in range(2)]
        threads=[threading.Thread(target=s.serve_forever,daemon=True) for s in upstreams]
        for t in threads:t.start()
        try:
            with tempfile.TemporaryDirectory() as d:
                root=Path(d);codex=root/'codex';codex.mkdir();data=root/'settings';data.mkdir()
                (codex/'config.toml').write_text('model_provider="custom"\n[model_providers.custom]\nbase_url="http://127.0.0.1:'+str(upstreams[0].server_port)+'/v1"\nrequires_openai_auth=true\n')
                (codex/'auth.json').write_text('{"OPENAI_API_KEY":"fallback-key"}')
                with sqlite3.connect(codex/'state_5.sqlite') as c:
                    c.executescript('CREATE TABLE threads(id TEXT,cwd TEXT);CREATE TABLE project_roots(project_id TEXT,position INTEGER,path TEXT);')
                    c.executemany('INSERT INTO threads VALUES(?,?)',[('thread-a',str(root/'a')),('thread-b',str(root/'b')),('thread-default',str(root/'c'))])
                    c.executemany('INSERT INTO project_roots VALUES(?,?,?)',[('a',0,str(root/'a')),('b',0,str(root/'b')),('c',0,str(root/'c'))])
                core.atomic_write(data/'settings.json',json.dumps({'token':'local-only-token','projects':{
                    'a':{'path':str(root/'a'),'has_key':True,'base_url':''},
                    'b':{'path':str(root/'b'),'has_key':True,'base_url':'http://127.0.0.1:'+str(upstreams[1].server_port)+'/v1'}},'default':{}}))
                router=gateway.Router(('127.0.0.1',0),data,codex,key_lookup=lambda k:{'a':'key-a','b':'key-b'}[k])
                t=threading.Thread(target=router.serve_forever,daemon=True);t.start()
                def request(thread, token='local-only-token', extra=None):
                    req=Request('http://127.0.0.1:'+str(router.server_port)+'/v1/responses',data=b'{"input":"dummy"}',headers={'Authorization':'Bearer '+token,'Thread-Id':thread,'Content-Type':'application/json', **(extra or {})})
                    with build_opener(ProxyHandler({})).open(req,timeout=5) as r:return r.read()
                try:
                    workers=[threading.Thread(target=lambda x=x: self.assertIn(b'response.completed',request(x))) for x in ('thread-a','thread-b','thread-default')]
                    for w in workers:w.start()
                    for w in workers:w.join()
                    self.assertEqual({(port,key) for port,key,_ in received},{(upstreams[0].server_port,'Bearer key-a'),(upstreams[1].server_port,'Bearer key-b'),(upstreams[0].server_port,'Bearer fallback-key')})
                    before=len(received)
                    with self.assertRaises(HTTPError) as error:request('unknown-thread')
                    self.assertEqual(error.exception.code,409)
                    with self.assertRaises(HTTPError) as error:request('thread-a','wrong-token')
                    self.assertEqual(error.exception.code,401)
                    self.assertEqual(len(received),before)
                    # Startup helper requests are not in the thread DB, but
                    # carry the registered project in Codex request metadata.
                    request('ephemeral-helper',extra={'Session-Id':'session-a',
                             'X-Codex-Turn-Metadata':json.dumps({'workspaces':{str(root/'a'):{}}}),
                             'X-Forwarded-For':'198.51.100.2'})
                    self.assertEqual(received[-1][1], 'Bearer key-a')
                    self.assertNotIn('session-id', forwarded_headers[-1])
                    self.assertNotIn('thread-id', forwarded_headers[-1])
                    self.assertNotIn('x-codex-turn-metadata', forwarded_headers[-1])
                    self.assertNotIn('x-forwarded-for', forwarded_headers[-1])
                    with self.assertRaises(HTTPError) as error:
                        request('ambiguous-helper',extra={'X-Codex-Turn-Metadata':json.dumps({'workspaces':{str(root/'a'):{},str(root/'b'):{}}})})
                    self.assertEqual(error.exception.code,409)
                finally:router.shutdown();router.server_close();t.join()
        finally:
            for s in upstreams:s.shutdown();s.server_close()
            for t in threads:t.join()


if __name__=='__main__':unittest.main()
