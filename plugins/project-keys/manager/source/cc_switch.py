"""Read the selected Codex provider from CC Switch; never write its database."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import tomllib
from config_core import UserError


def current(codex):
    explicit = os.environ.get('CPK_CC_SWITCH_DB')
    if not explicit and (sys.platform != 'darwin' or Path(codex).resolve() != (Path.home() / '.codex').resolve()):
        return None
    database = Path(explicit) if explicit else Path.home() / '.cc-switch/cc-switch.db'
    if not database.exists():
        return None
    try:
        with sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True, timeout=2) as connection:
            rows = connection.execute("SELECT name,settings_config FROM providers WHERE app_type='codex' AND is_current=1").fetchall()
        if not rows:
            return None
        if len(rows) != 1:
            raise ValueError('ambiguous current provider')
        label, raw = rows[0]
        record = json.loads(raw)
        config = record.get('config', '')
        data = tomllib.loads(config) if isinstance(config, str) else config
        if not isinstance(data, dict):
            raise ValueError('invalid config')
        name = data.get('model_provider', 'openai')
        provider = data.get('model_providers', {}).get(name, {})
        auth = record.get('auth') or {}
        key = auth.get('OPENAI_API_KEY') or provider.get('experimental_bearer_token') or ''
        if not isinstance(key, str):
            raise ValueError('invalid key')
        return {'data': data, 'provider': provider, 'name': name,
                'source': 'CC Switch · ' + str(label), 'cc_key': key.strip()}
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
        # Do not fall back to an old key when a selected provider is unreadable.
        raise UserError('无法读取 CC Switch 当前 Codex 配置，请检查 CC Switch 后刷新；未改用其他 Key。') from None
