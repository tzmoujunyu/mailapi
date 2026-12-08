"""Private, structured records for browser and JSON login attempts."""
import json
import logging
import os
import secrets
import time
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler

from starlette.datastructures import MutableHeaders

from .auth_storage import ensure_private_directory
from .web_security import client_ip


class PrivateLoginHandler(RotatingFileHandler):
    def _open(self):
        descriptor = os.open(self.baseFilename, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        os.fchmod(descriptor, 0o600)
        return os.fdopen(descriptor, "a", encoding="utf-8")


def configure_login_audit(directory, name, max_bytes, backup_count):
    logger = logging.Logger(name, logging.INFO)
    path = ensure_private_directory(directory) / "login.jsonl"
    handler = PrivateLoginHandler(path, maxBytes=max(1024, max_bytes), backupCount=max(1, backup_count), encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    logger.propagate = False
    return logger


class LoginAuditMiddleware:
    def __init__(self, app, logger):
        self.app = app
        self.logger = logger

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] not in {
                "/login", "/api/auth/login", "/api/auth/passkey/verify", "/api/auth/security/complete", "/api/auth/security/recover"}:
            await self.app(scope, receive, send)
            return
        state = scope.setdefault("state", {})
        state["login_request_id"] = secrets.token_hex(16)
        started = time.perf_counter()
        status, complete, cookie_issued = 500, False, False

        async def audit_send(message):
            nonlocal status, complete, cookie_issued
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                headers["X-Login-Request-ID"] = state["login_request_id"]
                cookie_issued = any(value.startswith("mailapi_session=") for value in headers.getlist("set-cookie"))
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                complete = True

        try:
            await self.app(scope, receive, audit_send)
        finally:
            reason = state.get("login_reason") or {
                400: "invalid_request", 403: "request_forbidden", 408: "request_timeout",
                413: "request_too_large", 422: "invalid_request",
            }.get(status, "server_error" if status >= 500 else "request_rejected")
            outcome = "pending" if reason == "verification_pending" else "success" if status in {200, 303} else "limited" if status == 429 else "error" if status >= 500 else "failure"
            actor = (state.get("site_actor") or state.get("site_user") or {}) if scope["path"] not in {"/login", "/api/auth/login"} else {}
            event = {
                "at": datetime.now(timezone.utc).isoformat(), "request_id": state["login_request_id"],
                "path": scope["path"], "ip": client_ip(scope),
                "scheme": scope["scheme"], "username": state.get("login_username") or actor.get("username", ""),
                "user_id": state.get("login_user_id") or actor.get("id"), "outcome": outcome, "reason": reason,
                "status": status, "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                "response_complete": complete, "cookie_issued": cookie_issued,
            }
            self.logger.info(json.dumps(event, ensure_ascii=False))
