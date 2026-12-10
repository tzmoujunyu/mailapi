"""Financial personal data is encrypted, explicitly revealed, and permission scoped."""
from base64 import b64encode
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

from mailapi_shared.accounts import SESSION_COOKIE
from mailapi_shared.credential_crypto import CredentialCryptoError, CredentialKeyring
from mailapi_shared.finance_audit import FinanceAudit
from mailapi_shared.site_accounts import SiteAccountError, SiteAccountStore
from mailapi_shared.site_database import open_site_accounts, write_site_database


ROOT = Path(__file__).resolve().parents[1]
CARD = "6222021234567890123"


class AccountProfileFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = tempfile.TemporaryDirectory()
        cls.enterClassContext(patch.dict(os.environ, {
            "MAILAPI_MODE": "production", "MAILAPI_WORKSPACE_ENABLED": "1",
            "MAILAPI_DATA_DIR": cls.runtime.name, "MAILAPI_EXTERNAL_WATCHERS": "0",
            "MAILAPI_SITE_ACCOUNTS_BACKEND": "json",
        }))
        name = "mailapi_shared._account_profile_test_application"
        spec = importlib.util.spec_from_file_location(name, ROOT / "mailapi_shared/application.py")
        cls.module = importlib.util.module_from_spec(spec)
        sys.modules[name] = cls.module
        spec.loader.exec_module(cls.module)

    @classmethod
    def tearDownClass(cls):
        sys.modules.pop(cls.module.__name__, None)
        for handler in list(cls.module.ERROR_LOGGER.handlers):
            handler.close()
            cls.module.ERROR_LOGGER.removeHandler(handler)
        cls.runtime.cleanup()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        data = self.root / "data"
        data.mkdir()
        self.enterContext(patch("mailapi_shared.site_accounts.password_is_pwned", return_value=False))
        seed = SiteAccountStore(self.root / "seed.json")
        seed.ensure_admin("fixture-entry-8642")
        self.tokens = {"admin": seed.login("admin", "fixture-entry-8642")[0]}
        self.users = {"admin": next(iter(seed._data["users"].values()))}
        for name, role in [("alice", "user"), ("bob", "user"), ("manager", "manager"), ("finance", "finance_manager")]:
            self.users[name] = seed.create_user(self.users["admin"]["id"], name, "fixture-entry-1673", role)
            with seed._edit() as snapshot:
                snapshot["users"][self.users[name]["id"]]["must_change_password"] = False
            self.tokens[name] = seed.login(name, "fixture-entry-1673")[0]
        seed.save_group(self.users["admin"]["id"], None, {"name": "A组", "member_ids": [self.users["alice"]["id"]]}, set())
        key = self.root / "key.json"
        key.touch(mode=0o600)
        key.write_text(json.dumps({"namespace": "profile-fixture", "environment": "test", "active": "v1",
                                  "keys": {"v1": b64encode(AESGCM.generate_key(bit_length=256)).decode()}}))
        self.ring = CredentialKeyring(key, data_dirs=(data,))
        write_site_database(data / "site_accounts.sqlite3", seed._data, keyring=self.ring)
        self.site = open_site_accounts(data, backend="sqlite", keyring=self.ring)
        self.enterContext(patch.object(self.module.app.state, "site_accounts", self.site))
        self.audit = FinanceAudit(data)
        self.enterContext(patch.object(self.module.app.state, "finance_audit", self.audit))
        self.clients = {}
        for name, token in self.tokens.items():
            self.clients[name] = TestClient(self.module.app, cookies={SESSION_COOKIE: token}, follow_redirects=False)
            self.addCleanup(self.clients[name].close)

    def save(self, name="alice", **fields):
        return self.clients[name].put("/api/auth/profile", json={"revision": 0, "student_number": "0012345",
            "bank_card_number": CARD, "bank_name": "中国工商银行杭州测试支行",
            "current_password": "fixture-entry-8642" if name == "admin" else "fixture-entry-1673", **fields})


class AccountProfileTests(AccountProfileFixture):

    def test_page_and_masked_profile_are_owned_by_the_logged_in_user(self):
        self.assertEqual(self.save().status_code, 200)
        response = self.clients["alice"].get("/account")
        self.assertEqual(response.status_code, 200)
        self.assertIn('data-test-view="profile"', response.text)
        self.assertNotIn(CARD, response.text)
        result = self.clients["alice"].get("/api/auth/profile").json()
        self.assertEqual(result["finance"]["student_number"], "0012345")
        self.assertEqual(result["finance"]["bank_card_masked"], "•••• 0123")
        self.assertNotIn("bank_card_number", result["finance"])
        self.assertEqual([group["name"] for group in result["groups"]], ["A组"])
        other = self.clients["bob"].get("/api/auth/profile", params={"user_id": self.users["alice"]["id"]}).json()
        self.assertEqual(other["user"]["username"], "bob")
        self.assertFalse(other["finance"]["has_bank_card"])

    def test_only_owner_and_finance_review_roles_can_explicitly_read_the_full_card(self):
        self.save()
        self.assertEqual(self.clients["alice"].post("/api/auth/profile/bank-card", json={"current_password":"fixture-entry-1673"}).json()["bank_card_number"], CARD)
        target = self.users["alice"]["id"]
        url = f"/api/admin/finance/users/{target}/profile"
        for role in ("admin", "manager", "finance"):
            self.assertNotIn("bank_card_number", self.clients[role].get(url).json()["finance"])
            response = self.clients[role].post(url, json={"current_password":"fixture-entry-8642" if role == "admin" else "fixture-entry-1673"})
            self.assertEqual(response.status_code, 200, role)
            self.assertEqual(response.json()["finance"]["bank_card_number"], CARD)
            self.assertFalse(response.json()["finance"]["editable"])
            self.assertEqual(response.headers["cache-control"], "no-store, private")
        for role in ("alice", "bob"):
            self.assertEqual(self.clients[role].get(url).status_code, 403)
        for url in ("/api/auth/me", "/api/admin/users"):
            response = self.clients["admin"].get(url)
            self.assertNotIn(CARD, response.text)
            self.assertNotIn("finance_profile", response.text)
        self.assertEqual(self.clients["finance"].get("/api/admin/users").status_code, 403)

    def test_reviewer_detail_links_to_actual_payer_instead_of_the_delegating_administrator(self):
        self.save()
        alice = self.users["alice"]
        item = self.module.TEST_FEATURE_STORE.create_finance_application(user_id=alice["id"], username=alice["username"],
            user_note="", groups=[], project="代提交检查", amount_cents=100, files=[], submitted_by=self.users["admin"])
        url = f"/api/finance/applications/{item['id']}/history"
        for name in ("admin", "manager", "finance"):
            current = self.clients[name].get(url).json()["item"]
            self.assertEqual(current["payer_user_id"], alice["id"])
            self.assertNotIn("bank_card_number", current)
            response = self.clients[name].post(f"/api/admin/finance/users/{current['payer_user_id']}/profile",
                                             json={"current_password":"fixture-entry-8642" if name == "admin" else "fixture-entry-1673"})
            self.assertEqual(response.json()["finance"]["bank_card_number"], CARD)
        own = self.clients["alice"].get(url).json()["item"]
        self.assertNotIn("payer_user_id", own)
        self.assertNotIn("user_id", own)

    def test_card_omission_keeps_it_and_explicit_clear_removes_it(self):
        self.save()
        response = self.clients["alice"].put("/api/auth/profile", json={"revision": 1, "bank_name": "新开户行", "current_password":"fixture-entry-1673"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.site.finance_profile(self.users["alice"]["id"], full=True)["bank_card_number"], CARD)
        response = self.clients["alice"].put("/api/auth/profile", json={"revision": 2, "bank_card_number": "", "current_password":"fixture-entry-1673"})
        self.assertFalse(response.json()["finance"]["has_bank_card"])

    def test_login_like_autofill_cannot_partially_overwrite_the_saved_profile(self):
        self.save()
        user_id = self.users['alice']['id']
        before = self.site.finance_profile(user_id, full=True)
        password_hash = self.site._data['users'][user_id]['password_hash']
        response = self.save(revision=1, student_number='alice', bank_card_number='fixture-website-password')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.site.finance_profile(user_id, full=True), before)
        self.assertEqual(self.site._data['users'][user_id]['password_hash'], password_hash)

    def test_admin_account_directory_has_only_masked_financial_and_security_summaries(self):
        self.save()
        response = self.clients['admin'].get('/api/admin/users')
        self.assertEqual(response.status_code, 200)
        item = next(item for item in response.json()['items'] if item['username'] == 'alice')
        profile = item['profile_summary']
        self.assertTrue(all(profile[key] for key in ('has_student_number','has_bank_card','has_bank_name')))
        self.assertEqual(profile['bank_card_masked'], '•••• 0123')
        self.assertEqual(profile['student_number_masked'], '00***45')
        self.assertEqual(profile['bank_name_masked'], '中国工商…')
        encoded = json.dumps(item, ensure_ascii=False)
        for secret in (CARD, '0012345', '中国工商银行杭州测试支行', 'password_hash', 'totp_secret', 'bank_card_number'):
            self.assertNotIn(secret, encoded)
        self.assertEqual(set(item['security_summary']), {'totp_enabled','passkey_count','recovery_configured'})
        self.assertFalse(item['security_summary']['totp_enabled'])
        ordinary = self.clients['manager'].get('/api/admin/users')
        self.assertEqual(ordinary.status_code, 200)
        for user in ordinary.json()['items']:
            self.assertNotIn('profile_summary', user)
            self.assertNotIn('security_summary', user)
        for role in ('alice','bob','finance'):
            self.assertEqual(self.clients[role].get('/api/admin/users').status_code, 403)

    def test_invalid_or_stale_updates_never_overwrite_existing_information(self):
        self.save()
        for fields in ({"revision": True}, {"bank_card_number": "not-a-card"}, {"bank_name": "branch\nsecond"},
                       {"student_number": 12345}, {"user_id": self.users["bob"]["id"]}):
            with self.subTest(fields=list(fields)):
                response = self.save(**fields)
                self.assertIn(response.status_code, (400, 409))
        stale = self.save(bank_name="stale branch")
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(self.site.finance_profile(self.users["alice"]["id"])["bank_name"], "中国工商银行杭州测试支行")
        cross_site = self.clients["alice"].put("/api/auth/profile", headers={"Origin": "https://foreign.example"},
                                            json={"revision": 1, "bank_card_number": ""})
        self.assertEqual(cross_site.status_code, 403)

    def test_bank_details_are_encrypted_at_rest_and_preserved_on_restart(self):
        before = {uid: user["password_hash"] for uid, user in self.site._data["users"].items()}
        self.save()
        with closing(sqlite3.connect(self.site.path)) as db:
            raw, = db.execute("SELECT details FROM users WHERE id=?", (self.users["alice"]["id"],)).fetchone()
            self.assertIsInstance(json.loads(raw)["finance_profile"], list)
            for value in (CARD, "0012345", "中国工商银行杭州测试支行"):
                self.assertNotIn(value, raw)
        reopened = open_site_accounts(self.site.path.parent, backend="sqlite", keyring=self.ring)
        self.assertEqual(reopened.finance_profile(self.users["alice"]["id"], full=True)["bank_card_number"], CARD)
        self.assertEqual(before, {uid: user["password_hash"] for uid, user in reopened._data["users"].items()})
        self.assertEqual(reopened.session_user(self.tokens["alice"])["username"], "alice")

    def test_encrypted_profile_cannot_be_transplanted_to_another_account(self):
        self.save()
        with closing(sqlite3.connect(self.site.path)) as db, db:
            first, = db.execute("SELECT details FROM users WHERE id=?", (self.users["alice"]["id"],)).fetchone()
            second, = db.execute("SELECT details FROM users WHERE id=?", (self.users["bob"]["id"],)).fetchone()
            second = json.loads(second)
            second["finance_profile"] = json.loads(first)["finance_profile"]
            db.execute("UPDATE users SET details=? WHERE id=?", (json.dumps(second), self.users["bob"]["id"]))
        with self.assertRaises(CredentialCryptoError):
            open_site_accounts(self.site.path.parent, backend="sqlite", keyring=self.ring)

    def test_user_preview_hides_all_financial_data_and_denies_reveals_and_updates(self):
        self.save()
        scope = {"preview": "1", "user_id": self.users["alice"]["id"]}
        admin = self.clients["admin"]
        response = admin.get("/api/auth/profile", params=scope)
        self.assertEqual(response.json()["user"]["username"], "alice")
        self.assertEqual(response.json()["finance"], {"hidden": True, "editable": False})
        for value in (CARD, "0012345", "中国工商银行杭州测试支行"):
            self.assertNotIn(value, response.text)
        self.assertEqual(admin.get("/api/auth/profile/bank-card", params=scope).status_code, 403)
        self.assertEqual(admin.put("/api/auth/profile", params=scope, json={"revision": 1, "bank_name": "not allowed"}).status_code, 403)
        target = self.users["alice"]["id"]
        self.assertEqual(admin.get(f"/api/admin/finance/users/{target}/profile", params=scope).status_code, 403)
        self.assertIn('data-user-preview-id="' + target + '"', admin.get("/account", params=scope).text)

    def test_unencrypted_storage_cannot_accept_bank_details_and_anonymous_access_is_denied(self):
        plain = SiteAccountStore(self.root / "plain.json")
        with self.assertRaises(SiteAccountError) as error:
            plain.save_finance_profile("missing", {"revision": 0, "bank_card_number": CARD})
        self.assertEqual(error.exception.status_code, 503)
        client = TestClient(self.module.app, follow_redirects=False)
        self.addCleanup(client.close)
        self.assertEqual(client.get("/account").status_code, 303)
        self.assertEqual(client.get("/api/auth/profile").status_code, 401)


if __name__ == "__main__":
    unittest.main()
