import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from mailapi_shared.login_audit import LoginAuditMiddleware, configure_login_audit


class LoginAuditTests(unittest.TestCase):
    def test_active_and_rotated_login_records_are_private_json_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "logs"
            logger = configure_login_audit(root, "fixture.login", 1024, 2)
            try:
                for number in range(40):
                    logger.info(json.dumps({"request_id": str(number), "username": "text\nnot-a-new-record", "reason": "authenticated"}))
                files = list(root.glob("login.jsonl*"))
                self.assertEqual(len(files), 3)
                self.assertEqual(os.stat(root).st_mode & 0o777, 0o700)
                for path in files:
                    self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
                    for line in path.read_text().splitlines():
                        self.assertEqual(json.loads(line)["username"], "text\nnot-a-new-record")
            finally:
                for handler in logger.handlers:
                    handler.close()


class LoginAuditDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_delivery_distinguishes_authentication_from_response_completion(self):
        async def app(scope, receive, send):
            scope["state"]["login_reason"] = "authenticated"
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"set-cookie", b"mailapi_session=fixture-private-session")]})
            await send({"type": "http.response.body", "body": b"fixture-private-body"})

        async def send(message):
            if message["type"] == "http.response.body":
                raise ConnectionError("fixture-private-error")

        logger = Mock()
        middleware = LoginAuditMiddleware(app, logger)
        scope = {"type": "http", "method": "POST", "path": "/api/auth/login", "scheme": "https"}
        with self.assertRaises(ConnectionError):
            await middleware(scope, None, send)
        event = json.loads(logger.info.call_args.args[0])
        self.assertEqual(event["reason"], "authenticated")
        self.assertTrue(event["cookie_issued"])
        self.assertFalse(event["response_complete"])
        self.assertNotIn("fixture-private", logger.info.call_args.args[0])
