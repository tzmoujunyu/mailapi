"""Durable financial access events; never store passwords or bank details."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import sqlite3

from .auth_storage import ensure_private_directory
from .site_accounts import SiteAccountError
from .web_security import client_ip


SCHEMA = """
CREATE TABLE IF NOT EXISTS finance_access_audit (
    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, actor_id TEXT NOT NULL,
    actor_name TEXT NOT NULL, ip TEXT NOT NULL, action TEXT NOT NULL,
    target_id TEXT NOT NULL, outcome TEXT NOT NULL, metadata_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_finance_access_audit_time ON finance_access_audit(created_at,id);
"""


class FinanceAudit:
    def __init__(self, directory):
        # Share the workspace database, already covered by its encrypted backups.
        self.path = ensure_private_directory(directory) / "test_features.sqlite3"

    def _connect(self):
        # Defer database creation until an actual financial access is audited.
        # A production deployment with the workspace disabled stays unchanged.
        descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
        finally:
            os.close(descriptor)
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.executescript(SCHEMA)
        except BaseException:
            db.close()
            raise
        return db

    def record(self, request, action, target_id="", *, outcome="authorized", **metadata):
        if set(metadata) - {"report", "format", "scope", "count", "fields", "reason"}:
            raise ValueError("Unsafe financial audit metadata")
        actor = getattr(request.state, "site_actor", None) or request.state.site_user
        values = (secrets.token_hex(16), datetime.now(timezone.utc).isoformat(),
                  actor["id"], actor["username"], client_ip(request.scope), action,
                  target_id, outcome, json.dumps(metadata, ensure_ascii=False))
        try:
            with closing(self._connect()) as db, db:
                db.execute("INSERT INTO finance_access_audit VALUES (?,?,?,?,?,?,?,?,?)", values)
        except (sqlite3.Error, OSError):
            raise SiteAccountError("无法记录财务安全审计，请稍后重试", 503,
                                   code="finance_audit_unavailable") from None


def install_finance_audit(app, directory):
    if not getattr(app.state, "finance_audit", None):
        app.state.finance_audit = FinanceAudit(Path(directory))
