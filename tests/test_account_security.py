"""Real WebAuthn signatures, isolated encrypted fixtures, and denial-path regressions."""
import hashlib
from copy import deepcopy
import json
from pathlib import Path
import secrets
import sqlite3
import time
from unittest.mock import patch

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
import pyotp
from webauthn.helpers import bytes_to_base64url as b64

from mailapi_shared.account_security import AccountSecurity, device_labels
from mailapi_shared.accounts import SESSION_COOKIE
from mailapi_shared.site_accounts import SiteAccountError
from mailapi_shared.site_database import open_site_accounts, read_site_snapshot, write_site_database
from tests.test_account_profile import AccountProfileFixture, CARD


class Authenticator:
    """An ES256 test authenticator; server crypto verification is never mocked."""
    def __init__(self):
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.id = secrets.token_bytes(32)
        self.counter = 0

    def credential(self, options, *, register=False, origin="http://localhost:8001", rp="localhost", uv=True, user=None):
        client = json.dumps({"type": "webauthn.create" if register else "webauthn.get",
                             "challenge": options["publicKey"]["challenge"], "origin": origin}).encode()
        flags = 1 | (4 if uv else 0) | (64 if register else 0)
        self.counter += 0 if register else 1
        auth = hashlib.sha256(rp.encode()).digest() + bytes([flags]) + self.counter.to_bytes(4, "big")
        if register:
            key = self.private.public_key().public_numbers()
            cose = {1: 2, 3: -7, -1: 1, -2: key.x.to_bytes(32, "big"), -3: key.y.to_bytes(32, "big")}
            auth += bytes(16) + len(self.id).to_bytes(2, "big") + self.id + cbor2.dumps(cose)
            response = {"clientDataJSON": b64(client), "attestationObject": b64(cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth}))}
        else:
            signature = self.private.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
            response = {"clientDataJSON": b64(client), "authenticatorData": b64(auth), "signature": b64(signature),
                        "userHandle": b64(user.encode()) if user else None}
        return {"id": b64(self.id), "rawId": b64(self.id), "type": "public-key", "response": response, "clientExtensionResults": {}}


class AccountSecurityTests(AccountProfileFixture):
    def setUp(self):
        super().setUp()
        self.security = AccountSecurity(self.site, "http://localhost:8001")
        for client in self.clients.values():
            client.base_url = 'http://localhost:8001'

    def password(self, name):
        return "fixture-entry-8642" if name == "admin" else "fixture-entry-1673"

    def ticket(self, name, purpose="security.manage", *, method="password", value=None):
        return self.security.verify(self.tokens[name], method, self.password(name) if value is None else value, purpose)

    def install_totp(self, name):
        setup = self.security.begin_totp(self.tokens[name], self.ticket(name))
        result = self.security.finish_totp(self.tokens[name], setup["setup_id"], pyotp.TOTP(setup["secret"]).at(time.time() - 30))
        self.tokens[name] = result["token"]
        self.clients[name].cookies.set(SESSION_COOKIE, result["token"])
        return setup["secret"], result["recovery_codes"]

    def install_passkey(self, name="alice"):
        auth = Authenticator()
        opts = self.security.passkey_options(self.tokens[name], purpose="register", ticket=self.ticket(name), name="测试设备")
        result = self.security.passkey_verify(self.tokens[name], opts["challenge_id"], auth.credential(opts, register=True))
        self.tokens[name] = result["token"]
        self.clients[name].cookies.set(SESSION_COOKIE, result["token"])
        return auth, result["recovery_codes"]

    def passkey_ticket(self, auth, name="alice", purpose="profile.update"):
        opts = self.security.passkey_options(self.tokens[name], purpose=purpose)
        return self.security.passkey_verify(self.tokens[name], opts["challenge_id"], auth.credential(opts))["verification_ticket"]

    def test_session_list_is_private_scoped_and_persistent(self):
        url = '/api/auth/security/sessions'
        client = self.clients['alice']
        other, _ = self.site.login('alice', self.password('alice'))
        result = client.get(url)
        self.assertEqual(result.status_code, 200)
        self.assertIn('no-store', result.headers['cache-control'])
        current, second = result.json()['items']
        self.assertTrue(current['current'])
        self.assertFalse(second['current'])
        self.assertIsNone(current['created_at'])
        self.assertGreater(second['created_at'], 0)
        for token in [other, *self.tokens.values()]:
            self.assertNotIn(token, result.text)
            self.assertNotIn(hashlib.sha256(token.encode()).hexdigest(), result.text)
        self.assertEqual(self.clients['manager'].get(url).status_code, 403)
        self.assertEqual(self.clients['admin'].get(url, params={'preview':1, 'user_id':self.users['alice']['id']}).status_code, 403)
        reopened = open_site_accounts(self.site.path.parent, backend='sqlite', keyring=self.ring)
        service = AccountSecurity(reopened, 'http://localhost:8001')
        self.assertEqual(service.list_sessions(self.tokens['alice']), result.json())
        with self.site._edit() as data:
            data['sessions'][hashlib.sha256(other.encode()).hexdigest()]['expires_at'] = int(time.time()) - 1
        self.assertEqual(client.get(url).json()['items'], [current])
        with self.site._edit() as data:
            data['users'][self.users['alice']['id']]['must_change_password'] = True
        self.assertEqual(client.get(url).status_code, 403)

    def test_device_label_compatibility_and_fallback(self):
        for agent, expected in (
            ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/120 Safari/537', ('Chrome', 'macOS')),
            ('Mozilla/5.0 (Macintosh; Intel Mac OS X) Version/17 Mobile/1 Safari/605', ('Safari', 'iPadOS')),
            ('(iPhone; CPU iPhone OS 17 like Mac OS X) CriOS/120 Mobile/1 Safari/604', ('Chrome', 'iOS')),
            ('(Linux; Android 14) Chrome/125 Mobile Safari/537 EdgA/125', ('Edge', 'Android')),
            ('(X11; Linux x86_64) Firefox/130', ('Firefox', 'Linux')),
            ('(Windows NT 10.0) Chrome/125 Safari/537 OPR/100', ('Opera', 'Windows')),
            ('custom-client/raw-label', (None, None)),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(device_labels(agent), expected)

    def test_device_labels_at_login_and_activity_are_coarse_and_persistent(self):
        client = self.clients['alice']
        agent = 'Mozilla/5.0 (Windows NT 10.0; Win64) Chrome/126.0 Safari/537.36 Edg/126.0 private-marker'
        now = int(time.time())
        with patch('mailapi_shared.account_security.time.time', return_value=now):
            result = client.post('/api/auth/login', headers={'user-agent': agent},
                                 json={'username':'alice', 'password':self.password('alice')})
        self.assertEqual(result.status_code, 200)
        token = result.cookies[SESSION_COOKIE]
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE, token)
        url = '/api/auth/security/sessions'
        current, old = client.get(url).json()['items']
        self.assertEqual((current['browser'], current['os']), ('Edge', 'Windows'))
        self.assertEqual((current['created_at'], current['last_active_at']), (now, now))
        self.assertIsNone(old['browser'])
        self.assertIsNone(old['os'])
        self.assertIsNone(old['last_active_at'])
        key = hashlib.sha256(token.encode()).hexdigest()
        expiry = self.site._data['sessions'][key]['expires_at']
        with patch.object(self.site, '_write_snapshot', wraps=self.site._write_snapshot) as write:
            with patch('mailapi_shared.account_security.time.time', return_value=now + 299):
                self.assertEqual(client.get('/api/auth/me').status_code, 200)
                write.assert_not_called()
            with patch('mailapi_shared.account_security.time.time', return_value=now + 300):
                client.get('/static/theme.css')
                write.assert_not_called()
                self.assertEqual(client.get('/api/auth/me').status_code, 200)
                self.assertEqual(client.get(url).json()['items'][0]['last_active_at'], now + 300)
                write.assert_called_once()
        reopened = open_site_accounts(self.site.path.parent, backend='sqlite', keyring=self.ring)
        persisted = reopened._data['sessions'][key]
        self.assertEqual(persisted['last_active_at'], now + 300)
        self.assertEqual(persisted['expires_at'], expiry)
        self.assertEqual(persisted['browser'], 'Edge')
        self.assertEqual(persisted['os'], 'Windows')
        self.assertNotIn('private-marker', str(persisted))
        self.assertNotIn('126.0', str(persisted))

    def test_single_signout_is_bound_to_session_account_and_target(self):
        client = self.clients['alice']
        url = '/api/auth/security/sessions'
        tokens = [self.site.login('alice', self.password('alice'))[0] for _ in range(2)]
        here = client.get(url).json()['items'][0]['id']
        first, second = [self.security.list_sessions(t)['items'][0]['id'] for t in tokens]
        foreign = self.clients['bob'].get(url).json()['items'][0]['id']

        def proof(target, token=None):
            return self.security.verify(token or self.tokens['alice'], 'password', self.password('alice'),
                                        'sessions.revoke', target)

        def revoke(target, ticket=None):
            return client.post(url + '/revoke', json={'target': target, 'verification_ticket': ticket})

        for bad in ('', 'bad', None, ['others'], 'A' * 64):
            self.assertEqual(revoke(bad).status_code, 400)
        self.assertEqual(revoke(first).status_code, 403)
        for target, wrong in ((second, proof(first)), ('others', proof(first)), (first, proof(first, tokens[1]))):
            with self.assertRaises(SiteAccountError) as denied:
                self.security.revoke_sessions(self.tokens['alice'], wrong, target)
            self.assertEqual(denied.exception.status_code, 403)
        for target in (here, foreign):
            self.assertEqual(revoke(target, proof(target)).status_code, 404)
        ticket = proof(first)
        self.assertEqual(revoke(first, ticket).json(), {'revoked': 1})
        self.assertEqual(revoke(first, ticket).status_code, 403)
        self.assertEqual(revoke(first, proof(first)).status_code, 404)
        self.assertIsNone(self.site.session_user(tokens[0]))
        for token in (tokens[1], self.tokens['alice'], self.tokens['bob']):
            self.assertTrue(self.site.session_user(token))
        self.assertEqual([item['id'] for item in client.get(url).json()['items']], [here, second])
        with self.site._connect() as db:
            rows = db.execute("SELECT action, outcome FROM account_security_audit").fetchall()
        self.assertIn(('sessions.revoke_one','success'), rows)
        self.assertIn(('sessions.revoke_one','denied'), rows)
        reopened = open_site_accounts(self.site.path.parent, backend='sqlite', keyring=self.ring)
        self.assertIsNone(AccountSecurity(reopened,'http://localhost:8001').session_user(tokens[0]))

    def test_activity_does_not_restore_logged_out_or_unverified_sessions(self):
        current = self.tokens['alice']
        self.site.logout(current)
        with patch.object(self.site, '_write_snapshot') as write:
            for token in [current, self.tokens['manager']]:
                self.security.note_activity(token)
            write.assert_not_called()
        self.assertIsNone(self.site.session_user(current))

    def test_strong_single_signout_needs_targeted_passkey_proof(self):
        auth, _ = self.install_passkey()
        current = self.tokens['alice']
        options = self.security.passkey_options(purpose='login', binding='other')
        other = self.security.passkey_verify(None, options['challenge_id'],
            auth.credential(options, user=self.users['alice']['id']), binding='other')['token']
        target = self.security.list_sessions(other)['items'][0]['id']
        with self.assertRaises(SiteAccountError):
            self.security.verify(current, 'password', self.password('alice'), 'sessions.revoke', target)
        options = self.security.passkey_options(current, purpose='sessions.revoke', target=target)
        result = self.security.passkey_verify(current, options['challenge_id'], auth.credential(options))
        self.assertEqual(self.security.revoke_sessions(current, result['verification_ticket'], target), {'revoked':1})
        self.assertIsNone(self.site.session_user(other))
        self.assertTrue(self.site.session_user(current))

    def test_sign_out_other_sessions_requires_fresh_proof_and_retains_current(self):
        url = '/api/auth/security/sessions/revoke'
        client = self.clients['alice']
        token = self.tokens['alice']
        others = [self.site.login('alice', self.password('alice'))[0] for _ in range(2)]
        self.assertEqual(client.post(url, json={'target':'others'}).status_code, 403)
        wrong = self.ticket('alice', 'profile.update')
        self.assertEqual(client.post(url, json={'target':'others','verification_ticket':wrong}).status_code, 403)
        proof = self.security.verify(token,'password',self.password('alice'),'sessions.revoke','others')
        payload = {'target':'others', 'verification_ticket':proof}
        self.assertEqual(client.post(url, json=payload).json(), {'revoked':2})
        self.assertEqual(client.post(url, json=payload).status_code, 403)
        self.assertTrue(self.site.session_user(token))
        self.assertTrue(self.site.session_user(self.tokens['bob']))
        self.assertTrue(all(not self.site.session_user(other) for other in others))
        reopened = open_site_accounts(self.site.path.parent, backend='sqlite', keyring=self.ring)
        service = AccountSecurity(reopened, 'http://localhost:8001')
        self.assertTrue(service.session_user(token))
        self.assertTrue(all(not service.session_user(other) for other in others))
        with self.site._connect() as db:
            actions = db.execute("SELECT action,outcome FROM account_security_audit").fetchall()
        self.assertIn(('sessions.revoke_others','success'), actions)
        self.assertIn(('sessions.revoke_others','denied'), actions)

    def test_strong_session_signout_accepts_passkey_and_invalidates_pending_login(self):
        auth, _ = self.install_passkey('alice')
        current = self.tokens['alice']
        pending, user = self.site.login('alice', self.password('alice'))
        self.assertEqual(user['security_limited'], 'mfa')
        self.assertEqual(len(self.security.list_sessions(current)['items']), 1)
        with self.assertRaises(SiteAccountError):
            self.security.list_sessions(pending)
        with self.assertRaises(SiteAccountError):
            self.security.verify(current, 'password', self.password('alice'), 'sessions.revoke', 'others')
        options = self.security.passkey_options(current, purpose='sessions.revoke', target='others')
        result = self.security.passkey_verify(current, options['challenge_id'], auth.credential(options))
        self.assertEqual(self.security.revoke_sessions(current, result['verification_ticket'], 'others'), {'revoked':1})
        self.assertIsNone(self.site.session_user(pending))
        self.assertTrue(self.site.session_user(current))

    def test_cancelled_request_requires_confirmed_disconnect(self):
        import asyncio
        from unittest.mock import AsyncMock, Mock

        request = Mock(method="GET")
        request.is_disconnected = AsyncMock(return_value=True)
        handler = AsyncMock(side_effect=RuntimeError("No response returned."))
        with patch.object(self.module, 'log_exception') as log:
            self.assertEqual(asyncio.run(self.module.error_log_guard(request, handler)).status_code, 499)
            log.assert_not_called()
            request.is_disconnected.return_value = False
            with self.assertRaises(RuntimeError):
                asyncio.run(self.module.error_log_guard(request, handler))
            log.assert_called_once()

    def test_role_policy_and_password_only_sessions_cannot_reach_business_or_finance(self):
        for name in ("admin", "manager", "finance"):
            result = self.clients[name].post("/api/auth/login", json={"username": name, "password": self.password(name)})
            self.assertEqual(result.status_code, 202, result.text)
            self.assertEqual(result.json()["user"]["security_limited"], "setup")
            self.assertEqual(self.clients[name].get("/api/finance/applications").json()["code"], "security_setup_required")
            self.assertEqual(self.clients[name].get("/account").status_code, 200)
            self.assertEqual(self.clients[name].get('/api/test-ui/preferences').status_code,200)
            self.assertEqual(self.clients[name].put('/api/test-ui/preferences',json={'theme':'dark'}).status_code,200)
            self.assertEqual(self.clients[name].get('/api/finance/applications').status_code,403)
            self.assertTrue(self.clients[name].get("/api/auth/profile").json()["finance"]["hidden"])
            self.assertEqual(self.clients[name].post("/api/auth/password", json={"current_password": self.password(name), "new_password": "replacement-8742"}).status_code, 403)
        self.assertEqual(self.clients["alice"].get("/api/finance/applications").status_code, 200)

    def test_totp_login_replay_and_setup_binding_and_encrypted_storage(self):
        secret, codes = self.install_totp("manager")
        login = self.clients["manager"].post("/api/auth/login", json={"username": "manager", "password": self.password("manager"), "totp_code": pyotp.TOTP(secret).now()})
        self.assertEqual(login.status_code, 200, login.text)
        self.assertFalse(login.json()["user"]["security_limited"])
        self.assertEqual(self.clients["manager"].get("/api/finance/applications").status_code, 200)
        replay = self.clients["manager"].post("/api/auth/login", json={"username": "manager", "password": self.password("manager"), "totp_code": pyotp.TOTP(secret).now()})
        self.assertEqual(replay.json()["code"], "totp_replayed")
        with self.site._connect() as db:
            stored = " ".join(row[0] for row in db.execute("SELECT details FROM users"))
        for sensitive in (secret, *codes):
            self.assertNotIn(sensitive, stored)
        reopened = open_site_accounts(self.site.path.parent, backend="sqlite", keyring=self.ring)
        AccountSecurity(reopened, "http://localhost:8001")
        session_token = next(c.value for c in self.clients["manager"].cookies.jar if c.name == SESSION_COOKIE and c.domain)
        self.assertTrue(reopened.session_user(session_token))

    def test_recovery_requires_password_and_only_allows_rebinding_not_business_access(self):
        secret, codes = self.install_totp("alice")
        self.assertEqual(self.clients["alice"].post("/api/auth/security/recover", json={"code": codes[0]}).status_code, 403)
        pending = self.clients["alice"].post("/api/auth/login", json={"username": "alice", "password": self.password("alice")})
        self.assertEqual(pending.status_code, 202)
        self.assertEqual(self.clients["alice"].post("/api/auth/security/recover", json={"code": "0" * 32}).status_code, 403)
        recovery = self.clients["alice"].post("/api/auth/security/recover", json={"code": codes[0]})
        self.assertEqual(recovery.status_code, 200, recovery.text)
        self.assertEqual(recovery.json()["user"]["security_limited"], "recovery")
        for path in ("/api/finance/applications", "/api/admin/users"):
            self.assertIn(self.clients["alice"].get(path).status_code, (401, 403))
        self.assertEqual(self.clients["alice"].post("/api/auth/profile/bank-card", json={"current_password": self.password("alice")}).status_code, 403)
        self.assertIsNone(self.site.session_user(self.tokens["alice"]))
        proof = self.clients["alice"].post("/api/auth/security/verify", json={"method": "recovery", "purpose": "security.manage"}).json()["verification_ticket"]
        setup = self.clients["alice"].post("/api/auth/security/totp/options", json={"verification_ticket": proof}).json()
        finish = self.clients["alice"].post("/api/auth/security/totp/verify", json={"setup_id": setup["setup_id"], "code": pyotp.TOTP(setup["secret"]).now()})
        self.assertEqual(finish.status_code, 200, finish.text)
        self.assertEqual(len(finish.json()["recovery_codes"]), 10)
        self.assertFalse(finish.json()["user"]["security_limited"])
        self.clients["alice"].post("/api/auth/login", json={"username": "alice", "password": self.password("alice")})
        self.assertEqual(self.clients["alice"].post("/api/auth/security/recover", json={"code": codes[1]}).status_code, 403)

    def test_real_passkey_registration_passwordless_login_and_one_use_finance_proof(self):
        auth, _ = self.install_passkey()
        opts = self.security.passkey_options(binding="browser")
        result = self.security.passkey_verify(None, opts["challenge_id"], auth.credential(opts, user=self.users["alice"]["id"]), binding="browser")
        self.assertFalse(self.security.session_user(result["token"])["security_limited"])
        with self.assertRaises(SiteAccountError):
            self.security.passkey_verify(None, opts["challenge_id"], auth.credential(opts), binding="browser")
        proof = self.passkey_ticket(auth)
        payload = {"revision": 0, "bank_card_number": CARD, "verification_ticket": proof}
        self.assertEqual(self.clients["alice"].put("/api/auth/profile", json=payload).status_code, 200)
        self.assertEqual(self.clients["alice"].put("/api/auth/profile", json=payload).status_code, 403)
        # Password alone cannot bypass an enabled strong factor, including legacy HTTP shape.
        self.assertEqual(self.clients["alice"].post("/api/auth/profile/bank-card", json={"current_password": self.password("alice")}).status_code, 403)
        reveal = self.passkey_ticket(auth, purpose="bank.reveal")
        self.assertEqual(self.clients["alice"].post("/api/auth/profile/bank-card", json={"verification_ticket": reveal}).json()["bank_card_number"], CARD)

    def test_real_passkey_rejects_origin_rp_uv_signature_cookie_and_cross_user(self):
        auth, _ = self.install_passkey()
        for args in ({"origin": "https://evil.example"}, {"rp": "evil.example"}, {"uv": False}):
            opts = self.security.passkey_options(binding="browser")
            with self.assertRaises(SiteAccountError):
                self.security.passkey_verify(None, opts["challenge_id"], auth.credential(opts, **args), binding="browser")
        opts = self.security.passkey_options(binding="browser")
        with self.assertRaises(SiteAccountError):
            self.security.passkey_verify(None, opts["challenge_id"], auth.credential(opts), binding="other")
        opts = self.security.passkey_options(self.tokens["alice"], purpose="bank.reveal")
        with self.assertRaises(SiteAccountError):
            self.security.passkey_verify(self.tokens["bob"], opts["challenge_id"], auth.credential(opts))
        opts = self.security.passkey_options(binding="browser")
        credential = auth.credential(opts)
        credential["response"]["signature"] = b64(b"invalid-signature")
        with self.assertRaises(SiteAccountError):
            self.security.passkey_verify(None, opts["challenge_id"], credential, binding="browser")

    def test_last_factor_protection_preview_and_cross_session_proofs(self):
        auth, _ = self.install_passkey("manager")
        proof = self.passkey_ticket(auth, name="manager", purpose="security.manage")
        with self.assertRaisesRegex(SiteAccountError, "最后"):
            self.security.manage(self.tokens["manager"], proof, "remove_passkey", b64(auth.id))
        self.assertEqual(self.clients["bob"].post("/api/auth/passkey/options", json={"purpose": "register", "verification_ticket": "invented"}).status_code, 403)
        # Preview rejects even GET status and never returns factor names or recovery state.
        self.assertEqual(self.clients["admin"].get("/api/auth/security", params={"preview": 1, "user_id": self.users["alice"]["id"]}).status_code, 403)

    def test_finance_grant_fixed_ten_minutes_and_credential_change_invalidates_it(self):
        secret, _ = self.install_totp("finance")
        url = f'/api/admin/finance/users/{self.users["alice"]["id"]}/profile'
        now = time.time()
        with patch("mailapi_shared.account_security.time.time", return_value=now):
            proof = self.ticket("finance", "finance", method="totp", value=pyotp.TOTP(secret).at(now))
            first = self.clients["finance"].post(url, json={"verification_ticket": proof})
            self.assertEqual(first.status_code, 200, first.text)
            self.assertEqual(first.json()["reauth_expires_at"], now + 600)
        with patch("mailapi_shared.account_security.time.time", return_value=now + 599):
            cached = self.clients["finance"].post(url, json={})
            self.assertEqual(cached.status_code, 200)
            self.assertEqual(cached.json()["reauth_expires_at"], now + 600)
        with patch("mailapi_shared.account_security.time.time", return_value=now + 600):
            self.assertEqual(self.clients["finance"].post(url, json={}).status_code, 403)
        with self.site._edit() as data:
            data["users"][self.users["finance"]["id"]]["account_security"]["version"] += 1
        self.assertEqual(self.clients["finance"].post(url, json={}).status_code, 401)

    def test_pending_mfa_expires_and_password_change_cannot_commit_old_proof(self):
        auth, _ = self.install_passkey()
        proof = self.passkey_ticket(auth)
        save = self.site.save_finance_profile
        def change_then_save(*args, **kwargs):
            with self.site._edit() as data:
                data["users"][self.users["alice"]["id"]]["account_security"]["version"] += 1
            return save(*args, **kwargs)
        with patch.object(self.site, "save_finance_profile", side_effect=change_then_save):
            self.assertEqual(self.clients["alice"].put("/api/auth/profile", json={"revision": 0, "bank_card_number": CARD, "verification_ticket": proof}).status_code, 401)
        self.assertFalse(self.site.finance_profile(self.users["alice"]["id"])["has_bank_card"])

    def test_security_audit_does_not_save_secrets_and_failure_stops_verification(self):
        client = self.clients["alice"]
        result = client.post("/api/auth/security/verify", json={"method": "password", "value": self.password("alice"), "purpose": "security.manage"})
        self.assertEqual(result.status_code, 200)
        with self.site._connect() as db:
            events = list(db.execute("SELECT * FROM account_security_audit"))
        self.assertGreaterEqual(len(events), 2)
        self.assertNotIn(self.password("alice"), str(events))
        with patch.object(self.site, "_connect", side_effect=sqlite3.OperationalError("read only")):
            response = client.post("/api/auth/security/verify", json={"method": "password", "value": self.password("alice"), "purpose": "security.manage"})
        self.assertEqual(response.status_code, 503)

    def test_registration_is_not_public_and_challenges_expire(self):
        client = self.clients["alice"]
        client.cookies.clear()
        self.assertEqual(client.post("/api/auth/passkey/options", json={"purpose": "register"}).status_code, 401)
        options = self.security.passkey_options(binding="browser")
        with patch("mailapi_shared.account_security.time.time", return_value=time.time() + 121):
            with self.assertRaisesRegex(SiteAccountError, "失效"):
                self.security.passkey_verify(None, options["challenge_id"], {}, binding="browser")

    def test_legacy_snapshot_without_security_columns_keeps_passwords_and_status(self):
        before = {u["id"]: (u["password_hash"], u["status"], u["password_version"]) for u in self.site._data["users"].values()}
        with self.site._connect() as db, db:
            db.execute("ALTER TABLE sessions DROP COLUMN security_json")
            db.execute("ALTER TABLE sessions DROP COLUMN finance_reauth_at")
            db.execute("ALTER TABLE sessions DROP COLUMN finance_password_version")
            old = read_site_snapshot(db, keyring=self.ring)
        recovered = self.root / 'historical-restored.sqlite3'
        write_site_database(recovered, old, keyring=self.ring)
        reopened = open_site_accounts(self.site.path.parent, backend='sqlite', keyring=self.ring)
        self.assertEqual(before, {u["id"]: (u["password_hash"], u["status"], u["password_version"]) for u in reopened._data["users"].values()})
        with reopened._connect() as db:
            self.assertIn('security_json', {row[1] for row in db.execute('PRAGMA table_info(sessions)')})

    def test_pending_login_can_restart_after_five_minutes_but_cannot_recover_with_stale_password(self):
        _, codes = self.install_totp('alice')
        self.clients['alice'].post('/api/auth/login', json={'username':'alice','password':self.password('alice')})
        with patch('mailapi_shared.account_security.time.time', return_value=time.time() + 301):
            self.assertEqual(self.clients['alice'].post('/api/auth/security/recover', json={'code':codes[0]}).status_code, 403)
        self.assertEqual(self.clients['alice'].get('/login').status_code, 200)
        retry = self.clients['alice'].post('/login', data={'username':'alice','password':self.password('alice')})
        self.assertEqual(retry.status_code, 303)
        self.assertEqual(retry.headers['location'], '/account#security')

    def test_malformed_requests_and_cross_origin_cannot_bind_factors(self):
        for body in ({'purpose':[]}, {'purpose':'login','name':None}, {'purpose':'login','target':{}}):
            self.assertEqual(self.clients['alice'].post('/api/auth/passkey/options', json=body).status_code, 400)
        response = self.clients['alice'].post('/api/auth/security/verify', json={'method':[], 'purpose':'security.manage'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.clients['alice'].post('/api/auth/passkey/options', json={}, headers={'Origin':'https://evil.example'}).status_code, 403)

    def test_admin_manual_recovery_preserves_password_and_cannot_reset_admin(self):
        admin_auth, _ = self.install_passkey('admin')
        self.install_passkey('bob')
        target = self.users['bob']['id']
        before = deepcopy(self.site._data['users'][target])
        opts = self.security.passkey_options(self.tokens['admin'], purpose='security.reset', target=target)
        ticket = self.security.passkey_verify(self.tokens['admin'], opts['challenge_id'], admin_auth.credential(opts))['verification_ticket']
        self.assertEqual(self.clients['admin'].post('/api/auth/security/reset-user', json={'verification_ticket':ticket,'target_id':target,'identity_checked':True}).status_code, 200)
        current = self.site._data['users'][target]
        for key in ('password_hash','password_version','must_change_password','role','status'):
            self.assertEqual(current[key], before[key])
        self.assertIsNone(self.site.session_user(self.tokens['bob']))
        self.assertEqual(self.site.login('bob', self.password('bob'))[1]['security_limited'], 'setup')
        opts = self.security.passkey_options(self.tokens['admin'], purpose='security.reset', target=self.users['admin']['id'])
        ticket = self.security.passkey_verify(self.tokens['admin'], opts['challenge_id'], admin_auth.credential(opts))['verification_ticket']
        with self.assertRaises(SiteAccountError):
            self.security.reset_other(self.tokens['admin'], ticket, self.users['admin']['id'])

    def test_offline_admin_recovery_retires_old_passkeys_and_recovery_codes(self):
        auth, _ = self.install_passkey('admin')
        self.site.provision_admin('admin', 'fixture-replacement-8931', pyotp.random_base32())
        self.assertIsNone(self.site.session_user(self.tokens['admin']))
        opts = self.security.passkey_options(binding='browser')
        with self.assertRaises(SiteAccountError):
            self.security.passkey_verify(None, opts['challenge_id'], auth.credential(opts), binding='browser')
        current = self.site._data['users'][self.users['admin']['id']]
        self.assertEqual(current['account_security']['recovery_codes'], [])

    def test_password_only_user_cannot_generate_recovery_codes_or_promote_a_weak_session(self):
        before = deepcopy(self.site._data['users'][self.users['alice']['id']])
        proof = self.ticket('alice')
        response = self.clients['alice'].post('/api/auth/security/manage', json={'verification_ticket':proof,'action':'recovery_codes'})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.site._data['users'][self.users['alice']['id']], before)
        self.assertFalse(self.security.required(before))

    def test_manager_cannot_reset_other_user_factors_even_with_a_valid_strong_proof(self):
        auth, _ = self.install_passkey('manager')
        target = self.users['alice']['id']
        options = self.security.passkey_options(self.tokens['manager'],purpose='security.reset',target=target)
        proof = self.security.passkey_verify(self.tokens['manager'],options['challenge_id'],auth.credential(options))['verification_ticket']
        response = self.clients['manager'].post('/api/auth/security/reset-user',json={'verification_ticket':proof,'target_id':target,'identity_checked':True})
        self.assertEqual(response.status_code,403)
        self.assertNotIn('account_security',self.site._data['users'][target])

    def test_ordinary_user_can_explicitly_disable_but_admin_cannot(self):
        for name in ('alice','manager'):
            auth, codes = self.install_passkey(name)
            old = self.tokens[name]
            proof = self.passkey_ticket(auth, name=name, purpose='security.manage')
            reply = self.clients[name].post('/api/auth/security/manage',json={'verification_ticket':proof,'action':'disable'})
            if name == 'manager':
                self.assertEqual(reply.status_code,403)
                self.assertTrue(self.security.required(self.site._data['users'][self.users[name]['id']]))
            else:
                self.assertEqual(reply.status_code,200,reply.text)
                self.assertIsNone(self.site.session_user(old))
                user = self.site._data['users'][self.users[name]['id']]
                self.assertEqual(user['account_security']['recovery_codes'],[])
                self.assertFalse(self.security.required(user))
                self.assertFalse(self.site.login('alice',self.password('alice'))[1]['security_limited'])

    def test_second_factor_failure_audit_identifies_the_password_verified_account(self):
        self.install_totp('manager')
        self.clients['manager'].post('/api/auth/login',json={'username':'manager','password':self.password('manager')})
        response=self.clients['manager'].post('/api/auth/security/complete',json={'code':'invalid'})
        self.assertEqual(response.status_code,403)
        request_id=response.headers['x-login-request-id']
        events=[json.loads(line) for line in (Path(self.module.DATA_DIR) / 'logs/login.jsonl').read_text().splitlines()]
        event=next(event for event in events if event['request_id']==request_id)
        self.assertEqual(event['username'],'manager')
        self.assertEqual(event['user_id'],self.users['manager']['id'])
        self.assertEqual(event['outcome'],'failure')

    def test_ip_url_is_rejected_before_enrollment_proof_or_challenge_is_consumed(self):
        from fastapi.testclient import TestClient
        proof=self.ticket('alice')
        pending=len(self.security.pending)
        client=TestClient(self.module.app,base_url='http://127.0.0.1:8001',cookies={SESSION_COOKIE:self.tokens['alice']})
        self.addCleanup(client.close)
        status=client.get('/api/auth/security')
        self.assertFalse(status.json()['origin_matches'])
        reply=client.post('/api/auth/passkey/options',json={'purpose':'register','verification_ticket':proof})
        self.assertEqual(reply.status_code,409)
        self.assertEqual(reply.json()['code'],'passkey_origin_mismatch')
        self.assertIn('http://localhost:8001',reply.json()['detail'])
        self.assertEqual(len(self.security.pending),pending)
        options=self.clients['alice'].post('/api/auth/passkey/options',json={'purpose':'register','verification_ticket':proof})
        self.assertEqual(options.status_code,200,options.text)
        self.assertEqual(options.json()['publicKey']['rp']['id'],'localhost')

    def test_ip_literal_is_never_used_as_a_relying_party_domain(self):
        for origin in ('https://127.0.0.1','https://[::1]'):
            with self.assertRaises(ValueError):
                AccountSecurity(self.site,origin)
