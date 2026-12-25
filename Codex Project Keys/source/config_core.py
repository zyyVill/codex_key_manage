"""Small, lossless managed overlay for Codex project TOML. Keep provider backups private."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time
try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 and older
    try:
        import tomli as tomllib
    except ModuleNotFoundError:
        class _MissingToml:
            TOMLDecodeError = ValueError

            @staticmethod
            def loads(_value):
                raise UserError('当前 Python 版本不支持 TOML 解析。请使用 Python 3.11 以上，或安装 tomli。')

        tomllib = _MissingToml()
from urllib.parse import urlsplit

BEGIN = '# >>> Codex Project Keys selector\n'
END = '# <<< Codex Project Keys selector\n'
PBEGIN = '# >>> Codex Project Keys provider\n'
PEND = '# <<< Codex Project Keys provider\n'
HOST_BEGIN = '# >>> Codex Project Keys host route\n'
HOST_END = '# <<< Codex Project Keys host route\n'


class UserError(Exception):
    pass


def quote(value):
    return json.dumps(str(value), ensure_ascii=False)


def identity(host, path):
    return hashlib.sha256((host + '\0' + path).encode()).hexdigest()[:24]


def validate_url(value):
    value = value.strip().rstrip('/')
    if not value:
        return ''
    try:
        u = urlsplit(value)
        if u.port == 0 or any(c.isspace() or ord(c) < 32 or c == '\\' for c in value):
            raise ValueError()
    except ValueError:
        raise UserError('接口地址或端口无效。') from None
    if u.scheme not in ('http', 'https') or not u.hostname or u.username or u.password or u.query or u.fragment:
        raise UserError('Base URL 请填写完整的 http(s) 地址，不含用户名、密码、查询参数或 #。')
    if u.scheme == 'http' and u.hostname not in ('localhost', '127.0.0.1', '::1'):
        raise UserError('远程接口请使用 HTTPS；HTTP 仅允许本机地址。')
    return value


def atomic_write(path, value, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as f:
            f.write(value)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_config(path):
    path = Path(path)
    if not path.exists():
        return '', {}
    text = path.read_text(encoding='utf-8')
    try:
        return text, tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise UserError('现有 config.toml 无法解析，已保留原文件，请先修正格式。')


def default_provider(home):
    _, data = read_config(Path(home) / 'config.toml')
    name = data.get('model_provider', 'openai')
    provider = data.get('model_providers', {}).get(name, {})
    return data, provider, name


def default_secret(home):
    _, p, name = default_provider(home)
    if p.get('experimental_bearer_token'):
        return p['experimental_bearer_token']
    if p.get('env_key') and os.environ.get(p['env_key']):
        return os.environ[p['env_key']]
    if name == 'openai' or p.get('requires_openai_auth'):
        try:
            key = json.loads((Path(home) / 'auth.json').read_text()).get('OPENAI_API_KEY')
            if key:
                return key
        except (OSError, ValueError):
            pass
        if os.environ.get('OPENAI_API_KEY'):
            return os.environ['OPENAI_API_KEY']
    raise UserError('默认配置没有可读取的 API Key。若使用 ChatGPT 登录，请同时填写独立 Key 和 Base URL。')


def selected_base(home, override):
    _, p, name = default_provider(home)
    return validate_url(override or p.get('base_url') or
                        ('https://api.openai.com/v1' if name == 'openai' else ''))


def private_folder(folder, create=False):
    folder = Path(folder)
    if create:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise UserError('备份目录不安全，请检查所属用户和权限（700）。')
    return folder


def provider_backup(codex, *, content=None, digest=None):
    """Only use fixed, content-addressed names under the host's Codex home."""
    writing = content is not None
    if writing:
        digest = hashlib.sha256(content.encode()).hexdigest()
    if codex is None or not re.fullmatch('[0-9a-f]{64}', digest or ''):
        raise UserError('默认连接备份引用无效。')
    try:
        folder = private_folder(Path(codex) / '.cpk-backups', create=writing)
        path = folder / (digest + '.toml')
        if writing and not path.is_symlink() and not path.exists():
            atomic_write(path, content)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_nlink != 1):
                raise UserError('默认连接备份文件不安全，请检查所属用户和权限（600）。')
            raw = stream.read()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise UserError('默认连接备份校验失败，已停止写入。')
        return digest if writing else raw.decode('utf-8')
    except (OSError, UnicodeError):
        raise UserError('无法访问默认连接备份，请检查 Codex 目录中的 .cpk-backups。') from None


def restore_fragment(block, codex, legacy):
    matches = re.findall(r'^# (original-ref|original|restore): (.*)$', block, re.M)
    if len(matches) != 1:
        raise UserError('恢复标记缺失或重复，已停止写入。')
    kind, value = matches[0]
    if kind == 'original-ref':
        return provider_backup(codex, digest=value)
    if kind == legacy:
        try:
            restored_value = base64.b64decode(value, validate=True).decode()
            if restored_value:
                return restored_value
        except ValueError:
            pass
    raise UserError('原配置恢复信息无效，已停止写入。')


def clean_overlay(text, codex=None):
    """Restore the exact original selector position; retain unrelated later edits."""
    if BEGIN not in text:
        if PBEGIN in text:
            raise UserError('项目管理标记不完整，已停止写入，请检查配置或从备份恢复。')
        return text
    if any(text.count(marker) != 1 for marker in (BEGIN, END, PBEGIN, PEND)):
        raise UserError('项目管理标记存在冲突，已停止写入。')
    first = text.index(BEGIN)
    last = text.index(END, first) + len(END)
    selector = text[first:last]
    original = restore_fragment(selector, codex, 'restore')
    if original == '\x00':
        original = ''
    a = text.index(PBEGIN)
    b = text.index(PEND, a) + len(PEND)
    # The provider marker records how many newlines we added before it.
    trim_match = re.search(r'^# separator: ([0-2])$', text[a:b], re.M)
    trim = int(trim_match[1]) if trim_match else 0
    text = text[:a - trim] + text[b:]
    return text[:first] + original + text[last:]


def overlay(text, project_id, base_url, command, args, cwd, codex=None):
    clean = clean_overlay(text, codex)
    tomllib.loads(clean)
    # Only a top-level model_provider assignment can be replaced. Do not touch
    # provider/model tables, comments, hooks or arrays in the user's file.
    header = re.search(r'^\s*\[', clean, re.M)
    limit = header.start() if header else len(clean)
    found = re.search(r'^model_provider\s*=.*(?:\n|$)', clean[:limit], re.M)
    old = found[0] if found else ''
    if old and codex is not None:
        selector = BEGIN + '# original-ref: ' + provider_backup(codex, content=old) + '\n'
    elif old:
        selector = BEGIN + '# restore: ' + base64.b64encode(old.encode()).decode() + '\n'
    else:
        selector = BEGIN + '# restore: AA==\n'
        # A NUL sentinel distinguishes an absent assignment from empty base64.
    selector += 'model_provider = ' + quote('cpk_' + project_id) + '\n' + END
    if found:
        result = clean[:found.start()] + selector + clean[found.end():]
    else:
        result = selector + clean
    separator = '' if not result or result.endswith('\n\n') else ('\n' if result.endswith('\n') else '\n\n')
    provider_id = 'cpk_' + project_id
    block = (PBEGIN + '# separator: ' + str(len(separator)) + '\n'
             + '[model_providers.' + provider_id + ']\n'
             + 'name = "Project Key"\n'
             + 'base_url = ' + quote(base_url) + '\n'
             + 'wire_api = "responses"\nrequires_openai_auth = false\nsupports_websockets = false\n'
             + '[model_providers.' + provider_id + '.auth]\n'
             + 'command = ' + quote(command) + '\n'
             + 'args = ' + json.dumps(args, ensure_ascii=False) + '\n'
             + 'cwd = ' + quote(cwd) + '\nrefresh_interval_ms = 1000\ntimeout_ms = 15000\n'
             + PEND)
    result += separator + block
    tomllib.loads(result)
    return result


def restored(text, codex=None):
    if HOST_BEGIN in text or HOST_END in text:
        if text.count(HOST_BEGIN) != 1 or text.count(HOST_END) != 1:
            raise UserError('默认连接恢复标记不完整，已停止写入。')
        start = text.index(HOST_BEGIN)
        end = text.index(HOST_END) + len(HOST_END)
        original = restore_fragment(text[start:end], codex, 'original')
        if not original.strip() or '\x00' in original:
            raise UserError('默认连接备份内容无效。')
        text = text[:start] + original + text[end:]
    clean = clean_overlay(text, codex)
    try:
        tomllib.loads(clean)
    except tomllib.TOMLDecodeError:
        raise UserError('恢复后的配置无效，已停止写入。') from None
    return clean


def write_project(root, text, expected_hash, backup_dir):
    root = Path(root)
    if not root.is_dir():
        raise UserError('项目目录不存在或磁盘尚未挂载。')
    parent = root / '.codex'
    target = parent / 'config.toml'
    if parent.is_symlink() or target.is_symlink():
        raise UserError('项目配置是符号链接，已停止写入以免影响其他项目。')
    original = target.read_text() if target.exists() else ''
    if hashlib.sha256(original.encode()).hexdigest() != expected_hash:
        raise UserError('项目配置刚被其他程序修改，请刷新后重试。')
    if original == text:
        return
    if original:
        directory = Path(backup_dir)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write(directory / (str(time.time_ns()) + '.toml'), original)
    if not text and target.exists():
        target.unlink()
    elif text:
        atomic_write(target, text)
