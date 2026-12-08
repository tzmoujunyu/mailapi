"""Finance administration must not grant identity, resource or API administration."""
import hashlib
import io
import json
import unittest
from unittest.mock import patch

from PIL import Image

from mailapi_shared.operations_notices import OperationsNotices
from tests import test_test_features_http as http_tests


FIELDS = {'number': '20261122000000000001', 'code': '', 'date': '2026-11-22', 'total': '12.50', 'check_code': ''}


class FinanceRolePermissionTests(unittest.TestCase):
    def setUp(self):
        http_tests.FinanceFeatureHttpTests.setUp(self)
        for role in ('finance_manager', 'manager'):
            self.site.users[role] = {'id': role, 'username': role, 'role': role, 'note': ''}
        self.site.users['bob-id'] = {'id': 'bob-id', 'username': 'bob', 'role': 'user', 'note': ''}
        self.finance = {'x-test-user': 'finance_manager'}
        self.recognizer = self.enterContext(patch('mailapi_shared.finance_invoices.recognize_file', return_value={
            'fields': FIELDS, 'method': 'ocr', 'confidence': .99, 'multiple': False}))

    def item(self, owner='alice-id', *, files=False):
        entries = []
        if files:
            for kind, color in (('invoice', 'red'), ('payment', 'blue')):
                data = io.BytesIO()
                Image.new('RGB', (320, 180), color).save(data, format='PNG')
                content = data.getvalue()
                name = kind + '.png'
                (self.store.files / name).write_bytes(content)
                entries.append({'id': kind + '-id', 'kind': kind, 'stored_name': name, 'original_name': name,
                                'content_type': 'image/png', 'size': len(content), 'sha256': hashlib.sha256(content).hexdigest()})
        return self.store.create_finance_application(user_id=owner, username=self.site.users[owner]['username'],
            user_note='', groups=[], project='权限测试', amount_cents=1250, files=entries,
            invoice_fields=FIELDS if files else None)

    def test_finance_and_existing_manager_can_read_review_re_review_and_export(self):
        for role in ('finance_manager', 'manager'):
            headers = {'x-test-user': role}
            item = self.item()
            base = '/api/admin/finance/applications/' + item['id']
            self.assertEqual(self.client.get('/api/admin/finance/applications', headers=headers).status_code, 200)
            self.assertEqual(self.client.get('/api/finance/applications/'+item['id']+'/history', headers=headers).status_code, 200)
            response = self.client.post(base+'/review', headers=headers, json={'status': 'approved', 'version': 1})
            self.assertEqual(response.status_code, 200, response.text)
            event = self.store.finance_history(item['id'])[0]
            self.assertEqual(self.client.post('/api/admin/finance/download.zip', headers=headers,
                json={'event_ids': [event['id']]}).status_code, 200)
            response = self.client.post(base+'/re-review', headers=headers,
                json={'status': 'rejected', 'version': 1, 'event_id': event['id'], 'note': '更正误操作'})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(self.client.post('/api/admin/finance/download.zip', headers=headers,
                json={'event_ids': [event['id']]}).status_code, 400)
            self.assertEqual(self.client.get('/api/admin/finance/history', headers=headers).status_code, 200)
            for report in ('applications', 'history', 'groups'):
                result = self.client.post('/api/finance/reports/export', headers=headers,
                    json={'report': report, 'format': 'csv', 'scope': 'all'})
                self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.client.get('/api/admin/finance/applications', headers={'x-test-user': 'alice-id'}).status_code, 403)
        self.assertEqual(self.client.post('/api/finance/reports/export', headers={'x-test-user': 'alice-id'},
            json={'report': 'applications', 'format': 'csv', 'scope': 'all'}).status_code, 403)

    def test_finance_can_read_invoice_and_both_previews_without_editing_another_application(self):
        item = self.item(files=True)
        base = '/api/finance/applications/' + item['id']
        for suffix in ('/invoice', '/history', '/download?kind=invoice', '/download?kind=payment', '/download.zip'):
            self.assertEqual(self.client.get(base+suffix, headers=self.finance).status_code, 200, suffix)
            self.assertEqual(self.client.get(base+suffix, headers={'x-test-user': 'bob-id'}).status_code, 404, suffix)
        for kind in ('invoice', 'payment'):
            preview = self.client.get(base+'/attachment-preview', params={'kind': kind}, headers=self.finance)
            self.assertEqual(preview.status_code, 200, preview.text)
            for key in ('thumbnail', 'src'):
                image = self.client.get(preview.json()['pages'][0][key], headers=self.finance)
                self.assertEqual(image.status_code, 200)
        verified = self.client.post('/api/admin/finance/applications/'+item['id']+'/invoice/verify', headers=self.finance,
            json={'status': 'verified', 'note': '人工登记', 'version': 1, 'revision': 0})
        self.assertEqual(verified.status_code, 200, verified.text)
        self.assertEqual(self.client.put(base, headers=self.finance, data={'project': '不允许修改', 'version': 1}).status_code, 404)
        self.assertEqual(self.client.post(base+'/cancel', headers=self.finance).status_code, 409)
        self.assertEqual(self.store.finance_application(item['id'])['status'], 'pending')

    def test_on_behalf_submission_preserves_payer_and_minimal_directory(self):
        self.site.groups['group-id']['member_ids'] = ['alice-id']
        directory = self.client.get('/api/admin/finance/payers', headers=self.finance)
        self.assertEqual(directory.status_code, 200, directory.text)
        self.assertTrue(all(set(user) == {'id', 'username', 'note', 'groups'} for user in directory.json()['items']))
        response = self.client.post('/api/admin/finance/applications', headers=self.finance,
            data={'payer_user_id': 'alice-id', 'project': '代提交', 'invoice_fields': json.dumps(FIELDS)},
            files={'invoice': ('invoice.pdf', b'isolated-invoice', 'application/pdf')})
        self.assertEqual(response.status_code, 201, response.text)
        item = response.json()['item']
        self.assertTrue(item['submitted_on_behalf'])
        self.assertEqual(item['submitted_by_name'], 'finance_manager')
        self.assertEqual(item['username'], 'alice')
        self.assertEqual(item['expense_group_id'], 'group-id')
        own = self.client.get('/api/finance/applications', headers={'x-test-user': 'alice-id'}).json()['items']
        self.assertEqual([entry['id'] for entry in own], [item['id']])
        self.assertEqual(self.client.get('/api/finance/applications', headers=self.finance).json()['items'], [])
        self.assertEqual(self.client.get('/api/admin/finance/payers', headers={'x-test-user': 'alice-id'}).status_code, 403)

    def test_finance_drafts_are_private_to_saver_even_for_finance_admin(self):
        save = http_tests.FinanceFeatureHttpTests.save_draft
        alice = save(self, files=http_tests.FinanceFeatureHttpTests.upload()).json()['item']
        proxy = save(self, 'proxy-0123456789abcdef', user='finance_manager',
            fields={'on_behalf': True, 'payer_user_id': 'alice-id'}).json()['item']
        for viewer, item in (('finance_manager', alice), ('admin-id', proxy), ('alice-id', proxy)):
            headers = {'x-test-user': viewer}
            for method, suffix, kwargs in (
                ('GET', '', {}), ('DELETE', '?revision=1', {}),
                ('PUT', '', {'data': {'revision': 1, 'fields': '{}'}}),
            ):
                result = self.client.request(method, '/api/finance/drafts/'+item['id']+suffix, headers=headers, **kwargs)
                self.assertEqual(result.status_code, 404, result.text)
        download = self.client.get('/api/finance/drafts/'+alice['id']+'/files/invoice?revision=1', headers=self.finance)
        self.assertEqual(download.status_code, 404)
        self.assertEqual([item['id'] for item in self.client.get('/api/finance/drafts', headers=self.finance).json()['items']], [proxy['id']])

    def test_finance_notices_include_review_queue_but_not_another_users_private_results(self):
        first = self.item()
        self.store.review_finance_application(first['id'], 'rejected', 'admin-id', 'admin', '补充材料', expected_version=1)
        notices = self.client.get('/api/finance/notifications', headers=self.finance).json()
        self.assertEqual([item['kind'] for item in notices['items']], ['submitted'])
        own = self.client.get('/api/finance/notifications', headers={'x-test-user': 'alice-id'}).json()
        private_id = own['items'][0]['id']
        self.assertEqual(own['items'][0]['kind'], 'reviewed')
        self.assertEqual(self.client.post('/api/finance/notifications/read', headers=self.finance,
            json={'ids': [private_id, notices['items'][0]['id']]}).status_code, 200)
        self.assertEqual(self.client.get('/api/finance/notifications', headers=self.finance).json()['unread_count'], 0)
        with self.store._connect() as db:
            leaked = db.execute('SELECT 1 FROM finance_notification_reads WHERE user_id=? AND notification_id=?',
                                ('finance_manager', private_id)).fetchone()
        self.assertIsNone(leaked)

    def test_finance_announcements_do_not_grant_site_announcements_or_general_api_admin(self):
        response = self.client.post('/api/admin/finance/announcements', headers=self.finance,
            json={'title': '财务通知', 'body': '财务正文', 'pinned': True})
        self.assertEqual(response.status_code, 201, response.text)
        item = response.json()['item']
        self.assertEqual(self.client.get('/api/admin/finance/announcements', headers=self.finance).status_code, 200)
        updated = self.client.put('/api/admin/finance/announcements/'+item['id'], headers=self.finance,
            json={'title': '更新通知', 'body': '新正文', 'revision': item['revision']})
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(self.client.delete('/api/admin/finance/announcements/'+item['id'], headers=self.finance).status_code, 200)
        data = io.BytesIO()
        Image.new('RGB', (60, 40), 'white').save(data, format='PNG')
        for scope, expected in (('finance', 201), ('site', 403)):
            result = self.client.post('/api/announcement-images/'+scope, headers=self.finance,
                files={'image': ('announcement.png', data.getvalue(), 'image/png')})
            self.assertEqual(result.status_code, expected, result.text)
        for path in ('/api/admin/api2api/audit', '/api/admin/api2api/config', '/api/admin/api2api/keys',
                     '/api/test-ui/views/editor.js', '/api/test-ui/views/access.js'):
            self.assertEqual(self.client.get(path, headers=self.finance).status_code, 403, path)
        # The shared console controller is available to group members; public
        # management still requires independently checked backend permissions.
        self.assertEqual(self.client.get('/api/test-ui/views/admin.js', headers=self.finance).status_code, 200)
        self.assertEqual(self.client.post('/api/admin/site-announcements', headers=self.finance,
            json={'title': '禁止', 'body': '禁止'}).status_code, 403)
        other = self.store.create_api_key('alice-id', 'private-key')
        own = self.store.create_api_key('finance_manager', 'own-key')
        keys = self.client.get('/api/api2api/keys', headers=self.finance).json()['items']
        self.assertEqual([item['id'] for item in keys], [own['id']])
        self.assertNotIn(other['id'], [item['id'] for item in keys])

    def test_operational_notices_keep_finance_role_on_normal_user_scope(self):
        notices = OperationsNotices(self.store)
        notices.observe([
            {'key': 'backup:test', 'kind': 'backup', 'label': '备份状态', 'active': True},
            {'key': 'quota:alice', 'kind': 'api_quota', 'user_id': 'alice-id', 'label': '他人额度', 'active': True},
            {'key': 'quota:finance', 'kind': 'api_quota', 'user_id': 'finance_manager', 'label': '本人额度', 'active': True},
            {'key': 'resource:allowed', 'kind': 'expired', 'resource_key': 'allowed', 'label': '有权限资源', 'active': True},
            {'key': 'resource:denied', 'kind': 'expired', 'resource_key': 'denied', 'label': '无权限资源', 'active': True},
        ])
        rows = notices.visible(self.site.users['finance_manager'], lambda user, key: key == 'allowed')
        self.assertEqual({row['label'] for row in rows}, {'本人额度', '有权限资源'})

