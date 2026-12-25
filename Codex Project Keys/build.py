#!/usr/bin/env python3
"""Build the native macOS window; no third-party Python or JS packages."""
from pathlib import Path
import plistlib
import shutil
import subprocess

ROOT = Path(__file__).resolve().parent
APP = ROOT / 'Codex Project Keys.app'
contents = APP / 'Contents'
(contents / 'MacOS').mkdir(parents=True, exist_ok=True)
(contents / 'Resources/source').mkdir(parents=True, exist_ok=True)
for cache in (contents / 'Resources/source').rglob('__pycache__'):
    shutil.rmtree(cache)
for path in (ROOT / 'source').iterdir():
    if path.suffix in ('.py', '.html', '.css', '.js') and not path.name.startswith('test_'):
        shutil.copy2(path, contents / 'Resources/source' / path.name)
info = {'CFBundleIdentifier': 'local.codex-project-keys', 'CFBundleName': 'Codex Project Keys',
        'CFBundleDisplayName': 'Codex Project Keys', 'CFBundleExecutable': 'ProjectKeys',
        'CFBundlePackageType': 'APPL', 'CFBundleShortVersionString': '1.5', 'CFBundleVersion': '6',
        'LSMinimumSystemVersion': '13.0', 'NSHighResolutionCapable': True,
        'NSHumanReadableCopyright': 'Personal local utility'}
with (contents / 'Info.plist').open('wb') as f:
    plistlib.dump(info, f)
subprocess.run(['/usr/bin/swiftc', '-O', '-module-cache-path', '/private/tmp/cpk-swift-module-cache',
                '-framework', 'AppKit', '-framework', 'WebKit', '-framework', 'Security',
                str(ROOT / 'source/App.swift'), '-o', str(contents / 'MacOS/ProjectKeys')], check=True)
subprocess.run(['/usr/bin/codesign', '--force', '--sign', '-', str(APP)], check=True)
subprocess.run(['/usr/bin/codesign', '--verify', str(APP)], check=True)
print(APP)
