"""Build on first open. Keep the working app independent of the plugin cache."""
import fcntl
import hashlib
import json
from pathlib import Path
import os
import platform
import plistlib
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT.parent / 'assets'
VERSION = json.loads((ROOT.parent / '.codex-plugin/plugin.json').read_text())['version']
BUNDLE_ID = 'local.codex-project-keys'
APP_NAME = 'Codex Project Keys.app'


class SetupError(Exception):
    """Only messages safe to return over MCP."""


def app_path():
    return Path.home() / 'Library/Application Support/CodexProjectKeys/Manager' / APP_NAME


def resources():
    return sorted(p for p in (ROOT / 'source').iterdir()
                  if p.suffix in ('.py', '.html', '.css', '.js') and not p.name.startswith('test_'))


def fingerprint():
    digest = hashlib.sha256((VERSION + sys.executable + platform.machine()).encode())
    for path in [Path(__file__), ROOT / 'source/App.swift', ASSETS / 'ProjectKeys.icns', *resources()]:
        digest.update(path.name.encode() + b'\0' + path.read_bytes() + b'\0')
    return digest.hexdigest()


def check_runtime():
    if sys.platform != 'darwin' or int(platform.mac_ver()[0].split('.')[0] or 0) < 13:
        raise SetupError('请在 macOS 13 或更高版本的本机会话中打开项目 Key 管理器。')
    if sys.version_info < (3, 11):
        raise SetupError('请安装 Python 3.11 或更高版本。')


def run(args, hint, timeout=60):
    try:
        subprocess.run(args, check=True, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        raise SetupError(hint) from None


def verify(app):
    run(['/usr/bin/codesign', '--verify', '--strict', str(app)], '管理器签名校验失败，请重新安装插件。', 12)


def compile_app(app, digest):
    run(['/usr/bin/xcrun', '--find', 'swiftc'],
        '缺少 Swift 编译器。请在终端执行 xcode-select --install，完成安装后重新打开。', 10)
    contents = app / 'Contents'
    mac = contents / 'MacOS'
    sources = contents / 'Resources/source'
    mac.mkdir(parents=True)
    sources.mkdir(parents=True)
    for path in resources():
        shutil.copyfile(path, sources / path.name)
    shutil.copyfile(ASSETS / 'ProjectKeys.icns', contents / 'Resources/ProjectKeys.icns')
    info = {'CFBundleIdentifier': BUNDLE_ID, 'CFBundleName': 'Codex Project Keys',
            'CFBundleDisplayName': 'Codex Project Keys', 'CFBundleExecutable': 'ProjectKeys',
            'CFBundlePackageType': 'APPL', 'CFBundleShortVersionString': VERSION, 'CFBundleVersion': VERSION,
            'CFBundleIconFile': 'ProjectKeys.icns', 'LSMinimumSystemVersion': '13.0',
            'NSHighResolutionCapable': True, 'CPKBuildDigest': digest, 'CPKPython': sys.executable}
    (contents / 'Info.plist').write_bytes(plistlib.dumps(info))
    run(['/usr/bin/swiftc', '-O', '-module-cache-path', str(app.parent / 'swift-cache'),
         '-framework', 'AppKit', '-framework', 'WebKit', '-framework', 'Security',
         str(ROOT / 'source/App.swift'), '-o', str(mac / 'ProjectKeys')],
        'Swift 编译失败。请检查 Xcode 命令行工具和可用磁盘空间。', 80)
    run(['/usr/bin/codesign', '--force', '--sign', '-', str(app)], '本机应用签名失败。')
    verify(app)


def ensure_app(target=None):
    check_runtime()
    dest = Path(target) if target else app_path()
    home = dest.parent
    home.mkdir(parents=True, mode=0o700, exist_ok=True)
    if home.is_symlink() or home.stat().st_uid != os.getuid():
        raise SetupError('管理器安装目录不安全，请检查目录权限。')
    digest = fingerprint()
    with (home / '.build.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if dest.is_symlink():
            raise SetupError('管理器安装路径是符号链接，已停止安装。')
        if dest.exists():
            try:
                info = plistlib.loads((dest / 'Contents/Info.plist').read_bytes())
            except (ValueError, OSError, plistlib.InvalidFileException):
                info = {}
            if info.get('CFBundleIdentifier') != BUNDLE_ID or not info.get('CPKBuildDigest'):
                raise SetupError('安装位置已存在其他应用，已保留原文件。')
            if info['CPKBuildDigest'] == digest and (dest / 'Contents/MacOS/ProjectKeys').is_file():
                try:
                    verify(dest)
                    return dest
                except SetupError:
                    pass
        with tempfile.TemporaryDirectory(prefix='.build-', dir=home) as temp:
            staged = Path(temp) / APP_NAME
            compile_app(staged, digest)
            previous = Path(temp) / 'previous.app'
            if dest.exists():
                dest.rename(previous)
            try:
                staged.rename(dest)
            except OSError:
                if previous.exists():
                    previous.rename(dest)
                raise
    return dest


if __name__ == '__main__':
    try:
        print(ensure_app())
    except SetupError as error:
        sys.exit(str(error))
