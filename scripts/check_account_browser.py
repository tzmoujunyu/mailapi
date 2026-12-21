"""Run with local uv and Playwright on NODE_PATH. No real accounts, keys or providers."""
from base64 import b64encode
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
from unittest.mock import patch

import uvicorn


ROOT = Path(__file__).resolve().parents[1]


def run(root):
    # Resolve configuration relative to a clean copy, never the developer's .env or runtime.
    for name in ('mailapi_shared', 'test_app', 'mail_providers'):
        shutil.copytree(ROOT / name, root / name, ignore=shutil.ignore_patterns('__pycache__', 'static') if name == 'test_app' else shutil.ignore_patterns('__pycache__'))
    for file in ROOT.glob('*.py'):
        shutil.copy(file, root)
    os.chdir(root)
    sys.path.insert(0, str(root))
    from mailapi_shared.site_accounts import SiteAccountStore
    from mailapi_shared.site_database import write_site_database
    from mailapi_shared.resource_database import create_resource_database
    from mailapi_shared.credential_crypto import CredentialKeyring

    data = root / 'data'
    data.mkdir()
    key = root.parent / 'key.json'
    key.write_text(json.dumps(dict(namespace='browser-test', environment='test', active='v1',
                                   keys={'v1': b64encode(secrets.token_bytes(32)).decode()})))
    ring = CredentialKeyring(key, data_dirs=(data,))
    seed = SiteAccountStore(root / 'seed.json')
    password = secrets.token_urlsafe(24)
    with patch('mailapi_shared.site_accounts.password_is_pwned', return_value=False):
        seed.ensure_admin(password)
        admin = next(iter(seed._data['users'].values()))['id']
        for name, role in [('finance_manager','finance_manager'), ('manager','manager'), ('user','user'), ('otp_manager','manager')]:
            user = seed.create_user(admin, name, password, role)
            with seed._edit() as snapshot:
                snapshot['users'][user['id']]['must_change_password'] = False
        seed.create_user(admin, 'initial', password, 'manager')
    write_site_database(data / 'site_accounts.sqlite3', seed._data, keyring=ring)
    create_resource_database(data, keyring=ring)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        url = f'http://localhost:{sock.getsockname()[1]}'
        os.environ.update(MAILAPI_MODE='test', TEST_EXTERNAL_WATCHERS='0', TEST_ADMIN_PASSWORD=password,
                          TEST_SITE_ACCOUNTS_BACKEND='sqlite', TEST_RESOURCE_BACKEND='sqlite',
                          TEST_DATA_DIR=str(data), TEST_CREDENTIAL_KEY_FILE=str(key), TEST_SNAPSHOT_FROM_PRODUCTION='0',
                          TEST_ACCOUNT_SECURITY_ENABLED='1', TEST_APP_BASE_URL=url)
        from mailapi_shared.application import app
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level='warning'))
        thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            subprocess.run(['node', ROOT / 'frontend/test/account-browser.cjs'], check=True, timeout=120,
                           text=True, input=json.dumps(dict(url=url, password=password, python=sys.executable)))
        finally:
            server.should_exit = True
            thread.join(10)


if __name__ == '__main__':
    os.umask(0o077)
    with TemporaryDirectory() as directory:
        run(Path(directory) / 'repo')
