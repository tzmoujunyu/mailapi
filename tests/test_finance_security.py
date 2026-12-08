"""Security regressions use synthetic identities, isolated databases and files."""
from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from mailapi_shared.accounts import SESSION_COOKIE
from mailapi_shared.credential_crypto import CredentialCryptoError
from mailapi_shared.site_database import open_site_accounts
from mailapi_shared.web_security import ProxyIngress
from tests.test_account_profile import AccountProfileFixture, CARD
from tests import test_test_features_http as finance_http


PASSWORD = "fixture-entry-1673"


class FinanceSecurityTests(AccountProfileFixture):
    def payer_url(self, name="alice"):
        return f"/api/admin/finance/users/{self.users[name]['id']}/profile"

    def reveal(self, name="finance", password=PASSWORD, target="alice"):
        return self.clients[name].post(self.payer_url(target), json={} if password is None else {"current_password": password})

    def proxy_client(self, name, address):
        client = TestClient(ProxyIngress(self.module.app, "https://mail.example", ["127.0.0.1"]),
            base_url="https://mail.example", client=("127.0.0.1", 40000),
            cookies={SESSION_COOKIE:self.tokens[name]},
            headers={"X-Forwarded-Proto":"https", "X-Forwarded-For":address})
        self.addCleanup(client.close)
        return client

    def test_initial_password_cannot_read_or_modify_business_data_and_change_restores_access(self):
        self.save()
        with self.site._edit() as data:
            data["users"][self.users["alice"]["id"]]["must_change_password"] = True
        client = self.clients["alice"]
        for method, url, args in (("GET","/api/finance/applications",{}),
                                  ("PUT","/api/auth/profile",{"json":{"revision":1,"bank_card_number":""}}),
                                  ("POST","/api/auth/profile/bank-card",{"json":{"current_password":PASSWORD}})):
            response = client.request(method,url,**args)
            self.assertEqual(response.status_code,403)
            self.assertEqual(response.json()["code"],"password_change_required")
            self.assertNotIn(CARD,response.text)
        profile = client.get("/api/auth/profile").json()
        self.assertEqual(profile["finance"],{"hidden":True,"editable":False})
        self.assertEqual(client.get("/").headers["location"],"/account?change_password=1")
        self.assertEqual(client.get("/account").status_code,200)
        changed=client.post("/api/auth/password",json={"current_password":PASSWORD,"new_password":"replacement-fixture-7391"})
        self.assertEqual(changed.status_code,200)
        self.assertEqual(client.get("/api/auth/me").status_code,401)
        self.assertEqual(client.post("/api/auth/login",json={"username":"alice","password":"replacement-fixture-7391"}).status_code,200)
        self.assertEqual(client.get("/api/finance/applications").status_code,200)

    def test_password_checks_are_bounded_per_account_using_verified_proxy_addresses(self):
        for index,name in enumerate(("alice","bob","manager","finance")):
            client=self.proxy_client(name,f"198.51.100.{index+1}")
            payload={"current_password":"incorrect-fixture", "new_password":"replacement-fixture-7391"}
            for attempt in range(8):
                response=client.post("/api/auth/password",json=payload)
                self.assertEqual(response.status_code,403,(name,attempt,response.text))
            limited=client.post("/api/auth/password",json=payload)
            self.assertEqual(limited.status_code,429)
            self.assertGreater(int(limited.headers["retry-after"]),0)
        # Four independent user IPs must not exhaust a shared 127.0.0.1 bucket.
        admin=self.proxy_client("admin","198.51.100.50")
        self.assertEqual(admin.post("/api/auth/profile/bank-card",json={"current_password":"fixture-entry-8642"}).status_code,200)

    def test_sensitive_read_and_own_updates_always_need_password_and_share_the_check_budget(self):
        self.save()
        for payload in ({"revision":1,"bank_name":"new"},
                        {"revision":1,"bank_card_number":"","current_password":"wrong"}):
            self.assertEqual(self.clients["alice"].put("/api/auth/profile",json=payload).status_code,403)
        self.assertEqual(self.clients["alice"].get("/api/auth/profile/bank-card").status_code,405)
        self.assertEqual(self.clients["alice"].post("/api/auth/profile/bank-card",json={}).status_code,403)
        for _ in range(7):
            self.assertEqual(self.clients["alice"].post("/api/auth/profile/bank-card",json={"current_password":"wrong"}).status_code,403)
        self.assertEqual(self.clients["alice"].post("/api/auth/password",json={"current_password":PASSWORD,"new_password":"replacement-fixture-7391"}).status_code,429)
        self.assertEqual(self.site.finance_profile(self.users["alice"]["id"],full=True)["bank_card_number"],CARD)

    def test_successful_password_checks_do_not_consume_failure_budget(self):
        for _ in range(12):
            response=self.clients["alice"].post("/api/auth/profile/bank-card",json={"current_password":PASSWORD})
            self.assertEqual(response.status_code,200,response.text)

    def test_password_reset_during_own_profile_save_cannot_commit_verified_old_credentials(self):
        save=self.site.save_finance_profile
        def reset_then_save(*args,**kwargs):
            self.site.update_user(self.users["admin"]["id"],self.users["alice"]["id"],{"password":"replacement-fixture-7391"})
            return save(*args,**kwargs)
        with patch.object(self.site,"save_finance_profile",side_effect=reset_then_save):
            self.assertEqual(self.save().status_code,401)
        self.assertFalse(self.site.finance_profile(self.users["alice"]["id"])["has_bank_card"])

    def test_finance_verification_is_session_bound_ten_minutes_and_does_not_extend_on_reads(self):
        self.save()
        now=time.time()
        with patch("mailapi_shared.site_accounts.time.time",return_value=now):
            self.assertEqual(self.reveal(password=None).json()["code"],"finance_reauth_required")
            first=self.reveal()
            self.assertEqual(first.status_code,200,first.text)
            self.assertEqual(first.json()["reauth_expires_at"],now+600)
        with patch("mailapi_shared.site_accounts.time.time",return_value=now+599):
            cached=self.reveal(password=None)
            self.assertEqual(cached.status_code,200,cached.text)
            self.assertEqual(cached.json()["reauth_expires_at"],now+600)
            self.assertEqual(self.reveal(password=None,target="bob").status_code,200)
            self.assertEqual(self.clients["finance"].put("/api/auth/profile",json={"revision":0,"bank_name":"new"}).status_code,403)
            self.assertEqual(self.clients["finance"].post("/api/auth/profile/bank-card",json={}).status_code,403)
        with patch("mailapi_shared.site_accounts.time.time",return_value=now+600):
            self.assertEqual(self.reveal(password=None).json()["code"],"finance_reauth_required")
        with patch("mailapi_shared.site_accounts.time.time",return_value=now-1):
            self.assertEqual(self.reveal(password=None).status_code,403)
        token,_=self.site.login("finance",PASSWORD)
        second=TestClient(self.module.app,cookies={SESSION_COOKIE:token})
        self.addCleanup(second.close)
        self.assertEqual(second.post(self.payer_url(),json={}).status_code,403)

    def test_finance_grant_survives_sqlite_reopen_but_not_version_changes_logout_or_role_changes(self):
        self.assertEqual(self.reveal().status_code,200)
        reopened=open_site_accounts(self.site.path.parent,backend="sqlite",keyring=self.ring)
        self.assertIsNotNone(reopened.finance_reauth_expiry(self.tokens["finance"],self.users["finance"]["id"]))
        with self.site._edit() as data:
            data["users"][self.users["finance"]["id"]]["password_version"] += 1
        self.assertEqual(self.reveal(password=None).status_code,403)
        self.assertEqual(self.reveal().status_code,200)
        self.site.update_user(self.users["admin"]["id"],self.users["finance"]["id"],{"role":"user"})
        self.assertEqual(self.reveal(password=None).status_code,401)
        self.site.logout(self.tokens["manager"])
        self.assertEqual(self.reveal(name="manager").status_code,401)

    def test_password_reset_revokes_finance_grant(self):
        self.assertEqual(self.reveal().status_code,200)
        self.site.update_user(self.users["admin"]["id"],self.users["finance"]["id"],{"password":"replacement-fixture-7391"})
        self.assertEqual(self.reveal(password=None).status_code,401)

    def test_full_information_is_never_returned_by_get_and_user_cannot_use_reviewer_route(self):
        self.save()
        self.assertNotIn("bank_card_number",self.clients["finance"].get(self.payer_url()).json()["finance"])
        self.assertEqual(self.reveal(name="bob").status_code,403)
        self.assertEqual(self.reveal().status_code,200)
        self.assertNotIn(CARD,self.clients["finance"].get(self.payer_url()).text)
        preview={"preview":"1","user_id":self.users["alice"]["id"]}
        self.assertEqual(self.clients["admin"].post(self.payer_url(),params=preview,json={"current_password":"fixture-entry-8642"}).status_code,403)

    def test_audit_uses_trusted_address_and_does_not_store_bank_details_passwords_or_session(self):
        self.save()
        client=self.proxy_client("finance","192.0.2.90, 198.51.100.91")
        self.assertEqual(client.post(self.payer_url(),json={"current_password":PASSWORD}).status_code,200)
        direct=TestClient(self.module.app,client=("198.51.100.92",50000),cookies={SESSION_COOKIE:self.tokens["alice"]})
        self.addCleanup(direct.close)
        self.assertEqual(direct.post("/api/auth/profile/bank-card",headers={"X-Forwarded-For":"127.0.0.1"},json={"current_password":PASSWORD}).status_code,200)
        self.assertEqual(self.clients["admin"].post("/api/finance/reports/export",json={"report":"applications","format":"csv","scope":"all"}).status_code,200)
        with closing(sqlite3.connect(self.audit.path)) as db:
            rows=db.execute("SELECT actor_id,ip,action,outcome,metadata_json FROM finance_access_audit ORDER BY rowid").fetchall()
        self.assertIn((self.users["finance"]["id"],"198.51.100.91","payer.reveal","authorized","{}"),rows)
        self.assertTrue(any(row[1:3]==("198.51.100.92","bank.reveal") for row in rows))
        self.assertTrue(any(row[2]=="report.export" for row in rows))
        for secret in (CARD,PASSWORD,self.tokens["finance"],"0012345"):
            self.assertNotIn(secret,json.dumps(rows))

    def test_audit_failure_blocks_reads_updates_and_exports_without_side_effects(self):
        with patch.object(self.audit,"_connect",side_effect=sqlite3.OperationalError("synthetic-private-storage-error")):
            self.assertEqual(self.save().status_code,503)
            self.assertFalse(self.site.finance_profile(self.users["alice"]["id"])["has_bank_card"])
        self.save()
        with patch.object(self.audit,"_connect",side_effect=sqlite3.OperationalError("synthetic-private-storage-error")):
            result=self.clients["alice"].post("/api/auth/profile/bank-card",json={"current_password":PASSWORD})
            self.assertEqual(result.status_code,503)
            self.assertNotIn(CARD,result.text)
            self.assertNotIn("synthetic-private-storage-error",result.text)
            self.assertEqual(self.reveal().status_code,503)
            self.assertEqual(self.clients["admin"].post("/api/finance/reports/export",json={"report":"applications","format":"csv","scope":"all"}).status_code,503)

    def test_old_sqlite_sessions_migrate_without_changing_accounts_or_session_ownership(self):
        with closing(sqlite3.connect(self.site.path)) as db,db:
            before=db.execute("SELECT digest,user_id,expires_at,mfa_verified FROM sessions ORDER BY digest").fetchall()
            version=db.execute("PRAGMA user_version").fetchone()[0]
            db.execute("ALTER TABLE sessions DROP COLUMN finance_reauth_at")
            db.execute("ALTER TABLE sessions DROP COLUMN finance_password_version")
        with self.assertRaises(CredentialCryptoError):
            open_site_accounts(self.site.path.parent,backend="sqlite")
        with closing(sqlite3.connect(self.site.path)) as db:
            self.assertNotIn("finance_reauth_at",{row[1] for row in db.execute("PRAGMA table_info(sessions)")})
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],version)
        reopened=open_site_accounts(self.site.path.parent,backend="sqlite",keyring=self.ring)
        with closing(sqlite3.connect(self.site.path)) as db:
            self.assertEqual(db.execute("SELECT digest,user_id,expires_at,mfa_verified FROM sessions ORDER BY digest").fetchall(),before)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],version)
        self.assertIsNone(reopened.finance_reauth_expiry(self.tokens["finance"],self.users["finance"]["id"]))

    def test_production_disables_documentation_and_debug(self):
        self.assertFalse(self.module.app.debug)
        for path in ("/docs","/redoc","/openapi.json"):
            self.assertEqual(self.clients["alice"].get(path).status_code,404)


class AttachmentSecurityTests(unittest.TestCase):
    # Reuse setup helpers without running the lifecycle suite a second time.
    save_draft = finance_http.FinanceFeatureHttpTests.save_draft

    def setUp(self):
        finance_http.FinanceFeatureHttpTests.setUp(self)
        self.validation_patcher.stop()

    def test_spoofed_empty_truncated_and_oversized_files_are_rejected_without_files(self):
        for content in (b"<script>synthetic</script>",b"",b"\x89PNG\r\n\x1a\ntruncated",b"%PDF-1.7\ninvalid"):
            response=self.save_draft(files={"payment_record":("receipt.png",content,"image/png")})
            self.assertEqual(response.status_code,400 if not content else 422,response.text)
        response=self.save_draft(files={"invoice":("big.pdf",b"x"*(10*1024*1024+1),"application/pdf")})
        self.assertEqual(response.status_code,400)
        self.assertEqual(list(self.store.files.iterdir()),[])
        self.assertEqual(list(Path(self.directory).glob('.finance-check-*')),[])

    def test_real_formats_use_actual_content_type_not_filename_or_declared_mime(self):
        for index,format in enumerate(("PNG","JPEG","WEBP","PDF")):
            output=io.BytesIO()
            with Image.new("RGB",(40,30),"white") as image:
                image.save(output,format=format)
            response=self.save_draft(draft_id=f"secure-{index:025d}",files={"invoice":("../../wrong.txt",output.getvalue(),"text/plain")})
            self.assertEqual(response.status_code,200,response.text)
            file=response.json()["item"]["files"][0]
            self.assertEqual(file["content_type"],{"PNG":"image/png","JPEG":"image/jpeg","WEBP":"image/webp","PDF":"application/pdf"}[format])
        self.assertEqual(len(list(self.store.files.iterdir())),4)
        self.assertEqual(list(Path(self.directory).glob('.finance-check-*')),[])

    def test_pdf_page_limit_and_timeout_fail_closed_and_cleanup(self):
        output=io.BytesIO()
        five=io.BytesIO()
        images=[Image.new("RGB",(40,30),"white") for _ in range(6)]
        try:
            images[0].save(output,format="PDF",save_all=True,append_images=images[1:])
            images[0].save(five,format="PDF",save_all=True,append_images=images[1:5])
        finally:
            for image in images:image.close()
        self.assertEqual(self.save_draft(draft_id="five-pages-0123456789abcdef",files={"invoice":("five.pdf",five.getvalue(),"application/pdf")}).status_code,200)
        before=set(self.store.files.iterdir())
        self.assertEqual(self.save_draft(files={"invoice":("six.pdf",output.getvalue(),"application/pdf")}).status_code,422)
        with patch("mailapi_shared.finance_uploads.attachment_preview",side_effect=subprocess.TimeoutExpired("fixture",20)):
            self.assertEqual(self.save_draft(files={"invoice":("one.pdf",output.getvalue(),"application/pdf")}).status_code,422)
        self.assertEqual(set(self.store.files.iterdir()),before)
        self.assertEqual(list(Path(self.directory).glob('.finance-check-*')),[])
