"""Account-first login uses real encrypted accounts, sessions, TOTP and ES256 credentials."""
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pyotp

from mailapi_shared.account_security import AccountSecurity, digest
from mailapi_shared.accounts import PASSKEY_COOKIE, SESSION_COOKIE
from tests.test_account_profile import AccountProfileFixture
from tests import test_account_security as fixtures


class LoginFlowTests(AccountProfileFixture):
    password = fixtures.AccountSecurityTests.password
    ticket = fixtures.AccountSecurityTests.ticket
    install_totp = fixtures.AccountSecurityTests.install_totp
    install_passkey = fixtures.AccountSecurityTests.install_passkey

    def setUp(self):
        super().setUp()
        self.security = AccountSecurity(self.site, 'http://localhost:8001')
        for client in self.clients.values():
            client.base_url = 'http://localhost:8001'

    def begin(self, name='alice', *, client=None, **fields):
        client = client or self.clients[name]
        reply = client.post('/api/auth/login/start', json={'username': name, **fields})
        self.assertEqual(reply.status_code, 200, reply.text)
        return reply.json()

    def password_step(self, attempt, client=None, password=None):
        return (client or self.clients[attempt['username']]).post('/api/auth/login', json={
            'flow_id': attempt['flow_id'], 'password': password or self.password(attempt['username'])})

    def test_modern_login_is_gated_and_local_ip_redirects_before_credentials(self):
        client = self.clients['alice']; client.cookies.clear()
        reply = client.get('/login?mode=admin')
        self.assertEqual(reply.status_code, 200)
        self.assertIn('data-account-first', reply.text)
        self.assertNotIn('id="login-mode"', reply.text)
        self.assertIn('/static/login-security.css', reply.text)
        self.assertLess(reply.text.index('/static/account-identity.js'), reply.text.index('/static/login-security.js'))
        self.assertIn('HttpOnly', reply.headers['set-cookie'])
        self.assertIn('no-store', reply.headers['cache-control'])
        redirect = client.get('http://127.0.0.1:8001/login')
        self.assertEqual(redirect.status_code, 303)
        self.assertEqual(redirect.headers['location'], 'http://localhost:8001/login')
        self.assertNotIn('set-cookie', redirect.headers)
        account = client.get('http://127.0.0.1:8001/account')
        self.assertEqual(account.headers['location'], 'http://localhost:8001/account')
        with patch.object(self.site, 'account_security', None):
            self.assertNotIn('data-account-first', client.get('/login').text)
            self.assertEqual(client.post('/api/auth/login/start', json={'username':'alice'}).status_code, 401)

    def test_password_account_unknown_and_disabled_do_not_disclose_roles_or_totp(self):
        client = self.clients['alice']
        for name in ('alice', 'not-registered', 'manager'):
            attempt = self.begin(name, client=client)
            self.assertEqual(set(attempt), {'flow_id','username','step'})
            self.assertEqual(attempt['step'], 'password')
        for name in ('alice', 'not-registered'):
            attempt = self.begin(name, client=client)
            reply = self.password_step(attempt, client, 'invalid-fixture-password')
            self.assertEqual(reply.status_code, 401)
            self.assertEqual(reply.json()['code'], 'credentials_invalid')
        attempt = self.begin()
        result = self.password_step(attempt)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['login']['step'], 'done')
        self.assertEqual(self.password_step(attempt).json()['code'], 'login_flow_expired')

    def test_local_canonicalization_does_not_move_oauth_callback_parameters(self):
        client = self.clients['alice']; client.cookies.clear()
        reply = client.get('http://127.0.0.1:8001/?state=fixture-invalid-state&error=access_denied')
        self.assertNotEqual(reply.status_code, 500)
        self.assertFalse(reply.headers.get('location', '').startswith('http://localhost:8001'))

    def test_mfa_is_after_password_refresh_preserves_it_and_replay_is_rejected(self):
        secret, _ = self.install_totp('manager')
        client = self.clients['manager']; attempt = self.begin('manager')
        early = client.post('/api/auth/security/complete', json={'flow_id':attempt['flow_id'],'code':pyotp.TOTP(secret).now()})
        self.assertEqual(early.status_code, 403)
        password = self.password_step(attempt)
        self.assertEqual(password.status_code, 202, password.text)
        self.assertEqual(password.json()['login']['step'], 'totp')
        self.assertEqual(client.get('/api/finance/applications').status_code, 403)
        resumed = client.get('/api/auth/login/state').json()
        self.assertEqual(resumed['username'], 'manager')
        self.assertEqual(resumed['step'], 'totp')
        self.assertNotEqual(resumed['flow_id'], attempt['flow_id'])
        result = client.post('/api/auth/security/complete', json={'flow_id':resumed['flow_id'],'code':pyotp.TOTP(secret).now()})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertFalse(result.json()['user']['security_limited'])
        self.assertEqual(client.get('/api/finance/applications').status_code, 200)
        attempt = self.begin('manager'); self.password_step(attempt)
        replay = client.post('/api/auth/security/complete', json={'flow_id':attempt['flow_id'],'code':pyotp.TOTP(secret).now()})
        self.assertEqual(replay.json()['code'], 'totp_replayed')

    def test_switching_account_revokes_partial_session_and_old_challenges(self):
        secret, _ = self.install_totp('manager')
        client = self.clients['manager']; attempt = self.begin('manager')
        password_reply = self.password_step(attempt)
        partial_token = password_reply.cookies.get(SESSION_COOKIE)
        second = self.begin('alice', client=client)
        self.assertIsNone(self.security.session_user(partial_token))
        denied = client.post('/api/auth/security/complete', json={'flow_id':attempt['flow_id'],'code':pyotp.TOTP(secret).now()})
        self.assertIn(denied.status_code, (401,403))
        result = self.password_step(second, client)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['user']['username'], 'alice')

    def test_cancel_does_not_revoke_other_browser_or_completed_sessions(self):
        secret, _ = self.install_totp('manager')
        client = self.clients['manager']; attempt = self.begin('manager')
        original = self.password_step(attempt).cookies.get(SESSION_COOKIE)
        other = self.clients['bob']
        self.assertEqual(other.post('/api/auth/login/cancel', json={'flow_id':attempt['flow_id']}).status_code, 200)
        self.assertIsNotNone(self.security.session_user(original))
        self.assertEqual(client.post('/api/auth/login/cancel', json={'flow_id':attempt['flow_id']}).status_code, 200)
        self.assertIsNone(self.security.session_user(original))
        fresh = self.begin('alice', client=client)
        complete = self.password_step(fresh, client).cookies.get(SESSION_COOKIE)
        client.post('/api/auth/login/cancel', json={'flow_id':fresh['flow_id']})
        self.assertIsNotNone(self.security.session_user(complete))

    def test_bound_passkey_rejects_another_account_and_cancelled_flow(self):
        alice_auth, _ = self.install_passkey('alice')
        bob_auth, _ = self.install_passkey('bob')
        client = self.clients['alice']; attempt = self.begin()
        self.assertEqual(attempt['step'], 'passkey')
        def options():
            response = client.post('/api/auth/passkey/options', json={'flow_id':attempt['flow_id']})
            self.assertEqual(response.status_code,200,response.text)
            return response.json()
        opts = options()
        self.assertEqual(opts['publicKey']['allowCredentials'][0]['id'], fixtures.b64(alice_auth.id))
        wrong = client.post('/api/auth/passkey/verify',json={'challenge_id':opts['challenge_id'],
            'credential':bob_auth.credential(opts,user=self.users['bob']['id'])})
        self.assertEqual(wrong.status_code,403)
        opts = options()
        self.begin('bob',client=client)
        stale = client.post('/api/auth/passkey/verify', json={'challenge_id':opts['challenge_id'],
            'credential':alice_auth.credential(opts,user=self.users['alice']['id'])})
        self.assertEqual(stale.json()['code'],'login_flow_expired')
        attempt = self.begin()
        opts = options()
        success = client.post('/api/auth/passkey/verify', json={'challenge_id':opts['challenge_id'],
            'credential':alice_auth.credential(opts,user=self.users['alice']['id'])})
        self.assertEqual(success.status_code,200,success.text)
        self.assertEqual(success.json()['user']['username'],'alice')

    def test_autofill_is_discoverable_but_late_completion_cannot_replace_manual_login(self):
        auth, _ = self.install_passkey()
        client = self.clients['alice']
        attempt = self.begin('',client=client,autofill=True)
        self.assertEqual(attempt['step'],'autofill')
        opts = client.post('/api/auth/passkey/options',json={'flow_id':attempt['flow_id']}).json()
        self.assertEqual(opts['publicKey'].get('allowCredentials'),[])
        self.begin('bob',client=client)
        late = client.post('/api/auth/passkey/verify',json={'challenge_id':opts['challenge_id'],
            'credential':auth.credential(opts,user=self.users['alice']['id'])})
        self.assertEqual(late.json()['code'],'login_flow_expired')
        self.assertEqual(client.post('/api/auth/login/start',json={'username':'alice','autofill':True}).status_code,400)

    def test_recovery_requires_password_and_grants_only_rebinding(self):
        _, codes = self.install_passkey()
        client = self.clients['alice']; attempt = self.begin()
        early = client.post('/api/auth/security/recover',json={'flow_id':attempt['flow_id'],'code':codes[0]})
        self.assertEqual(early.status_code,403)
        self.assertEqual(self.password_step(attempt).status_code,202)
        result = client.post('/api/auth/security/recover',json={'flow_id':attempt['flow_id'],'code':codes[0]})
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['user']['security_limited'],'recovery')
        self.assertEqual(client.get('/api/finance/applications').status_code,403)
        self.assertEqual(client.get('/api/auth/login/state').json()['step'],'setup')
        self.assertEqual(client.get('/account').status_code,200)

    def test_wrong_browser_expiration_account_change_and_payload_tampering_fail(self):
        attempt = self.begin(); client = self.clients['alice']
        other = self.clients['bob']
        self.assertEqual(self.password_step(attempt,other).json()['code'],'login_flow_expired')
        tampered=client.post('/api/auth/login',json={'flow_id':attempt['flow_id'],'username':'bob','password':self.password('bob')})
        self.assertEqual(tampered.status_code,403)
        self.security.pending[digest(attempt['flow_id'])]['expires'] = time.time()-1
        self.assertEqual(self.password_step(attempt).json()['code'],'login_flow_expired')
        attempt = self.begin()
        with self.site._edit() as data:
            data['users'][self.users['alice']['id']]['password_version'] = 3
        self.assertEqual(self.password_step(attempt).json()['code'],'login_flow_expired')
        self.assertEqual(client.post('/api/auth/login/start',json={'username':'alice','user_id':'bob'}).status_code,400)

    def test_first_time_admin_uses_restricted_setup_and_lookup_has_separate_budget(self):
        attempt = self.begin('manager')
        result = self.password_step(attempt)
        self.assertEqual(result.status_code,202,result.text)
        self.assertEqual(result.json()['login']['step'],'setup')
        self.assertEqual(self.clients['manager'].get('/api/admin/users').status_code,403)
        client = self.clients['bob']
        for _ in range(30):
            self.begin('lookups-only',client=client)
        limited = client.post('/api/auth/login/start',json={'username':'lookups-only'})
        self.assertEqual(limited.status_code,429)
        attempt = self.begin('bob')
        self.assertEqual(self.password_step(attempt).status_code,200)

    def test_cancelling_during_password_hash_cannot_leave_an_unreturned_session(self):
        from mailapi_shared import account_security as security_module
        attempt = self.begin()
        client = self.clients['alice']
        binding = client.cookies.get(PASSKEY_COOKIE)
        original = security_module.password_matches
        started, release = threading.Event(), threading.Event()
        def slow_hash(*args):
            started.set()
            if not release.wait(5):
                raise RuntimeError('Fixture password hash was not released')
            return original(*args)
        before = set(self.site._data['sessions'])
        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(security_module, 'password_matches', slow_hash):
            pending = pool.submit(self.password_step, attempt)
            try:
                self.assertTrue(started.wait(5))
                self.security.cancel_login(binding, attempt['flow_id'])
            finally:
                release.set()
            response = pending.result(timeout=5)
        self.assertEqual(response.json()['code'], 'login_flow_expired')
        self.assertNotIn('set-cookie', response.headers)
        self.assertEqual(set(self.site._data['sessions']), before)
