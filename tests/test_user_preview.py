import asyncio
from contextlib import ExitStack, closing
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from mailapi_shared.account_credentials import AccountCredentialStore
from mailapi_shared.accounts import SESSION_COOKIE
from mailapi_shared.group_gpt_pools import GroupGPTPools
from mailapi_shared.site_accounts import SiteAccountStore
from mailapi_shared.user_preview import READ_ONLY


ROOT = Path(__file__).resolve().parents[1]


class FullUserPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.name = 'mailapi_shared._full_preview_test_application'
        environment = {'MAILAPI_MODE': 'test', 'TEST_DATA_DIR': cls.directory.name,
                       'TEST_SNAPSHOT_FROM_PRODUCTION': '0', 'TEST_EXTERNAL_WATCHERS': '0',
                       'TEST_SITE_ACCOUNTS_BACKEND': 'json', 'TEST_RESOURCE_BACKEND': 'json',
                       'TEST_CREDENTIAL_KEY_FILE': '', 'TEST_OAUTH_ENCRYPTION': '0',
                       'TEST_OAUTH_CLIENTS_ENCRYPTED': '0', 'MAILAPI_WORKSPACE_ENABLED': '1'}
        with patch.dict(os.environ, environment):
            spec = importlib.util.spec_from_file_location(cls.name, ROOT / 'mailapi_shared/application.py')
            cls.module = importlib.util.module_from_spec(spec)
            sys.modules[cls.name] = cls.module
            spec.loader.exec_module(cls.module)

    @classmethod
    def tearDownClass(cls):
        asyncio.run(cls.module.app.state.newapi_gateway.close())
        for handler in list(cls.module.ERROR_LOGGER.handlers):
            handler.close(); cls.module.ERROR_LOGGER.removeHandler(handler)
        sys.modules.pop(cls.name, None)
        cls.directory.cleanup()

    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.temp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch('mailapi_shared.site_accounts.password_is_pwned', return_value=False))
        # This suite checks preview isolation, using byte labels rather than real
        # documents; actual attachment parsing is exercised by the security suite.
        self.stack.enter_context(patch('mailapi_shared.finance_uploads.validated_type', return_value=('application/pdf','.pdf')))
        self.site = SiteAccountStore(self.temp / 'site.json')
        self.site.ensure_admin('fixture-password-72843')
        token, self.admin = self.site.login('admin', 'fixture-password-72843')
        self.clients = {'admin': TestClient(self.module.app, cookies={SESSION_COOKIE: token}, follow_redirects=False)}
        self.addCleanup(self.clients['admin'].close)
        self.users = {'admin': self.admin}
        for name, role in [('alice', 'user'), ('bob', 'user'), ('manager', 'manager'), ('finance', 'finance_manager')]:
            user = self.site.create_user(self.admin['id'], name, 'fixture-password-39651', role)
            self.users[name] = user
            with self.site._edit() as data:
                data['users'][user['id']]['must_change_password'] = False
            session, _ = self.site.login(name, 'fixture-password-39651')
            self.clients[name] = TestClient(self.module.app, cookies={SESSION_COOKIE: session}, follow_redirects=False)
            self.addCleanup(self.clients[name].close)
        self.group = self.site.save_group(self.admin['id'], None, {'name': 'A', 'member_ids': [self.users['alice']['id']]}, set())
        self.other_group = self.site.save_group(self.admin['id'], None, {'name': 'B', 'member_ids': [self.users['bob']['id']]}, set())
        self.pools = GroupGPTPools(self.temp)
        self.account = self.pools.get(self.group['id']).save_account(None, {'login': 'private-a@example.test', 'password': 'fixture-private-secret'}, {})
        self.pools.get(self.other_group['id']).save_account(None, {'login': 'private-b@example.test'}, {})
        for name, value in [('site_accounts', self.site), ('group_gpt_pools', self.pools)]:
            self.stack.enter_context(patch.object(self.module.app.state, name, value))
        for name, value in [('CREDENTIAL_STORE', AccountCredentialStore(self.temp / 'public.json')), ('ACCOUNTS', []), ('CODEX_ACCOUNTS', {}), ('STATE', {}), ('CODE_HISTORY', {})]:
            self.stack.enter_context(patch.object(self.module, name, value))
        self.store = self.module.TEST_FEATURE_STORE

    def preview(self, path, who='alice'):
        return path + ('&' if '?' in path else '?') + 'preview=1&user_id=' + self.users[who]['id']

    def snapshot(self):
        with closing(self.store._connect()) as db:
            return {name: db.execute('SELECT * FROM "' + name + '" ORDER BY rowid').fetchall()
                    for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}

    def application(self, who):
        response = self.clients[who].post('/api/finance/applications',
            data={'project': who + '-invoice', 'amount': '12.50',
                  'invoice_fields': json.dumps({'number': '20261207' + self.users[who]['id'][:12].replace('a','1').replace('b','2').replace('c','3').replace('d','4').replace('e','5').replace('f','6'), 'code': '', 'date': '2026-12-07', 'total': '12.50', 'check_code': ''})},
            files={'invoice': ('invoice.pdf', ('fixture-invoice-' + self.users[who]['id']).encode(), 'application/pdf')})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()['item']

    def test_identity_persists_on_every_page_without_replacing_the_admin_session(self):
        admin = self.clients['admin']
        before = self.site.path.read_bytes()
        for path in ['/', '/admin', '/test-features', '/preview']:
            response = admin.get(self.preview(path))
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIn('data-user-preview-name="alice"', response.text)
            self.assertIn('data-test-account-id="' + self.users['alice']['id'] + '"', response.text)
            self.assertNotIn('href="/admin/access"', response.text)
        identity = admin.get(self.preview('/api/auth/me')).json()
        self.assertEqual(identity['user']['id'], self.users['alice']['id'])
        self.assertTrue(identity['preview']['read_only'])
        self.assertEqual(identity['groups'], [{'id': self.group['id'], 'name': 'A'}])
        self.assertEqual(admin.get('/api/auth/me').json()['user']['id'], self.admin['id'])
        self.assertEqual(self.site.path.read_bytes(), before)
        self.assertFalse(READ_ONLY.get())

    def test_private_resources_and_console_use_only_the_subject_groups(self):
        client = self.clients['admin']
        public_path = self.module.CREDENTIAL_STORE.path
        self.assertFalse(public_path.exists())
        page = client.get(self.preview('/admin')).text
        self.assertIn('data-group-id="' + self.group['id'] + '"', page)
        self.assertNotIn('value="' + self.other_group['id'] + '"', page)
        self.assertEqual(client.get(self.preview('/admin?group_id=' + self.other_group['id'])).status_code, 404)
        data = client.get(self.preview('/api/accounts?include_groups=1')).json()['items']
        self.assertEqual([item['private_group_id'] for item in data], [self.group['id']])
        self.assertFalse(public_path.exists(), 'Preview must not run the legacy pool migration')
        self.assertEqual(client.get(self.preview('/api/group-gpt/' + self.other_group['id'] + '/accounts')).status_code, 404)

    def test_only_root_admin_can_start_preview_and_invalid_subjects_fail_closed(self):
        for name in ['alice', 'manager', 'finance']:
            self.assertEqual(self.clients[name].get(self.preview('/api/auth/me', 'bob')).status_code, 403)
            self.assertEqual(self.clients[name].get('/preview?user_id=' + self.users['bob']['id']).status_code, 403)
        self.assertEqual(self.clients['admin'].get('/api/auth/me?preview=1&user_id=missing').status_code, 404)
        self.assertEqual(self.clients['admin'].get('/api/auth/me?preview=1').status_code, 400)
        self.assertEqual(self.clients['admin'].get(self.preview('/api/auth/me') + '&user_id=missing').status_code, 400)
        with self.site._edit() as data:
            data['users'][self.users['bob']['id']]['status'] = 'disabled'
        self.assertEqual(self.clients['admin'].get(self.preview('/api/auth/me', 'bob')).status_code, 404)

    def test_write_methods_and_secret_exports_are_rejected_before_handlers_run(self):
        before = self.snapshot(); identities = self.site.path.read_bytes()
        private = self.pools.get(self.group['id']).database.path if hasattr(self.pools.get(self.group['id']), 'database') else self.temp / 'group_gpt_pools' / self.group['id'] / 'accounts.encrypted.json'
        original = private.read_bytes()
        for method, path in [('POST', '/api/auth/password'), ('POST', '/api/auth/logout'),
            ('PUT', '/api/auth/preferences'), ('PUT', '/api/view-preferences/api-logs'),
            ('POST', '/api/finance/applications'), ('POST', '/api/finance/notifications/read'),
            ('POST', '/api/site-announcements/read'), ('POST', '/api/operations/notifications/read'),
            ('POST', '/api/admin/finance/applications/fake/approve'), ('DELETE', '/api/api2api/keys/fake'),
            ('PUT', '/api/api2api/keys/fake/enabled'), ('POST', '/api/v1/chat/completions'),
            ('POST', '/api/group-gpt/' + self.group['id'] + '/accounts')]:
            self.assertEqual(self.clients['admin'].request(method, self.preview(path), json={}).status_code, 403, path)
        for path in ['/api/group-gpt/' + self.group['id'] + '/accounts/' + self.account['key'] + '/credentials/password',
                     '/api/group-gpt/' + self.group['id'] + '/accounts/' + self.account['key'] + '/codex/fake/auth',
                     '/api/coding-plans/fake/api-key', '/api/relay-accounts/fake/password', '/api/codex/fake/auth']:
            self.assertEqual(self.clients['admin'].get(self.preview(path)).status_code, 403, path)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.site.path.read_bytes(), identities)
        self.assertEqual(private.read_bytes(), original)

    def test_api_usage_and_finance_are_scoped_to_subject_instead_of_administrator(self):
        akey = self.store.create_api_key(self.users['alice']['id'], 'Alice only')
        bkey = self.store.create_api_key(self.users['bob']['id'], 'Bob only')
        for who, key, count in [('alice', akey, 11), ('bob', bkey, 97)]:
            self.store.record_usage(key_id=key['id'], user_id=self.users[who]['id'], model=who, prompt_tokens=count,
                                    completion_tokens=0, total_tokens=count, status_code=200, request_ms=10, error='')
        own = self.application('alice'); other = self.application('bob')
        client = self.clients['admin']
        self.assertEqual(client.get(self.preview('/api/api2api/usage')).json()['total_tokens'], 11)
        self.assertEqual([item['name'] for item in client.get(self.preview('/api/api2api/keys')).json()['items']], ['Alice only'])
        rows = client.get(self.preview('/api/finance/applications')).json()['items']
        self.assertEqual([item['id'] for item in rows], [own['id']])
        self.assertEqual(client.get(self.preview('/api/finance/applications/' + other['id'] + '/history')).status_code, 404)
        reference = 'http://testserver/test-features?preview=1&user_id=' + self.users['alice']['id']
        self.assertEqual(client.get('/api/finance/applications/' + other['id'] + '/history', headers={'Referer': reference}).status_code, 404)
        self.assertEqual(client.post('/api/auth/logout', headers={'Referer': reference}).status_code, 403)

    def test_viewing_notifications_and_preferences_is_not_a_write(self):
        self.application('alice')
        before = self.snapshot()
        for who in ['alice', 'finance', 'admin']:
            for path in ['/api/finance/notifications', '/api/operations/notifications', '/api/site-announcements', '/api/auth/preferences', '/api/test-ui/preferences']:
                response = self.clients['admin'].get(self.preview(path, who))
                self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.snapshot(), before)

    def test_drafts_and_mail_history_are_private_and_authenticating_content_is_masked(self):
        drafts = {}
        for who in ['alice', 'bob']:
            response = self.clients[who].put('/api/finance/drafts/draft-' + self.users[who]['id'],
                data={'revision': '0', 'fields': json.dumps({'project': who + '-draft'})},
                files={'invoice': ('invoice.pdf', b'fixture-draft-invoice', 'application/pdf'),
                       'payment_record': ('payment.png', b'fixture-payment', 'image/png')})
            self.assertEqual(response.status_code, 200, response.text)
            drafts[who] = response.json()['item']
        client = self.clients['admin']
        before = self.snapshot()
        items = client.get(self.preview('/api/finance/drafts')).json()['items']
        self.assertEqual([item['id'] for item in items], [drafts['alice']['id']])
        invoice = '/api/finance/drafts/' + drafts['alice']['id'] + '/files/invoice?revision=1'
        self.assertEqual(client.get(self.preview(invoice)).content, b'fixture-draft-invoice')
        self.assertEqual(client.get(self.preview('/api/finance/drafts/' + drafts['bob']['id'])).status_code, 404)
        self.assertEqual(self.snapshot(), before)
        mailbox = {'name': 'private-mail', 'email': 'alice@example.test', 'provider': 'gmail',
                   'owner_group_id': self.group['id'], 'listed': True}
        record = {'email': mailbox['email'], 'rule_id': 'openai', 'type': 'code',
                  'value': '123456', 'code': '123456', 'subject': 'Secret verification 123456',
                  'created_at': datetime.now(timezone.utc).isoformat()}
        with patch.object(self.module, 'ACCOUNTS', [mailbox]), patch.object(self.module, 'CODE_HISTORY', {'private-mail': [record]}):
            history = client.get(self.preview('/api/history/private-mail')).json()
            self.assertEqual(len(history['items']), 1)
            self.assertNotIn('123456', json.dumps(history))
            self.assertNotIn('Secret verification', json.dumps(history))
            self.assertEqual(client.get(self.preview('/api/history/private-mail', 'bob')).status_code, 404)
            self.assertEqual(record['value'], '123456')

    def test_target_membership_is_rechecked_and_normal_tabs_do_not_inherit_preview(self):
        client = self.clients['admin']
        self.assertEqual(client.get(self.preview('/api/group-gpt/' + self.group['id'] + '/accounts')).status_code, 200)
        self.site.save_group(self.admin['id'], self.group['id'], {'member_ids': []}, set())
        self.assertEqual(client.get(self.preview('/api/group-gpt/' + self.group['id'] + '/accounts')).status_code, 404)
        self.assertEqual(client.get('/api/group-gpt/' + self.group['id'] + '/accounts').status_code, 200)


if __name__ == '__main__':
    unittest.main()
