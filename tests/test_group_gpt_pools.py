import base64
from contextlib import ExitStack
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from concurrent.futures import ThreadPoolExecutor

from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
import pyotp
from fastapi.testclient import TestClient

from mailapi_shared.account_credentials import AccountCredentialStore
from mailapi_shared.accounts import SESSION_COOKIE
from mailapi_shared.credential_crypto import CredentialKeyring
from mailapi_shared.group_gpt_pools import GroupGPTPools
from mailapi_shared.site_accounts import SiteAccountStore


ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "fixture-password-8642"
TOTP = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"


class GroupGPTPoolsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = tempfile.TemporaryDirectory()
        name = "mailapi_shared._group_pools_test_application"
        with patch.dict(os.environ, {"MAILAPI_MODE": "production", "MAILAPI_DATA_DIR": cls.runtime.name,
                                    "MAILAPI_EXTERNAL_WATCHERS": "0", "MAILAPI_SITE_ACCOUNTS_BACKEND": "json"}):
            spec = importlib.util.spec_from_file_location(name, ROOT / "mailapi_shared/application.py")
            cls.module = importlib.util.module_from_spec(spec)
            sys.modules[name] = cls.module
            spec.loader.exec_module(cls.module)
        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    @classmethod
    def tearDownClass(cls):
        sys.modules.pop(cls.module.__name__, None)
        for handler in list(cls.module.ERROR_LOGGER.handlers):
            handler.close()
            cls.module.ERROR_LOGGER.removeHandler(handler)
        cls.runtime.cleanup()

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.directory = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch("mailapi_shared.site_accounts.password_is_pwned", return_value=False))
        site = self.site = SiteAccountStore(self.directory / "site.json", require_admin_mfa=True)
        site.provision_admin("admin", PASSWORD, TOTP)
        self.admin_token, self.admin = site.login("admin", PASSWORD, pyotp.TOTP(TOTP).now())
        self.reader = site.create_user(self.admin["id"], "reader", PASSWORD)
        self.other = site.create_user(self.admin["id"], "other", PASSWORD)
        self.manager = site.create_user(self.admin["id"], "manager", PASSWORD, "manager")
        with site._edit() as data:
            for user in (self.reader, self.other, self.manager):
                data["users"][user["id"]]["must_change_password"] = False
        self.reader_token, _ = site.login("reader", PASSWORD)
        self.other_token, _ = site.login("other", PASSWORD)
        self.manager_token, _ = site.login("manager", PASSWORD)
        self.a = site.save_group(self.admin["id"], None, {"name": "A组", "member_ids": [self.reader["id"]]}, set())
        self.b = site.save_group(self.admin["id"], None, {"name": "B组", "member_ids": [self.other["id"]]}, set())
        module = self.module
        self.pools = GroupGPTPools(self.directory)
        self.stack.enter_context(patch.object(module.app.state, "site_accounts", site))
        self.stack.enter_context(patch.object(module.app.state, "group_gpt_pools", self.pools))
        self.stack.enter_context(patch.object(module, "CREDENTIAL_STORE", AccountCredentialStore(self.directory / "global.json")))
        self.stack.enter_context(patch.object(module, "ACCOUNTS", []))
        self.stack.enter_context(patch.object(module, "CODEX_ACCOUNTS", {}))
        self.stack.enter_context(patch.object(module.ACCOUNT_CODEX_OAUTH, "sessions", {}))
        self.stack.enter_context(patch.object(module, "STATE", {}))
        self.stack.enter_context(patch.object(module, "CODE_HISTORY", {}))
        for name in ["save_mail_accounts", "start_mail_watcher", "stop_mail_watcher", "save_codex_accounts"]:
            self.stack.enter_context(patch.object(module, name))
        self.stack.enter_context(patch.object(module.AUTH_ARTIFACT_VERSIONS, "write_json"))
        self.client = TestClient(module.app)
        self.addCleanup(self.client.close)
        self.login(self.reader_token)

    def login(self, token):
        self.client.cookies.clear()
        self.client.cookies.set(SESSION_COOKIE, token)

    def url(self, group=None, tail="/accounts"):
        return f"/api/group-gpt/{(group or self.a)['id']}{tail}"

    def create(self, group=None, **payload):
        response = self.client.post(self.url(group), json={"login": "shared@example.com", **payload})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["item"]

    def test_shared_console_limits_scope_options_and_keeps_private_data(self):
        item = self.create(password="fixture-private-password")
        before = self.pools.get(self.a["id"]).require_account(item["key"])
        response = self.client.get('/admin')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn('<h1>控制台</h1>', response.text)
        self.assertIn('data-mode="private"', response.text)
        self.assertIn('data-group-id="' + self.a['id'] + '"', response.text)
        self.assertNotIn('<option value="">全站公共资源</option>', response.text)
        self.assertNotIn('>' + self.b['name'] + '</option>', response.text)
        self.assertNotIn('href="/group-console"', response.text)
        self.assertNotIn('fixture-private-password', response.text)
        self.assertEqual(self.client.get('/admin?group_id=' + self.b['id']).status_code, 404)
        old = self.client.get('/group-console', follow_redirects=False)
        self.assertEqual((old.status_code, old.headers['location']), (303, '/admin'))
        self.assertEqual(self.pools.get(self.a['id']).require_account(item['key']), before)
        self.login(self.manager_token)
        empty = self.client.get('/admin')
        self.assertEqual(empty.status_code, 200)
        self.assertIn('暂未加入小组', empty.text)
        self.assertNotIn('<option value="">全站公共资源</option>', empty.text)
        self.login(self.admin_token)
        public = self.client.get('/admin')
        self.assertIn('data-mode="public"', public.text)
        self.assertIn('>' + self.a['name'] + '</option>', public.text)
        self.assertIn('>' + self.b['name'] + '</option>', public.text)
        self.assertEqual(self.client.get('/admin?group_id=' + self.b['id']).status_code, 200)

    def test_resource_view_combines_only_permitted_pools_without_secret_values(self):
        first = self.create(password="fixture-group-password", secret=TOTP)
        self.login(self.other_token)
        second = self.create(self.b, login="other-private@example.com", password="fixture-other-password")
        self.login(self.reader_token)
        self.assertEqual(self.client.get('/api/accounts').json()['items'], [])
        response = self.client.get('/api/accounts?include_groups=1')
        items = response.json()['items']
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['private_group_id'], self.a['id'])
        self.assertEqual(items[0]['private_account_key'], first['key'])
        self.assertNotIn('fixture-group-password', response.text)
        self.assertNotIn(TOTP, response.text)
        self.assertNotIn(second['key'], response.text)
        self.login(self.admin_token)
        self.assertEqual(len(self.client.get('/api/accounts?include_groups=1').json()['items']), 2)
        preview = self.client.get('/api/accounts?include_groups=1&preview=1&user_id=' + self.other['id']).json()['items']
        self.assertEqual([item['private_group_id'] for item in preview], [self.b['id']])
        self.site.save_group(self.admin['id'], self.a['id'], {'name':self.a['name'], 'member_ids':[]}, set())
        self.login(self.reader_token)
        self.assertEqual(self.client.get('/api/accounts?include_groups=1').json()['items'], [])

    def auth(self, *, workspace="workspace-a", access_workspace=None, expired=False):
        module = self.module
        base = {"sub": "fixture-subject", "iss": module.CODEX_ISSUER,
                "exp": int(time.time()) + (-60 if expired else 3600)}
        access = {**base, "aud": "https://api.openai.com/v1",
                  "https://api.openai.com/auth": {"chatgpt_account_id": "account-a"}}
        if access_workspace:
            access["workspace_id"] = access_workspace
        identity = {**base, "aud": module.CODEX_CLIENT_ID, "email": "shared@example.com",
                    "workspace_id": workspace, "https://api.openai.com/auth": {"chatgpt_account_id": "account-a"}}
        return {"tokens": {"access_token": jwt.encode(access, self.private_key, algorithm="RS256"),
                           "id_token": jwt.encode(identity, self.private_key, algorithm="RS256"),
                           "refresh_token": "fixture-private-refresh"}}

    def upload(self, account, **kwargs):
        with patch.object(self.module.CODEX_SIGNING_KEYS, "get_signing_key_from_jwt",
                          return_value=SimpleNamespace(key=self.private_key.public_key())):
            return self.client.put(self.url(tail=f"/accounts/{account['key']}/codex-auth"),
                                   json={"revision": account["revision"], "auth_json": json.dumps(self.auth(**kwargs))})

    def mailbox(self, group, name, email="same@example.com", provider="gmail"):
        cfg = {"name": name, "email": email, "provider": provider, "enabled": True, "listed": True,
               "owner_group_id": group["id"], "token_file": str(self.directory / (name + ".json")),
               "resource_id": name.encode().hex().ljust(32, '0')[:32], "credential_file": str(self.directory / "google.json")}
        self.module.ACCOUNTS.append(cfg)
        self.module.CODE_HISTORY[name] = [{"email": email, "code": "123456", "created_at": self.module.now_iso(),
                                           "rule_id": "openai", "rule_name": "OpenAI 验证码"}]
        return cfg

    def test_private_crud_same_login_in_other_group_and_global_pool_isolation(self):
        account = self.create(password="private-password", secret=TOTP)
        self.assertNotIn("private-password", json.dumps(account))
        self.assertNotIn(TOTP, json.dumps(account))
        endpoint = self.url(tail=f"/accounts/{account['key']}")
        password = self.client.get(endpoint + "/credentials/password")
        self.assertEqual(password.json()["value"], "private-password")
        self.assertIn("no-store", password.headers["cache-control"])
        self.assertEqual(len(self.client.get(endpoint + "/credentials/totp-code").json()["value"]), 6)
        self.assertEqual(self.module.CREDENTIAL_STORE.list_accounts(), [])
        self.assertEqual(self.client.post(self.url(self.b), json={"login": "blocked"}).status_code, 404)
        self.login(self.admin_token)
        other = self.create(self.b, password="other-password")
        self.assertNotEqual(account["key"], other["key"])
        self.login(self.other_token)
        self.assertEqual(self.client.get(self.url()).status_code, 404)
        previewed = self.client.get('/api/group-gpt/groups?preview=1&user_id=' + self.reader['id'])
        self.assertEqual(previewed.status_code, 403)
        self.assertEqual(self.client.get(self.url(self.b)).json()["items"][0]["key"], other["key"])
        guessed = self.url(self.b, f"/accounts/{account['key']}")
        for suffix in ["/credentials/password", "/history", "/codex/workspace/auth"]:
            self.assertEqual(self.client.get(guessed + suffix).status_code, 404)
        self.assertEqual(self.client.put(guessed, json={"revision": account["revision"], "login": "stolen"}).status_code, 404)
        self.assertEqual(self.client.request('DELETE', guessed, json={"revision": account["revision"]}).status_code, 404)

    def test_revision_check_clear_credentials_and_restart(self):
        account = self.create(password="first-password")
        endpoint = self.url(tail=f"/accounts/{account['key']}")
        edited = self.client.put(endpoint, json={"revision": account["revision"], "login": "renamed"}).json()["item"]
        self.assertEqual(self.client.put(endpoint, json={"revision": account["revision"], "password": "stale"}).status_code, 409)
        self.assertEqual(self.client.request('DELETE', endpoint, json={"revision": account["revision"]}).status_code, 409)
        self.assertEqual(self.client.request('DELETE', endpoint + "/credentials/password", json={"revision": edited["revision"]}).status_code, 200)
        current = self.client.get(self.url()).json()["items"][0]
        self.assertFalse(current["has_gpt_password"])
        reopened = GroupGPTPools(self.directory).get(self.a["id"])
        self.assertEqual(reopened.account_by_key(account["key"])["login"], "renamed")
        raw = (self.pools.directory / self.a["id"] / "accounts.encrypted.json").read_text()
        self.assertNotIn("first-password", raw)
        self.assertNotIn("shared@example.com", raw)
        self.assertEqual(self.client.request('DELETE', endpoint, json={"revision": current["revision"]}).status_code, 200)

    def test_admin_has_all_groups_manager_only_membership_and_preview_is_read_only(self):
        self.assertEqual([item["id"] for item in self.client.get('/api/group-gpt/groups').json()["items"]], [self.a["id"]])
        self.login(self.manager_token)
        self.assertEqual(self.client.get('/api/group-gpt/groups').json()["items"], [])
        self.assertEqual(self.client.get(self.url()).status_code, 404)
        self.assertEqual(self.client.get('/api/group-gpt/groups?preview=1&user_id=' + self.other['id']).status_code, 403)
        self.login(self.admin_token)
        data = self.client.get('/api/group-gpt/groups').json()
        self.assertTrue(data["can_manage_all"])
        self.assertEqual({item["id"] for item in data["items"]}, {self.a["id"], self.b["id"]})
        self.create()
        preview = f"?preview=1&user_id={self.reader['id']}"
        data = self.client.get('/api/group-gpt/groups' + preview).json()
        self.assertTrue(data["read_only"])
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(self.client.post(self.url() + preview, json={"login": "blocked"}).status_code, 403)
        self.assertEqual(self.client.get(self.url(self.b) + preview).status_code, 404)

    def test_removal_from_group_revokes_all_access_and_forged_scope_is_rejected(self):
        account = self.create()
        self.assertEqual(self.client.post(self.url(), json={"login": "x", "owner_group_id": self.b["id"]}).status_code, 400)
        self.site.save_group(self.admin["id"], self.a["id"], {"member_ids": []}, set())
        self.assertEqual(self.client.get(self.url()).status_code, 404)
        self.assertEqual(self.client.get(self.url(tail=f"/accounts/{account['key']}/credentials/password")).status_code, 404)
        self.assertEqual(self.client.get(self.url(tail="/mailboxes")).status_code, 404)

    def test_auth_workspaces_export_and_no_partial_update_on_storage_failure(self):
        account = self.create()
        response = self.upload(account)
        self.assertEqual(response.status_code, 200, response.text)
        account = response.json()["item"]
        self.assertEqual(len(account["codex"]), 1)
        self.assertNotIn("gpt_password_account", account["codex"][0])
        self.assertNotIn("fixture-private-refresh", json.dumps(account))
        codex_id = account["codex"][0]["id"]
        url = self.url(tail=f"/accounts/{account['key']}/codex/{codex_id}/auth")
        self.assertEqual(self.client.get(url).json()["tokens"]["refresh_token"], "fixture-private-refresh")
        self.assertEqual(self.module.CODEX_ACCOUNTS, {})
        self.assertEqual(self.upload(account, access_workspace="wrong-workspace").status_code, 400)
        self.assertIn("过期", self.upload(account, expired=True).json()["detail"])
        store = self.pools.get(self.a["id"])
        before = store.codex_records(account["key"])
        self.assertTrue(next(iter(before.values()))['validate_token_identity'])
        with patch.object(store._database, "save", side_effect=OSError("synthetic storage failure")):
            with self.assertRaises(OSError):
                self.upload(account, workspace="workspace-b")
        self.assertEqual(store.codex_records(account["key"]), before)
        response = self.upload(account, workspace="workspace-b")
        self.assertEqual(len(response.json()["item"]["codex"]), 2)
        account = response.json()['item']
        account = self.client.put(self.url(tail=f"/accounts/{account['key']}"),
                                  json={'revision': account['revision'], 'login': 'renamed@example.com'}).json()['item']
        self.assertEqual(self.upload(account).status_code, 200)
        self.login(self.other_token)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_private_mail_read_bind_manage_and_legacy_routes_do_not_bypass_group(self):
        mail_a = self.mailbox(self.a, "private-a")
        mail_b = self.mailbox(self.b, "private-b")
        listing = self.client.get(self.url(tail="/mailboxes")).json()["items"]
        self.assertEqual([item["name"] for item in listing], [mail_a["name"]])
        self.assertNotIn("token_file", json.dumps(listing))
        account = self.create(mailbox_ids=[mail_a["name"]])
        response = self.client.put(self.url(tail=f"/accounts/{account['key']}"),
                                   json={"revision": account["revision"], "mailbox_ids": [mail_b["name"]]})
        self.assertEqual(response.status_code, 400)
        for suffix in ["/history", ""]:
            if suffix:
                self.assertEqual(self.client.get(self.url(tail=f"/mailboxes/{mail_b['name']}{suffix}")).status_code, 404)
        self.assertEqual(self.client.get(f"/api/history/{mail_a['name']}?scope=mailbox").status_code, 200)
        self.assertEqual(self.client.get(f"/api/history/{mail_b['name']}?scope=mailbox").status_code, 404)
        changed = self.client.put(self.url(tail=f"/mailboxes/{mail_a['name']}"), json={"note": "仅A组", "enabled": False})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(changed.json()["item"]["note"], "仅A组")
        self.assertTrue(mail_b["enabled"])
        self.login(self.admin_token)
        self.assertNotIn(mail_a["name"], self.client.get('/api/admin/mail/accounts').text)
        self.assertNotIn(mail_a["resource_id"], self.client.get('/api/admin/resources').text)
        self.assertEqual(self.client.post(f"/api/admin/mail/accounts/{mail_a['name']}/enable").status_code, 403)
        self.assertEqual(self.client.delete(f"/api/history/{mail_a['name']}").status_code, 403)
        self.assertEqual(self.client.delete(self.url(tail=f"/mailboxes/{mail_a['name']}")).status_code, 200)
        self.assertEqual(self.pools.get(self.a["id"]).account_by_key(account["key"])["mailbox_ids"], [])

    def test_oauth_same_email_in_two_groups_does_not_overwrite_other_tokens(self):
        module = self.module
        original = {"name": "public", "email": "same@example.com", "provider": "gmail", "enabled": True,
                    "token_file": str(self.directory / "public.json")}
        module.ACCOUNTS.append(original)
        service = Mock()
        service.users.return_value.getProfile.return_value.execute.return_value = {"emailAddress": "same@example.com"}
        credentials = Mock()
        credentials.to_json.return_value = json.dumps({"refresh_token": "fake-mail-refresh"})
        with patch.object(module, "build", return_value=service), patch.object(module, "AuthorizedHttp"):
            for group, actor_id, name in [(self.a, self.reader["id"], "private-a"), (self.b, self.other["id"], "private-b")]:
                cfg = {"name": name, "email": "等待授权", "provider": "gmail", "owner_group_id": group["id"],
                       "token_file": str(self.directory / (name + ".json")), "listed": True}
                session = {"cfg": cfg, "managed_action": "add", "group_actor_id": actor_id, "group_started_at": time.monotonic()}
                result = module.complete_managed_gmail_auth(session, credentials)
                self.assertEqual(result["owner_group_id"], group["id"])
                self.assertEqual(result["name"], name)
        self.assertEqual(len(module.ACCOUNTS), 3)
        self.assertIs(module.ACCOUNTS[0], original)
        self.site.save_group(self.admin["id"], self.a["id"], {"member_ids": []}, set())
        with self.assertRaisesRegex(RuntimeError, "权限已撤销"):
            module.validate_group_mail_session({"cfg": {"owner_group_id": self.a["id"]}, "group_actor_id": self.reader["id"],
                                                "group_started_at": time.monotonic()})

    def test_membership_is_rechecked_after_auth_verification_and_group_delete_stops_mail(self):
        account = self.create()
        def revoke(_):
            self.site.save_group(self.admin["id"], self.a["id"], {"member_ids": []}, set())
            return SimpleNamespace(key=self.private_key.public_key())
        with patch.object(self.module.CODEX_SIGNING_KEYS, "get_signing_key_from_jwt", side_effect=revoke):
            response = self.client.put(self.url(tail=f"/accounts/{account['key']}/codex-auth"),
                                       json={"revision": account["revision"], "auth_json": json.dumps(self.auth())})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.pools.get(self.a["id"]).codex_records(account["key"]), {})
        mail = self.mailbox(self.a, "private-a")
        self.login(self.admin_token)
        self.assertEqual(self.client.delete('/api/admin/groups/' + self.a["id"]).status_code, 200)
        self.module.stop_mail_watcher.assert_called_with(mail["name"])
        self.assertEqual(self.client.get(self.url()).status_code, 404)

    def test_keyring_encryption_is_bound_to_group_and_can_be_reopened(self):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        key_path = self.directory / "key.json"
        key_path.write_text(json.dumps({"namespace": "group-pool-test", "active": "v1",
                                       "keys": {"v1": base64.b64encode(AESGCM.generate_key(bit_length=256)).decode()}}))
        key_path.chmod(0o600)
        ring = CredentialKeyring(key_path, data_dirs=(self.directory / "encrypted",))
        registry = GroupGPTPools(self.directory / "encrypted", ring)
        store = registry.get(self.a["id"])
        account = store.save_account(None, {"login": "encrypted-user", "password": "encrypted-secret"}, {},
                                     actor={"source": "user", "id": "test", "name": "test"})
        loaded = GroupGPTPools(self.directory / "encrypted", ring).get(self.a["id"])
        self.assertEqual(loaded.get("encrypted-user", "password"), "encrypted-secret")
        self.assertEqual(loaded.account_by_key(account["key"])["login"], "encrypted-user")
        original = registry.directory / self.a["id"] / "accounts.encrypted.json"
        target = registry.directory / self.b["id"] / "accounts.encrypted.json"
        target.parent.mkdir()
        target.write_bytes(original.read_bytes())
        with self.assertRaises(ValueError):
            GroupGPTPools(self.directory / "encrypted", ring).get(self.b["id"])

    def test_snapshot_uses_an_independent_encryption_key(self):
        from mailapi_shared.group_gpt_pools import copy_group_pools
        self.create(password="snapshot-password")
        destination = self.directory / "snapshot"
        copy_group_pools(self.directory, destination)
        target = GroupGPTPools(destination).get(self.a["id"])
        self.assertEqual(target.get("shared@example.com", "password"), "snapshot-password")
        self.assertNotEqual((self.pools.directory / self.a["id"] / 'accounts.key').read_bytes(),
                            (destination / 'group_gpt_pools' / self.a["id"] / 'accounts.key').read_bytes())

    def test_mailbox_binding_changes_revision_and_manager_cannot_read_private_codes(self):
        mailbox = self.mailbox(self.a, "private-a")
        self.mailbox(self.b, "private-b")
        account = self.create()
        response = self.client.put(self.url(tail=f"/accounts/{account['key']}"),
                                   json={"revision": account["revision"], "mailbox_ids": [mailbox["name"]]})
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(response.json()["item"]["revision"], account["revision"])
        self.login(self.manager_token)
        self.assertEqual(self.client.get('/api/codes').json()["items"], [])
        self.assertEqual(self.client.get('/api/mailboxes').json()["items"], [])
        self.assertEqual(self.client.get('/api/mailboxes?preview=1&user_id=' + self.reader['id']).status_code, 403)

    def test_private_google_start_binds_actor_and_foreign_callback_is_rejected(self):
        sessions = []
        def create(cfg, **kwargs):
            session = {"cfg": dict(cfg), "auth_url": "https://accounts.google.com/fake", "state": "fixture-state"}
            sessions.append(session)
            return session
        with patch.object(self.module, "create_auth_session", side_effect=create):
            response = self.client.post(self.url(tail='/mailboxes/auth/start'), json={"provider": "gmail"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(sessions[0]["cfg"]["owner_group_id"], self.a["id"])
        self.assertEqual(sessions[0]["group_actor_id"], self.reader["id"])
        self.login(self.other_token)
        with patch.object(self.module, 'AUTH_SESSIONS', {'fixture-state': sessions[0]}):
            response = self.client.post(self.url(self.b, '/mailboxes/auth/complete'),
                                        json={"callback_url": "http://localhost/?state=fixture-state&code=fixture-code"})
        self.assertEqual(response.status_code, 404)

    def test_private_mail_is_not_automatically_linked_to_public_gpt_with_the_same_email(self):
        mail = self.mailbox(self.a, 'private-a', email='shared@example.com')
        global_store = self.module.CREDENTIAL_STORE
        global_store.migrate_pool([], [])
        account = global_store.save_account(None, {'login': mail['email']}, {},
                                           actor={'source':'admin','id':self.admin['id'],'name':'admin'})
        legacy = dict(global_store._data['items'][mail['email']]); legacy.pop('mailbox_ids')
        global_store._save({**global_store._data, 'items':{mail['email']:legacy}})
        resource = 'gpt:' + account['key']
        self.site.save_group(self.admin['id'], self.b['id'], {'resource_keys':[resource]}, {resource})
        self.login(self.other_token)
        response = self.client.get('/api/accounts')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['items'][0]['mail'], [])
        self.assertNotIn('123456', response.text)
        self.login(self.admin_token)
        self.assertEqual(self.client.get('/api/admin/gpt/accounts/'+account['key']+'/mailboxes').json()['items'], [])

    def test_private_mail_is_not_migrated_into_the_public_gpt_pool(self):
        self.mailbox(self.a, 'private-a', email='private@example.com')
        self.module.ensure_gpt_pool()
        self.assertEqual(self.module.CREDENTIAL_STORE.list_accounts(), [])

    def test_encrypted_production_pool_snapshot_can_be_opened_with_an_independent_key(self):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        key = self.directory / 'production-key.json'
        key.write_text(json.dumps({'environment':'production','namespace':'pool-snapshot','active':'v1',
                                  'keys':{'v1':base64.b64encode(AESGCM.generate_key(bit_length=256)).decode()}}))
        key.chmod(0o600)
        source = self.directory / 'source'; source.mkdir()
        target = self.directory / 'snapshot'; target.mkdir()
        ring = CredentialKeyring(key, data_dirs=(source,), production=True)
        store = GroupGPTPools(source, ring).get(self.a['id'])
        account = store.save_account(None, {'login':'private@example.com','password':'snapshot-password'}, {},
                                     actor={'source':'user','id':'fixture','name':'fixture'})
        with patch.object(self.module, '_production_data', source), \
             patch.object(self.module, 'dotenv_entries', return_value=[('MAILAPI_CREDENTIAL_KEY_FILE',str(key))]), \
             patch.dict(os.environ, {'MAILAPI_RESOURCE_BACKEND':'json'}):
            self.module._copy_production_snapshot(target)
        copied = GroupGPTPools(target).get(self.a['id'])
        self.assertEqual(copied.account_by_key(account['key'])['login'], 'private@example.com')
        self.assertEqual(copied.get('private@example.com','password'), 'snapshot-password')

    def test_private_outlook_authorization_keeps_group_scope(self):
        module = self.module
        authorization = Mock(spec=module.OutlookAuthorization)
        authorization.complete.return_value = 'synthetic-access'
        authorization.serialized_cache.return_value = {'fixture': 'outlook-cache'}
        cfg = {"name": "outlook-private", "provider": "outlook", "email": "等待授权", "owner_group_id": self.a['id'],
               "token_file": str(self.directory / 'outlook.json'), "listed": True}
        session = {"cfg": cfg, "flow": {}, "authorization": authorization, "managed_action": 'add',
                   "group_actor_id": self.reader['id'], "group_started_at": time.monotonic()}
        with patch.object(module, 'fetch_outlook_profile', return_value={'email': 'outlook@example.com'}):
            result = module.complete_managed_outlook_auth(session, {})
        self.assertEqual(result['owner_group_id'], self.a['id'])
        self.assertEqual(result['email'], 'outlook@example.com')

    def test_quota_refresh_is_cooled_down_without_global_security_side_effects(self):
        account = self.upload(self.create()).json()['item']
        record = account['codex'][0]
        target = self.url(tail=f"/accounts/{account['key']}/codex/{record['id']}/quota")
        def refresh(before, **options):
            self.assertFalse(options['record_security_events'])
            return {**before, 'status': 'fixture-updated'}
        with patch.object(self.module, 'EXTERNAL_WATCHERS', True), \
             patch.object(self.module, 'refresh_codex_account_record', side_effect=refresh) as upstream:
            self.assertEqual(self.client.post(target).status_code, 200)
            self.assertEqual(self.client.post(target).status_code, 200)
            upstream.assert_called_once()


    def oauth_start(self, account, *, public=False, codex_id=None, group=None):
        path = (f"/api/accounts/gpt/{account['key']}" if public else self.url(group, tail=f"/accounts/{account['key']}")) + '/codex-oauth'
        response = self.client.post(path + '/start', json={'revision': account['revision'], **({'codex_id': codex_id} if codex_id else {})})
        self.assertEqual(response.status_code, 200, response.text)
        query = self.module.urllib.parse.parse_qs(self.module.urllib.parse.urlsplit(response.json()['auth_url']).query)
        state = query['state'][0]
        self.assertEqual(query['code_challenge_method'], ['S256'])
        verifier = self.module.ACCOUNT_CODEX_OAUTH.sessions[state]['verifier']
        self.assertEqual(query['code_challenge'][0], self.module.base64_url_no_pad(__import__('hashlib').sha256(verifier.encode()).digest()))
        callback = f"http://localhost:1455/auth/callback?state={state}&code=fixture-code"
        return path, callback, state

    def public_oauth_account(self, login='shared@example.com'):
        item = self.module.CREDENTIAL_STORE.save_account(None, {'login': login}, {})
        self.site.save_group(self.admin['id'], self.a['id'], {'resource_keys': ['gpt:' + item['key']]}, {'gpt:' + item['key']})
        return item

    def test_oauth_reopening_public_or_private_account_reuses_original_link_without_extending_expiry(self):
        for public in [False, True]:
            with self.subTest(public=public):
                account = self.public_oauth_account() if public else self.create()
                path, callback, state = self.oauth_start(account, public=public)
                session = self.module.ACCOUNT_CODEX_OAUTH.sessions[state]
                session['created'] -= 120
                created, verifier = session['created'], session['verifier']
                response = self.client.post(path + '/start', json={'revision': account['revision']})
                self.assertEqual(response.status_code, 200, response.text)
                data = response.json()
                query = self.module.urllib.parse.parse_qs(self.module.urllib.parse.urlsplit(data['auth_url']).query)
                self.assertEqual(query['state'], [state])
                self.assertTrue(data['resumed'])
                self.assertGreater(data['expires_in'], 770)
                self.assertLessEqual(data['expires_in'], 780)
                self.assertEqual(self.module.ACCOUNT_CODEX_OAUTH.sessions[state]['created'], created)
                self.assertEqual(self.module.ACCOUNT_CODEX_OAUTH.sessions[state]['verifier'], verifier)
                self.assertIn('no-store', response.headers['cache-control'])
                self.assertNotIn(verifier, response.text)
                with patch.object(self.module, 'save_codex_record_auth_file'), \
                     patch.object(self.module, 'exchange_codex_code_for_tokens', return_value=self.auth()['tokens']) as exchange:
                    saved = self.client.post(path + '/complete', json={'callback_url': callback})
                    self.assertEqual(saved.status_code, 200, saved.text)
                    self.assertEqual(self.client.post(path + '/complete', json={'callback_url': callback}).status_code, 404)
                    exchange.assert_called_once_with('fixture-code', verifier)

    def test_oauth_only_explicit_restart_replaces_pending_link_and_preserves_other_targets(self):
        account = self.create()
        path, old_callback, old_state = self.oauth_start(account)
        other = self.create(login='other-resource@example.com')
        _, _, other_state = self.oauth_start(other)
        public = self.public_oauth_account()
        _, _, public_state = self.oauth_start(public, public=True)
        self.login(self.admin_token)
        response = self.client.post(path + '/start', json={'revision': account['revision'], 'restart': True})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(old_state, response.json()['auth_url'])
        self.assertIn(old_state, self.module.ACCOUNT_CODEX_OAUTH.sessions)
        self.login(self.reader_token)
        for invalid in ['true', 1, None, [], {}]:
            response = self.client.post(path + '/start', json={'revision': account['revision'], 'restart': invalid})
            self.assertEqual(response.status_code, 400, response.text)
            self.assertIn(old_state, self.module.ACCOUNT_CODEX_OAUTH.sessions)
        response = self.client.post(path + '/start', json={'revision': account['revision'], 'restart': False})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn(old_state, response.json()['auth_url'])
        response = self.client.post(path + '/start', json={'revision': account['revision'], 'restart': True})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()['resumed'])
        new_state = self.module.urllib.parse.parse_qs(self.module.urllib.parse.urlsplit(response.json()['auth_url']).query)['state'][0]
        self.assertNotEqual(new_state, old_state)
        self.assertNotIn(old_state, self.module.ACCOUNT_CODEX_OAUTH.sessions)
        self.assertIn(other_state, self.module.ACCOUNT_CODEX_OAUTH.sessions)
        self.assertIn(public_state, self.module.ACCOUNT_CODEX_OAUTH.sessions)
        with patch.object(self.module, 'exchange_codex_code_for_tokens', return_value=self.auth()['tokens']) as exchange:
            self.assertEqual(self.client.post(path + '/complete', json={'callback_url': old_callback}).status_code, 404)
            exchange.assert_not_called()
            callback = f'http://localhost:1455/auth/callback?state={new_state}&code=fixture-code'
            self.assertEqual(self.client.post(path + '/complete', json={'callback_url': callback}).status_code, 200)
            exchange.assert_called_once()

    def test_oauth_expired_link_is_not_resumed_or_exchanged(self):
        account = self.create()
        path, old_callback, state = self.oauth_start(account)
        self.module.ACCOUNT_CODEX_OAUTH.sessions[state]['created'] -= 901
        response = self.client.post(path + '/start', json={'revision': account['revision']})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()['resumed'])
        self.assertNotIn(state, response.json()['auth_url'])
        self.assertNotIn(state, self.module.ACCOUNT_CODEX_OAUTH.sessions)
        with patch.object(self.module, 'exchange_codex_code_for_tokens') as exchange:
            self.assertEqual(self.client.post(path + '/complete', json={'callback_url': old_callback}).status_code, 404)
            exchange.assert_not_called()

    def test_oauth_concurrent_reopens_share_one_pending_link(self):
        account = self.create()
        path, _, state = self.oauth_start(account)
        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = [executor.submit(self.client.post, path + '/start', json={'revision': account['revision']}) for _ in range(4)]
            for future in futures:
                response = future.result(timeout=5)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertIn(state, response.json()['auth_url'])
                self.assertTrue(response.json()['resumed'])
        self.assertEqual(len(self.module.ACCOUNT_CODEX_OAUTH.sessions), 1)

    def test_oauth_existing_link_can_be_resumed_or_restarted_at_pending_capacity(self):
        account = self.create()
        path, _, state = self.oauth_start(account)
        oauth = self.module.ACCOUNT_CODEX_OAUTH
        original = oauth.sessions[state]
        other = self.create(login='another@example.com')
        other_path = self.url(tail=f"/accounts/{other['key']}/codex-oauth/start")
        for total, same_owner in [(16, True), (512, False)]:
            with self.subTest(total=total):
                sessions = {state: original}
                sessions.update({f'gpt.fixture-{i}': {**original,
                    'owner': original['owner'] if same_owner else 'fixture-other-owner',
                    'target': {**original['target'], 'key': f'other-account-{i}'}}
                    for i in range(total - 1)})
                with patch.object(oauth, 'sessions', sessions):
                    response = self.client.post(path + '/start', json={'revision': account['revision']})
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertTrue(response.json()['resumed'])
                    self.assertIn(state, response.json()['auth_url'])
                    response = self.client.post(other_path, json={'revision': other['revision']})
                    self.assertEqual(response.status_code, 429, response.text)
                    response = self.client.post(path + '/start', json={'revision': account['revision'], 'restart': True})
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertFalse(response.json()['resumed'])
                    self.assertNotIn(state, oauth.sessions)
                    self.assertEqual(len(oauth.sessions), total)

    def test_oauth_private_success_survives_restart_without_public_credentials_or_tokens_in_response(self):
        account = self.create()
        path, callback, _ = self.oauth_start(account)
        tokens = self.auth()['tokens']
        with patch.object(self.module, 'exchange_codex_code_for_tokens', return_value=tokens) as exchange:
            response = self.client.post(path + '/complete', json={'callback_url': callback})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(self.client.post(path + '/complete', json={'callback_url': callback}).status_code, 404)
            exchange.assert_called_once()
        record = next(iter(GroupGPTPools(self.directory).get(self.a['id']).codex_records(account['key']).values()))
        self.assertEqual(record['token']['refresh_token'], 'fixture-private-refresh')
        self.assertNotIn('fixture-private-refresh', response.text)
        self.assertEqual(self.module.CODEX_ACCOUNTS, {})
        self.assertEqual(self.module.CREDENTIAL_STORE.list_accounts(), [])
        self.module.save_codex_accounts.assert_not_called()
        self.assertIn('reader', str(self.pools.get(self.a['id']).history(account['key'])))

    def test_oauth_public_binds_the_existing_key_including_username_only_accounts(self):
        for login in ['shared@example.com', 'team-login']:
            with self.subTest(login=login), patch.object(self.module, 'save_codex_record_auth_file') as write:
                self.module.CODEX_ACCOUNTS.clear()
                self.module.CREDENTIAL_STORE._data = {'items': {}, 'history': {}}
                account = self.public_oauth_account(login)
                path, callback, _ = self.oauth_start(account, public=True)
                with patch.object(self.module, 'exchange_codex_code_for_tokens', return_value=self.auth()['tokens']):
                    response = self.client.post(path + '/complete', json={'callback_url': callback})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual([item['key'] for item in self.module.CREDENTIAL_STORE.list_accounts()], [account['key']])
                self.assertEqual(self.module.CREDENTIAL_STORE.get(login, 'codex_email'), 'shared@example.com')
                write.assert_called_once()
                self.assertEqual(self.pools.get(self.a['id']).list_accounts(), [])
                self.assertEqual([item['key'] for item in self.client.get('/api/accounts').json()['items']], [account['key']])

    def test_oauth_wrong_email_or_selected_workspace_cannot_replace_existing_private_authorization(self):
        account = self.upload(self.create()).json()['item']
        before = self.pools.get(self.a['id']).codex_records(account['key'])
        codex_id = next(iter(before))
        path, callback, _ = self.oauth_start(account, codex_id=codex_id)
        with patch.object(self.module, 'exchange_codex_code_for_tokens', return_value=self.auth(workspace='other-workspace')['tokens']):
            response = self.client.post(path + '/complete', json={'callback_url': callback})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.pools.get(self.a['id']).codex_records(account['key']), before)
        other = self.create(login='different@example.com')
        path, callback, _ = self.oauth_start(other)
        with patch.object(self.module, 'exchange_codex_code_for_tokens', return_value=self.auth()['tokens']):
            self.assertEqual(self.client.post(path + '/complete', json={'callback_url': callback}).status_code, 409)
        self.assertEqual(self.pools.get(self.a['id']).codex_records(other['key']), {})

    def test_oauth_state_cannot_be_submitted_by_another_user_account_or_pool(self):
        account = self.create()
        other = self.create(login='another@example.com')
        path, callback, state = self.oauth_start(account)
        with patch.object(self.module, 'exchange_codex_code_for_tokens', return_value=self.auth()['tokens']) as exchange:
            wrong_account = self.url(tail=f"/accounts/{other['key']}/codex-oauth/complete")
            self.assertEqual(self.client.post(wrong_account, json={'callback_url': callback}).status_code, 404)
            self.login(self.admin_token)
            self.assertEqual(self.client.post(path + '/complete', json={'callback_url': callback}).status_code, 404)
            self.login(self.reader_token)
            public = self.public_oauth_account()
            wrong_pool = f"/api/accounts/gpt/{public['key']}/codex-oauth/complete"
            self.assertEqual(self.client.post(wrong_pool, json={'callback_url': callback}).status_code, 404)
            exchange.assert_not_called()
            self.assertIn(state, self.module.ACCOUNT_CODEX_OAUTH.sessions)
            self.assertEqual(self.client.post(path + '/complete', json={'callback_url': callback}).status_code, 200)

    def test_oauth_rechecks_group_membership_after_the_provider_exchange(self):
        account = self.create()
        path, callback, _ = self.oauth_start(account)
        def exchange(*_args):
            self.site.save_group(self.admin['id'], self.a['id'], {'member_ids': []}, set())
            return self.auth()['tokens']
        with patch.object(self.module, 'exchange_codex_code_for_tokens', side_effect=exchange):
            response = self.client.post(path + '/complete', json={'callback_url': callback})
        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(self.pools.get(self.a['id']).codex_records(account['key']), {})

    def test_oauth_revoked_website_session_cannot_save_after_the_provider_exchange(self):
        account = self.create()
        path, callback, _ = self.oauth_start(account)
        def exchange(*_args):
            self.site.logout(self.reader_token)
            return self.auth()['tokens']
        with patch.object(self.module, 'exchange_codex_code_for_tokens', side_effect=exchange):
            response = self.client.post(path + '/complete', json={'callback_url':callback})
        self.assertEqual(response.status_code,401,response.text)
        self.assertEqual(self.pools.get(self.a['id']).codex_records(account['key']),{})

    def test_oauth_rejects_stale_deleted_unlisted_and_expired_targets_before_exchange(self):
        for action in ['edit', 'delete', 'expire', 'unlist']:
            with self.subTest(action=action):
                account = self.public_oauth_account() if action == 'unlist' else self.create(login=action + '@example.com')
                path, callback, state = self.oauth_start(account, public=action == 'unlist')
                store = self.module.CREDENTIAL_STORE if action == 'unlist' else self.pools.get(self.a['id'])
                if action == 'edit':
                    store.save_account(account['key'], {'login': 'changed@example.com'}, {}, actor={'source':'user','name':'reader','id':self.reader['id']})
                elif action == 'delete':
                    store.remove_account(account['key'], account['revision'])
                elif action == 'unlist':
                    store.save_account(account['key'], {'listed':False}, {}, actor={'source':'admin','name':'admin','id':self.admin['id']})
                else:
                    self.module.ACCOUNT_CODEX_OAUTH.sessions[state]['created'] -= 901
                with patch.object(self.module, 'exchange_codex_code_for_tokens') as exchange:
                    response = self.client.post(path + '/complete', json={'callback_url': callback})
                self.assertIn(response.status_code, [404, 409], response.text)
                exchange.assert_not_called()

    def test_oauth_preview_and_cross_origin_requests_cannot_start_or_complete(self):
        account = self.create()
        path = self.url(tail=f"/accounts/{account['key']}/codex-oauth")
        self.assertEqual(self.client.post(path + '/start', json={}).status_code, 409)
        self.assertEqual(self.client.post(path + '/start', json={'revision':account['revision']}, headers={'Origin':'https://evil.example'}).status_code, 403)
        self.login(self.admin_token)
        preview = '?preview=1&user_id=' + self.reader['id']
        for action in ['start', 'complete']:
            self.assertEqual(self.client.post(path + '/' + action + preview, json={'revision':account['revision']}).status_code, 403)
        self.assertEqual(self.module.ACCOUNT_CODEX_OAUTH.sessions, {})

    def test_oauth_return_page_never_exchanges_or_saves_without_explicit_authenticated_submission(self):
        account = self.create()
        path, callback, state = self.oauth_start(account)
        self.client.cookies.clear()
        with patch.object(self.module, 'exchange_codex_code_for_tokens') as exchange:
            response = self.client.get('/auth/callback?state=' + state + '&code=fixture-code')
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIn('回到刚才 GPT 账号的授权窗口提交', response.text)
            self.assertIn('no-store', response.headers['cache-control'])
            self.assertEqual(self.client.post(path + '/complete', json={'callback_url':callback}).status_code, 401)
            exchange.assert_not_called()
        self.assertEqual(self.pools.get(self.a['id']).codex_records(account['key']), {})

    def test_oauth_provider_failure_does_not_expose_errors_or_allow_replay(self):
        account = self.create()
        path, callback, _ = self.oauth_start(account)
        with patch.object(self.module, 'exchange_codex_code_for_tokens', side_effect=RuntimeError('fixture-secret-provider-content')) as exchange:
            response = self.client.post(path + '/complete', json={'callback_url':callback})
            self.assertEqual(response.status_code, 502)
            self.assertNotIn('fixture-secret-provider-content', response.text)
            self.assertEqual(self.client.post(path + '/complete', json={'callback_url':callback}).status_code, 404)
            exchange.assert_called_once()

    def test_oauth_parallel_return_submissions_exchange_the_code_only_once(self):
        account = self.create()
        path, callback, _ = self.oauth_start(account)
        entered, release = threading.Event(), threading.Event()
        tokens = self.auth()['tokens']
        def exchange(*_args):
            entered.set()
            if not release.wait(3):
                raise RuntimeError('test timeout')
            return tokens
        with patch.object(self.module, 'exchange_codex_code_for_tokens', side_effect=exchange) as upstream, ThreadPoolExecutor() as executor:
            first = executor.submit(self.client.post, path + '/complete', json={'callback_url':callback})
            self.assertTrue(entered.wait(3))
            try:
                self.assertEqual(self.client.post(path + '/complete', json={'callback_url':callback}).status_code, 404)
            finally:
                release.set()
            self.assertEqual(first.result(timeout=3).status_code, 200)
            upstream.assert_called_once()

    def test_oauth_renamed_public_login_keeps_its_existing_codex_identity(self):
        account = self.public_oauth_account()
        with patch.object(self.module, 'save_codex_record_auth_file'), patch.object(self.module, 'exchange_codex_code_for_tokens', return_value=self.auth()['tokens']):
            path, callback, _ = self.oauth_start(account, public=True)
            self.assertEqual(self.client.post(path + '/complete', json={'callback_url':callback}).status_code, 200)
            store = self.module.CREDENTIAL_STORE
            changed = store.save_account(account['key'], {'login':'renamed@example.com'}, {}, actor={'id':self.reader['id'],'name':'reader','source':'user'})
            path, callback, state = self.oauth_start(changed, public=True)
            self.assertEqual(self.module.ACCOUNT_CODEX_OAUTH.sessions[state]['target']['email'], 'shared@example.com')
            self.assertEqual(self.client.post(path + '/complete', json={'callback_url':callback}).status_code, 200)
        self.assertEqual(store.get('renamed@example.com','codex_email'),'shared@example.com')
        self.assertEqual(len(store.list_accounts()),1)

    def test_oauth_same_codex_identity_in_different_groups_keeps_independent_tokens(self):
        first = self.create()
        self.login(self.admin_token)
        second = self.create(self.b)
        first_path, first_callback, _ = self.oauth_start(first)
        second_path, second_callback, _ = self.oauth_start(second, group=self.b)
        tokens = self.auth()['tokens']
        with patch.object(self.module, 'exchange_codex_code_for_tokens', side_effect=[
            {**tokens,'refresh_token':'fixture-a-refresh'}, {**tokens,'refresh_token':'fixture-b-refresh'},
        ]):
            self.assertEqual(self.client.post(first_path + '/complete', json={'callback_url':first_callback}).status_code,200)
            self.assertEqual(self.client.post(second_path + '/complete', json={'callback_url':second_callback}).status_code,200)
        a = next(iter(self.pools.get(self.a['id']).codex_records(first['key']).values()))
        b = next(iter(self.pools.get(self.b['id']).codex_records(second['key']).values()))
        self.assertEqual(a['token']['refresh_token'],'fixture-a-refresh')
        self.assertEqual(b['token']['refresh_token'],'fixture-b-refresh')
        self.assertEqual(self.module.CODEX_ACCOUNTS,{})


if __name__ == "__main__":
    unittest.main()
