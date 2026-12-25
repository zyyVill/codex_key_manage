import json
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest
from unittest.mock import patch

import install

ROOT = Path(__file__).resolve().parent
PLUGIN = ROOT / 'plugins/project-keys'
sys.path.insert(0, str(PLUGIN))
from manager import build


class PackageTests(unittest.TestCase):
    def test_assets_and_entrypoints_are_self_contained(self):
        market = json.loads((ROOT / '.agents/plugins/marketplace.json').read_text())
        manifest = json.loads((PLUGIN / '.codex-plugin/plugin.json').read_text())
        self.assertEqual(ROOT / market['plugins'][0]['source']['path'], PLUGIN)
        self.assertEqual(manifest['name'] + '@' + market['name'], install.PLUGIN)
        ui = manifest['interface']
        for item in [manifest['onboardingSkill'], manifest['mcpServers'], ui['logo'],
                     ui['composerIcon'], *ui['screenshots'], 'python.sh', 'manager/source/App.swift']:
            path = (PLUGIN / item).resolve()
            self.assertTrue(path.is_relative_to(PLUGIN) and path.is_file(), item)
        server = json.loads((PLUGIN / manifest['mcpServers']).read_text())['mcpServers']['project_keys']
        self.assertEqual(server['cwd'], '.')
        self.assertEqual(server['command'], '/bin/sh')
        self.assertTrue((PLUGIN / server['args'][0]).is_file())

    def test_refuse_unrelated_marketplace(self):
        source = {'sourceType': 'git', 'source': 'https://github.com/' + install.REPO + '.git', 'ref': 'main'}
        self.assertTrue(install.matching_source(source))
        for changes in [{'ref': 'dev'}, {'sourceType': 'local'}, {'source': 'https://example.test/' + install.REPO}]:
            self.assertFalse(install.matching_source({**source, **changes}))


class BuildTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = Path(directory.name) / build.APP_NAME
        self.enterContext(patch.object(build, 'check_runtime'))
        self.compile = self.enterContext(patch.object(build, 'compile_app', side_effect=self.stage))
        self.verify = self.enterContext(patch.object(build, 'verify'))

    def stage(self, app, digest):
        contents = app / 'Contents'
        (contents / 'MacOS').mkdir(parents=True)
        (contents / 'MacOS/ProjectKeys').write_text(digest)
        (contents / 'Info.plist').write_bytes(plistlib.dumps({
            'CFBundleIdentifier': build.BUNDLE_ID, 'CPKBuildDigest': digest}))

    def test_reuse_then_upgrade(self):
        self.assertEqual(build.ensure_app(self.app), self.app)
        build.ensure_app(self.app)
        self.compile.assert_called_once()
        self.verify.assert_called_once_with(self.app)
        with patch.object(build, 'VERSION', 'next'):
            build.ensure_app(self.app)
            self.assertEqual((self.app / 'Contents/MacOS/ProjectKeys').read_text(), build.fingerprint())
        self.assertEqual(self.compile.call_count, 2)

    def test_failed_build_preserves_previous_app(self):
        self.stage(self.app, 'previous')
        self.compile.side_effect = build.SetupError('cannot compile')
        with self.assertRaises(build.SetupError):
            build.ensure_app(self.app)
        self.assertEqual((self.app / 'Contents/MacOS/ProjectKeys').read_text(), 'previous')

    def test_bad_signature_rebuilds(self):
        self.stage(self.app, build.fingerprint())
        self.verify.side_effect = build.SetupError('invalid signature')
        build.ensure_app(self.app)
        self.compile.assert_called_once()

    def test_unrelated_file_is_untouched(self):
        self.app.write_text('unrelated')
        with self.assertRaises(build.SetupError):
            build.ensure_app(self.app)
        self.compile.assert_not_called()
        self.assertEqual(self.app.read_text(), 'unrelated')
