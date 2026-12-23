import tempfile
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import pyotp
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from fastapi.responses import JSONResponse

from mailapi_shared.accounts import SESSION_COOKIE, create_account_router
from mailapi_shared.login_audit import LoginAuditMiddleware
from mailapi_shared.site_accounts import SiteAccountError, SiteAccountStore
from mailapi_shared.web_security import BodyLimitMiddleware, ProxyIngress, SecurityHeadersMiddleware


class WebSecurityTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("mailapi_shared.site_accounts.password_is_pwned", return_value=False))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "login.html").write_text("<!-- LOGIN_ERROR -->", encoding="utf-8")
        self.store = SiteAccountStore(root / "site_accounts.json", require_admin_mfa=True)
        self.totp = pyotp.TOTP("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ")
        self.password = "fixture-entry-8642"
        self.app = FastAPI()
        self.app.state.site_accounts = self.store

        @self.app.middleware("http")
        async def session_state(request, call_next):
            request.state.site_user = self.store.session_user(request.cookies.get(SESSION_COOKIE, ""))
            return await call_next(request)

        @self.app.exception_handler(SiteAccountError)
        async def account_error(request, error):
            return JSONResponse({"detail": str(error)}, status_code=error.status_code)

        self.login_failure = Mock()
        self.app.include_router(create_account_router(root, lambda: [], on_admin_failure=self.login_failure))
        self.app.add_middleware(BodyLimitMiddleware)
        self.app.add_middleware(SecurityHeadersMiddleware)
        self.audit = Mock()
        self.app.add_middleware(LoginAuditMiddleware, logger=self.audit)

    def test_admin_otp_is_required_single_use_and_rotation_revokes_session(self):
        self.store.ensure_admin("legacy-test-password")
        with self.assertRaises(SiteAccountError):
            self.store.check_admin_setup()
        self.assertIsNone(self.store.login("admin", "legacy-test-password"))
        self.store.provision_admin("admin", self.password, self.totp.secret)
        self.store.check_admin_setup()
        with TestClient(self.app, base_url="https://testserver") as client:
            payload = {"username": "admin", "password": self.password}
            self.assertEqual(client.post("/api/auth/login", json=payload).status_code, 401)
            with patch("mailapi_shared.site_accounts.time.time", return_value=1111111109):
                payload["totp_code"] = self.totp.at(1111111109)
                response = client.post("/api/auth/login", json=payload)
                self.assertEqual(response.status_code, 200)
                self.assertIn("Secure", response.headers["set-cookie"])
                self.assertIn("HttpOnly", response.headers["set-cookie"])
                self.assertNotIn("totp_secret", response.text)
                token = client.cookies["mailapi_session"]
                self.assertEqual(client.post("/api/auth/login", json=payload).status_code, 401)
                self.assertEqual(self.store.session_user(token)["username"], "admin")
                self.store.provision_admin("admin", "rotated-test-password", pyotp.random_base32())
                self.assertIsNone(self.store.session_user(token))
                self.assertIsNone(self.store.login("admin", self.password, payload["totp_code"]))

    def test_pre_upgrade_admin_session_is_denied_but_managers_use_password_only(self):
        legacy = SiteAccountStore(self.store.path)
        legacy.ensure_admin(self.password)
        token, user = legacy.login("admin", self.password)
        legacy.create_user(user["id"], "manager", "fixture-entry-1673", "manager")
        secure = SiteAccountStore(self.store.path, require_admin_mfa=True)
        self.assertIsNone(secure.session_user(token))
        _, manager = secure.login("manager", "fixture-entry-1673")
        self.assertEqual(manager["role"], "manager")
        secure.provision_admin("manager", "fixture-entry-1876", self.totp.secret)
        _, manager = secure.login("manager", "fixture-entry-1876")
        self.assertTrue(manager["must_change_password"])

    def test_manager_and_finance_manager_login_without_otp_after_admin_password_reset(self):
        self.store.provision_admin("admin", self.password, self.totp.secret)
        admin = next(user for user in self.store._data["users"].values() if user["role"] == "admin")
        for role in ("manager", "finance_manager"):
            user = self.store.create_user(admin["id"], role, "fixture-entry-1673", role)
            old_token, _ = self.store.login(role, "fixture-entry-1673")
            self.store.update_user(admin["id"], user["id"], {"password": "fixture-reset-entry"})
            self.assertIsNone(self.store.session_user(old_token))
            with TestClient(self.app) as client:
                self.assertEqual(client.post("/api/auth/login", json={
                    "username": role, "password": "fixture-entry-1673"}).status_code, 401)
                response = client.post("/api/auth/login", json={"username": role, "password": "fixture-reset-entry"})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(self.store.session_user(client.cookies["mailapi_session"])["role"], role)
        self.assertIsNone(self.store.login("admin", self.password))

    def test_login_failure_explains_otp_problems_without_revealing_unknown_accounts(self):
        self.store.provision_admin("admin", self.password, self.totp.secret)
        now = 1111111109
        valid_code = self.totp.at(now)
        valid_window = {self.totp.at(now + offset) for offset in (-30, 0, 30)}
        wrong_code = next(f"{i:06d}" for i in range(4) if f"{i:06d}" not in valid_window)
        good = {"username": "admin", "password": self.password, "totp_code": valid_code}
        with TestClient(self.app) as client, patch("mailapi_shared.site_accounts.time.time", return_value=now):
            unknown = client.post("/api/auth/login", json={**good, "username": "unknown"})
            wrong_password = client.post("/api/auth/login", json={**good, "password": "incorrect"})
            self.assertEqual(unknown.status_code, 401)
            for field in ("detail", "code"):
                self.assertEqual(unknown.json()[field], wrong_password.json()[field])
            for payload, message in (
                ({**good, "totp_code": ""}, "请输入验证器中的 6 位动态验证码。"),
                ({**good, "totp_code": "abc"}, "动态验证码需为 6 位数字。"),
                ({**good, "totp_code": wrong_code}, "动态验证码无效或已过期，请使用最新验证码，并检查验证器设备的时间。"),
            ):
                response = client.post("/login?mode=admin", data=payload, follow_redirects=False)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.text, message)
            self.assertEqual(client.post("/api/auth/login", json=good).status_code, 200)
            replay = client.post("/api/auth/login", json=good)
            self.assertEqual(replay.status_code, 401)
            self.assertEqual(replay.json()["code"], "totp_replayed")
            self.assertIn("已使用", replay.json()["detail"])
        self.assertEqual(self.login_failure.call_args_list, [call("password_mismatch"), call("totp_missing"),
                         call("totp_bad_format"), call("totp_mismatch"), call("totp_replayed")])

    def test_account_and_ip_throttling_share_the_browser_and_json_limits(self):
        with patch.object(self.store, "login", return_value=None) as check:
            first = self.enterContext(TestClient(self.app, client=("192.0.2.1", 1)))
            second = self.enterContext(TestClient(self.app, client=("192.0.2.2", 1)))
            for _ in range(8):
                self.assertEqual(first.post("/api/auth/login", json={"username": "admin"}).status_code, 401)
            response = second.post("/login", data={"username": "ADMIN"})
            self.assertEqual(response.status_code, 429)
            self.assertGreater(int(response.headers["retry-after"]), 0)
            for number in range(22):
                self.assertEqual(first.post("/api/auth/login", json={"username": str(number)}).status_code, 401)
            self.assertEqual(first.post("/api/auth/login", json={"username": "elsewhere"}).status_code, 429)
            self.assertEqual(check.call_count, 30)

    def test_successful_logins_do_not_consume_or_erase_the_failure_budget(self):
        self.store.provision_admin("admin", self.password, self.totp.secret)
        admin = next(user for user in self.store._data["users"].values() if user["role"] == "admin")
        self.store.create_user(admin["id"], "viewer", self.password)
        good = {"username": "viewer", "password": self.password}
        bad = {**good, "password": "incorrect"}
        with TestClient(self.app) as client:
            for _ in range(35):
                self.assertEqual(client.post("/api/auth/login", json=good).status_code, 200)
            for _ in range(7):
                self.assertEqual(client.post("/api/auth/login", json=bad).status_code, 401)
            self.assertEqual(client.post("/api/auth/login", json=good).status_code, 200)
            self.assertEqual(client.post("/api/auth/login", json=bad).status_code, 401)
            limited = client.post("/api/auth/login", json=good)
            self.assertEqual(limited.status_code, 429)
            self.assertIn(limited.headers["retry-after"], limited.json()["detail"])
            self.assertEqual(limited.json()["code"], "rate_limited")

    def test_login_audit_covers_results_and_rejections_without_credentials(self):
        self.store.provision_admin("admin", self.password, self.totp.secret)
        now = 1111111109
        payload = {"username": "admin", "password": self.password, "totp_code": self.totp.at(now)}
        with TestClient(self.app, base_url="https://testserver", client=("192.0.2.12", 10)) as client, \
                patch("mailapi_shared.site_accounts.time.time", return_value=now):
            success = client.post("/api/auth/login?ignored=private-value", json=payload,
                                  headers={"X-Forwarded-For": "203.0.113.99", "X-Login-Request-ID": "untrusted-id"})
            replay = client.post("/api/auth/login", json=payload)
            malformed = client.post("/api/auth/login", content="not-json")
            oversized = client.post("/login", content=b"x" * 8193)
            events = [json.loads(entry.args[0]) for entry in self.audit.info.call_args_list]
            self.assertEqual([entry["status"] for entry in events], [200, 401, 400, 413])
            self.assertEqual([entry["reason"] for entry in events],
                             ["authenticated", "totp_replayed", "invalid_request", "request_too_large"])
            self.assertEqual(events[0]["ip"], "192.0.2.12")
            self.assertEqual(events[0]["request_id"], success.headers["x-login-request-id"])
            self.assertNotEqual(events[0]["request_id"], "untrusted-id")
            self.assertEqual(replay.json()["request_id"], replay.headers["x-login-request-id"])
            self.assertTrue(events[0]["cookie_issued"])
            self.assertFalse(events[1]["cookie_issued"])
            self.assertTrue(all(entry["response_complete"] for entry in events))
            self.assertEqual(len({entry["request_id"] for entry in events}), 4)
            encoded = json.dumps(events)
            for private in (self.password, payload["totp_code"], client.cookies[SESSION_COOKIE],
                            "private-value", "untrusted-id", "203.0.113.99"):
                self.assertNotIn(private, encoded)
            self.assertEqual(malformed.status_code, 400)
            self.assertEqual(oversized.status_code, 413)

    def test_login_errors_preserve_only_escaped_username_and_reveal_the_otp_field(self):
        template = Path(__file__).resolve().parents[1] / "mailapi_shared/static/login.html"
        (self.store.path.parent / "login.html").write_text(template.read_text(), encoding="utf-8")
        self.store.provision_admin("admin", self.password, self.totp.secret)
        with TestClient(self.app) as client:
            response = client.post("/login", data={"username": " ADMIN ", "password": self.password})
            self.assertEqual(response.status_code, 401)
            self.assertIn('data-requires-totp="true"', response.text)
            self.assertIn('value="admin"', response.text)
            self.assertIn("排查编号：" + response.headers["x-login-request-id"], response.text)
            self.assertNotIn(self.password, response.text)
            response = client.post("/login", data={"username": '\"><img src=x onerror=alert(1)>', "password": "incorrect"})
            self.assertNotIn('<img src=x', response.text)
            self.assertIn('&quot;&gt;&lt;img', response.text)
            response = client.get("/login")
            self.assertNotIn("<!-- LOGIN_", response.text)

    def test_internal_errors_release_the_pending_limit_and_are_audited(self):
        with TestClient(self.app, raise_server_exceptions=False) as client, \
                patch.object(self.store, "login", side_effect=RuntimeError("private exception text")) as login:
            for _ in range(10):
                self.assertEqual(client.post("/api/auth/login", json={"username": "admin"}).status_code, 500)
            self.assertEqual(login.call_count, 10)
        events = [json.loads(entry.args[0]) for entry in self.audit.info.call_args_list]
        self.assertTrue(all(entry["reason"] == "server_error" and entry["outcome"] == "error" for entry in events))
        self.assertNotIn("private exception text", json.dumps(events))

    def test_browser_repeat_after_login_reuses_only_a_valid_matching_session(self):
        self.store.provision_admin("admin", self.password, self.totp.secret)

        now = 1111111109
        payload = {"username": "admin", "password": self.password, "totp_code": self.totp.at(now)}
        with TestClient(self.app, base_url="https://testserver") as client, \
                patch("mailapi_shared.site_accounts.time.time", return_value=now):
            first = client.post("/login?mode=admin", data=payload, follow_redirects=False)
            self.assertEqual(first.status_code, 303)
            token = client.cookies[SESSION_COOKIE]
            for _ in range(10):
                repeated = client.post("/login?mode=admin", data={**payload, "username": " ADMIN "}, follow_redirects=False)
                self.assertEqual(repeated.status_code, 303)
                self.assertEqual(repeated.headers["location"], first.headers["location"])
                self.assertNotIn("set-cookie", repeated.headers)
            self.login_failure.assert_not_called()
            events = [json.loads(entry.args[0]) for entry in self.audit.info.call_args_list]
            self.assertEqual([entry["reason"] for entry in events], ["authenticated"] + ["session_reused"] * 10)
            self.assertFalse(any(entry["cookie_issued"] for entry in events[1:]))
            self.assertEqual(len(self.store._data["sessions"]), 1)
            self.assertEqual(client.get("/api/auth/me").status_code, 200)
            # Account switching and the JSON login still verify credentials.
            self.assertEqual(client.post("/login", data={**payload, "username": "another"}).status_code, 401)
            self.assertEqual(client.post("/api/auth/login", json=payload).status_code, 401)
            self.assertEqual(self.login_failure.call_args_list, [call("totp_replayed")])
            self.assertEqual(self.store.session_user(token)["username"], "admin")
            client.cookies.clear()
            self.assertEqual(client.post("/login?mode=admin", data=payload).status_code, 401)
            client.cookies.set(SESSION_COOKIE, token)
            self.store.logout(token)
            self.assertEqual(client.post("/login?mode=admin", data=payload).status_code, 401)

    def test_body_limit_rejects_content_length_and_streamed_bodies_before_login(self):
        with TestClient(self.app) as client, patch.object(self.store, "login") as login:
            response = client.post("/login", content=b"", headers={"Content-Length": "8193"})
            self.assertEqual(response.status_code, 413)
            response = client.post("/api/auth/login", content=iter((b"a" * 8192, b"b")))
            self.assertEqual(response.status_code, 413)
            self.assertIn("no-store", response.headers["cache-control"])
            login.assert_not_called()

    def test_invoice_recognition_and_preview_accept_file_sized_bodies_with_a_bounded_limit(self):
        @self.app.post('/api/finance/invoices/{operation}')
        async def upload(request: Request):
            return {'bytes':len(await request.body())}
        with TestClient(self.app) as client:
            for operation in ('analyze','preview'):
                path='/api/finance/invoices/'+operation
                response=client.post(path,content=b'x'*(2*1024*1024))
                self.assertEqual(response.status_code,200)
                self.assertEqual(response.json()['bytes'],2*1024*1024)
                self.assertEqual(client.post(path,content=b'',headers={'Content-Length':str(11*1024*1024+1)}).status_code,413)
            self.assertEqual(client.post('/api/finance/invoices/unrelated',content=b'x'*(2*1024*1024)).status_code,413)

    def test_large_finance_batch_limit_only_applies_to_uploads_and_replays_in_chunks(self):
        from mailapi_shared.web_security import FINANCE_BODY_LIMIT, BODY_LIMIT
        self.assertGreater(FINANCE_BODY_LIMIT, 60 * 10 * 1024 * 1024)

        @self.app.post('/api/finance/applications')
        async def upload(request: Request):
            return {'sizes':[len(chunk) async for chunk in request.stream() if chunk]}

        with TestClient(self.app) as client:
            path='/api/finance/applications'
            response=client.post(path,content=b'x'*(BODY_LIMIT*2+11))
            self.assertEqual(response.json()['sizes'],[BODY_LIMIT,BODY_LIMIT,11])
            for method,url in [('POST',path),('POST','/api/admin/finance/applications'),('PUT',path+'/a'),('PUT','/api/finance/drafts/a')]:
                self.assertEqual(client.request(method,url,headers={'Content-Length':str(FINANCE_BODY_LIMIT+1)}).status_code,413)
            self.assertEqual(client.post(path+'/a/cancel',headers={'Content-Length':str(BODY_LIMIT+1)}).status_code,413)

    def test_only_trusted_socket_peer_can_supply_public_proxy_headers(self):
        @self.app.get("/peer")
        def peer(request: Request):
            return {"scheme": request.url.scheme, "client": request.client.host}

        ingress = ProxyIngress(self.app, "https://mail.example", ["10.0.0.10"])
        forwarded = {"Host": "mail.example", "X-Forwarded-Proto": "https", "X-Forwarded-For": "192.0.2.42"}
        with TestClient(ingress, client=("10.0.0.11", 1)) as direct:
            self.assertEqual(direct.get("/peer", headers=forwarded).status_code, 403)
        with TestClient(ingress, client=("10.0.0.10", 1)) as proxy:
            response = proxy.get("/peer", headers=forwarded)
            self.assertEqual(response.json(), {"scheme": "https", "client": "192.0.2.42"})
            self.assertIn("max-age=", response.headers["strict-transport-security"])
            self.assertEqual(response.headers["x-frame-options"], "DENY")
            self.assertEqual(proxy.get("/peer", headers={**forwarded, "Host": "wrong.example"}).status_code, 403)
            self.assertEqual(proxy.get("/peer", headers={**forwarded, "X-Forwarded-Proto": "http"}).status_code, 403)
        with TestClient(ingress, client=("127.0.0.1", 1)) as local:
            response = local.get("/peer", headers=forwarded)
            self.assertEqual(response.json(), {"scheme": "http", "client": "127.0.0.1"})
            self.assertNotIn("strict-transport-security", response.headers)
