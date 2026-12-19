from datetime import datetime, timedelta, timezone
import importlib.util
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, PropertyMock, patch

from google.auth.exceptions import RefreshError, TransportError
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from requests.exceptions import SSLError

from mailapi_shared.google_oauth_callback import parse_google_callback_link


class GmailAuthorizationTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = Path(__file__).resolve().parents[1] / "mailapi_shared" / "application.py"
        spec = importlib.util.spec_from_file_location("mailapi_shared.gmail_authorization_test", source)
        self.app = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, {
            "MAILAPI_MODE": "test",
            "TEST_DATA_DIR": str(directory),
            "TEST_EXTERNAL_WATCHERS": "1",
            "TEST_GMAIL_ACCOUNTS": "[]",
            "GMAIL_AUTH_FALLBACK": "auto",
        }):
            spec.loader.exec_module(self.app)
        client_file = directory / "client.json"
        client_file.touch()
        self.cfg = {
            "name": "account-1",
            "email": "gmail@example.com",
            "provider": "gmail",
            "enabled": True,
            "token_file": self.app.gmail_token_path("account-1"),
            "credential_file": str(client_file),
        }
        self.app.ACCOUNTS = [self.cfg]
        self.waiting = threading.Event()
        self.listening = threading.Event()
        save_state = self.app.save_state

        def observe_state(name, values):
            save_state(name, values)
            status = values.get("status", "")
            if status.startswith("等待 Google 授权"):
                self.waiting.set()
            if status == "监听中":
                self.listening.set()

        self.app.CHECK_INTERVAL_SECONDS = 0.01
        self.enterContext(patch.object(self.app, "save_state", side_effect=observe_state))
        self.enterContext(patch.object(self.app, "print", create=True))
        self.enterContext(patch.object(self.app, "log_exception"))
        self.flow = self.enterContext(patch.object(InstalledAppFlow, "from_client_secrets_file"))

    def start_waiter(self):
        flow = Mock(spec=InstalledAppFlow)
        flow.authorization_url.return_value = ("https://example.com/oauth", "automatic-state")
        self.flow.return_value = flow
        name = self.cfg["name"]
        self.assertTrue(self.app.start_mail_watcher(self.cfg))
        watcher = self.app.MAIL_WATCHERS[name]
        self.addCleanup(self.app.stop_mail_watcher, name)
        self.assertTrue(self.waiting.wait(timeout=2))
        session = self.app.AUTH_SESSIONS[name]
        self.addCleanup(session["event"].set)
        return watcher["thread"]

    def test_stopping_watcher_ends_automatic_auth_wait(self):
        old_thread = self.start_waiter()
        self.app.stop_mail_watcher(self.cfg["name"], cancel_auth=False)
        self.assertFalse(old_thread.is_alive())
        self.assertEqual(self.app.AUTH_SESSIONS, {})

    def test_private_refresh_retries_without_moving_token_or_requesting_new_auth(self):
        self.cfg["owner_group_id"] = "group-1"
        path = Path(self.cfg["token_file"])
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"fixture")
        creds = Mock(valid=False, expired=True, refresh_token="fixture")
        creds.refresh.side_effect = [TransportError("refresh token timeout"),
                                     SSLError("CERTIFICATE_VERIFY_FAILED"), None]
        type(creds).valid = PropertyMock(side_effect=lambda: creds.refresh.call_count == 3)
        stop = threading.Event()
        waits = []

        def wait(seconds):
            waits.append(seconds)
            if self.listening.is_set() or len(waits) >= 3:
                stop.set()

        stop.wait = wait
        with (
            patch.object(self.app, "OAUTH_FILES", None),
            patch.object(Credentials, "from_authorized_user_file", return_value=creds),
            patch.object(self.app, "request_gmail_browser_auth") as auth,
            patch.object(self.app, "backup_token_file") as backup,
            patch.object(self.app, "write_oauth_json"),
            patch.object(self.app, "gmail_token_json", return_value={}),
            patch.object(self.app, "build"),
            patch.object(self.app, "read_history_id", return_value=10),
            patch.object(self.app, "scan_unread_once") as unread,
            patch.object(self.app, "scan_gmail_history", return_value=10),
        ):
            self.app.watch_gmail_account(self.cfg, stop)
        auth.assert_not_called()
        backup.assert_not_called()
        self.assertEqual(waits, [5, 10, self.app.CHECK_INTERVAL_SECONDS])
        self.assertIn("证书", self.app.save_state.call_args_list[2].args[1]["status"])
        self.assertTrue(self.listening.is_set())
        self.assertIs(unread.call_args.args[1], self.cfg)
        self.assertTrue(self.app.should_reauth_after_google_refresh_error(RefreshError("invalid_grant")))

    def test_stop_during_backoff_prevents_duplicate_and_restart(self):
        waiting = threading.Event()
        name = self.cfg["name"]

        def observe(_, patch):
            if "重试" in patch["status"]:
                waiting.set()

        with patch.object(self.app, "get_gmail_service", side_effect=TimeoutError()) as build, \
                patch.object(self.app, "save_state", side_effect=observe):
            self.assertTrue(self.app.start_mail_watcher(self.cfg))
            self.addCleanup(self.app.stop_mail_watcher, name)
            self.assertTrue(waiting.wait(2))
            thread = self.app.MAIL_WATCHERS[name]["thread"]
            self.assertFalse(self.app.start_mail_watcher(self.cfg))
            self.app.stop_mail_watcher(name)
            self.assertFalse(thread.is_alive())
            build.assert_called_once()
            self.assertNotIn(name, self.app.MAIL_WATCHERS)

    def test_web_reauthorization_retires_old_waiter_and_starts_new_watcher(self):
        old_thread = self.start_waiter()
        flow = Mock(spec=InstalledAppFlow)
        flow.authorization_url.return_value = ("https://example.com/oauth", "managed-state")
        flow.credentials = Credentials(
            "test-token",
            refresh_token="test-refresh-token",
            client_id="test-client",
            client_secret="test-secret",
            expiry=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1),
        )
        self.flow.return_value = flow
        name = self.cfg["name"]
        self.assertEqual(self.app.start_gmail_admin_auth(name).status_code, 303)
        old_thread.join(timeout=1)
        self.assertFalse(old_thread.is_alive())
        session = self.app.AUTH_SESSIONS[name]
        self.assertIs(self.app.AUTH_SESSIONS["managed-state"], session)

        service = Mock()
        service.users().getProfile().execute.return_value = {"emailAddress": self.cfg["email"], "historyId": "1"}
        service.users().history().list().execute.return_value = {"historyId": "1"}
        callback = parse_google_callback_link("http://localhost:8001/?state=managed-state&code=test-code")
        with (
            patch.object(self.app, "build", return_value=service),
            patch.object(self.app, "fetch_google_oauth_token"),
            patch.object(self.app, "scan_unread_once"),
            patch.object(Credentials, "refresh", side_effect=AssertionError("unexpected token refresh")),
        ):
            self.app.finish_google_auth_session(session, callback)
            self.assertTrue(self.listening.wait(timeout=2))
        self.assertEqual(self.app.AUTH_SESSIONS, {})
        self.assertEqual(self.app.STATE[name]["status"], "监听中")


if __name__ == "__main__":
    unittest.main()
