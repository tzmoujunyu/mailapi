from contextlib import closing
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from mailapi_shared.operations_notices import install_operations_notices
from mailapi_shared.site_accounts import ADMIN_ROLES
from mailapi_shared.site_announcements import install_site_announcements
from mailapi_shared.test_features import TestFeatureStore
from mailapi_shared.view_preferences import install_view_preferences


class FinanceRoleCrosscheckTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.store = TestFeatureStore(Path(directory), None)
        self.app = FastAPI()

        @self.app.middleware('http')
        async def identity(request: Request, call_next):
            role = request.headers.get('x-role')
            request.state.site_user = {'id': request.headers.get('x-user', 'financier'), 'role': role} if role else None
            return await call_next(request)

        self.app.state.site_accounts = SimpleNamespace(get_user=lambda uid: {'id': uid})
        self.allowed = {'gpt:own'}
        self.app.state.operation_resource_allowed = lambda user, key: user['role'] in ADMIN_ROLES or key in self.allowed
        self.backup_status_calls = 0

        def backup_status():
            self.backup_status_calls += 1
            return {'configured': True, 'available': True}

        self.app.state.backup_status_provider = backup_status
        install_operations_notices(self.app, self.store, None)
        install_view_preferences(self.app, self.store)
        install_site_announcements(self.app, self.store)
        self.client = self.enterContext(TestClient(self.app))

        async def stop_polling():
            self.app.state.operations_stop_event.set()
            await self.app.state.operations_task

        self.client.portal.call(stop_polling)
        self.finance = {'x-user': 'financier', 'x-role': 'finance_manager'}
        self.app.state.operations_notices.observe([
            {'key': 'api:own', 'kind': 'api_quota', 'user_id': 'financier', 'label': 'own', 'active': True},
            {'key': 'api:other', 'kind': 'api_quota', 'user_id': 'other', 'label': 'other', 'active': True},
            {'key': 'backup:failed', 'kind': 'backup', 'label': 'backup', 'active': True},
            {'key': 'gpt:own:auth', 'kind': 'authorization', 'resource_key': 'gpt:own', 'label': 'own resource', 'active': True},
            {'key': 'gpt:other:auth', 'kind': 'authorization', 'resource_key': 'gpt:other', 'label': 'other resource', 'active': True},
        ])

    def notifications(self, headers=None):
        response = self.client.get('/api/operations/notifications', headers=headers or self.finance)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_finance_role_does_not_gain_other_users_api_or_backup_visibility(self):
        result = self.notifications()
        self.assertEqual({row['source_key'] for row in result['items']}, {'api:own', 'gpt:own:auth'})
        self.assertNotIn('backup_status', result)
        self.assertEqual(self.backup_status_calls, 0)
        self.allowed.clear()
        self.assertEqual([row['source_key'] for row in self.notifications()['items']], ['api:own'])
        for role in ('manager', 'admin'):
            result = self.notifications({'x-role': role, 'x-user': role})
            self.assertEqual(result['total'], 5)
            self.assertTrue(result['backup_status']['configured'])
        self.assertEqual(self.backup_status_calls, 2)

    def test_mark_read_cannot_mark_notices_hidden_from_finance_role(self):
        all_rows = self.notifications({'x-role': 'admin'})['items']
        response = self.client.post('/api/operations/notifications/read', headers=self.finance,
                                    json={'through_id': max(row['id'] for row in all_rows)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.notifications()['unread_count'], 0)
        with closing(self.store._connect()) as db:
            read_ids = {row[0] for row in db.execute('SELECT notice_id FROM operational_notice_reads WHERE user_id=?', ('financier',))}
        self.assertEqual(read_ids, {row['id'] for row in all_rows if row['source_key'] in {'api:own', 'gpt:own:auth'}})

    def test_finance_filters_remain_private_to_saving_account(self):
        settings = {'period': 'month', 'status': 'pending', 'user': 'other', 'group': 'group-1'}
        route = '/api/view-preferences/finance-review'
        response = self.client.put(route, headers=self.finance, json={'settings': settings})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(route, headers=self.finance).json()['settings'], settings)
        for role in ('user', 'manager', 'admin', 'finance_manager'):
            self.assertEqual(self.client.get(route, headers={'x-user': 'other', 'x-role': role}).json()['settings'], {})
        response = self.client.put(route, headers=self.finance, json={'settings': {}, 'user_id': 'other'})
        self.assertEqual(response.status_code, 400)

    def test_finance_role_reads_but_cannot_manage_general_website_announcements(self):
        payload = {'title': 'Website notice', 'body': 'General website content'}
        created = self.client.post('/api/admin/site-announcements', headers={'x-role': 'admin'}, json=payload)
        self.assertEqual(created.status_code, 201)
        listing = self.client.get('/api/site-announcements', headers=self.finance).json()
        self.assertFalse(listing['can_manage'])
        self.assertEqual(listing['items'][0]['title'], payload['title'])
        notice = listing['items'][0]
        for method, path, body in (
            ('post', '/api/admin/site-announcements', payload),
            ('put', '/api/admin/site-announcements/' + notice['id'], payload | {'revision': notice['revision']}),
            ('delete', '/api/admin/site-announcements/' + notice['id'], None),
        ):
            self.assertEqual(self.client.request(method, path, headers=self.finance, json=body).status_code, 403)
