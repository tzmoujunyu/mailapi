import atexit
import base64
import glob
import hashlib
import html
import http.server
import json
import logging
import os
import secrets
import re
import shutil
import sqlite3
import threading
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from functools import partial
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, List, Optional

import jwt
import httplib2
from google.auth.exceptions import RefreshError
from google_auth_httplib2 import AuthorizedHttp
from requests.exceptions import ConnectionError as RequestsConnectionError, Timeout as RequestsTimeout
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from fastapi import FastAPI, Query, Request as FastAPIRequest, UploadFile, File
from fastapi.responses import (
    FileResponse,
    Response,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from typing import TypedDict

from .mail_messages import (
    IncomingMail,
    extract_mail_result,
    extract_verification_code as extract_code_from_mail,
    normalize_mail_conditions,
)
from .mail_providers.outlook import (
    OutlookAPIError,
    OutlookAuthorization,
    OutlookAuthorizationRequired,
    OutlookConfigurationError,
    OutlookMailbox,
    fetch_outlook_profile,
    load_outlook_settings as parse_outlook_settings,
    outlook_incoming_mail,
)
from .mail_providers.retry import mail_retry_reason
from .google_oauth_callback import (
    GoogleCallbackLink,
    GoogleCallbackLinkError,
    authorization_response_for_redirect,
    parse_google_callback_link,
)
from .codex_oauth_callback import (
    CodexCallbackLinkError,
    parse_codex_callback_link,
    validate_codex_account_email,
)
from .auth_storage import (
    archive_auth_file,
    ensure_private_directory,
    files_are_identical,
    migrate_auth_file,
    secure_auth_file,
    unique_archive_path,
)
from .account_credentials import ACCOUNT_FIELDS, AccountCredentialStore, AccountRestoreError
from .credential_crypto import CredentialCryptoError, CredentialKeyring
from .oauth_files import OAuthFiles, codex_token_version
from .oauth_clients import gmail_token_info, load_clients
from .mail_retention import retain_mail_records
from .log_privacy import error_diagnostic, redact_log_text, safe_traceback
from .login_audit import LoginAuditMiddleware, configure_login_audit
from .console_page import prepare_console
from .user_preview import READ_ONLY, establish_preview, is_preview, mail_metadata, reject_write_or_secret, scoped_url
from .configuration import dotenv_entries
from .workspace_config import workspace_enabled
from .auth_artifact_versions import AuthArtifactVersionStore
from .gpt_history import SOURCE_LABELS, describe_change
from .subscription_dates import public_subscription, read_subscription_claims
from .account_passwords import (
    AccountPasswordError,
    AccountPasswordStore,
    normalize_totp_secret,
    generate_totp_code,
)
from .coding_plan_quota import CodingPlanQuotaCache
from .codex_quota_schedule import CodexQuotaSchedule
from .resource_accounts import ResourceStore, ResourceStoreError
from .site_accounts import ADMIN_ROLES, SiteAccountError
from .site_database import DATABASE_NAME, LEGACY_NAME, open_site_accounts
from .accounts import SESSION_COOKIE, create_account_router, read_payload, themed_page
from .account_security import SESSION_DEVICE, device_labels
from .group_gpt_pools import GroupGPTPools, copy_group_pools
from .group_gpt_routes import authorized_group_pool, create_group_gpt_router, visible_groups
from .account_codex_oauth import AccountCodexOAuth, create_account_codex_oauth_router, manual_callback_html
from .group_mail_pools import GroupMailService, group_member_allowed
from .codex_tip_content import MAX_IMAGE_BYTES, image_directory, image_file, legacy_blocks, validate_blocks
from .content_uploads import save_content_upload
from .web_security import BodyLimitMiddleware, ProxyIngress, SecurityHeadersMiddleware, UICompressionMiddleware, same_origin
from .resource_database import DATABASE_NAME as RESOURCE_DATABASE_NAME, SECRET_DIRECTORY as RESOURCE_SECRET_DIRECTORY
from .resource_database import FIELDS as RESOURCE_POOLS, ResourceDatabase


def load_dotenv_file(path: str | Path = ".env") -> None:
    try:
        for key, value in dotenv_entries(path):
            os.environ.setdefault(key, value)
    except (OSError, UnicodeError) as error:
        print(f".env 加载失败：{error}")


BASE_DIR = Path(__file__).resolve().parents[1]
APP_MODE = os.getenv("MAILAPI_MODE", "test").strip().lower()
if APP_MODE not in {"test", "production"}:
    raise RuntimeError("MAILAPI_MODE 必须是 test 或 production")
IS_TEST = APP_MODE == "test"
STATIC_DIR = BASE_DIR / "mailapi_shared" / "static"
load_dotenv_file(BASE_DIR / (".env.test" if IS_TEST else ".env"))
WORKSPACE_ENABLED = workspace_enabled()
APP_PORT = int(os.getenv("TEST_PORT" if IS_TEST else "PORT", "8001" if IS_TEST else "8000"))
TEST_PORT = APP_PORT if IS_TEST else 8001

CHECK_INTERVAL_SECONDS = 3
MAX_POLL_RESULTS = 100
MAX_HISTORY_RECORDS = 30
MAIL_HISTORY_RETENTION_SECONDS = 24 * 60 * 60
MAIL_HISTORY_SWEEP_SECONDS = 5 * 60
SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]
_production_data = (BASE_DIR / "runtime").resolve()


def _setting(name: str, test_name: Optional[str] = None, default: str = "") -> str:
    key = test_name if IS_TEST and test_name else name
    value = os.getenv(key, default)
    return str(value).strip() if value is not None else ""


APP_HOST = _setting(
    "MAILAPI_HOST",
    "TEST_HOST",
    "127.0.0.1",
)


def _parse_bool(value: str, default: bool = False) -> bool:
    if not value:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _validate_configured_test_data(path: Path) -> Path:
    default_data = _production_data / "test"
    if _production_data.is_relative_to(path) or (
        _production_data in path.parents
        and path != default_data
        and default_data not in path.parents
    ):
        raise RuntimeError("TEST_DATA_DIR 必须使用 runtime/test 或正式 runtime 以外的独立目录")
    # Read the directory setting without loading production credentials into the test environment.
    configured_roots = [os.getenv("MAILAPI_DATA_DIR")]
    configured_roots.extend(value for key, value in dotenv_entries(BASE_DIR / ".env") if key == "MAILAPI_DATA_DIR")
    for configured in configured_roots:
        if configured is None:
            continue
        root = (BASE_DIR / Path(configured).expanduser()).resolve()
        if root != _production_data and (path.is_relative_to(root) or root.is_relative_to(path)):
            raise RuntimeError("TEST_DATA_DIR 不能与正式 MAILAPI_DATA_DIR 重叠")
    for entry in path.rglob("*"):
        if entry.is_symlink() and not entry.resolve().is_relative_to(path):
            raise RuntimeError("TEST_DATA_DIR 含有指向目录外的符号链接")
    return path


def _snapshot_ignore(directory: str, names: List[str]) -> set[str]:
    path = Path(directory)
    ignored = {name for name in names if (path / name).is_symlink()}
    if path == _production_data:
        ignored.update({"test", LEGACY_NAME, DATABASE_NAME, DATABASE_NAME + "-journal",
                        DATABASE_NAME + "-wal", DATABASE_NAME + "-shm",
                        "test_features.sqlite3", "test_features.sqlite3-journal",
                        "test_features.sqlite3-wal", "test_features.sqlite3-shm", "finance_files",
                        "account_credentials.restore.key",
                        "group_gpt_pools",
                        RESOURCE_DATABASE_NAME, RESOURCE_DATABASE_NAME + "-journal",
                        RESOURCE_DATABASE_NAME + "-wal", RESOURCE_DATABASE_NAME + "-shm",
                        RESOURCE_SECRET_DIRECTORY})
    return ignored


def _copy_site_accounts_snapshot(source: Path, destination: Path, source_config: Dict[str, str]) -> None:
    """Copy website accounts and group grants without carrying live sessions into test mode."""
    configured_backend = os.getenv("MAILAPI_SITE_ACCOUNTS_BACKEND", source_config.get("MAILAPI_SITE_ACCOUNTS_BACKEND", "json")).strip()
    source_db = source / DATABASE_NAME
    source_json = source / LEGACY_NAME
    if configured_backend == "sqlite" and source_db.is_file():
        backend = "sqlite"
    elif configured_backend == "json" and source_json.is_file():
        backend = "json"
    elif source_db.is_file():
        backend = "sqlite"
    elif source_json.is_file():
        backend = "json"
    else:
        return

    os.environ.setdefault("TEST_SITE_ACCOUNTS_BACKEND", backend)
    target = destination / (DATABASE_NAME if backend == "sqlite" else LEGACY_NAME)
    if backend == "json":
        snapshot = json.loads(source_json.read_text(encoding="utf-8"))
        if not isinstance(snapshot, dict):
            raise RuntimeError("正式网站账户快照格式无效")
        snapshot["sessions"] = {}
        target.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(target, 0o600)
        return

    with sqlite3.connect(source_db) as source_db_connection, sqlite3.connect(target) as target_db_connection:
        source_db_connection.backup(target_db_connection)
        target_db_connection.execute("DELETE FROM sessions")
        target_db_connection.commit()
    os.chmod(target, 0o600)


def _copy_production_snapshot(destination: Path) -> None:
    if not _production_data.is_dir():
        os.chmod(destination, 0o700)
        return
    source_config = dict(dotenv_entries(BASE_DIR / ".env"))
    use_database = os.getenv("MAILAPI_RESOURCE_BACKEND", source_config.get("MAILAPI_RESOURCE_BACKEND", "json")).strip() == "sqlite"

    def ignore(directory, names):
        ignored = _snapshot_ignore(directory, names)
        if use_database and Path(directory) == _production_data:
            ignored.update(RESOURCE_POOLS)
        return ignored

    shutil.copytree(_production_data, destination, dirs_exist_ok=True, ignore=ignore)
    _copy_site_accounts_snapshot(_production_data, destination, source_config)
    if (_production_data / 'group_gpt_pools').is_dir():
        source_key = os.getenv('MAILAPI_CREDENTIAL_KEY_FILE', source_config.get('MAILAPI_CREDENTIAL_KEY_FILE', ''))
        reader = CredentialKeyring(source_key, data_dirs=(_production_data, destination), production=True) if source_key else None
        copy_group_pools(_production_data, destination, reader_keyring=reader)
    if use_database:
        ResourceDatabase(_production_data).export_json(destination, include_restore_points=False)
    os.chmod(destination, 0o700)


def _prepare_test_data() -> tuple[Optional[tempfile.TemporaryDirectory], Path, bool]:
    configured = os.getenv("TEST_DATA_DIR", "").strip()
    if configured:
        path = Path(os.path.abspath(os.path.expanduser(configured)))
        _validate_configured_test_data(path.resolve())
        path.mkdir(parents=True, exist_ok=True)
        if _parse_bool(os.getenv("TEST_SNAPSHOT_FROM_PRODUCTION", "")) and not any(path.iterdir()):
            _copy_production_snapshot(path)
        return None, path, False

    if os.getenv("TEST_CREDENTIAL_KEY_FILE") or _parse_bool(os.getenv("TEST_OAUTH_ENCRYPTION", "")):
        raise RuntimeError("凭据加密须显式指定独立的 TEST_DATA_DIR")

    if os.getenv("MAILAPI_CREDENTIAL_KEY_FILE") or any(
        key == "MAILAPI_CREDENTIAL_KEY_FILE" and value for key, value in dotenv_entries(BASE_DIR / ".env")
    ):
        raise RuntimeError("正式资源已启用加密，请为测试版指定独立的 TEST_DATA_DIR")

    owner = tempfile.TemporaryDirectory(prefix="mailapi-test-")
    path = Path(owner.name)
    _copy_production_snapshot(path)
    os.chmod(path, 0o700)
    return owner, path, True


if IS_TEST:
    _TEST_DATA_OWNER, _test_data, TEST_DATA_EPHEMERAL = _prepare_test_data()
    DATA_DIR = str(_test_data)
    TEST_DATA_SOURCE = str(_production_data)
else:
    _TEST_DATA_OWNER = None
    TEST_DATA_EPHEMERAL = False
    TEST_DATA_SOURCE = str(_production_data)
    configured_data = Path(os.getenv("MAILAPI_DATA_DIR", "runtime")).expanduser()
    DATA_DIR = str(configured_data if configured_data.is_absolute() else BASE_DIR / configured_data)


def _cleanup_test_data() -> None:
    if _TEST_DATA_OWNER is not None:
        _TEST_DATA_OWNER.cleanup()


atexit.register(_cleanup_test_data)
EXTERNAL_WATCHERS = _parse_bool(
    os.getenv("TEST_EXTERNAL_WATCHERS" if IS_TEST else "MAILAPI_EXTERNAL_WATCHERS", ""),
    default=not IS_TEST,
)
# Compatibility name retained for the test-version integration checks.
TEST_EXTERNAL_WATCHERS = EXTERNAL_WATCHERS
SITE_BACKEND = _setting("MAILAPI_SITE_ACCOUNTS_BACKEND", "TEST_SITE_ACCOUNTS_BACKEND", "json")
RESOURCE_BACKEND = _setting("MAILAPI_RESOURCE_BACKEND", "TEST_RESOURCE_BACKEND", "json")
KEY_FILE = _setting("MAILAPI_CREDENTIAL_KEY_FILE", "TEST_CREDENTIAL_KEY_FILE")
CREDENTIAL_KEYRING = None
if KEY_FILE:
    if SITE_BACKEND != "sqlite" or RESOURCE_BACKEND != "sqlite":
        raise RuntimeError("凭据加密须启用两个 SQLite 后端")
    if IS_TEST and EXTERNAL_WATCHERS:
        raise RuntimeError("凭据加密测试须关闭外部监听")
    CREDENTIAL_KEYRING = CredentialKeyring(KEY_FILE, data_dirs=(Path(DATA_DIR), _production_data), production=not IS_TEST)
OAUTH_ENCRYPTED = _parse_bool(_setting("MAILAPI_OAUTH_ENCRYPTION", "TEST_OAUTH_ENCRYPTION"))
if OAUTH_ENCRYPTED and not CREDENTIAL_KEYRING:
    raise RuntimeError("加密 OAuth 授权须配置对应环境的凭据密钥")
if OAUTH_ENCRYPTED:
    DATA_DIR = str(Path(DATA_DIR).resolve())
OAUTH_FILES = OAuthFiles(DATA_DIR, CREDENTIAL_KEYRING) if OAUTH_ENCRYPTED else None
CLIENTS_ENCRYPTED = _parse_bool(_setting("MAILAPI_OAUTH_CLIENTS_ENCRYPTED", "TEST_OAUTH_CLIENTS_ENCRYPTED"))
if CLIENTS_ENCRYPTED and not OAUTH_FILES:
    raise RuntimeError("集中 OAuth 客户端配置需要启用 OAuth 文件加密")
OAUTH_CLIENTS = load_clients(OAUTH_FILES) if CLIENTS_ENCRYPTED else None
EXTERNAL_WATCHERS_DISABLED_STATUS = (
    "测试模式：未启动外部监听" if IS_TEST else "外部监听未启用"
)
HISTORY_DIR = os.path.join(DATA_DIR, "history")
HISTORY_ID_DIR = os.path.join(DATA_DIR, "history_id")
CODEX_AUTH_DIR = os.path.join(DATA_DIR, "codex_auth")
CODEX_AUTH_BACKUP_DIR = os.path.join(CODEX_AUTH_DIR, "backups")
LEGACY_CODEX_AUTH_FILE = os.path.join(DATA_DIR, "codex_auth.json")
CODEX_ACCOUNTS_FILE = os.path.join(DATA_DIR, "codex_accounts.json")
GMAIL_ACCOUNTS_FILE = os.path.join(DATA_DIR, "gmail_accounts.json")
GPT_PASSWORDS_FILE = os.path.join(DATA_DIR, "gpt_passwords.json")
TOTP_SECRETS_FILE = os.path.join(DATA_DIR, "totp_secrets.json")
GMAIL_TOKEN_DIR = os.path.join(DATA_DIR, "gmail_tokens")
GMAIL_TOKEN_BACKUP_DIR = os.path.join(GMAIL_TOKEN_DIR, "backups")
OUTLOOK_TOKEN_DIR = os.path.join(DATA_DIR, "outlook_tokens")
MAIL_FILTERS_FILE = os.path.join(DATA_DIR, "mail_filters.json")
CODING_PLANS_FILE = os.path.join(DATA_DIR, "coding_plans.json")
RELAY_ACCOUNTS_FILE = os.path.join(DATA_DIR, "relay_accounts.json")
CODEX_TIPS_FILE = os.path.join(DATA_DIR, "codex_tips.json")
AUTH_ARTIFACT_VERSIONS_FILE = os.path.join(DATA_DIR, "auth_artifact_versions.json")
AUTH_ARTIFACT_ARCHIVE_DIR = os.path.join(DATA_DIR, "auth_artifact_versions")
AUTH_ARTIFACT_CLEANUP = _parse_bool(
    _setting("MAILAPI_AUTH_ARTIFACT_CLEANUP", "TEST_AUTH_ARTIFACT_CLEANUP")
)
AUTH_ARTIFACT_KEEP_HISTORY = int(
    _setting("MAILAPI_AUTH_ARTIFACT_KEEP_HISTORY", "TEST_AUTH_ARTIFACT_KEEP_HISTORY", "5") or "5"
)
AUTH_ARTIFACT_MAX_AGE_DAYS = int(
    _setting("MAILAPI_AUTH_ARTIFACT_MAX_AGE_DAYS", "TEST_AUTH_ARTIFACT_MAX_AGE_DAYS", "30") or "30"
)
if AUTH_ARTIFACT_CLEANUP and not OAUTH_FILES:
    raise RuntimeError("授权归档清理须启用 OAuth 加密存储")
OUTLOOK_POLL_INTERVAL_SECONDS = int(os.getenv("OUTLOOK_POLL_INTERVAL_SECONDS", "3"))
OUTLOOK_CATCHUP_LIMIT = int(os.getenv("OUTLOOK_CATCHUP_LIMIT", "30"))
ERROR_LOG_DIR = os.path.join(DATA_DIR, "logs")
ERROR_LOG_FILE = os.path.join(ERROR_LOG_DIR, "errors.log")
ERROR_LOG_MAX_BYTES = int(os.getenv("ERROR_LOG_MAX_BYTES", str(5 * 1024 * 1024)))
ERROR_LOG_BACKUP_COUNT = int(os.getenv("ERROR_LOG_BACKUP_COUNT", "5"))
GMAIL_AUTH_FALLBACK = os.getenv("GMAIL_AUTH_FALLBACK", "auto").strip().lower()
GMAIL_OAUTH_REDIRECT_BASE = _setting(
    "GMAIL_OAUTH_REDIRECT_BASE",
    "TEST_GMAIL_OAUTH_REDIRECT_BASE",
    f"http://localhost:{APP_PORT}",
).rstrip("/")
APP_BASE_URL = _setting("APP_BASE_URL", "TEST_APP_BASE_URL", GMAIL_OAUTH_REDIRECT_BASE).rstrip("/")
CODEX_ISSUER = os.getenv("CODEX_ISSUER", "https://auth.openai.com").rstrip("/")
CODEX_OAUTH_REDIRECT_BASE = _setting(
    "CODEX_OAUTH_REDIRECT_BASE",
    "TEST_CODEX_OAUTH_REDIRECT_BASE",
    "http://localhost:1455",
).rstrip("/")
CODEX_LOGIN_ADDR = _setting(
    "CODEX_LOGIN_ADDR",
    "TEST_CODEX_LOGIN_ADDR",
    urllib.parse.urlparse(CODEX_OAUTH_REDIRECT_BASE).netloc or "localhost:1455",
)
CODEX_USAGE_BASE_URL = os.getenv("CODEX_USAGE_BASE_URL", "https://chatgpt.com").rstrip("/")
CODEX_CLIENT_ID = os.getenv("CODEX_CLIENT_ID", "app_EMoamEEZ73f0CkXaXp7hrann").strip()
CODEX_OAUTH_TOKEN_URL = os.getenv("CODEX_OAUTH_TOKEN_URL", f"{CODEX_ISSUER}/oauth/token").strip()
CODEX_REFRESH_TOKEN_URL = os.getenv("CODEX_REFRESH_TOKEN_URL", CODEX_OAUTH_TOKEN_URL).strip()
CODEX_HTTP_TIMEOUT_SECONDS = int(os.getenv("CODEX_HTTP_TIMEOUT_SECONDS", "30"))
CODEX_SIGNING_KEYS = jwt.PyJWKClient(f"{CODEX_ISSUER}/.well-known/jwks.json", timeout=10)
CODEX_RESET_CREDITS_REFRESH_INTERVAL_SECONDS = int(os.getenv("CODEX_RESET_CREDITS_REFRESH_INTERVAL_SECONDS", "7200"))
AUTH_REMINDER_EVERY = int(os.getenv("AUTH_REMINDER_EVERY", "10"))
CODEX_EXHAUSTED_USED_PERCENT = 99.9
GOOGLE_OAUTH_TRANSPORT_LOCK = threading.Lock()
HISTORY_LOCK = threading.Lock()
AUTH_SESSION_LOCK = threading.Lock()
OUTLOOK_AUTH_SESSION_LOCK = threading.Lock()
CODEX_ACCOUNTS_LOCK = threading.RLock()
CODEX_QUOTA_SCHEDULE = CodexQuotaSchedule()
CODEX_AUTH_SESSION_LOCK = threading.Lock()
CODEX_LOGIN_SERVER_LOCK = threading.Lock()
CODEX_LOGIN_SERVER: Optional[http.server.ThreadingHTTPServer] = None
MAIL_ACCOUNTS_LOCK = threading.RLock()
MAIL_WATCHERS_LOCK = threading.Lock()
ERROR_LOGGER = logging.getLogger(f"mailapi.{APP_MODE}.errors")
OPENAI_CODE_SENDERS = {
    item.strip().lower()
    for item in os.getenv(
        "OPENAI_CODE_SENDERS",
        "noreply@tm.openai.com,noreply@tm1.openai.com",
    ).split(",")
    if item.strip()
}
GMAIL_SENDER_QUERY = " OR ".join(sorted(OPENAI_CODE_SENDERS))
SEARCH_QUERY = (
    f"is:unread from:({GMAIL_SENDER_QUERY}) "
    '(subject:(ChatGPT OR OpenAI OR temporary OR login OR 验证码 OR 登录代码 OR "verification code") '
    'OR "ChatGPT" OR "OpenAI")'
)

class AccountConfig(TypedDict, total=False):
    name: str
    email: str
    provider: str
    token_file: str
    credential_file: str
    enabled: bool
    resource_id: str
    listed: bool
    note: str


app = FastAPI(title="MailAPI 测试版" if IS_TEST else "MailAPI", debug=False,
              docs_url="/docs" if IS_TEST else None,
              redoc_url="/redoc" if IS_TEST else None,
              openapi_url="/openapi.json" if IS_TEST else None)
app.add_middleware(BodyLimitMiddleware)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def should_use_console_auth() -> bool:
    return GMAIL_AUTH_FALLBACK == "console"


AUTH_SESSIONS: Dict[str, Dict[str, object]] = {}


class GmailAuthCancelled(Exception):
    pass


def oauth_callback_url(account_name: str) -> str:
    return f"{GMAIL_OAUTH_REDIRECT_BASE}/"


def gmail_oauth_flow(cfg):
    if OAUTH_CLIENTS:
        return InstalledAppFlow.from_client_config(OAUTH_CLIENTS["google"], SCOPES)
    return InstalledAppFlow.from_client_secrets_file(cfg["credential_file"], SCOPES)


def load_outlook_settings(default_redirect_uri=""):
    config = OAUTH_CLIENTS["outlook"] if OAUTH_CLIENTS else None
    return parse_outlook_settings(default_redirect_uri, config=config)


def create_auth_session(
    cfg: AccountConfig,
    managed: bool = False,
    stop_event: Optional[threading.Event] = None,
) -> Dict[str, object]:
    flow = gmail_oauth_flow(cfg)
    flow.redirect_uri = oauth_callback_url(cfg["name"])
    auth_url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="select_account consent",
    )
    session = {
        "account_name": cfg["name"],
        "flow": flow,
        "event": threading.Event(),
        "auth_url": auth_url,
        "state": state,
        "credentials": None,
        "error": None,
        "managed": managed,
        "cfg": dict(cfg),
        "completion_lock": threading.Lock(),
    }
    with AUTH_SESSION_LOCK:
        if stop_event is not None and stop_event.is_set():
            raise GmailAuthCancelled
        previous = AUTH_SESSIONS.get(cfg["name"])
        if previous:
            AUTH_SESSIONS.pop(str(previous.get("state") or ""), None)
            previous["cancelled"] = True
            previous_event = previous["event"]
            if isinstance(previous_event, threading.Event):
                previous_event.set()
        AUTH_SESSIONS[cfg["name"]] = session
        AUTH_SESSIONS[state] = session
    return session


def wait_for_auth_session(
    cfg: AccountConfig, session: Dict[str, object], stop_event: threading.Event
) -> Credentials:
    auth_url = str(session["auth_url"])
    event = session["event"]
    if not hasattr(event, "wait"):
        raise RuntimeError("授权会话初始化失败")

    print(f"[{cfg['name']}] 缺少授权 token，请打开以下链接完成 Google 授权：\n{auth_url}")
    print(f"[{cfg['name']}] 授权回调将使用现有 Web 端口：{GMAIL_OAUTH_REDIRECT_BASE}/")
    wait_count = 0
    while not event.wait(CHECK_INTERVAL_SECONDS):
        if stop_event.is_set():
            raise GmailAuthCancelled
        wait_count += 1
        if AUTH_REMINDER_EVERY > 0 and wait_count % AUTH_REMINDER_EVERY == 0:
            print(f"[{cfg['name']}] 仍在等待 Google 授权，请打开以下链接：\n{auth_url}")
        save_state(cfg["name"], {"status": "等待 Google 授权，请查看终端授权链接"})

    if stop_event.is_set() or session.get("cancelled"):
        raise GmailAuthCancelled

    error = session.get("error")
    if error:
        raise RuntimeError(f"Google 授权失败: {error}")

    creds = session.get("credentials")
    if not isinstance(creds, Credentials):
        raise RuntimeError("Google 授权完成但未收到 credentials")
    return creds


def request_gmail_credentials(cfg: AccountConfig, flow: InstalledAppFlow) -> Credentials:
    print(f"[{cfg['name']}] 已设置强制控制台授权，打开链接后将 code 粘贴到终端。")
    return flow.run_console()


def request_gmail_browser_auth(cfg: AccountConfig, stop_event: threading.Event) -> Credentials:
    if stop_event.is_set():
        raise GmailAuthCancelled
    print(f"[{cfg['name']}] 开始浏览器授权：{cfg['email']}（token: {cfg['token_file']}）")
    if should_use_console_auth():
        flow = gmail_oauth_flow(cfg)
        return request_gmail_credentials(cfg, flow)

    session = create_auth_session(cfg, stop_event=stop_event)
    try:
        return wait_for_auth_session(cfg, session, stop_event)
    finally:
        remove_google_auth_session(session)


def is_google_cert_error(detail: str) -> bool:
    return "CERTIFICATE_VERIFY_FAILED" in detail or "self-signed certificate" in detail


def format_google_auth_error(error: Exception) -> str:
    detail = str(error)
    if isinstance(error, (RequestsTimeout, TimeoutError)):
        return "连接 Google 授权服务超时，请检查服务器外网或代理后重试；授权已过期时请重新发起授权。"
    if is_google_cert_error(detail):
        return (
            "HTTPS 证书校验失败。通常是代理、抓包工具或网络网关使用了 Python 不信任的"
            "自签根证书。请先把该根证书加入系统/Python 信任链，或设置 REQUESTS_CA_BUNDLE/"
            f"SSL_CERT_FILE 指向 CA 证书文件（可写入 .env），然后重启程序重新授权。原始错误: {detail}"
        )
    if isinstance(error, RequestsConnectionError):
        return "无法连接 Google 授权服务，请检查服务器外网或代理后重试。"
    return detail


def fetch_google_oauth_token(
    flow: InstalledAppFlow,
    callback: GoogleCallbackLink,
) -> None:
    redirect_uri = str(flow.redirect_uri or "").strip()
    parsed = urllib.parse.urlparse(redirect_uri)
    authorization_response = authorization_response_for_redirect(
        callback,
        redirect_uri,
    )
    if parsed.scheme.lower() != "http":
        flow.fetch_token(authorization_response=authorization_response, timeout=(5, 15))
        return

    if (parsed.hostname or "").lower() not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("Google OAuth 的非本地回调必须使用 HTTPS")

    if not GOOGLE_OAUTH_TRANSPORT_LOCK.acquire(timeout=5):
        raise RuntimeError("Google 授权正在处理中，请稍候重试。")
    try:
        previous = os.environ.get("OAUTHLIB_INSECURE_TRANSPORT")
        os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"
        try:
            flow.fetch_token(authorization_response=authorization_response, timeout=(5, 15))
        finally:
            if previous is None:
                os.environ.pop("OAUTHLIB_INSECURE_TRANSPORT", None)
            else:
                os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = previous
    finally:
        GOOGLE_OAUTH_TRANSPORT_LOCK.release()


def should_reauth_after_google_refresh_error(error: Exception) -> bool:
    if mail_retry_reason(error):
        return False
    detail = str(error).lower()
    return any(
        marker in detail
        for marker in (
            "invalid_grant",
            "token has been expired",
            "revoked",
        )
    )


DEFAULT_ACCOUNTS: List[AccountConfig] = [] if IS_TEST else [
    {
        "name": "account-1",
        "email": "santeekyan0162@gmail.com",
        "provider": "gmail",
        "token_file": os.path.join(GMAIL_TOKEN_DIR, "account-1.json"),
        "credential_file": str(BASE_DIR / "credentials.json"),
        "enabled": True,
    },
    {
        "name": "account-2",
        "email": "janymil722@gmail.com",
        "provider": "gmail",
        "token_file": os.path.join(GMAIL_TOKEN_DIR, "account-2.json"),
        "credential_file": str(BASE_DIR / "credentials.json"),
        "enabled": True,
    },
]


ensure_private_directory(DATA_DIR)
os.makedirs(HISTORY_DIR, exist_ok=True)
os.makedirs(HISTORY_ID_DIR, exist_ok=True)
ensure_private_directory(CODEX_AUTH_DIR)
ensure_private_directory(CODEX_AUTH_BACKUP_DIR)
ensure_private_directory(GMAIL_TOKEN_DIR)
ensure_private_directory(GMAIL_TOKEN_BACKUP_DIR)
ensure_private_directory(OUTLOOK_TOKEN_DIR)
ensure_private_directory(ERROR_LOG_DIR)


def configure_error_logging() -> None:
    if ERROR_LOGGER.handlers:
        return
    ERROR_LOGGER.setLevel(logging.ERROR)
    ERROR_LOGGER.propagate = False
    handler = RotatingFileHandler(
        ERROR_LOG_FILE,
        maxBytes=max(1024, ERROR_LOG_MAX_BYTES),
        backupCount=max(1, ERROR_LOG_BACKUP_COUNT),
        encoding="utf-8",
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s [%(threadName)s] %(message)s")
    )
    ERROR_LOGGER.addHandler(handler)
    try:
        os.chmod(ERROR_LOG_FILE, 0o600)
    except OSError:
        pass


def log_exception(context: str, error: Exception) -> None:
    stack = safe_traceback(error)
    ERROR_LOGGER.error("%s: %s%s", redact_log_text(context), error_diagnostic(error),
                       f" [{stack}]" if stack else "")


configure_error_logging()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def now_ts() -> int:
    return int(time.time())


def base64_url_no_pad(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("utf-8").rstrip("=")


def generate_codex_pkce() -> Dict[str, str]:
    verifier = base64_url_no_pad(secrets.token_bytes(64))
    challenge = base64_url_no_pad(hashlib.sha256(verifier.encode("utf-8")).digest())
    return {"code_verifier": verifier, "code_challenge": challenge}


def generate_codex_state() -> str:
    return base64_url_no_pad(secrets.token_bytes(32))


def codex_oauth_callback_url() -> str:
    return f"{CODEX_OAUTH_REDIRECT_BASE}/auth/callback"


def build_codex_authorize_url(code_challenge: str, state: str) -> str:
    query = {
        "response_type": "code",
        "client_id": CODEX_CLIENT_ID,
        "redirect_uri": codex_oauth_callback_url(),
        "scope": "openid profile email offline_access api.connectors.read api.connectors.invoke",
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "id_token_add_organizations": "true",
        "codex_cli_simplified_flow": "true",
        "state": state,
        "originator": "codex_cli_rs",
    }
    return f"{CODEX_ISSUER}/oauth/authorize?{urllib.parse.urlencode(query)}"


def create_codex_auth_session(
    reason: str, target_account: Optional[Dict[str, Any]] = None,
    actor: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    pkce = generate_codex_pkce()
    state = generate_codex_state()
    target = target_account or {}
    session = {
        "state": state,
        "code_verifier": pkce["code_verifier"],
        "auth_url": build_codex_authorize_url(pkce["code_challenge"], state),
        "reason": reason,
        "target_email": str(target.get("email") or "").strip(),
        "actor": actor,
        "created_at": now_iso(),
    }
    with CODEX_AUTH_SESSION_LOCK:
        CODEX_AUTH_SESSIONS[state] = session
    return session


def exchange_codex_code_for_tokens(code: str, code_verifier: str) -> Dict[str, str]:
    data = urllib.parse.urlencode(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": codex_oauth_callback_url(),
            "client_id": CODEX_CLIENT_ID,
            "code_verifier": code_verifier,
        }
    ).encode("utf-8")
    value = http_json(
        CODEX_OAUTH_TOKEN_URL,
        {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        data=data,
    )
    access_token = str(value.get("access_token") or "").strip()
    id_token = str(value.get("id_token") or "").strip()
    refresh_token = str(value.get("refresh_token") or "").strip()
    if not access_token:
        raise RuntimeError("token 响应缺少 access_token")
    return {
        "access_token": access_token,
        "id_token": id_token,
        "refresh_token": refresh_token,
    }


def codex_auth_payload_from_tokens(tokens: Dict[str, str]) -> Dict[str, Any]:
    payload = {
        "tokens": {
            "access_token": tokens.get("access_token", ""),
            "id_token": tokens.get("id_token", ""),
            "refresh_token": tokens.get("refresh_token", ""),
        },
        "source": "oauth",
        "updated_at": now_iso(),
    }
    record = build_codex_account_record(extract_codex_token_payload(payload))
    payload.update(
        {
            "account_id": record.get("id"),
            "email": record.get("email"),
            "subject": record.get("subject"),
            "chatgpt_account_id": record.get("chatgpt_account_id"),
            "workspace_id": record.get("workspace_id"),
            "chatgpt_plan_type": record.get("chatgpt_plan_type"),
            "access_token_expires_at": record.get("access_token_expires_at"),
        }
    )
    return payload


def codex_auth_identity(payload: Dict[str, Any]) -> str:
    tokens = payload.get("tokens") if isinstance(payload.get("tokens"), dict) else {}
    access_token = str(tokens.get("access_token") or payload.get("access_token") or "").strip()
    identity = (
        str(payload.get("account_id") or "").strip()
        or str(payload.get("chatgpt_account_id") or "").strip()
        or str(payload.get("workspace_id") or "").strip()
        or str(payload.get("email") or "").strip()
        or str(payload.get("subject") or "").strip()
    )
    if identity:
        return identity
    if access_token:
        return f"token-{hashlib.sha256(access_token.encode('utf-8')).hexdigest()[:12]}"
    return "codex_auth"


def safe_codex_auth_filename(payload: Dict[str, Any]) -> str:
    identity = codex_auth_identity(payload)
    name = re.sub(r"[^A-Za-z0-9_.=-]+", "_", identity).strip("._")
    return f"{(name or 'codex_auth')[:160]}.json"


def write_json_atomic(path: str, value: Any) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    temporary = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(temporary, "w", encoding="utf-8") as f:
            os.chmod(temporary, 0o600)
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


def read_oauth_json(path):
    if OAUTH_FILES:
        return OAUTH_FILES.read_json(path)
    with open(path, encoding="utf-8") as source:
        return json.load(source)


def write_oauth_json(path, value):
    if OAUTH_FILES:
        OAUTH_FILES.write_json(path, value)
    else:
        write_json_atomic(path, value)


def gmail_token_json(credentials):
    # The application client secret comes from the encrypted client store on reload.
    return json.loads(credentials.to_json(strip=["client_secret"])) if OAUTH_CLIENTS else json.loads(credentials.to_json())


MAIL_FILTERS_LOCK = threading.Lock()


def default_mail_filters() -> List[Dict[str, Any]]:
    return [{
        "id": "openai",
        "name": "OpenAI 验证码",
        "builtin": True,
        "enabled": True,
        "senders": sorted(OPENAI_CODE_SENDERS),
        "sender_mode": "exact",
        "sender_pattern": "",
        "subject": "",
        "body": "",
        "match_mode": "all",
        "text_mode": "all",
        "code_pattern": r"(?<!\d)(\d{4,8})(?!\d)",
        "extract_type": "code",
        "link_text_pattern": r"(?i)sign\s*in|login|continue|verify",
        "allowed_hosts": [],
    }]


def normalize_mail_filter(value: Any, *, builtin: bool = False) -> Dict[str, Any]:
    item = value if isinstance(value, dict) else {}
    senders = item.get("senders", item.get("sender", []))
    if isinstance(senders, str):
        senders = senders.split(",")
    senders = [str(x).strip().lower() for x in (senders if isinstance(senders, list) else []) if str(x).strip()]
    sender_mode = str(item.get("sender_mode") or "exact").lower()
    if sender_mode not in {"exact", "domain", "regex"}:
        sender_mode = "exact"
    sender_pattern = str(item.get("sender_pattern") or "").strip()
    if len(sender_pattern) > 500:
        raise ValueError("发件人正则最多 500 个字符")
    if sender_mode == "regex":
        if not sender_pattern:
            raise ValueError("正则发件人规则不能为空")
        try:
            re.compile(sender_pattern)
        except re.error as error:
            raise ValueError(f"发件人正则无效：{error}") from error
    elif not senders:
        raise ValueError("至少填写一个发件人邮箱")
    if sender_mode != "regex":
        pattern = r"[^\s@(),:<>]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}" if sender_mode == "exact" else r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"
        if any(not re.fullmatch(pattern, sender) for sender in senders):
            raise ValueError("请填写有效的邮箱地址或域名，不支持搜索表达式")
    name = str(item.get("name") or (senders[0] if senders else "自定义收件箱")).strip()[:120]
    if not name:
        raise ValueError("收件箱名称不能为空")
    code_pattern = str(item.get("code_pattern") or r"(?<!\d)(\d{4,8})(?!\d)").strip()
    if len(code_pattern) > 500:
        raise ValueError("验证码正则最多 500 个字符")
    try:
        re.compile(code_pattern)
    except re.error as error:
        raise ValueError(f"验证码正则无效：{error}") from error
    extract_type = str(item.get("extract_type") or "code").lower()
    if extract_type not in {"code", "link", "auto"}:
        extract_type = "code"
    allowed_hosts = item.get("allowed_hosts", [])
    if isinstance(allowed_hosts, str):
        allowed_hosts = allowed_hosts.split(",")
    allowed_hosts = [str(x).strip().lower() for x in (allowed_hosts if isinstance(allowed_hosts, list) else []) if str(x).strip()]
    if extract_type in {"link", "auto"} and not allowed_hosts:
        raise ValueError("提取登录链接时必须填写允许的链接域名")
    if any(not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host) for host in allowed_hosts):
        raise ValueError("链接白名单请填写完整域名，不含协议、路径或通配符")
    link_text_pattern = str(item.get("link_text_pattern") or r"(?i)sign\s*in|login|continue|verify").strip()[:500]
    try:
        re.compile(link_text_pattern)
    except re.error as error:
        raise ValueError(f"登录按钮文字正则无效：{error}") from error
    conditions = normalize_mail_conditions(item.get("conditions"))
    condition_logic = str(item.get("condition_logic") or item.get("match_mode") or "all").strip().lower()
    if condition_logic not in {"all", "any"}:
        raise ValueError("高级条件关系必须是全部满足或任一满足")
    return {
        "id": str(item.get("id") or secrets.token_hex(8)),
        "name": name,
        "builtin": bool(builtin or item.get("builtin")),
        "enabled": bool(item.get("enabled", True)),
        "senders": senders,
        "sender_mode": sender_mode,
        "sender_pattern": sender_pattern,
        "subject": str(item.get("subject") or "").strip()[:500],
        "body": str(item.get("body") or "").strip()[:500],
        "match_mode": "any" if str(item.get("match_mode") or "all").lower() == "any" else "all",
        "text_mode": "any" if str(item.get("text_mode") or "all").lower() == "any" else "all",
        "conditions": conditions,
        "condition_logic": condition_logic,
        "code_pattern": code_pattern[:500],
        "extract_type": extract_type,
        "link_text_pattern": link_text_pattern,
        "allowed_hosts": allowed_hosts,
    }


def load_mail_filters() -> List[Dict[str, Any]]:
    filters: List[Dict[str, Any]] = []
    try:
        with open(MAIL_FILTERS_FILE, "r", encoding="utf-8") as f:
            payload = json.load(f)
        values = payload.get("items", []) if isinstance(payload, dict) else []
        filters = [normalize_mail_filter(value) for value in values if isinstance(value, dict)]
    except (FileNotFoundError, json.JSONDecodeError, OSError, ValueError):
        filters = []
    builtin = normalize_mail_filter(default_mail_filters()[0], builtin=True)
    filters = [item for item in filters if not item.get("builtin") and item["id"] != "openai"]
    return [builtin] + filters


def save_mail_filters() -> None:
    with MAIL_FILTERS_LOCK:
        write_json_atomic(MAIL_FILTERS_FILE, {"items": [dict(item) for item in MAIL_FILTERS]})


def mail_filter_search_query() -> str:
    # Gmail cannot express arbitrary sender regexes; enforce them after fetching.
    if any(item.get("enabled", True) and item.get("sender_mode") == "regex" for item in MAIL_FILTERS):
        return "is:unread"
    senders = sorted({sender for item in MAIL_FILTERS if item.get("enabled", True) for sender in item.get("senders", [])})
    return f"is:unread from:({' OR '.join(senders)})" if senders else "is:unread"


def migrate_codex_auth_layout() -> None:
    ensure_private_directory(CODEX_AUTH_DIR)
    ensure_private_directory(CODEX_AUTH_BACKUP_DIR)
    if os.path.isfile(LEGACY_CODEX_AUTH_FILE):
        try:
            value = read_oauth_json(LEGACY_CODEX_AUTH_FILE)
            target_name = (
                safe_codex_auth_filename(value)
                if isinstance(value, dict)
                else "legacy-import.json"
            )
            migrate_auth_file(
                LEGACY_CODEX_AUTH_FILE,
                os.path.join(CODEX_AUTH_DIR, target_name),
                CODEX_AUTH_BACKUP_DIR,
                storage=OAUTH_FILES,
            )
        except Exception as error:  # noqa: BLE001
            if OAUTH_FILES:
                raise
            log_exception("迁移旧 Codex auth 文件", error)
            archive_auth_file(LEGACY_CODEX_AUTH_FILE, CODEX_AUTH_BACKUP_DIR)

    for backup in glob.glob(f"{LEGACY_CODEX_AUTH_FILE}.bak.*"):
        archive_auth_file(backup, CODEX_AUTH_BACKUP_DIR, storage=OAUTH_FILES)
    for filename in os.listdir(CODEX_AUTH_DIR):
        path = os.path.join(CODEX_AUTH_DIR, filename)
        if os.path.isfile(path) and filename.endswith(".json"):
            secure_auth_file(path)


def save_codex_record_auth_file(record: Dict[str, Any], *, previous_token=None) -> None:
    token = record.get("token") if isinstance(record.get("token"), dict) else {}
    payload = {
        "tokens": {
            "access_token": token.get("access_token") or "",
            "id_token": token.get("id_token") or "",
            "refresh_token": token.get("refresh_token") or "",
        },
        "source": "refresh",
        "updated_at": now_iso(),
        "account_id": record.get("id"),
        "email": record.get("email"),
        "subject": record.get("subject"),
        "chatgpt_account_id": record.get("chatgpt_account_id"),
        "workspace_id": record.get("workspace_id"),
        "chatgpt_plan_type": record.get("chatgpt_plan_type"),
        "access_token_expires_at": record.get("access_token_expires_at"),
    }
    if previous_token is not None:
        # A rotated token must survive a crash between the file write and the database commit.
        payload["refresh_of"] = codex_token_version(previous_token)
        payload["auth_revision"] = record.get("auth_revision", "")
    path = os.path.join(CODEX_AUTH_DIR, safe_codex_auth_filename(payload))
    AUTH_ARTIFACT_VERSIONS.write_json(
        path,
        payload,
        provider="codex",
        resource_id=record.get("id") or record.get("email") or "unknown",
        source=str(payload.get("source") or "refresh"),
        writer=write_json_atomic,
    )


def delete_codex_record_auth_files(record: Dict[str, Any], *, strict: bool = False) -> None:
    paths = []
    if os.path.isdir(CODEX_AUTH_DIR):
        paths.extend(
            os.path.join(CODEX_AUTH_DIR, name)
            for name in os.listdir(CODEX_AUTH_DIR)
            if name.endswith(".json")
        )
    record_id = str(record.get("id") or "")
    record_email = str(record.get("email") or "")
    record_workspace = str(record.get("workspace_id") or "")
    for path in paths:
        try:
            payload = read_oauth_json(path)
            if not isinstance(payload, dict):
                continue
            same_id = str(payload.get("account_id") or "") == record_id
            same_account = (
                record_email
                and str(payload.get("email") or "") == record_email
                and str(payload.get("workspace_id") or "") == record_workspace
            )
            if same_id or same_account:
                os.remove(path)
        except FileNotFoundError:
            continue
        except Exception as e:  # noqa: BLE001
            if isinstance(e, CredentialCryptoError) or (strict and isinstance(e, OSError)):
                raise
            log_exception(f"删除 Codex auth 文件 {path}", e)
            print(f"Codex auth 文件删除失败：{error_diagnostic(e)}")


def load_codex_auth_files() -> List[Dict[str, Any]]:
    entries = []
    paths = []
    if os.path.isdir(CODEX_AUTH_DIR):
        for filename in sorted(os.listdir(CODEX_AUTH_DIR)):
            if filename.endswith(".json"):
                paths.append(os.path.join(CODEX_AUTH_DIR, filename))

    for path in paths:
        try:
            value = read_oauth_json(path)
            items = value if isinstance(value, list) else [value]
            for item in items:
                if isinstance(item, dict):
                    entries.append((os.path.getmtime(path), path, item))
        except Exception as e:  # noqa: BLE001
            if OAUTH_FILES:
                raise
            log_exception(f"加载 Codex auth 文件 {path}", e)
            print(f"Codex auth 文件加载失败：{error_diagnostic(e)}")

    deduped: Dict[str, Dict[str, Any]] = {}
    for _, path, payload in sorted(entries, key=lambda item: item[0]):
        key = codex_auth_identity(payload) or path
        deduped[key] = payload
    return list(deduped.values())


def import_codex_auth_file(
    refresh_snapshot: bool = False, overwrite_existing_tokens: bool = True
) -> List[Dict[str, Any]]:
    imported: List[Dict[str, Any]] = []
    for payload in load_codex_auth_files():
        imported.extend(
            import_codex_auth_json(
                json.dumps(payload),
                refresh_snapshot=refresh_snapshot,
                overwrite_existing_tokens=overwrite_existing_tokens,
            )
        )
    return imported


def complete_codex_oauth_callback(code: str, state: str) -> List[Dict[str, Any]]:
    with CODEX_AUTH_SESSION_LOCK:
        session = CODEX_AUTH_SESSIONS.pop(state, None)
    if not session:
        raise RuntimeError("Codex 授权会话不存在或已过期，请重新点击导入/刷新")

    tokens = exchange_codex_code_for_tokens(code, str(session["code_verifier"]))
    payload = codex_auth_payload_from_tokens(tokens)
    validate_codex_account_email(
        str(session.get("target_email") or ""),
        str(payload.get("email") or ""),
    )
    return import_codex_auth_json(json.dumps(payload), refresh_snapshot=True,
                                  actor=session.get("actor"), save_auth=True)


def decode_jwt_claims(token: str) -> Dict[str, Any]:
    parts = token.split(".")
    if len(parts) < 2:
        return {}
    payload = parts[1]
    payload += "=" * (-len(payload) % 4)
    try:
        decoded = base64.urlsafe_b64decode(payload.encode("utf-8"))
        value = json.loads(decoded.decode("utf-8"))
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def normalize_scoped_identity_value(value: Optional[str], marker: str) -> Optional[str]:
    raw = (value or "").strip()
    if not raw:
        return None

    scoped = raw.rsplit("::", 1)[-1]
    for segment in scoped.split("|"):
        segment = segment.strip()
        if segment.startswith(marker):
            found = segment[len(marker) :].strip()
            if found:
                return found

    if "::" in raw or "|" in raw or "=" in raw or raw.startswith("import-sub-"):
        return None
    return raw


def normalize_chatgpt_account_id(value: Optional[str]) -> Optional[str]:
    return normalize_scoped_identity_value(value, "cgpt=")


def normalize_workspace_id(value: Optional[str]) -> Optional[str]:
    return normalize_scoped_identity_value(value, "ws=")


def extract_auth_claims(claims: Dict[str, Any]) -> Dict[str, Any]:
    auth = claims.get("https://api.openai.com/auth")
    return auth if isinstance(auth, dict) else {}


def extract_chatgpt_account_id_from_token(token: str) -> Optional[str]:
    claims = decode_jwt_claims(token)
    direct = normalize_chatgpt_account_id(str(claims.get("chatgpt_account_id", "") or ""))
    if direct:
        return direct
    auth = extract_auth_claims(claims)
    return normalize_chatgpt_account_id(str(auth.get("chatgpt_account_id", "") or ""))


def extract_workspace_id_from_token(token: str) -> Optional[str]:
    claims = decode_jwt_claims(token)
    for key in ("workspace_id", "chatgpt_account_id", "organization_id", "org_id"):
        found = normalize_workspace_id(str(claims.get(key, "") or ""))
        if found:
            return found

    auth = extract_auth_claims(claims)
    orgs = auth.get("organizations")
    if isinstance(orgs, list):
        default_org = next(
            (item for item in orgs if isinstance(item, dict) and item.get("is_default")),
            None,
        )
        for item in (default_org, orgs[0] if orgs else None):
            if isinstance(item, dict):
                found = normalize_workspace_id(str(item.get("id", "") or ""))
                if found:
                    return found

    for key in ("workspace_id", "chatgpt_account_id", "organization_id", "org_id"):
        found = normalize_workspace_id(str(auth.get(key, "") or ""))
        if found:
            return found
    return None


def extract_plan_type_from_claims(claims: Dict[str, Any]) -> Optional[str]:
    auth = extract_auth_claims(claims)
    raw = str(auth.get("chatgpt_plan_type", "") or "").strip().lower()
    return raw or None


def extract_token_exp(token: str) -> Optional[int]:
    exp = decode_jwt_claims(token).get("exp")
    return exp if isinstance(exp, int) else None


def optional_string_any(sources: List[tuple]) -> Optional[str]:
    for source, key in sources:
        if not isinstance(source, dict):
            continue
        value = source.get(key)
        if isinstance(value, str):
            value = value.strip()
            if value:
                return value
    return None


def required_string_any(sources: List[tuple], label: str) -> str:
    value = optional_string_any(sources)
    if not value:
        raise ValueError(f"缺少 {label}")
    return value


def parse_codex_auth_items(raw_text: str) -> List[Dict[str, Any]]:
    value = json.loads(raw_text)
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if not isinstance(value, dict):
        raise ValueError("Codex 授权内容必须是 JSON 对象或数组")

    for key in ("items", "accounts"):
        items = value.get(key)
        if isinstance(items, list):
            return [item for item in items if isinstance(item, dict)]
        if isinstance(items, dict):
            nested = [item for item in items.values() if isinstance(item, dict)]
            if nested:
                return nested
    return [value]


def extract_codex_token_payload(item: Dict[str, Any]) -> Dict[str, str]:
    tokens = item.get("tokens")
    if not isinstance(tokens, dict):
        tokens = item
    user = item.get("user") if isinstance(item.get("user"), dict) else {}

    access_token = required_string_any(
        [
            (tokens, "access_token"),
            (tokens, "accessToken"),
            (item, "access_token"),
            (item, "accessToken"),
        ],
        "access_token/accessToken",
    )
    return {
        "access_token": access_token,
        "id_token": optional_string_any(
            [
                (tokens, "id_token"),
                (tokens, "idToken"),
                (item, "id_token"),
                (item, "idToken"),
            ]
        )
        or "",
        "refresh_token": optional_string_any(
            [
                (tokens, "refresh_token"),
                (tokens, "refreshToken"),
                (item, "refresh_token"),
                (item, "refreshToken"),
            ]
        )
        or "",
        "account_id_hint": optional_string_any(
            [
                (tokens, "account_id"),
                (tokens, "accountId"),
                (item, "account_id"),
                (item, "accountId"),
            ]
        )
        or "",
        "chatgpt_account_id_hint": optional_string_any(
            [
                (tokens, "chatgpt_account_id"),
                (tokens, "chatgptAccountId"),
                (item, "chatgpt_account_id"),
                (item, "chatgptAccountId"),
            ]
        )
        or "",
        "workspace_id_hint": optional_string_any(
            [
                (tokens, "workspace_id"),
                (tokens, "workspaceId"),
                (item, "workspace_id"),
                (item, "workspaceId"),
            ]
        )
        or "",
        "email": optional_string_any([(item, "email"), (user, "email")]) or "",
    }


def token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def build_codex_account_record(
    payload: Dict[str, str], existing: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    access_token = payload["access_token"]
    id_token = payload.get("id_token") or access_token
    access_claims = decode_jwt_claims(access_token)
    id_claims = decode_jwt_claims(id_token)
    claims = id_claims or access_claims

    subject = str(access_claims.get("sub") or claims.get("sub") or "").strip()
    email = (
        payload.get("email")
        or str(claims.get("email") or "").strip()
        or str(access_claims.get("email") or "").strip()
    )
    chatgpt_account_id = (
        normalize_chatgpt_account_id(payload.get("chatgpt_account_id_hint"))
        or extract_chatgpt_account_id_from_token(id_token)
        or extract_chatgpt_account_id_from_token(access_token)
    )
    workspace_id = (
        normalize_workspace_id(payload.get("workspace_id_hint"))
        or extract_workspace_id_from_token(id_token)
        or extract_workspace_id_from_token(access_token)
        or chatgpt_account_id
    )
    plan_type = extract_plan_type_from_claims(access_claims) or extract_plan_type_from_claims(claims)

    if chatgpt_account_id and workspace_id and chatgpt_account_id != workspace_id:
        account_id = f"{chatgpt_account_id}::ws={workspace_id}"
    else:
        account_id = (
            chatgpt_account_id
            or workspace_id
            or payload.get("account_id_hint")
            or subject
            or f"codex-{token_fingerprint(access_token)}"
        )

    now = now_iso()
    previous = existing or {}
    record = {
        "id": previous.get("id") or account_id,
        "label": email or chatgpt_account_id or workspace_id or account_id,
        "email": email,
        "subject": subject,
        "chatgpt_account_id": chatgpt_account_id,
        "workspace_id": workspace_id,
        "chatgpt_plan_type": plan_type,
        "account_id_hint": payload.get("account_id_hint") or "",
        "token": {
            "access_token": access_token,
            "id_token": payload.get("id_token") or "",
            "refresh_token": payload.get("refresh_token") or "",
        },
        "access_token_expires_at": extract_token_exp(access_token),
        "subscription": previous.get("subscription"),
        "usage": previous.get("usage"),
        "status": "已导入",
        "error": previous.get("error"),
        "subscription_error": None,
        "usage_error": None,
        "refresh_error": None,
        "reauth_required": False,
        "created_at": previous.get("created_at") or now,
        "updated_at": now,
        "last_refresh_at": previous.get("last_refresh_at"),
    }
    record["subscription"] = id_token_subscription(record)
    if previous.get("validate_token_identity"):
        record["validate_token_identity"] = True
    if previous.get("auth_revision"):
        record["auth_revision"] = previous["auth_revision"]
    return record


def scoped_codex_identity(access_token, id_token):
    access = decode_jwt_claims(access_token)
    identity = decode_jwt_claims(id_token)
    email = AccountCredentialStore.email_key(identity.get("email"))
    account = extract_chatgpt_account_id_from_token(id_token)
    workspace = extract_workspace_id_from_token(id_token)
    access_workspace = access.get("workspace_id") or extract_auth_claims(access).get("workspace_id")
    if ("@" not in email or not identity.get("sub") or identity["sub"] != access.get("sub")
            or not account or extract_chatgpt_account_id_from_token(access_token) != account
            or not workspace or (access_workspace and normalize_workspace_id(str(access_workspace)) != workspace)):
        raise ValueError("Codex 授权文件的账号或工作区不一致")
    return email, identity["sub"], account, workspace


def verify_scoped_codex_auth(raw_text):
    item = json.loads(raw_text)
    if not isinstance(item, dict):
        raise ValueError("请选择单个 Codex auth.json 文件")
    payload = extract_codex_token_payload(item)
    access, identity, refresh = (payload[field] for field in ("access_token", "id_token", "refresh_token"))
    if not identity or not refresh or not refresh.isascii() or not refresh.isprintable() or " " in refresh:
        raise ValueError("Codex 授权文件须包含完整的访问、身份和刷新令牌")
    for token, audience in ((access, "https://api.openai.com/v1"), (identity, CODEX_CLIENT_ID)):
        key = CODEX_SIGNING_KEYS.get_signing_key_from_jwt(token)
        jwt.decode(token, key.key, algorithms=["RS256"], audience=audience, issuer=CODEX_ISSUER,
                   options={"require": ["exp", "sub"]})
    email, _, _, _ = scoped_codex_identity(access, identity)
    return {"access_token": access, "id_token": identity, "refresh_token": refresh, "email": email}


def normalize_codex_base_url(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    if not base:
        base = "https://chatgpt.com"
    is_chatgpt_host = base.startswith("https://chatgpt.com") or base.startswith(
        "https://chat.openai.com"
    )
    if is_chatgpt_host and "/backend-api" not in base:
        base += "/backend-api"
    return base


def codex_usage_endpoint() -> str:
    base = normalize_codex_base_url(CODEX_USAGE_BASE_URL)
    if "/backend-api" in base:
        return f"{base}/wham/usage"
    return f"{base}/api/codex/usage"


def codex_reset_credits_endpoint() -> str:
    base = normalize_codex_base_url(CODEX_USAGE_BASE_URL)
    return f"{base}/wham/rate-limit-reset-credits" if "/backend-api" in base else f"{base}/api/codex/rate-limit-reset-credits"


def summarize_response_body(body: str) -> str:
    text = body.strip()
    if not text:
        return ""
    try:
        value = json.loads(text)
        if isinstance(value, dict):
            for key in ("message", "detail", "error", "code"):
                found = value.get(key)
                if isinstance(found, str) and found.strip():
                    return found.strip()[:240]
                if isinstance(found, dict):
                    nested = found.get("message") or found.get("code")
                    if isinstance(nested, str) and nested.strip():
                        return nested.strip()[:240]
    except Exception:
        pass
    return " ".join(text.split())[:240]


def response_error_details(headers: Any) -> str:
    details = []
    content_type = headers.get("Content-Type", "")
    if "html" in str(content_type).lower():
        details.append("kind=html")
    for name, label in (
        ("x-request-id", "request_id"),
        ("x-oai-request-id", "request_id"),
        ("cf-ray", "cf_ray"),
        ("x-openai-authorization-error", "auth_error"),
    ):
        value = headers.get(name)
        if value:
            details.append(f"{label}={value}")
    return f" [{', '.join(details)}]" if details else ""


def http_json(url: str, headers: Dict[str, str], data: Optional[bytes] = None) -> Dict[str, Any]:
    method = "POST" if data is not None else "GET"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=CODEX_HTTP_TIMEOUT_SECONDS) as response:
            content_type = response.headers.get("Content-Type", "")
            body = response.read().decode("utf-8", errors="replace")
            if "text/html" in content_type.lower():
                raise RuntimeError(f"上游返回 HTML: {summarize_response_body(body)}")
            if not body.strip():
                return {}
            value = json.loads(body)
            return value if isinstance(value, dict) else {"value": value}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        suffix = summarize_response_body(body)
        detail = f" status {e.code} {e.reason}{response_error_details(e.headers)}"
        if suffix:
            detail += f": {suffix}"
        raise RuntimeError(detail) from e
    except urllib.error.URLError as e:
        raise RuntimeError(str(e.reason)) from e
    except json.JSONDecodeError as e:
        raise RuntimeError(f"JSON 解析失败: {e}") from e


def parse_subscription_timestamp(value: Any) -> Optional[int]:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return int(datetime.fromisoformat(text).timestamp())
    except ValueError:
        return None


def id_token_subscription(record: Dict[str, Any], id_token: Optional[str] = None) -> Dict[str, Any]:
    tokens = record.get("token")
    tokens = tokens if isinstance(tokens, dict) else {}
    token = str(tokens.get("id_token") or "") if id_token is None else id_token
    account_id = normalize_chatgpt_account_id(str(record.get("chatgpt_account_id") or ""))
    workspace_id = normalize_workspace_id(str(record.get("workspace_id") or ""))
    identity_matches = bool(
        account_id and extract_chatgpt_account_id_from_token(token) == account_id
        and (not workspace_id or extract_workspace_id_from_token(token) == workspace_id)
    )
    snapshot = read_subscription_claims(decode_jwt_claims(token), account_id, workspace_id, identity_matches)
    previous = record.get("subscription")
    previous = previous if isinstance(previous, dict) else {}
    # A file imported at startup can have newer dates than the cached token.
    if (previous.get("source") == "id_token"
            and not previous.get("invalid_reason")
            and previous.get("account_id") == account_id and previous.get("workspace_id") == workspace_id
            and type(previous.get("expires_at")) is int
            and (snapshot["invalid_reason"] or (
                type(previous.get("checked_at")) is int and previous["checked_at"] <= now_ts()
                and previous["checked_at"] > (snapshot["checked_at"] or 0)))):
        return dict(previous)
    return snapshot


def parse_iso_timestamp(value: Any) -> Optional[int]:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return int(datetime.fromisoformat(text).timestamp())
    except ValueError:
        return None


def get_nested_number(value: Dict[str, Any], path: List[str]) -> Optional[float]:
    current: Any = value
    for key in path:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    if isinstance(current, (int, float)):
        return float(current)
    return None


def get_nested_int(value: Dict[str, Any], path: List[str]) -> Optional[int]:
    found = get_nested_number(value, path)
    return int(found) if found is not None else None


def normalize_weekly_usage_snapshot(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    windows = [
        (
            snapshot.get("used_percent"),
            snapshot.get("window_minutes"),
            snapshot.get("resets_at"),
        ),
        (
            snapshot.get("secondary_used_percent"),
            snapshot.get("secondary_window_minutes"),
            snapshot.get("secondary_resets_at"),
        ),
    ]
    available = [window for window in windows if window[0] is not None or window[1] is not None]
    weekly = max(available, key=lambda window: window[1] or 0) if available else (None, None, None)
    normalized = dict(snapshot)
    normalized["used_percent"], normalized["window_minutes"], normalized["resets_at"] = weekly
    normalized.pop("secondary_used_percent", None)
    normalized.pop("secondary_window_minutes", None)
    normalized.pop("secondary_resets_at", None)
    return normalized


def parse_usage_snapshot(value: Dict[str, Any]) -> Dict[str, Any]:
    window_seconds = get_nested_int(value, ["rate_limit", "primary_window", "limit_window_seconds"])
    secondary_window_seconds = get_nested_int(
        value, ["rate_limit", "secondary_window", "limit_window_seconds"]
    )
    return normalize_weekly_usage_snapshot({
        "used_percent": get_nested_number(value, ["rate_limit", "primary_window", "used_percent"]),
        "window_minutes": (window_seconds + 59) // 60 if window_seconds is not None else None,
        "resets_at": get_nested_int(value, ["rate_limit", "primary_window", "reset_at"]),
        "secondary_used_percent": get_nested_number(
            value, ["rate_limit", "secondary_window", "used_percent"]
        ),
        "secondary_window_minutes": (
            (secondary_window_seconds + 59) // 60
            if secondary_window_seconds is not None
            else None
        ),
        "secondary_resets_at": get_nested_int(
            value, ["rate_limit", "secondary_window", "reset_at"]
        ),
        "credits": value.get("credits"),
        "captured_at": now_ts(),
    })


def classify_usage_status(snapshot: Optional[Dict[str, Any]]) -> str:
    if not snapshot:
        return "unknown"
    snapshot = normalize_weekly_usage_snapshot(snapshot)
    primary_present = snapshot.get("used_percent") is not None and snapshot.get("window_minutes") is not None
    if not primary_present:
        return "unavailable"
    if float(snapshot.get("used_percent") or 0) >= CODEX_EXHAUSTED_USED_PERCENT:
        return "unavailable"
    credits = snapshot.get("credits") if isinstance(snapshot.get("credits"), dict) else {}
    if credits.get("overage_limit_reached") is True:
        return "unavailable"
    return "available"


def codex_error_status_reason(error: str) -> str:
    normalized = error.lower()
    if "订阅信息" in normalized:
        if "401" in normalized:
            return "subscription_http_401"
        if "403" in normalized:
            return "subscription_http_403"
        return "subscription_refresh_failed"
    if "401" in normalized:
        return "usage_http_401"
    if "403" in normalized:
        return "usage_http_403"
    if "timeout" in normalized or "timed out" in normalized:
        return "usage_refresh_timeout"
    if "name or service" in normalized or "dns" in normalized:
        return "usage_refresh_dns"
    if "connection" in normalized or "连接" in normalized:
        return "usage_refresh_connection"
    if "refresh token" in normalized or "invalid_grant" in normalized:
        return "refresh_token_invalid"
    return "usage_refresh_failed"


def codex_usage_status_reason(
    snapshot: Optional[Dict[str, Any]], error: Optional[str] = None
) -> str:
    if error:
        return codex_error_status_reason(error)
    if not snapshot:
        return "usage_unknown"

    snapshot = normalize_weekly_usage_snapshot(snapshot)
    primary_present = snapshot.get("used_percent") is not None and snapshot.get("window_minutes") is not None
    if not primary_present:
        return "usage_missing_weekly"
    if float(snapshot.get("used_percent") or 0) >= CODEX_EXHAUSTED_USED_PERCENT:
        return "usage_limit_exhausted"

    credits = snapshot.get("credits") if isinstance(snapshot.get("credits"), dict) else {}
    if credits.get("overage_limit_reached") is True:
        return "usage_limit_exhausted"
    return "usage_ok"


def fetch_codex_usage(access_token: str, workspace_id: Optional[str]) -> Dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
        "User-Agent": "codex_cli_rs/0.0.0",
        "originator": "codex_cli_rs",
    }
    if workspace_id:
        headers["ChatGPT-Account-ID"] = workspace_id
    return parse_usage_snapshot(http_json(codex_usage_endpoint(), headers))


def fetch_codex_reset_credits(access_token: str, workspace_id: Optional[str]) -> Dict[str, Any]:
    headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json", "User-Agent": "codex_cli_rs/0.0.0", "Origin": "https://chatgpt.com"}
    if workspace_id:
        headers["ChatGPT-Account-ID"] = workspace_id
    value = http_json(codex_reset_credits_endpoint(), headers)
    credits = value.get("credits") or value.get("reset_credits") or value.get("items") or value.get("data") or []
    if isinstance(credits, dict): credits = credits.get("credits") or credits.get("items") or []
    if not isinstance(credits, list): credits = []
    values = [parse_subscription_timestamp(x.get("expires_at") or x.get("expiresAt") or x.get("expiration_date")) for x in credits if isinstance(x, dict)]
    return {"available": len(credits), "earliest_expires_at": min((x for x in values if x is not None), default=None)}


def should_refresh_codex_token(error: str) -> bool:
    detail = error.lower()
    if "unsupported_country_region_territory" in detail:
        return False
    return " status 401 " in detail


def codex_refresh_requires_reauth(error: str) -> bool:
    detail = error.lower()
    return any(
        marker in detail
        for marker in (
            " status 400 ",
            " status 401 ",
            "invalid_grant",
            "refresh_token_expired",
            "refresh_token_reused",
            "refresh_token_invalidated",
            "app_session_terminated",
        )
    )


def refresh_codex_access_token(record: Dict[str, Any]) -> bool:
    token = record.get("token") if isinstance(record.get("token"), dict) else {}
    refresh_token = str(token.get("refresh_token") or "").strip()
    if not refresh_token:
        return False

    data = urllib.parse.urlencode(
        {
            "grant_type": "refresh_token",
            "client_id": CODEX_CLIENT_ID,
            "refresh_token": refresh_token,
            "scope": "openid profile email",
        }
    ).encode("utf-8")
    value = http_json(
        CODEX_REFRESH_TOKEN_URL,
        {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        data=data,
    )
    access_token = str(value.get("access_token") or "").strip()
    if not access_token:
        raise RuntimeError("刷新 token 响应缺少 access_token")

    if record.get("validate_token_identity"):
        id_token = str(value.get("id_token") or token.get("id_token") or "").strip()
        expected = (AccountCredentialStore.email_key(record.get("email")), record.get("subject"),
                    record.get("chatgpt_account_id"), record.get("workspace_id"))
        if scoped_codex_identity(access_token, id_token) != expected:
            raise ValueError("续期返回的账号与已关联账号不一致")

    token["access_token"] = access_token
    if isinstance(value.get("refresh_token"), str) and value["refresh_token"].strip():
        token["refresh_token"] = value["refresh_token"].strip()
    if isinstance(value.get("id_token"), str) and value["id_token"].strip():
        token["id_token"] = value["id_token"].strip()
    record["token"] = token

    refreshed_payload = {
        "access_token": token["access_token"],
        "id_token": token.get("id_token") or "",
        "refresh_token": token.get("refresh_token") or "",
        "account_id_hint": str(record.get("account_id_hint") or ""),
        "chatgpt_account_id_hint": str(record.get("chatgpt_account_id") or ""),
        "workspace_id_hint": str(record.get("workspace_id") or ""),
        "email": str(record.get("email") or ""),
    }
    refreshed_record = build_codex_account_record(refreshed_payload, record)
    record.update(refreshed_record)
    record["status"] = "token 已刷新"
    return True


def refresh_codex_account_record(
    record: Dict[str, Any],
    force_token_refresh: bool = False,
    *, record_security_events: bool = True,
) -> Dict[str, Any]:
    updated = dict(record)
    updated["token"] = dict(record.get("token") or {})
    if not str(updated["token"].get("access_token") or "").strip():
        raise ValueError("账号缺少 access_token")

    errors: List[str] = []
    usage_errors: List[str] = []
    refreshed_once = False
    refresh_attempted = False
    refresh_error: Optional[str] = None
    if force_token_refresh:
        refresh_attempted = True
        try:
            refreshed_once = refresh_codex_access_token(updated)
        except Exception as e:  # noqa: BLE001
            log_exception(
                f"手动续期 Codex token account={updated.get('email') or updated.get('id')}",
                e,
            )
            refresh_error = str(e)

    for attempt in range(2):
        errors = []
        usage_errors = []
        access_token = str(updated["token"].get("access_token") or "").strip()
        chatgpt_account_id = str(updated.get("chatgpt_account_id") or "").strip() or None
        workspace_id = str(updated.get("workspace_id") or "").strip() or chatgpt_account_id

        try:
            usage = fetch_codex_usage(access_token, workspace_id)
            updated["usage"] = usage
            updated["usage_status"] = classify_usage_status(usage)
            updated["status_reason"] = codex_usage_status_reason(usage)
        except Exception as e:  # noqa: BLE001
            log_exception(
                f"刷新 Codex 用量 account={updated.get('email') or updated.get('id')}",
                e,
            )
            message = f"额度信息: {e}"
            usage_errors.append(message)
            errors.append(message)

        last_reset_refresh = parse_iso_timestamp(updated.get("reset_credits_last_refresh_at")) or 0
        if now_ts() - last_reset_refresh >= max(300, CODEX_RESET_CREDITS_REFRESH_INTERVAL_SECONDS):
            try:
                updated["reset_credits"] = fetch_codex_reset_credits(access_token, workspace_id)
                updated["reset_credits_last_refresh_at"] = now_iso()
            except Exception as e:  # noqa: BLE001
                log_exception(f"刷新 Codex 重置卡 account={updated.get('email') or updated.get('id')}", e)
                updated["reset_credits_error"] = str(e)

        if (
            usage_errors
            and attempt == 0
            and not refresh_attempted
            and any(should_refresh_codex_token(error) for error in usage_errors)
        ):
            refresh_attempted = True
            try:
                refreshed_once = refresh_codex_access_token(updated)
                if refreshed_once:
                    continue
            except Exception as e:  # noqa: BLE001
                log_exception(
                    f"续期 Codex token account={updated.get('email') or updated.get('id')}",
                    e,
                )
                refresh_error = str(e)
                errors.append(f"刷新 token: {refresh_error}")
        break

    updated["last_refresh_at"] = now_iso()
    updated["updated_at"] = now_iso()
    updated["access_token_expires_at"] = extract_token_exp(str(updated["token"].get("access_token") or ""))
    updated["subscription"] = id_token_subscription(updated)
    updated["subscription_error"] = None
    updated.pop("subscription_last_refresh_at", None)
    updated["usage_error"] = "; ".join(usage_errors) if usage_errors else None
    updated["error"] = updated["usage_error"]
    updated["refresh_error"] = refresh_error
    updated["reauth_required"] = bool(
        (refresh_error and codex_refresh_requires_reauth(refresh_error))
        or (
            refresh_attempted
            and refresh_error is None
            and any(should_refresh_codex_token(error) for error in usage_errors)
        )
    )
    security_account = CREDENTIAL_STORE.account_for_codex_email(updated.get("email")) if record_security_events else None
    if security_account:
        if updated["reauth_required"]:
            CREDENTIAL_STORE.record_security_event(
                security_account["key"],
                "external_auth_invalidated",
                "外部 Codex 授权失效，需要重新授权",
            )
        elif refresh_error and refresh_attempted:
            CREDENTIAL_STORE.record_security_event(
                security_account["key"],
                "external_login_failure",
                "外部 Codex 登录续期失败，请稍后重试或重新授权",
            )
    if usage_errors:
        if updated["reauth_required"]:
            updated["status_reason"] = "refresh_token_invalid"
        else:
            updated["status_reason"] = codex_usage_status_reason(
                updated.get("usage") if isinstance(updated.get("usage"), dict) else None,
                updated["usage_error"],
            )
    else:
        updated["status_reason"] = codex_usage_status_reason(
            updated.get("usage") if isinstance(updated.get("usage"), dict) else None
        )
    if not usage_errors:
        updated["status"] = "已刷新"
    elif updated.get("subscription") or updated.get("usage"):
        updated["status"] = "部分刷新失败"
    else:
        updated["status"] = "刷新失败"
    return updated


def load_codex_accounts() -> None:
    try:
        if RESOURCE_DATABASE is not None:
            data = RESOURCE_DATABASE.load(Path(CODEX_ACCOUNTS_FILE).name)
        elif os.path.exists(CODEX_ACCOUNTS_FILE):
            with open(CODEX_ACCOUNTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        else:
            return
        items = data.get("items") if isinstance(data, dict) else data
        if not isinstance(items, list):
            return
        with CODEX_ACCOUNTS_LOCK:
            CODEX_ACCOUNTS.clear()
            for item in items:
                if isinstance(item, dict) and item.get("id"):
                    record = dict(item)
                    record["subscription"] = id_token_subscription(record)
                    record["subscription_error"] = None
                    record.pop("subscription_last_refresh_at", None)
                    CODEX_ACCOUNTS[str(item["id"])] = record
    except Exception as e:  # noqa: BLE001
        if RESOURCE_DATABASE is not None:
            raise
        log_exception(f"加载 Codex 账号信息 {CODEX_ACCOUNTS_FILE}", e)
        print(f"Codex 账号信息加载失败：{error_diagnostic(e)}")


def register_existing_auth_artifacts() -> None:
    for cfg in ACCOUNTS:
        provider = cfg.get("provider", "gmail")
        path = account_auth_file(cfg)
        if path:
            AUTH_ARTIFACT_VERSIONS.register_existing(
                path, provider=provider, resource_id=cfg.get("name") or "unknown"
            )
    if not os.path.isdir(CODEX_AUTH_DIR):
        return
    for filename in os.listdir(CODEX_AUTH_DIR):
        if not filename.endswith(".json"):
            continue
        path = os.path.join(CODEX_AUTH_DIR, filename)
        try:
            payload = read_oauth_json(path)
            if isinstance(payload, dict):
                AUTH_ARTIFACT_VERSIONS.register_existing(
                    path,
                    provider="codex",
                    resource_id=payload.get("account_id") or payload.get("email") or filename,
                )
        except (OSError, ValueError, TypeError) as error:
            if OAUTH_FILES:
                raise
            log_exception(f"记录现有授权文件版本 {path}", error)


def save_codex_accounts() -> None:
    with CODEX_ACCOUNTS_LOCK:
        items = list(CODEX_ACCOUNTS.values())
        if RESOURCE_DATABASE is not None:
            RESOURCE_DATABASE.save(Path(CODEX_ACCOUNTS_FILE).name, {"items": items})
        else:
            write_json_atomic(CODEX_ACCOUNTS_FILE, {"items": items})


def login_credentials(email: str) -> Dict[str, Any]:
    account = CREDENTIAL_STORE.account_for_login(email)
    name = account["key"] if account else "email:" + AccountCredentialStore.email_key(email)
    return {
        "gpt_password_account": name,
        "totp_secret_account": name,
        "has_gpt_password": CREDENTIAL_STORE.get(email, "password") is not None,
        "has_totp_secret": CREDENTIAL_STORE.get(email, "secret") is not None,
    }


def find_login_account(account_name: str) -> Optional[AccountConfig]:
    ensure_gpt_pool()
    account = CREDENTIAL_STORE.account_by_key(account_name)
    if account:
        return {"name": account["key"], "email": account["login"]}
    mail = find_mail_account(account_name)
    if mail and CREDENTIAL_STORE.account_for_login(mail["email"]):
        return mail
    return None


def sanitize_login_account(cfg: AccountConfig) -> Dict[str, Any]:
    if cfg.get("provider"):
        return sanitize_mail_account(cfg)
    return {"name": cfg["name"], "email": cfg["email"], **login_credentials(cfg["email"])}


def sanitize_codex_account(record: Dict[str, Any], *, include_login: bool = True) -> Dict[str, Any]:
    token = record.get("token") if isinstance(record.get("token"), dict) else {}
    raw_usage = record.get("usage") if isinstance(record.get("usage"), dict) else None
    usage = normalize_weekly_usage_snapshot(raw_usage) if raw_usage else None
    usage_status = classify_usage_status(usage)
    error = record.get("error")
    usage_error = record.get("usage_error")
    if error and str(error).startswith("订阅信息") and not usage_error:
        error = None
    status_reason = codex_usage_status_reason(usage, str(error) if error else None)
    if not error and status_reason in {"subscription_http_401", "subscription_http_403", "subscription_refresh_failed"}:
        status_reason = codex_usage_status_reason(usage)
    subscription = public_subscription(id_token_subscription(record))
    checked_at = subscription["checked_at"]
    return {
        **(login_credentials(str(record.get("email") or "")) if include_login else {}),
        "id": record.get("id"),
        "label": record.get("label"),
        "email": record.get("email"),
        "subject": record.get("subject"),
        "chatgpt_account_id": record.get("chatgpt_account_id"),
        "workspace_id": record.get("workspace_id"),
        "chatgpt_plan_type": record.get("chatgpt_plan_type"),
        "access_token_expires_at": record.get("access_token_expires_at"),
        "has_refresh_token": bool(str(token.get("refresh_token") or "").strip()),
        "subscription": subscription,
        "subscription_last_refresh_at": datetime.fromtimestamp(checked_at, timezone.utc).isoformat() if checked_at else None,
        "usage": usage,
        "reset_credits": record.get("reset_credits"),
        "reset_credits_error": record.get("reset_credits_error"),
        "usage_status": usage_status,
        "status_reason": status_reason,
        "status": record.get("status"),
        "error": error,
        "subscription_error": None,
        "usage_error": usage_error,
        "refresh_error": record.get("refresh_error"),
        "reauth_required": bool(record.get("reauth_required")),
        "created_at": record.get("created_at"),
        "updated_at": record.get("updated_at"),
        "last_refresh_at": record.get("last_refresh_at"),
    }


def codex_authorization_version(record):
    return record.get("auth_revision", "") if record is not None else None


def mark_codex_authorization_change(before, after):
    if (before or {}).get("token") != after.get("token") or (before or {}).get("email") != after.get("email"):
        after["auth_revision"] = secrets.token_hex(16)


def record_codex_changes(before, after, *, actor=None):
    record = after or before
    if not record:
        return
    account = CREDENTIAL_STORE.account_for_codex_email(record.get("email"))
    if not account:
        return

    def expiry(value):
        snapshot = (value or {}).get("subscription") or {}
        if snapshot.get("invalid_reason") or not snapshot.get("expires_at"):
            return ""
        return datetime.fromtimestamp(snapshot["expires_at"], timezone.utc).date().isoformat()

    if actor:
        description = describe_change("codex", (before or {}).get("token"), (after or {}).get("token"))
        if description:
            email = AccountCredentialStore.email_key(record.get("email"))
            if before and AccountCredentialStore.email_key(before.get("email")) != email:
                CREDENTIAL_STORE.record_change(account["key"], actor, description)
            else:
                field = "codex:" + str(record["id"])
                snapshot = {"before": before, "email": email, "version": codex_authorization_version(after)}
                CREDENTIAL_STORE.record_codex_change(account["key"], actor, field, snapshot, description)
    updated_expiry = expiry(after)
    if updated_expiry:
        CREDENTIAL_STORE.record_change(account["key"], GPT_SYSTEM_ACTOR, describe_change(
            "automatic_expiry", expiry(before), updated_expiry,
        ))


def import_codex_auth_json(
    raw_text: str,
    refresh_snapshot: bool = True,
    overwrite_existing_tokens: bool = True,
    *, actor: Optional[Dict[str, Any]] = None, save_auth: bool = False,
) -> List[Dict[str, Any]]:
    imported: List[Dict[str, Any]] = []
    for item in parse_codex_auth_items(raw_text):
        payload = extract_codex_token_payload(item)
        candidate = build_codex_account_record(payload)
        with CODEX_ACCOUNTS_LOCK:
            existing = CODEX_ACCOUNTS.get(str(candidate.get("id") or ""))
        if existing and not overwrite_existing_tokens:
            record = dict(existing)
            if (OAUTH_FILES and item.get("refresh_of") == codex_token_version(existing.get("token"))
                    and item.get("auth_revision") == existing.get("auth_revision", "")
                    and item.get("account_id") == existing["id"]):
                record = build_codex_account_record(payload, existing)
            record["subscription"] = id_token_subscription(record, payload.get("id_token") or "")
            record["subscription_error"] = None
            record.pop("subscription_last_refresh_at", None)
            with CODEX_ACCOUNTS_LOCK:
                if CODEX_ACCOUNTS.get(str(record["id"])) is not existing:
                    continue
                CODEX_ACCOUNTS[str(record["id"])] = record
                if CREDENTIAL_STORE.pool_ready:
                    CREDENTIAL_STORE.ensure_codex_account(str(record.get("email") or ""))
                    record_codex_changes(existing, record)
            imported.append(sanitize_codex_account(record))
            continue
        record = build_codex_account_record(payload, existing)
        if refresh_snapshot and EXTERNAL_WATCHERS:
            try:
                record = refresh_codex_account_record(record)
            except Exception as e:  # noqa: BLE001
                log_exception(
                    f"导入后刷新 Codex 账号 account={record.get('email') or record.get('id')}",
                    e,
                )
                record["status"] = "已导入，刷新失败"
                record["error"] = str(e)
                record["status_reason"] = codex_usage_status_reason(
                    record.get("usage") if isinstance(record.get("usage"), dict) else None,
                    str(e),
                )
                record["updated_at"] = now_iso()
        with CODEX_ACCOUNTS_LOCK:
            if CODEX_ACCOUNTS.get(str(record["id"])) is not existing:
                raise ValueError("Codex 账号信息已更新，请重新导入")
            if actor:
                mark_codex_authorization_change(existing, record)
            if save_auth or record.get("token") != candidate.get("token"):
                save_codex_record_auth_file(record)
            CODEX_ACCOUNTS[str(record["id"])] = record
            if CREDENTIAL_STORE.pool_ready:
                CREDENTIAL_STORE.ensure_codex_account(str(record.get("email") or ""), actor=actor)
            if actor or not overwrite_existing_tokens:
                record_codex_changes(existing, record, actor=actor)
        imported.append(sanitize_codex_account(record))
    save_codex_accounts()
    return imported


def refresh_codex_quota_once(account_id: str, *, manual: bool = False):
    with CODEX_ACCOUNTS_LOCK:
        record = CODEX_ACCOUNTS.get(account_id)
        if record is None or (record.get("reauth_required") and not manual):
            return record
        window = CODEX_QUOTA_SCHEDULE.begin(
            account_id, manual=manual, last_checked_at=parse_iso_timestamp(record.get("last_refresh_at")),
        )
        if window is None:
            return record
    try:
        try:
            updated = refresh_codex_account_record(record)
        except Exception as e:  # noqa: BLE001
            log_exception(
                f"{'手动' if manual else '后台'}刷新 Codex 账号 account={record.get('email') or account_id}",
                e,
            )
            updated = dict(record)
            updated["status"] = "刷新失败"
            updated["error"] = str(e)
            updated["status_reason"] = codex_usage_status_reason(
                updated.get("usage") if isinstance(updated.get("usage"), dict) else None,
                str(e),
            )
            updated["updated_at"] = now_iso()

        with CODEX_ACCOUNTS_LOCK:
            if CODEX_ACCOUNTS.get(account_id) is not record:
                return CODEX_ACCOUNTS.get(account_id)
            if record.get("token") != updated.get("token"):
                if OAUTH_FILES:
                    save_codex_record_auth_file(updated, previous_token=record.get("token"))
                else:
                    save_codex_record_auth_file(updated)
            CODEX_ACCOUNTS[account_id] = updated
            if OAUTH_FILES:
                save_codex_accounts()
            record_codex_changes(record, updated)
        if not OAUTH_FILES:
            save_codex_accounts()
        return updated
    finally:
        CODEX_QUOTA_SCHEDULE.finish(account_id, window)


def refresh_all_codex_accounts_once() -> None:
    with CODEX_ACCOUNTS_LOCK:
        account_ids = list(CODEX_ACCOUNTS)
    for account_id in account_ids:
        refresh_codex_quota_once(account_id)


def codex_refresh_loop() -> None:
    while True:
        try:
            refresh_all_codex_accounts_once()
        except Exception as e:  # noqa: BLE001
            log_exception("Codex 后台刷新循环", e)
            print(f"Codex 账号额度刷新失败：{error_diagnostic(e)}")
        time.sleep(5)


def gmail_token_path(account_name: str) -> str:
    return os.path.join(GMAIL_TOKEN_DIR, f"{account_name}.json")


def legacy_gmail_token_path(account_name: str) -> Optional[str]:
    match = re.fullmatch(r"account-(\d+)", account_name)
    if not match:
        return None
    return os.path.join(DATA_DIR, f"token_account{match.group(1)}.json")


def mail_auth_path(configured_path: str, default_path: str) -> str:
    if not IS_TEST and not OAUTH_FILES:
        return configured_path
    data_dir = Path(DATA_DIR).resolve()
    source = Path(configured_path).expanduser()
    if OAUTH_FILES and not source.is_absolute():
        source = data_dir / source
    source = source.resolve()
    if TEST_DATA_EPHEMERAL and source.is_relative_to(_production_data):
        source = (data_dir / source.relative_to(_production_data)).resolve()
    if source.is_relative_to(data_dir):
        return str(Path(DATA_DIR) / source.relative_to(data_dir))
    if not IS_TEST:
        raise CredentialCryptoError("正式 OAuth 文件路径须位于运行数据目录内")
    if not Path(default_path).resolve().is_relative_to(data_dir):
        raise RuntimeError("测试版授权文件必须位于测试数据目录内")
    return default_path


def migrate_gmail_token_layout(account_name: str, configured_path: str) -> str:
    target = gmail_token_path(account_name)
    backup_dir = os.path.join(GMAIL_TOKEN_BACKUP_DIR, account_name)
    ensure_private_directory(backup_dir)

    configured_path = mail_auth_path(configured_path, target)

    candidates = [configured_path, target]
    legacy = legacy_gmail_token_path(account_name)
    if legacy:
        candidates.append(legacy)
    candidates = list(dict.fromkeys(os.path.normpath(path) for path in candidates if path))

    authoritative = next(
        (
            path
            for path in candidates
            if path == os.path.normpath(configured_path) and os.path.isfile(path)
        ),
        None,
    )
    if not authoritative and os.path.isfile(target):
        authoritative = target
    if not authoritative:
        authoritative = next((path for path in candidates if os.path.isfile(path)), None)

    if authoritative:
        result = migrate_auth_file(authoritative, target, backup_dir, storage=OAUTH_FILES)
        if result in {"moved", "deduplicated"}:
            print(f"[{account_name}] Gmail token 已归档到 {target}")

    for candidate in candidates:
        if candidate in {target, authoritative} or not os.path.isfile(candidate):
            continue
        identical = OAUTH_FILES.identical if OAUTH_FILES else files_are_identical
        if os.path.isfile(target) and identical(Path(candidate), Path(target)):
            os.remove(candidate)
        else:
            archive_auth_file(candidate, backup_dir, storage=OAUTH_FILES)

    for candidate in candidates:
        for backup in glob.glob(f"{candidate}.bak.*"):
            archive_auth_file(backup, backup_dir, storage=OAUTH_FILES)

    secure_auth_file(target)
    return target


def mailbox_resource_key(cfg: AccountConfig) -> str:
    cfg.setdefault("listed", False)
    return "mailbox:" + cfg.setdefault("resource_id", secrets.token_hex(16))


def load_accounts() -> List[AccountConfig]:
    cfgs: Any = None
    if RESOURCE_DATABASE is not None:
        value = RESOURCE_DATABASE.load(Path(GMAIL_ACCOUNTS_FILE).name)
        cfgs = value["items"] if value is not None else None
    elif os.path.exists(GMAIL_ACCOUNTS_FILE):
        try:
            with open(GMAIL_ACCOUNTS_FILE, "r", encoding="utf-8") as f:
                value = json.load(f)
            cfgs = value.get("items") if isinstance(value, dict) else value
        except Exception as e:  # noqa: BLE001
            log_exception(f"加载 Gmail 账号配置 {GMAIL_ACCOUNTS_FILE}", e)
            print(f"Gmail 账号配置加载失败：{error_diagnostic(e)}")

    if not isinstance(cfgs, list):
        raw = os.getenv("TEST_GMAIL_ACCOUNTS" if IS_TEST else "GMAIL_ACCOUNTS")
        if raw:
            cfgs = json.loads(raw)
        else:
            cfgs = DEFAULT_ACCOUNTS

    normalized: List[AccountConfig] = []
    used_names = set()
    used_resources = set()
    for index, item in enumerate(cfgs, start=1):
        if not isinstance(item, dict):
            continue
        fallback_name = f"account-{index}"
        name = re.sub(r"[^A-Za-z0-9_-]+", "-", str(item.get("name") or fallback_name)).strip("-")
        if not name or name in used_names:
            name = fallback_name
        used_names.add(name)
        provider = str(item.get("provider") or "gmail").strip().lower()
        if provider not in {"gmail", "outlook"}:
            continue
        cfg: AccountConfig = {
            "name": name,
            "email": str(item.get("email") or "未配置"),
            "provider": provider,
            "enabled": item.get("enabled") is not False,
            "resource_id": str(item.get("resource_id") or ""),
            "listed": item.get("listed") is True,
            "note": str(item.get("note") or "").strip()[:500],
        }
        if item.get("owner_group_id"):
            owner = str(item["owner_group_id"])
            if not re.fullmatch(r"[0-9a-f]{32}", owner):
                raise ValueError("邮箱所属小组标识无效")
            cfg["owner_group_id"] = owner
        if not re.fullmatch(r"[0-9a-f]{32}", cfg["resource_id"]) or cfg["resource_id"] in used_resources:
            cfg["resource_id"] = secrets.token_hex(16)
        used_resources.add(cfg["resource_id"])
        if provider == "outlook":
            token_path = os.path.join(OUTLOOK_TOKEN_DIR, f"{name}.json")
            cfg["token_file"] = mail_auth_path(str(item.get("token_file") or token_path), token_path)
            secure_auth_file(cfg["token_file"])
        else:
            cfg["provider"] = "gmail"
            cfg["token_file"] = migrate_gmail_token_layout(
                name,
                str(item.get("token_file") or gmail_token_path(name)),
            )
            cfg["credential_file"] = str(item.get("credential_file") or str(BASE_DIR / "credentials.json"))
        normalized.append(cfg)
    return normalized


def save_mail_accounts() -> None:
    with MAIL_ACCOUNTS_LOCK:
        for item in ACCOUNTS:
            mailbox_resource_key(item)
        items = [dict(item) for item in ACCOUNTS]
        if OAUTH_FILES:
            for item in items:
                if item["provider"] in {"gmail", "outlook"} and item.get("token_file"):
                    item["token_file"] = Path(item["token_file"]).relative_to(DATA_DIR).as_posix()
        if RESOURCE_DATABASE is not None:
            RESOURCE_DATABASE.save(Path(GMAIL_ACCOUNTS_FILE).name, {"items": items})
        else:
            write_json_atomic(GMAIL_ACCOUNTS_FILE, {"items": items})


def find_mail_account(name: str) -> Optional[AccountConfig]:
    with MAIL_ACCOUNTS_LOCK:
        return next((item for item in ACCOUNTS if item["name"] == name), None)


def require_public_mailbox_management(name: str) -> None:
    cfg = find_mail_account(name)
    if cfg and cfg.get("owner_group_id"):
        raise SiteAccountError("请在控制台选择所属小组后管理该邮箱", 403)


def find_gmail_account(name: str) -> Optional[AccountConfig]:
    cfg = find_mail_account(name)
    return cfg if cfg and cfg.get("provider", "gmail") == "gmail" else None


def find_outlook_account(name: str) -> Optional[AccountConfig]:
    cfg = find_mail_account(name)
    return cfg if cfg and cfg.get("provider") == "outlook" else None


def next_account_name() -> str:
    with MAIL_ACCOUNTS_LOCK:
        used = {item["name"] for item in ACCOUNTS}
    index = 1
    while f"account-{index}" in used:
        index += 1
    return f"account-{index}"


def next_gmail_account_config() -> AccountConfig:
    name = f"account-{secrets.token_hex(16)}"
    return {
        "name": name,
        "email": "等待授权",
        "provider": "gmail",
        "token_file": os.path.join(GMAIL_TOKEN_DIR, f"{name}.json"),
        "credential_file": str(BASE_DIR / "credentials.json"),
        "enabled": True,
    }


def next_outlook_account_config() -> AccountConfig:
    name = f"account-{secrets.token_hex(16)}"
    return {
        "name": name,
        "email": "等待授权",
        "provider": "outlook",
        "token_file": os.path.join(OUTLOOK_TOKEN_DIR, f"{name}.json"),
        "enabled": True,
    }


app.state.site_accounts = open_site_accounts(
    DATA_DIR, backend=SITE_BACKEND, require_admin_mfa=not IS_TEST, keyring=CREDENTIAL_KEYRING,
)
ACCOUNT_SECURITY_ENABLED = _setting("MAILAPI_ACCOUNT_SECURITY_ENABLED", "TEST_ACCOUNT_SECURITY_ENABLED", "0") == "1"
if ACCOUNT_SECURITY_ENABLED:
    from .account_security import AccountSecurity
    AccountSecurity(app.state.site_accounts, APP_BASE_URL)
from .finance_audit import install_finance_audit
install_finance_audit(app, DATA_DIR)
app.state.auth_artifact_versions = AuthArtifactVersionStore(
    AUTH_ARTIFACT_VERSIONS_FILE, AUTH_ARTIFACT_ARCHIVE_DIR, oauth_files=OAUTH_FILES
)
AUTH_ARTIFACT_VERSIONS = app.state.auth_artifact_versions
app.state.group_gpt_pools = GroupGPTPools(DATA_DIR, CREDENTIAL_KEYRING)

if RESOURCE_BACKEND not in {"json", "sqlite"}:
    raise ValueError("资源存储须为 json 或 sqlite")
RESOURCE_DATABASE = (
    ResourceDatabase(DATA_DIR, keyring=CREDENTIAL_KEYRING, oauth_encrypted=OAUTH_ENCRYPTED)
    if RESOURCE_BACKEND == "sqlite" else None
)
if RESOURCE_DATABASE is not None:
    RESOURCE_DATABASE.prune_private_files()
migrate_codex_auth_layout()
ACCOUNTS = load_accounts()
MAIL_FILTERS = load_mail_filters()
GPT_PASSWORD_STORE = AccountPasswordStore(GPT_PASSWORDS_FILE)
TOTP_SECRET_STORE = AccountPasswordStore(TOTP_SECRETS_FILE)
CREDENTIAL_STORE = AccountCredentialStore(os.path.join(DATA_DIR, "account_credentials.json"),
                                          fresh_restore_points=IS_TEST and TEST_DATA_EPHEMERAL,
                                          database=RESOURCE_DATABASE)
CODING_PLAN_STORE = ResourceStore(CODING_PLANS_FILE, "api_key", "API key", database=RESOURCE_DATABASE)
CODING_PLAN_QUOTAS = CodingPlanQuotaCache()
RELAY_ACCOUNT_STORE = ResourceStore(RELAY_ACCOUNTS_FILE, "password", "密码", database=RESOURCE_DATABASE)
STATE_LOCK = threading.Lock()
STATE: Dict[str, Dict[str, Optional[str]]] = {}
CODE_HISTORY: Dict[str, List[Dict[str, str]]] = {}
CODEX_ACCOUNTS: Dict[str, Dict[str, Any]] = {}
CODEX_AUTH_SESSIONS: Dict[str, Dict[str, Any]] = {}
OUTLOOK_AUTH_SESSIONS: Dict[str, Dict[str, Any]] = {}
MAIL_WATCHERS: Dict[str, Dict[str, Any]] = {}


def ensure_mail_state(cfg: AccountConfig) -> None:
    with STATE_LOCK:
        existing = STATE.get(cfg["name"], {})
        STATE[cfg["name"]] = {
            "name": cfg["name"],
            "email": cfg["email"],
            "provider": cfg.get("provider", "gmail"),
            "last_code": existing.get("last_code"),
            "result_type": existing.get("result_type", "code"),
            "result_value": existing.get("result_value"),
            "rule_name": existing.get("rule_name"),
            "rule_id": existing.get("rule_id"),
            "message_id": existing.get("message_id"),
            "subject": existing.get("subject"),
            "updated_at": existing.get("updated_at"),
            "status": existing.get("status")
            or ("待启动" if cfg["enabled"] else "已停用"),
        }
    with HISTORY_LOCK:
        if cfg["name"] not in CODE_HISTORY:
            CODE_HISTORY[cfg["name"]] = load_code_history(cfg["name"])


def history_file_path(name: str) -> str:
    return os.path.join(HISTORY_DIR, f"{name}.codes.history.json")


def load_code_history(name: str) -> List[Dict[str, str]]:
    path = history_file_path(name)
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return data
    except Exception as e:  # noqa: BLE001
        log_exception(f"加载验证码历史 account={name}", e)
        return []
    return []


def save_code_history(name: str, records: List[Dict[str, str]]) -> None:
    write_json_atomic(history_file_path(name), records)


def clear_code_history(name: str) -> None:
    with HISTORY_LOCK:
        Path(history_file_path(name)).unlink(missing_ok=True)
        CODE_HISTORY.pop(name, None)


def append_code_record(name: str, record: Dict[str, str]) -> bool:
    with HISTORY_LOCK:
        records = recent_mail_records(CODE_HISTORY.get(name, []))
        if any(item.get("message_id") == record.get("message_id") for item in records):
            return False
        updated = [record, *records][:MAX_HISTORY_RECORDS]
        save_code_history(name, updated)
        CODE_HISTORY[name] = updated
        return True


def recent_mail_records(records):
    return retain_mail_records(records, now=time.time(), retention_seconds=MAIL_HISTORY_RETENTION_SECONDS)


for cfg in ACCOUNTS:
    ensure_mail_state(cfg)


def prune_code_histories():
    # Include retained files from deleted mailboxes, which are no longer in ACCOUNTS.
    suffix = ".codes.history.json"
    with HISTORY_LOCK:
        names = set(CODE_HISTORY)
        names.update(path.name.removesuffix(suffix) for path in Path(HISTORY_DIR).glob(f"*{suffix}")
                     if not path.is_symlink())
        for name in names:
            records = CODE_HISTORY[name] if name in CODE_HISTORY else load_code_history(name)
            kept = recent_mail_records(records)
            if kept != records:
                save_code_history(name, kept)
            if name in CODE_HISTORY:
                CODE_HISTORY[name] = kept
    with STATE_LOCK:
        for state in STATE.values():
            if state.get("updated_at") and not recent_mail_records([{"created_at": state["updated_at"]}]):
                for field in ("last_code", "result_value", "message_id", "subject", "rule_name", "rule_id", "updated_at"):
                    state[field] = None


def mail_history_sweep(stop):
    while not stop.wait(MAIL_HISTORY_SWEEP_SECONDS):
        try:
            prune_code_histories()
        except OSError as error:
            log_exception("清理过期接码历史", error)


@app.on_event("shutdown")
def stop_mail_history_sweep():
    stop = getattr(app.state, "mail_history_stop", None)
    if stop is not None:
        stop.set()


def request_access_role(request: FastAPIRequest) -> Optional[str]:
    user = getattr(request.state, "site_user", None)
    if user:
        return "admin" if user["role"] in ADMIN_ROLES else "user"
    return None


GPT_SYSTEM_ACTOR = {"source": "system", "name": "系统", "id": None}


def gpt_history_actor(request: FastAPIRequest) -> Dict[str, Any]:
    user = request.state.site_user
    return {"source": "admin" if user["role"] in ADMIN_ROLES else "user",
            "name": user["username"], "id": user["id"]}


def request_access_ok(request: FastAPIRequest) -> bool:
    return request_access_role(request) is not None


def can_access_resource(request: FastAPIRequest, key: str) -> bool:
    if request_access_role(request) == "admin":
        return True
    user = getattr(request.state, "site_user", None)
    if not user:
        return False
    return request.app.state.site_accounts.resource_allowed(user["id"], key)


def can_access_account(request: FastAPIRequest, email: str) -> bool:
    if request_access_role(request) == "admin":
        return True
    account = CREDENTIAL_STORE.account_for_login(email)
    if not account or not can_access_resource(request, "gpt:" + account["key"]):
        return False
    return account["listed"]


def can_access_mailbox(request: FastAPIRequest, mailbox_id: str) -> bool:
    cfg = find_mail_account(mailbox_id)
    if cfg and cfg.get("owner_group_id"):
        return can_access_group_mailbox(request, cfg)
    if request_access_role(request) == "admin":
        return True
    cfg = find_mail_account(mailbox_id)
    if cfg and can_access_mailbox_resource(request, cfg):
        return True
    return any(can_access_account(request, account["login"])
               and any(mailbox["name"] == mailbox_id for mailbox in account["mail"])
               for account in account_groups())


def can_access_mailbox_resource(request: FastAPIRequest, cfg: AccountConfig) -> bool:
    if cfg.get("owner_group_id"):
        return can_access_group_mailbox(request, cfg)
    if request_access_role(request) == "admin":
        return True
    return cfg.get("listed") is True and can_access_resource(request, mailbox_resource_key(cfg))


def can_access_group_mailbox(request: FastAPIRequest, cfg: AccountConfig) -> bool:
    user = getattr(request.state, "site_user", None)
    return group_member_allowed(request.app.state.site_accounts, user, cfg["owner_group_id"])


def validate_group_mail_session(session):
    group_id = session.get("cfg", {}).get("owner_group_id")
    if not group_id:
        return
    user = app.state.site_accounts.get_user(session.get("group_actor_id"), include_status=True)
    if (not group_member_allowed(app.state.site_accounts, user, group_id)
            or time.monotonic() - session.get("group_started_at", 0) > 900):
        raise RuntimeError("小组授权会话已失效或成员权限已撤销，请重新发起授权")
    if session.get("managed_action") == "reauth":
        current = find_mail_account(session["cfg"]["name"])
        if not current or current.get("owner_group_id") != group_id:
            raise RuntimeError("本组邮箱已移除，无法覆盖原授权")


def is_gpt_mail_result(record: Dict[str, Any]) -> bool:
    rule = record.get("rule_id")
    return (rule == "openai" or (not rule and record.get("rule_name") == "OpenAI 验证码")) and (
        record.get("type") or record.get("result_type") or "code"
    ) == "code"


def mailbox_history(
    cfg: AccountConfig, *, gpt_only: bool = False, rule_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    with HISTORY_LOCK:
        records = CODE_HISTORY.get(cfg["name"])
        if records is None:
            records = load_code_history(cfg["name"])
            CODE_HISTORY[cfg["name"]] = records
        return [mail_metadata(dict(item)) for item in recent_mail_records(records)
                if str(item.get("email") or "").casefold() == cfg["email"].casefold()
                and (rule_id is None or item.get("rule_id") == rule_id)
                and (not gpt_only or is_gpt_mail_result(item))]


def public_mailbox(
    cfg: AccountConfig, *, gpt_only: bool = False, rule_id: Optional[str] = None,
) -> Dict[str, Any]:
    with STATE_LOCK:
        state = dict(STATE.get(cfg["name"], {}))
    latest = state if state.get("email", "").casefold() == cfg["email"].casefold() and (
        state.get("result_value") or state.get("last_code")
    ) and recent_mail_records([{"created_at": state.get("updated_at")}]) else {}
    if (not latest or (rule_id is not None and latest.get("rule_id") != rule_id)
            or (gpt_only and not is_gpt_mail_result(latest))):
        latest = next(iter(mailbox_history(cfg, gpt_only=gpt_only, rule_id=rule_id)), {})
    return mail_metadata({
        "name": cfg["name"], "email": cfg["email"], "provider": cfg.get("provider", "gmail"),
        "resource_key": mailbox_resource_key(cfg), "listed": cfg.get("listed") is True,
        **({"note": cfg.get("note", "")} if not gpt_only and rule_id is None else {}),
        "enabled": cfg.get("enabled", True), "status": state.get("status") or "未知",
        "last_code": latest.get("code") or latest.get("last_code"),
        "result_type": latest.get("type") or latest.get("result_type") or "code",
        "result_value": latest.get("value") or latest.get("result_value") or latest.get("code") or latest.get("last_code"),
        "rule_id": latest.get("rule_id"), "rule_name": latest.get("rule_name"),
        "subject": latest.get("subject"), "updated_at": latest.get("created_at") or latest.get("updated_at"),
    })


def is_user_preview(request: FastAPIRequest) -> bool:
    return is_preview(request)


def requires_admin_access(request: FastAPIRequest) -> bool:
    path = request.url.path
    return (
        path.startswith("/admin/")
        or path in {"/static/admin.html", "/static/access.html"}
        or path == "/api/admin"
        or path.startswith("/api/admin/")
        or path == "/api/codex"
        or path.startswith("/api/codex/")
        or (path.startswith("/api/history/") and request.method != "GET")
    )


@app.middleware("http")
async def error_log_guard(request: FastAPIRequest, call_next):
    try:
        return await call_next(request)
    except Exception as e:  # noqa: BLE001
        # A client can close the connection while Starlette waits for response headers.
        if isinstance(e, RuntimeError) and str(e) == "No response returned." and await request.is_disconnected():
            return Response(status_code=499)
        log_exception(f"Web 请求 {request.method} {request.url.path}", e)
        raise


@app.exception_handler(SiteAccountError)
async def site_account_error(request: FastAPIRequest, error: SiteAccountError):
    return JSONResponse({"detail": str(error), **({"code": error.code} if error.code else {})}, status_code=error.status_code,
                        headers={"Cache-Control": "no-store, private"})


@app.middleware("http")
async def access_guard(request: FastAPIRequest, call_next):
    path = request.url.path
    request.state.site_user = request.app.state.site_accounts.session_user(request.cookies.get(SESSION_COOKIE, ""))
    try:
        establish_preview(request)
        reject_write_or_secret(request)
    except SiteAccountError as error:
        return JSONResponse({'detail': str(error), 'code': 'preview_unavailable' if error.status_code != 403 or not is_preview(request) else 'preview_read_only'}, status_code=error.status_code)
    callback = (
        path in {"/auth/callback", "/api/admin/outlook/auth/callback"}
        or path.startswith("/oauth2callback/")
        or (path == "/" and request.query_params.get("state") and (request.query_params.get("code") or request.query_params.get("error")))
    )
    # Microsoft form_post callbacks use the saved one-time state and MSAL flow validation.
    outlook_form_post = request.method == "POST" and path == "/api/admin/outlook/auth/callback"
    if request.method not in {"GET", "HEAD", "OPTIONS"} and not outlook_form_post:
        origin = request.headers.get("origin")
        fetch_site = request.headers.get("sec-fetch-site", "").lower()
        if fetch_site in {"cross-site", "same-site"} or (
            origin is not None and not same_origin(origin, request.url.scheme, request.headers.get("host", ""))
        ):
            return JSONResponse({"detail": "不允许跨站请求"}, status_code=403)
    workspace_api2api = WORKSPACE_ENABLED and path.startswith(("/api/v1/", "/v1/", "/api2api/v1/"))
    workspace_ui_asset = WORKSPACE_ENABLED and path in {
        "/static/test-i18n-en.js", "/static/test-i18n.js", "/static/test-ui.js", "/static/test-ui.css",
        "/static/test-header.js", "/static/test-header.css", "/static/test-notifications.js", "/static/test-navigation.svg",
    }
    security = getattr(request.app.state.site_accounts, "account_security", None)
    if (security and security.rp_id == 'localhost' and request.method == 'GET' and not callback
            and request.url.hostname in {'127.0.0.1', '::1'}
            and path in {'/login', '/account', '/', '/admin', '/admin/access', '/test-features'}):
        query = '?' + request.url.query if request.url.query else ''
        return RedirectResponse(security.origin + path + query, status_code=303)
    security_login = security and path in {'/api/auth/login/start', '/api/auth/login/state', '/api/auth/login/cancel'}
    security_public = security and path in {"/api/auth/passkey/options", "/api/auth/passkey/verify", "/static/account-identity.js", "/static/vendor/passkeys/passkeys.js", '/static/login-security.js', '/static/login-security.css'}
    security_public = security_public or security_login
    public = callback or workspace_api2api or workspace_ui_asset or security_public or path in {"/login", "/api/auth/login", "/static/theme.css", "/static/theme.js"}
    role = request_access_role(request)
    finance_management = (WORKSPACE_ENABLED and path.startswith("/api/admin/finance/")
                          and request.state.site_user and request.state.site_user["role"] == "finance_manager")
    if not public and (role is None or (requires_admin_access(request) and role != "admin" and not finance_management)):
        if path.startswith("/api/"):
            return JSONResponse({"detail": "需要管理员权限" if role else "请先登录"}, status_code=403 if role else 401)
        if role:
            return RedirectResponse(scoped_url(request, "/"), status_code=303)
        return RedirectResponse("/login", status_code=303)
    actor = getattr(request.state, "site_actor", None)
    security_only = path.startswith("/api/auth/security") or path.startswith("/api/auth/passkey/")
    security_only = security_only or security_login
    security_only = security_only or path in {"/account", "/login", "/api/auth/login", "/logout", "/api/auth/logout", "/api/auth/me", "/api/auth/profile", "/api/auth/preferences"}
    security_only = security_only or path.startswith("/static/") or path.startswith("/api/test-ui/views/")
    security_only = security_only or (path == "/api/test-ui/preferences" and request.method in {"GET", "PUT"})
    # A first-time administrator may change an initial password, but a password-only
    # MFA-pending session cannot reset credentials or reach business endpoints.
    if actor and actor.get("security_limited") == "setup" and actor.get("must_change_password") and path == "/api/auth/password":
        security_only = True
    if actor and actor.get("security_limited") and not security_only and not workspace_api2api:
        if path.startswith("/api/"):
            return JSONResponse({"detail": "请先完成账户安全验证", "code": "security_setup_required"}, status_code=403)
        return RedirectResponse("/account#security", status_code=303)
    change_only = path in {"/login", "/api/auth/login", "/api/auth/logout", "/logout", "/api/auth/password", "/account"}
    change_only = change_only or security_login
    change_only = change_only or (request.method == "GET" and path in {"/api/auth/me", "/api/auth/profile", "/api/auth/preferences"})
    change_only = change_only or path.startswith("/static/") or (path.startswith("/api/test-ui/views/") and path.endswith(".js"))
    change_only = change_only or (security and path.startswith(("/api/auth/security", "/api/auth/passkey/")))
    change_only = change_only or (path == "/api/test-ui/preferences" and request.method in {"GET", "PUT"})
    if actor and actor.get("must_change_password") and not change_only:
        if path.startswith("/api/"):
            return JSONResponse({"detail": "请先修改初始密码", "code": "password_change_required"}, status_code=403)
        return RedirectResponse("/account?change_password=1", status_code=303)
    device = None
    if security and not is_preview(request) and not callback and not workspace_api2api:
        # Workspace navigation checks /api/auth/me. Ignore assets and background notification polls.
        page_visit = request.method == "GET" and path in {
            "/", "/account", "/admin", "/admin/access", "/test-features", "/api/auth/me",
            "/api/auth/security/sessions",
        }
        action = request.method in {"POST", "PUT", "PATCH", "DELETE"} and path.startswith("/api/") and not public
        if actor and (page_visit or action):
            try:
                await run_in_threadpool(security.note_activity, request.cookies.get(SESSION_COOKIE, ""))
            except sqlite3.Error as error:
                log_exception("更新登录设备活动时间", error)
        if request.method == "POST" and (path == "/login" or path.startswith("/api/auth/")):
            device = SESSION_DEVICE.set(device_labels(request.headers.get("user-agent", "")))
    token = READ_ONLY.set(is_preview(request))
    try:
        response = await call_next(request)
        if is_preview(request) and response.headers.get('location'):
            response.headers['location'] = scoped_url(request, response.headers['location'])
        return response
    finally:
        READ_ONLY.reset(token)
        if device is not None:
            SESSION_DEVICE.reset(device)


def remove_google_auth_session(session: Dict[str, object]) -> None:
    with AUTH_SESSION_LOCK:
        for key in (str(session["account_name"]), str(session["state"])):
            if AUTH_SESSIONS.get(key) is session:
                AUTH_SESSIONS.pop(key)


def finish_google_auth_session(
    session: Dict[str, object],
    callback: GoogleCallbackLink,
) -> Optional[AccountConfig]:
    with AUTH_SESSION_LOCK:
        completion_lock = session.setdefault("completion_lock", threading.Lock())
    if not completion_lock.acquire(blocking=False):
        raise RuntimeError("此 Google 授权正在处理中，请稍候，不要重复提交。")
    try:
        with AUTH_SESSION_LOCK:
            if session.get("cancelled") or AUTH_SESSIONS.get(str(session["state"])) is not session:
                raise RuntimeError("授权会话已取消或完成，请重新发起授权。")
        flow = session["flow"]
        if not isinstance(flow, InstalledAppFlow):
            raise RuntimeError("授权会话数据异常")
        credentials = session.get("credentials")
        if not isinstance(credentials, Credentials):
            fetch_google_oauth_token(flow, callback)
            credentials = flow.credentials
            if not isinstance(credentials, Credentials):
                raise RuntimeError("Google token 交换完成但未收到 credentials")
            session["credentials"] = credentials
        session["error"] = None
        event = session["event"]
        if session.get("managed"):
            cfg = complete_managed_gmail_auth(session, credentials)
            remove_google_auth_session(session)
            return cfg
        if hasattr(event, "set"):
            event.set()
        return None
    finally:
        completion_lock.release()


def fail_google_auth_session(
    session: Dict[str, object],
    error: Exception,
) -> str:
    detail = format_google_auth_error(error)
    session["error"] = detail
    event = session["event"]
    if not session.get("managed") and hasattr(event, "set"):
        event.set()
    return detail


def complete_oauth_callback(request: FastAPIRequest) -> HTMLResponse:
    try:
        callback = parse_google_callback_link(str(request.url))
    except GoogleCallbackLinkError as error:
        return HTMLResponse(f"Google 授权返回链接无效：{html.escape(str(error))}", status_code=400)

    with AUTH_SESSION_LOCK:
        session = AUTH_SESSIONS.get(callback.state)
    if not session:
        return HTMLResponse("授权会话不存在或已完成，请重新发起授权。", status_code=404)

    try:
        cfg = finish_google_auth_session(session, callback)
        if cfg:
            destination = "/admin" + ("?" + urllib.parse.urlencode({"group_id": cfg["owner_group_id"]}) if cfg.get("owner_group_id") else "")
            return HTMLResponse(
                "Google 授权完成，账号已开始监听。"
                f'<script>setTimeout(() => window.location.href = {json.dumps(destination)}, 800);</script>'
                f'<p><a href="{html.escape(destination, quote=True)}">返回控制台：{html.escape(cfg["email"])}</a></p>'
            )
        return HTMLResponse("Google 授权完成，token 已返回服务器。可以关闭此页面并回到终端。")
    except Exception as e:  # noqa: BLE001
        log_exception(
            f"Google OAuth 回调 account={session.get('account_name') or 'unknown'}",
            e,
        )
        detail = fail_google_auth_session(session, e)
        return HTMLResponse(f"Google 授权失败：{html.escape(detail)}", status_code=400)


@app.get("/oauth2callback/{account_name}", response_class=HTMLResponse)
def oauth2_callback(account_name: str, request: FastAPIRequest):
    return complete_oauth_callback(request)


class EncryptedGmailCredentials(Credentials):
    def refresh(self, request):
        super().refresh(request)
        if self.stop_event.is_set():
            raise GmailAuthCancelled
        write_oauth_json(self.token_file, gmail_token_json(self))


def get_gmail_service(cfg: AccountConfig, stop_event: threading.Event):
    creds = None
    token_file = cfg["token_file"]
    if os.path.exists(token_file):
        if OAUTH_FILES:
            info = read_oauth_json(token_file)
            if OAUTH_CLIENTS:
                info = gmail_token_info(OAUTH_CLIENTS, info)
            creds = EncryptedGmailCredentials.from_authorized_user_info(info, SCOPES)
            creds.token_file, creds.stop_event = token_file, stop_event
        else:
            creds = Credentials.from_authorized_user_file(token_file, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(partial(GoogleRequest(), timeout=(5, 15)))
            except Exception as e:  # noqa: BLE001
                if stop_event.is_set():
                    raise GmailAuthCancelled from e
                if mail_retry_reason(e):
                    raise
                log_exception(f"刷新 Gmail token account={cfg['name']}", e)
                if not should_reauth_after_google_refresh_error(e):
                    raise RuntimeError(format_google_auth_error(e)) from e
                backup_path = backup_token_file(token_file)
                suffix = f"，旧 token 已备份到 {backup_path}" if backup_path else ""
                print(f"[{cfg['name']}] token 刷新失败，将重新授权{suffix}：{error_diagnostic(e)}")
                creds = None
        if not creds or not creds.valid:
            if not OAUTH_CLIENTS and not os.path.exists(cfg["credential_file"]):
                raise FileNotFoundError(
                    f"{cfg['name']} 的 credential 文件未找到: {cfg['credential_file']}"
                )
            creds = request_gmail_browser_auth(cfg, stop_event)
        if stop_event.is_set():
            raise GmailAuthCancelled
        if not isinstance(creds, EncryptedGmailCredentials):
            write_oauth_json(token_file, gmail_token_json(creds))
            if OAUTH_FILES:
                creds = EncryptedGmailCredentials.from_authorized_user_info(json.loads(creds.to_json()), SCOPES)
                creds.token_file, creds.stop_event = token_file, stop_event

    return build("gmail", "v1", http=AuthorizedHttp(creds, http=httplib2.Http(timeout=15)))


def backup_token_file(token_file: str) -> Optional[str]:
    if not os.path.exists(token_file):
        return None
    account_name = os.path.splitext(os.path.basename(token_file))[0]
    backup_dir = os.path.join(GMAIL_TOKEN_BACKUP_DIR, account_name)
    ensure_private_directory(backup_dir)
    filename = (
        f"{os.path.basename(token_file)}.bak."
        f"{datetime.now().strftime('%Y%m%d%H%M%S')}"
    )
    backup_path = os.path.join(backup_dir, filename)
    if OAUTH_FILES:
        backup_path = str(unique_archive_path(Path(backup_dir), filename))
        OAUTH_FILES.copy(token_file, backup_path)
        os.remove(token_file)
        return backup_path
    os.replace(token_file, backup_path)
    secure_auth_file(backup_path)
    return backup_path


def decode_body(data: Optional[str]) -> str:
    if not data:
        return ""
    padded = data + "=" * (-len(data) % 4)
    try:
        return base64.urlsafe_b64decode(padded).decode("utf-8", errors="ignore")
    except Exception:
        return ""


def collect_text_from_payload(payload: Dict) -> List[str]:
    if not payload:
        return []

    texts: List[str] = []
    for part in payload.get("parts", []):
        texts.extend(collect_text_from_payload(part))

    mime = (payload.get("mimeType") or "").lower()
    body_data = payload.get("body", {}).get("data", "")
    if body_data and (mime.startswith("text/plain") or mime.startswith("text/html")):
        raw = decode_body(body_data)
        texts.append(raw)

    return texts


def message_header(message: Dict, name: str) -> str:
    expected = name.lower()
    for header in message.get("payload", {}).get("headers", []):
        if str(header.get("name") or "").lower() == expected:
            return str(header.get("value") or "")
    return ""


def sender_email(message: Dict) -> str:
    raw = message_header(message, "From").lower()
    match = re.search(r"<([^<>\s]+@[^<>\s]+)>", raw)
    if match:
        return match.group(1)
    match = re.search(r"\b[^\s<>]+@[^\s<>]+\b", raw)
    return match.group(0).strip(".,;\"") if match else ""


def gmail_incoming_mail(message: Dict) -> IncomingMail:
    snippet = message.get("snippet", "")
    subject = message_header(message, "Subject")
    payload_texts = collect_text_from_payload(message.get("payload", {}))
    return IncomingMail(
        message_id=str(message.get("id") or ""),
        sender=sender_email(message),
        subject=subject,
        body="\n".join([snippet] + payload_texts),
        received_at=int(message.get("internalDate") or 0) // 1000,
    )


def extract_verification_code(message: Dict) -> Optional[str]:
    result = extract_configured_result(gmail_incoming_mail(message))
    return result["value"] if result and result["type"] == "code" else None


def extract_configured_result(message: IncomingMail) -> Optional[Dict[str, str]]:
    for rule in MAIL_FILTERS:
        if not rule.get("enabled", True):
            continue
        if rule.get("builtin"):
            code = extract_code_from_mail(message, OPENAI_CODE_SENDERS)
            result = {"type": "code", "value": code} if code else None
        else:
            result = extract_mail_result(message, rule)
        if result:
            return {**result, "code": result["value"] if result["type"] == "code" else "",
                    "rule_id": rule["id"], "rule_name": rule["name"],
                    "sender": message.sender, "message_id": message.message_id,
                    "subject": message.subject or "（无主题）"}
    return None


def parse_subject(message: Dict) -> str:
    return message_header(message, "Subject") or "（无主题）"


def mark_as_read(service, message_id: str):
    service.users().messages().batchModify(
        userId="me",
        body={"ids": [message_id], "removeLabelIds": ["UNREAD"]},
    ).execute()


def read_history_id(cfg: AccountConfig) -> int:
    path = os.path.join(HISTORY_ID_DIR, f"{cfg['name']}.history")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            content = f.read().strip()
            if content.isdigit():
                return int(content)
    return 0


def write_history_id(cfg: AccountConfig, history_id: int):
    path = os.path.join(HISTORY_ID_DIR, f"{cfg['name']}.history")
    write_json_atomic(path, history_id)


def save_state(name: str, patch: Dict[str, Optional[str]]):
    with STATE_LOCK:
        if name in STATE:
            STATE[name].update(patch)


def store_code_result(
    cfg: AccountConfig,
    result: Dict[str, str],
    status: str = "监听中",
) -> bool:
    result = {"type": "code", "value": result.get("code", ""), **result}
    inserted = append_code_record(
        cfg["name"],
        {
            **result,
            "code": result["code"],
            "message_id": result["message_id"],
            "subject": result["subject"],
            "created_at": now_iso(),
            "email": cfg["email"],
        },
    )
    if not inserted:
        return False
    save_state(
        cfg["name"],
        {
            "last_code": result["code"],
            "result_type": result["type"],
            "result_value": result["value"],
            "rule_name": result.get("rule_name", ""),
            "rule_id": result.get("rule_id", ""),
            "message_id": result["message_id"],
            "subject": result["subject"],
            "updated_at": now_iso(),
            "status": status,
        },
    )
    return True


def process_message(service, cfg: AccountConfig, message_id: str) -> Optional[Dict[str, str]]:
    msg = service.users().messages().get(userId="me", id=message_id, format="full").execute()

    labels = msg.get("labelIds", [])
    if "UNREAD" not in labels:
        return None

    return extract_configured_result(gmail_incoming_mail(msg))


def capture_gmail_message(service, cfg: AccountConfig, message_id: str, status: str = "监听中") -> None:
    try:
        result = process_message(service, cfg, message_id)
        if result:
            store_code_result(cfg, result, status=status)
            mark_as_read(service, result["message_id"])
    except HttpError as error:
        # An individual message can disappear after it was listed.
        if error.resp.status != 404:
            raise


def scan_unread_once(service, cfg: AccountConfig, stop_event: Optional[threading.Event] = None):
    stop_event = stop_event or threading.Event()
    params = {"userId": "me", "q": mail_filter_search_query(), "maxResults": 100}
    message_ids = {}
    while not stop_event.is_set():
        response = service.users().messages().list(**params).execute()
        for item in response.get("messages", []):
            message_ids[item["id"]] = None
        page_token = response.get("nextPageToken")
        if not page_token:
            break
        params["pageToken"] = page_token

    # Marking messages read would change the unread query while it is being paginated.
    for message_id in message_ids:
        if stop_event.is_set():
            return
        capture_gmail_message(service, cfg, message_id, status="已完成（补扫）")


class GmailHistoryExpired(RuntimeError):
    pass


def scan_gmail_history(service, cfg: AccountConfig, history_id: int, stop_event: threading.Event) -> Optional[int]:
    params = {"userId": "me", "startHistoryId": history_id, "maxResults": MAX_POLL_RESULTS}
    while not stop_event.is_set():
        try:
            response = service.users().history().list(**params).execute()
        except HttpError as error:
            if error.resp.status in (404, 410):
                raise GmailHistoryExpired from error
            raise
        for item in response.get("history", []):
            for added in item.get("messagesAdded", []):
                if stop_event.is_set():
                    return None
                message_id = added.get("message", {}).get("id")
                if message_id:
                    capture_gmail_message(service, cfg, message_id)
        page_token = response.get("nextPageToken")
        if not page_token:
            return None if stop_event.is_set() else int(response.get("historyId") or history_id)
        params["pageToken"] = page_token
    return None


def wait_for_mail_retry(name, stop_event, reason, previous_delay):
    delay = min(60, previous_delay * 2) if previous_delay else 5
    save_state(name, {"status": f"{reason}，{delay} 秒后自动重试"})
    stop_event.wait(delay)
    return delay


def watch_gmail_account(cfg: AccountConfig, stop_event: Optional[threading.Event] = None):
    stop_event = stop_event or threading.Event()
    name = cfg["name"]
    save_state(name, {"status": "启动中"})

    try:
        service = None
        retry_delay = 0
        history_id = read_history_id(cfg)
        scan_pending = True
        while not stop_event.is_set():
            try:
                if service is None:
                    service = get_gmail_service(cfg, stop_event)
                    if stop_event.is_set():
                        return
                catchup = scan_pending
                if scan_pending:
                    # Get the baseline before scanning so mail arriving during the scan
                    # is still visible to the next incremental query.
                    baseline = history_id
                    if not baseline:
                        profile = service.users().getProfile(userId="me").execute()
                        baseline = int(profile["historyId"])
                    scan_unread_once(service, cfg, stop_event)
                    if stop_event.is_set():
                        break
                    if not history_id:
                        write_history_id(cfg, baseline)
                        history_id = baseline
                    scan_pending = False

                next_history_id = scan_gmail_history(service, cfg, history_id, stop_event)
                if next_history_id is None:
                    break
                if next_history_id != history_id:
                    write_history_id(cfg, next_history_id)
                    history_id = next_history_id
                save_state(name, {"status": "监听中"})
                if catchup:
                    print("[gmail] 邮箱监听补扫完成", flush=True)
                retry_delay = 0

            except GmailAuthCancelled:
                return
            except GmailHistoryExpired:
                save_state(name, {"status": "历史游标过期，补扫"})
                history_id = 0
                scan_pending = True
            except Exception as e:  # noqa: BLE001
                if stop_event.is_set():
                    return
                reason = mail_retry_reason(e)
                if service is None and not reason:
                    raise
                log_exception(f"Gmail 监听 account={name}", e)
                if reason:
                    scan_pending = True
                    retry_delay = wait_for_mail_retry(name, stop_event, reason, retry_delay)
                    continue
                if (isinstance(e, RefreshError) and should_reauth_after_google_refresh_error(e)
                        or isinstance(e, HttpError) and e.resp.status == 401):
                    save_state(name, {"status": "需重新授权"})
                    break
                status = f"API 错误: {e.resp.status}" if isinstance(e, HttpError) else f"运行错误: {error_diagnostic(e)}"
                save_state(name, {"status": status})

            stop_event.wait(CHECK_INTERVAL_SECONDS)
    except Exception as e:  # noqa: BLE001
        log_exception(f"启动 Gmail 监听 account={name}", e)
        save_state(name, {"status": f"启动失败: {error_diagnostic(e)}"})
    finally:
        with MAIL_WATCHERS_LOCK:
            current = MAIL_WATCHERS.get(name)
            if current and current.get("thread") is threading.current_thread():
                MAIL_WATCHERS.pop(name, None)


def process_outlook_message(
    mailbox: OutlookMailbox,
    cfg: AccountConfig,
    message: Dict[str, Any],
) -> Optional[Dict[str, str]]:
    if message.get("isRead") is True:
        return None
    incoming = outlook_incoming_mail(message)
    extractor = globals().get("extract_configured_result")
    if extractor:
        return extractor(incoming)
    code = extract_code_from_mail(incoming, OPENAI_CODE_SENDERS)
    return {"code": code, "message_id": incoming.message_id, "subject": incoming.subject or "（无主题）"} if code else None


def save_outlook_cache(mailbox: OutlookMailbox, cfg: AccountConfig) -> None:
    mailbox.save_refreshed_cache(
        lambda value: write_oauth_json(str(cfg["token_file"]), value)
    )


def scan_outlook_unread_once(
    mailbox: OutlookMailbox,
    cfg: AccountConfig,
    status: str = "监听中",
) -> bool:
    messages = mailbox.get_unread_messages(limit=max(1, OUTLOOK_CATCHUP_LIMIT))
    save_outlook_cache(mailbox, cfg)
    got = False
    for message in reversed(messages):
        try:
            result = process_outlook_message(mailbox, cfg, message)
            if result:
                saved = store_code_result(cfg, result, status=status)
                got = saved or got
                mailbox.mark_as_read(result["message_id"])
        except (OutlookAuthorizationRequired, OutlookAPIError):
            raise
        except Exception as error:  # noqa: BLE001
            if mail_retry_reason(error):
                raise
            log_exception(f"Outlook 邮件处理 account={cfg['name']}", error)
    return got


def watch_outlook_account(
    cfg: AccountConfig,
    stop_event: Optional[threading.Event] = None,
) -> None:
    stop_event = stop_event or threading.Event()
    name = cfg["name"]
    save_state(name, {"status": "启动中"})
    try:
        settings = load_outlook_settings(
            f"{APP_BASE_URL}/api/admin/outlook/auth/callback"
        )
        mailbox = None
        retry_delay = 0
        connected = False
        first_scan = True
        while not stop_event.is_set():
            try:
                if mailbox is None:
                    mailbox = OutlookMailbox(settings, str(cfg["token_file"]), cfg["email"], oauth_files=OAUTH_FILES)
                    if stop_event.is_set():
                        return
                if not connected:
                    profile = mailbox.connect()
                    if stop_event.is_set():
                        return
                    if profile["email"].lower() != cfg["email"].lower():
                        raise OutlookAuthorizationRequired(
                            f"Outlook token 账号与记录不一致：{profile['email']}"
                        )
                    save_outlook_cache(mailbox, cfg)
                    connected = True
                got = scan_outlook_unread_once(
                    mailbox, cfg, status="已完成（补扫）" if first_scan else "监听中"
                )
                if stop_event.is_set():
                    return
                if first_scan:
                    print("[outlook] 邮箱监听补扫完成", flush=True)
                first_scan = False
                retry_delay = 0
                if not got:
                    save_state(name, {"status": "监听中"})
            except OutlookAuthorizationRequired as error:
                if stop_event.is_set():
                    return
                log_exception(f"Outlook 授权失效 account={name}", error)
                save_state(name, {"status": "需重新授权"})
                break
            except Exception as error:  # noqa: BLE001
                if stop_event.is_set():
                    return
                reason = mail_retry_reason(error)
                if mailbox is None and not reason:
                    raise
                log_exception(f"Outlook 监听 account={name}", error)
                if reason:
                    first_scan = True
                    retry_delay = wait_for_mail_retry(name, stop_event, reason, retry_delay)
                    continue
                if isinstance(error, OutlookAPIError):
                    if error.status in {401, 403}:
                        save_state(name, {"status": f"需重新授权: HTTP {error.status}"})
                        break
                    save_state(name, {"status": f"API 错误: {error.status}"})
                else:
                    save_state(name, {"status": f"运行错误: {error_diagnostic(error)}"})
            stop_event.wait(max(1, OUTLOOK_POLL_INTERVAL_SECONDS))
    except Exception as error:  # noqa: BLE001
        log_exception(f"启动 Outlook 监听 account={name}", error)
        save_state(name, {"status": f"启动失败: {error_diagnostic(error)}"})
    finally:
        with MAIL_WATCHERS_LOCK:
            current = MAIL_WATCHERS.get(name)
            if current and current.get("thread") is threading.current_thread():
                MAIL_WATCHERS.pop(name, None)


def start_mail_watcher(cfg: AccountConfig) -> bool:
    if cfg.get("owner_group_id") and not app.state.site_accounts.group_exists(cfg["owner_group_id"]):
        save_state(cfg["name"], {"status": "所属小组已移除，监听已停止"})
        return False
    if not cfg.get("enabled", True):
        save_state(cfg["name"], {"status": "已停用"})
        return False
    ensure_mail_state(cfg)
    if not EXTERNAL_WATCHERS:
        save_state(cfg["name"], {"status": EXTERNAL_WATCHERS_DISABLED_STATUS})
        return False
    provider = cfg.get("provider", "gmail")
    targets = {
        "gmail": watch_gmail_account,
        "outlook": watch_outlook_account,
    }
    target = targets.get(provider)
    if target is None:
        save_state(cfg["name"], {"status": f"不支持的邮箱类型: {provider}"})
        return False
    with MAIL_WATCHERS_LOCK:
        current = MAIL_WATCHERS.get(cfg["name"])
        if current and current.get("thread") and current["thread"].is_alive():
            return False
        stop_event = threading.Event()
        thread = threading.Thread(
            target=target,
            args=(cfg, stop_event),
            daemon=True,
            name=f"{provider}-{cfg['name']}",
        )
        MAIL_WATCHERS[cfg["name"]] = {
            "thread": thread,
            "stop_event": stop_event,
            "provider": provider,
        }
        thread.start()
    return True


def stop_mail_watcher(name: str, cancel_auth: bool = True) -> None:
    with MAIL_WATCHERS_LOCK:
        current = MAIL_WATCHERS.pop(name, None)
    if current:
        current["stop_event"].set()
        thread = current.get("thread")
        if thread and thread is not threading.current_thread():
            thread.join(timeout=CHECK_INTERVAL_SECONDS + 2)

    if cancel_auth:
        with AUTH_SESSION_LOCK:
            session = AUTH_SESSIONS.get(name)
            if session:
                session["error"] = "账号监听已停止"
                session["cancelled"] = True
                for key in (name, str(session.get("state") or "")):
                    if AUTH_SESSIONS.get(key) is session:
                        AUTH_SESSIONS.pop(key)
                event = session.get("event")
                if hasattr(event, "set"):
                    event.set()
        with OUTLOOK_AUTH_SESSION_LOCK:
            stale_states = [
                state
                for state, session in OUTLOOK_AUTH_SESSIONS.items()
                if isinstance(session.get("cfg"), dict)
                and session["cfg"].get("name") == name
            ]
            for state in stale_states:
                OUTLOOK_AUTH_SESSIONS.pop(state, None)


def complete_managed_gmail_auth(
    session: Dict[str, object], credentials: Credentials
) -> AccountConfig:
    raw_cfg = session.get("cfg")
    if not isinstance(raw_cfg, dict):
        raise RuntimeError("Gmail 授权会话缺少账号配置")
    cfg = dict(raw_cfg)
    validate_group_mail_session(session)
    service = build("gmail", "v1", http=AuthorizedHttp(credentials, http=httplib2.Http(timeout=15)))
    profile = service.users().getProfile(userId="me").execute()
    if session.get("cancelled"):
        raise RuntimeError("授权会话已取消，请重新发起授权。")
    email = str(profile.get("emailAddress") or "").strip()
    if not email:
        raise RuntimeError("Google 授权成功，但无法读取 Gmail 地址")

    expected_email = str(cfg.get("email") or "")
    if (session.get("managed_action") == "reauth" and expected_email not in {"未配置", "等待授权"}
            and expected_email.casefold() != email.casefold()):
        raise RuntimeError(f"选择的 Gmail 账号与原账号不一致：{email}")
    if session.get("managed_action") == "add":
        with MAIL_ACCOUNTS_LOCK:
            duplicate = next(
                (
                    item
                    for item in ACCOUNTS
                    if item.get("provider", "gmail") == "gmail"
                    and item["email"].lower() == email.lower()
                    and item.get("owner_group_id") == cfg.get("owner_group_id")
                ),
                None,
            )
        if duplicate:
            cfg = dict(duplicate)

    cfg["email"] = email
    cfg["provider"] = "gmail"
    cfg["enabled"] = True
    validate_group_mail_session(session)
    stop_mail_watcher(str(cfg["name"]), cancel_auth=False)
    AUTH_ARTIFACT_VERSIONS.write_json(
        str(cfg["token_file"]),
        gmail_token_json(credentials),
        provider="gmail",
        resource_id=cfg["name"],
        source=str(session.get("managed_action") or "oauth"),
        writer=write_json_atomic,
    )

    with MAIL_ACCOUNTS_LOCK:
        index = next((i for i, item in enumerate(ACCOUNTS) if item["name"] == cfg["name"]), None)
        if index is None:
            ACCOUNTS.append(cfg)
        else:
            current = ACCOUNTS[index]
            if current["email"].casefold() == email.casefold():
                mailbox_resource_key(current)
                cfg.update(resource_id=current["resource_id"], listed=current["listed"], note=current.get("note", ""))
            ACCOUNTS[index] = cfg
    save_mail_accounts()
    ensure_mail_state(cfg)
    save_state(cfg["name"], {"email": email, "status": "授权完成，正在启动"})
    start_mail_watcher(cfg)
    return cfg


def complete_managed_outlook_auth(
    session: Dict[str, Any],
    response: Dict[str, str],
) -> AccountConfig:
    authorization = session.get("authorization")
    flow = session.get("flow")
    raw_cfg = session.get("cfg")
    if not isinstance(authorization, OutlookAuthorization):
        raise RuntimeError("Outlook 授权会话数据异常")
    if not isinstance(flow, dict) or not isinstance(raw_cfg, dict):
        raise RuntimeError("Outlook 授权会话缺少账号配置")

    validate_group_mail_session(session)
    access_token = authorization.complete(flow, response)
    profile = fetch_outlook_profile(access_token)
    email = profile["email"]
    cfg: AccountConfig = dict(raw_cfg)
    action = str(session.get("managed_action") or "add")
    expected_email = str(cfg.get("email") or "")

    if (
        action == "reauth"
        and expected_email not in {"未配置", "等待授权"}
        and expected_email.lower() != email.lower()
    ):
        raise RuntimeError(f"选择的 Outlook 账号与原账号不一致：{email}")

    if action == "add":
        with MAIL_ACCOUNTS_LOCK:
            duplicate = next(
                (
                    item
                    for item in ACCOUNTS
                    if item.get("provider") == "outlook"
                    and item["email"].lower() == email.lower()
                    and item.get("owner_group_id") == cfg.get("owner_group_id")
                ),
                None,
            )
        if duplicate:
            cfg = dict(duplicate)

    cfg["email"] = email
    cfg["provider"] = "outlook"
    cfg["enabled"] = True
    validate_group_mail_session(session)
    stop_mail_watcher(str(cfg["name"]), cancel_auth=False)
    AUTH_ARTIFACT_VERSIONS.write_json(
        str(cfg["token_file"]),
        authorization.serialized_cache(),
        provider="outlook",
        resource_id=cfg["name"],
        source=str(session.get("managed_action") or "oauth"),
        writer=write_json_atomic,
    )

    with MAIL_ACCOUNTS_LOCK:
        index = next(
            (i for i, item in enumerate(ACCOUNTS) if item["name"] == cfg["name"]),
            None,
        )
        if index is None:
            ACCOUNTS.append(cfg)
        else:
            current = ACCOUNTS[index]
            if current["email"].casefold() == email.casefold():
                mailbox_resource_key(current)
                cfg.update(resource_id=current["resource_id"], listed=current["listed"], note=current.get("note", ""))
            ACCOUNTS[index] = cfg
    save_mail_accounts()
    ensure_mail_state(cfg)
    save_state(cfg["name"], {"email": email, "status": "授权完成，正在启动"})
    start_mail_watcher(cfg)
    return cfg


def account_auth_file(cfg: AccountConfig) -> str:
    return str(cfg.get("token_file") or "")


def sanitize_mail_account(cfg: AccountConfig) -> Dict[str, Any]:
    with STATE_LOCK:
        state = dict(STATE.get(cfg["name"], {}))
    auth_file = account_auth_file(cfg)
    return {
        "name": cfg["name"],
        "resource_key": mailbox_resource_key(cfg),
        "listed": cfg.get("listed") is True,
        "email": cfg["email"],
        "provider": cfg.get("provider", "gmail"),
        "enabled": cfg.get("enabled", True),
        "authorized": bool(auth_file and os.path.exists(auth_file)),
        "token_updated_at": (
            datetime.fromtimestamp(os.path.getmtime(auth_file), timezone.utc).isoformat()
            if auth_file and os.path.exists(auth_file)
            else None
        ),
        "status": state.get("status") or "未知",
        "updated_at": state.get("updated_at"),
        "has_gpt_password": gpt_password_for_account(cfg) is not None,
        "has_totp_secret": totp_secret_for_account(cfg) is not None,
    }


def gpt_password_for_account(cfg: AccountConfig) -> Optional[str]:
    return CREDENTIAL_STORE.get(cfg["email"], "password")


def totp_secret_for_account(cfg: AccountConfig) -> Optional[str]:
    return CREDENTIAL_STORE.get(cfg["email"], "secret")


@app.on_event("startup")
def start_watchers():
    if IS_TEST:
        app.state.site_accounts.ensure_admin(os.getenv("TEST_ADMIN_PASSWORD", ""))
    else:
        app.state.site_accounts.check_admin_setup()
    print(f"{APP_MODE} 版已启用网站账号登录；最高管理员用户名：admin")
    print(f"异常日志：{os.path.abspath(ERROR_LOG_FILE)}")
    save_mail_accounts()
    prune_code_histories()
    load_codex_accounts()
    register_existing_auth_artifacts()
    if AUTH_ARTIFACT_CLEANUP:
        cleanup = AUTH_ARTIFACT_VERSIONS.prune(
            keep_history=AUTH_ARTIFACT_KEEP_HISTORY,
            max_age_days=AUTH_ARTIFACT_MAX_AGE_DAYS,
            extra_directories=(GMAIL_TOKEN_BACKUP_DIR, CODEX_AUTH_BACKUP_DIR),
        )
        print(
            f"{APP_MODE} 版授权归档清理完成："
            f"删除 {cleanup['removed_files']} 个文件和 {cleanup['removed_recovery_points']} 个恢复点，"
            f"保留 {cleanup['remaining_entries']} 条记录，"
            f"加密恢复点 {cleanup['recovery_point']}"
        )
    CREDENTIAL_STORE.migrate(
        [cfg for cfg in ACCOUNTS if not cfg.get('owner_group_id')] + [{"name": f"codex:{item['id']}", "email": item.get("email") or ""} for item in CODEX_ACCOUNTS.values()],
        GPT_PASSWORD_STORE, TOTP_SECRET_STORE, {} if IS_TEST else os.environ,
    )
    ensure_gpt_pool()
    import_codex_auth_file(refresh_snapshot=False, overwrite_existing_tokens=False)
    if not IS_TEST:
        history_stop = threading.Event()
        app.state.mail_history_stop = history_stop
        threading.Thread(target=mail_history_sweep, args=(history_stop,), daemon=True).start()
    if EXTERNAL_WATCHERS:
        threading.Thread(target=codex_refresh_loop, daemon=True).start()
        for cfg in ACCOUNTS:
            start_mail_watcher(cfg)
    else:
        for cfg in ACCOUNTS:
            ensure_mail_state(cfg)
            save_state(cfg["name"], {"status": EXTERNAL_WATCHERS_DISABLED_STATUS})


@app.get("/")
def index(request: FastAPIRequest):
    if request.query_params.get("state") and (request.query_params.get("code") or request.query_params.get("error")):
        return complete_oauth_callback(request)
    return render_index_page(request)


@app.get("/preview")
def preview_page(request: FastAPIRequest):
    return render_index_page(request, preview=True)


def render_index_page(request: FastAPIRequest, preview: bool = False):
    page = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    role = request_access_role(request)
    admin_link = '<a class="small-btn" href="/admin">账号控制台</a>' if not WORKSPACE_ENABLED else ""
    test_features_link = '<a class="small-btn" href="/test-features">测试版 API 与财务</a>' if not WORKSPACE_ENABLED else ""
    preview_banner = (
        '<div class="preview-banner" role="status">用户账户主页预览：仅显示所选账户分组中已分配且上架的资源。请在账户管理中选择预览对象。'
        '<a href="/admin">返回账号控制台</a></div>'
        if preview and not WORKSPACE_ENABLED
        else ""
    )
    subject_id = request.query_params.get("user_id")
    if not subject_id and request.state.site_user:
        subject_id = request.state.site_user["id"]
    preview_script = ("<script>window.__USER_PREVIEW__ = true;window.__PREVIEW_USER_ID__ = "
                      + json.dumps(subject_id) + ";</script>") if preview and not WORKSPACE_ENABLED else ""
    performance_mode = "test" if IS_TEST else "disabled"
    performance_script = '<script src="/static/performance-monitor.js"></script>' if IS_TEST else ""
    return HTMLResponse(
        themed_page(page, request)
        .replace('data-performance-monitor="disabled"', f'data-performance-monitor="{performance_mode}"', 1)
        .replace("<!-- PERFORMANCE_MONITOR_SCRIPT -->", performance_script, 1)
        .replace("<!-- ADMIN_CONSOLE_LINK -->", admin_link if role == "admin" and not preview else "")
        .replace("<!-- TEST_FEATURES_LINK -->", test_features_link)
        .replace("<!-- PREVIEW_BANNER -->", preview_banner)
        .replace("<!-- PREVIEW_SCRIPT -->", preview_script),
        headers={"Cache-Control": "no-store, private", "Pragma": "no-cache"},
    )


@app.get("/admin")
def admin_page(request: FastAPIRequest):
    page = prepare_console((STATIC_DIR / "admin.html").read_text(encoding="utf-8"), request)
    performance_mode = "test" if IS_TEST else "disabled"
    performance_script = '<script src="/static/performance-monitor.js"></script>' if IS_TEST else ""
    test_features_link = ""
    return_resource_link = '<a class="btn" href="/">返回账号主页</a>' if not WORKSPACE_ENABLED else ""
    return HTMLResponse(
        themed_page(page, request)
        .replace('data-performance-monitor="disabled"', f'data-performance-monitor="{performance_mode}"', 1)
        .replace("<!-- PERFORMANCE_MONITOR_SCRIPT -->", performance_script, 1)
        .replace("<!-- TEST_FEATURES_LINK -->", test_features_link, 1)
        .replace("<!-- RETURN_RESOURCE_LINK -->", return_resource_link, 1),
        headers={"Cache-Control": "no-store, private", "Pragma": "no-cache"},
    )


@app.get("/group-console")
def old_group_console():
    return RedirectResponse("/admin", status_code=303)


@app.get("/api/codes")
def get_codes(request: FastAPIRequest):
    visible_accounts = account_groups()
    allowed_mailboxes = {
        mailbox["name"] for account in visible_accounts if can_access_account(request, account["login"])
        for mailbox in account["mail"]
    }
    administrator = request_access_role(request) == "admin"
    with MAIL_ACCOUNTS_LOCK:
        accounts = {item["name"]: item for item in ACCOUNTS}
    data = [public_mailbox(cfg, gpt_only=True) for name, cfg in accounts.items()
            if (can_access_group_mailbox(request, cfg) if cfg.get("owner_group_id") else
                administrator or name in allowed_mailboxes or can_access_mailbox_resource(request, cfg))]
    for item in data:
        cfg = accounts[item["name"]]
        via_gpt = not cfg.get("owner_group_id") and (administrator or item["name"] in allowed_mailboxes)
        item["has_gpt_password"] = via_gpt and gpt_password_for_account(cfg) is not None
        item["has_totp_secret"] = via_gpt and totp_secret_for_account(cfg) is not None
    return JSONResponse(
        content={"items": data, "updated_at": now_iso()},
        headers={"Cache-Control": "no-store, private"},
    )


@app.get("/api/mailboxes")
def get_mailbox_resources(request: FastAPIRequest):
    with MAIL_ACCOUNTS_LOCK:
        accounts = list(ACCOUNTS)
    groups = visible_groups(request, is_user_preview)
    names = {group["id"]: group["name"] for group in groups}
    items = []
    for cfg in accounts:
        if can_access_mailbox_resource(request, cfg):
            item = public_mailbox(cfg)
            if cfg.get("owner_group_id"):
                item.update(private_group_id=cfg["owner_group_id"], private_group_name=names.get(cfg["owner_group_id"], "小组私有"))
            items.append(item)
    return JSONResponse(
        content={"items": items,
                 "updated_at": now_iso()},
        headers={"Cache-Control": "no-store, private"},
    )


@app.post("/api/accounts/{account_name}/gpt-password")
@app.post("/api/mail/accounts/{account_name}/gpt-password")
@app.post("/api/gmail/accounts/{account_name}/gpt-password")
def get_gpt_password(account_name: str, request: FastAPIRequest):
    cfg = find_login_account(account_name)
    if not cfg or not can_access_account(request, cfg["email"]):
        return JSONResponse(content={"detail": f"未找到账号：{account_name}"}, status_code=404)
    password = gpt_password_for_account(cfg)
    if password is None:
        return JSONResponse(content={"detail": "该账号未配置 GPT 密码"}, status_code=404)
    return JSONResponse(
        content={"password": password},
        headers={"Cache-Control": "no-store, private", "Pragma": "no-cache"},
    )


@app.put("/api/admin/accounts/{account_name}/gpt-password")
@app.put("/api/admin/mail/accounts/{account_name}/gpt-password")
async def set_gpt_password(account_name: str, request: FastAPIRequest):
    cfg = find_login_account(account_name)
    if not cfg:
        return JSONResponse(content={"detail": f"未找到账号：{account_name}"}, status_code=404)

    body = await request.body()
    if len(body) > 8192:
        return JSONResponse(content={"detail": "GPT 密码内容过长"}, status_code=413)
    try:
        payload = json.loads(body.decode("utf-8"))
        password = payload.get("password") if isinstance(payload, dict) else None
        if not isinstance(password, str):
            raise AccountPasswordError("请求缺少 GPT 密码")
        reason = payload.get("password_reason") if isinstance(payload, dict) else None
        if reason not in {None, "external_backfill"}:
            raise AccountPasswordError("未知密码修改来源")
        if reason == "external_backfill" and request_access_role(request) != "admin":
            return JSONResponse(content={"detail": "只有 admin 可以标记外部密码回填"}, status_code=403)
        CREDENTIAL_STORE.set(
            cfg["email"], "password", password, actor=gpt_history_actor(request),
            change_reason=reason,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, AccountPasswordError) as error:
        return JSONResponse(content={"detail": str(error)}, status_code=400)

    return JSONResponse(
        content={"ok": True, "item": sanitize_login_account(cfg)},
        headers={"Cache-Control": "no-store, private", "Pragma": "no-cache"},
    )


@app.delete("/api/admin/accounts/{account_name}/gpt-password")
@app.delete("/api/admin/mail/accounts/{account_name}/gpt-password")
def delete_gpt_password(account_name: str, request: FastAPIRequest):
    cfg = find_login_account(account_name)
    if not cfg:
        return JSONResponse(content={"detail": f"未找到账号：{account_name}"}, status_code=404)
    CREDENTIAL_STORE.delete(cfg["email"], "password", actor=gpt_history_actor(request))
    return JSONResponse(
        content={"ok": True, "item": sanitize_login_account(cfg)},
        headers={"Cache-Control": "no-store, private", "Pragma": "no-cache"},
    )


@app.post("/api/accounts/{account_name}/totp-code")
def get_totp_code(account_name: str, request: FastAPIRequest):
    cfg = find_login_account(account_name)
    if not cfg or not can_access_account(request, cfg["email"]):
        return JSONResponse(content={"detail": "未找到账号"}, status_code=404)
    secret = totp_secret_for_account(cfg)
    if secret is None:
        return JSONResponse(content={"detail": "该账号未配置身份验证器(2FA)"}, status_code=404)
    try:
        result = generate_totp_code(secret, time.time())
    except AccountPasswordError as error:
        return JSONResponse(content={"detail": str(error)}, status_code=400)
    return JSONResponse(
        content=result,
        headers={"Cache-Control": "no-store, private", "Pragma": "no-cache"},
    )


@app.post("/api/accounts/{account_name}/totp-secret")
@app.post("/api/mail/accounts/{account_name}/totp-secret")
@app.post("/api/gmail/accounts/{account_name}/totp-secret")
def get_totp_secret(account_name: str, request: FastAPIRequest):
    cfg = find_login_account(account_name)
    if not cfg or not can_access_account(request, cfg["email"]):
        return JSONResponse(content={"detail": f"未找到账号：{account_name}"}, status_code=404)
    secret = totp_secret_for_account(cfg)
    if secret is None:
        return JSONResponse(content={"detail": "该账号未配置身份验证器(2FA)"}, status_code=404)
    return JSONResponse(
        content={"secret": secret},
        headers={"Cache-Control": "no-store, private", "Pragma": "no-cache"},
    )

@app.put("/api/admin/accounts/{account_name}/totp-secret")
@app.put("/api/admin/mail/accounts/{account_name}/totp-secret")
async def set_totp_secret(account_name: str, request: FastAPIRequest):
    cfg = find_login_account(account_name)
    if not cfg:
        return JSONResponse(content={"detail": f"未找到账号：{account_name}"}, status_code=404)
    body = await request.body()
    if len(body) > 8192:
        return JSONResponse(content={"detail": "2FA 密钥内容过长"}, status_code=413)
    try:
        payload = json.loads(body.decode("utf-8"))
        secret = normalize_totp_secret(
            payload.get("secret") if isinstance(payload, dict) else None
        )
        CREDENTIAL_STORE.set(cfg["email"], "secret", secret, actor=gpt_history_actor(request))
    except (UnicodeDecodeError, json.JSONDecodeError, AccountPasswordError) as error:
        return JSONResponse(content={"detail": str(error)}, status_code=400)
    return JSONResponse(content={"ok": True, "item": sanitize_login_account(cfg)})

@app.delete("/api/admin/accounts/{account_name}/totp-secret")
@app.delete("/api/admin/mail/accounts/{account_name}/totp-secret")
def delete_totp_secret(account_name: str, request: FastAPIRequest):
    cfg = find_login_account(account_name)
    if not cfg:
        return JSONResponse(content={"detail": f"未找到账号：{account_name}"}, status_code=404)
    CREDENTIAL_STORE.delete(cfg["email"], "secret", actor=gpt_history_actor(request))
    return JSONResponse(content={"ok": True, "item": sanitize_login_account(cfg)})

@app.get("/api/admin/mail/accounts")
@app.get("/api/admin/gmail/accounts")
def get_mail_accounts():
    with MAIL_ACCOUNTS_LOCK:
        items = [{**sanitize_mail_account(item), "note": item.get("note", "")} for item in ACCOUNTS
                 if not item.get("owner_group_id")]
    return JSONResponse(content={"items": items, "updated_at": now_iso()})


@app.get("/api/admin/mail-filters")
@app.get("/api/admin/mail/filters")
def get_mail_filters():
    with MAIL_FILTERS_LOCK:
        items = [dict(item) for item in MAIL_FILTERS]
    return JSONResponse(content={"items": items, "updated_at": now_iso()})


async def mail_filter_payload(request: FastAPIRequest) -> Dict[str, Any]:
    body = await request.body()
    if len(body) > 8192:
        raise ValueError("收件设置内容过长")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("收件设置必须是 JSON") from error
    if not isinstance(payload, dict):
        raise ValueError("收件设置格式无效")
    return payload


@app.post("/api/admin/mail-filters")
@app.post("/api/admin/mail/filters")
async def create_mail_filter(request: FastAPIRequest):
    global MAIL_FILTERS
    try:
        item = normalize_mail_filter(await mail_filter_payload(request))
    except ValueError as error:
        return JSONResponse(content={"detail": str(error)}, status_code=400)
    item["builtin"] = False
    with MAIL_FILTERS_LOCK:
        if any(existing["id"] == item["id"] for existing in MAIL_FILTERS):
            item["id"] = secrets.token_hex(8)
        MAIL_FILTERS = [*MAIL_FILTERS, item]
    save_mail_filters()
    return JSONResponse(content={"item": item}, status_code=201)


@app.put("/api/admin/mail-filters/{filter_id}")
@app.put("/api/admin/mail/filters/{filter_id}")
async def update_mail_filter(filter_id: str, request: FastAPIRequest):
    global MAIL_FILTERS
    with MAIL_FILTERS_LOCK:
        current = next((item for item in MAIL_FILTERS if item["id"] == filter_id), None)
    if not current:
        return JSONResponse(content={"detail": "未找到收件设置"}, status_code=404)
    if current.get("builtin"):
        return JSONResponse(content={"detail": "OpenAI 内置收件设置不可修改"}, status_code=409)
    try:
        item = normalize_mail_filter({**current, **(await mail_filter_payload(request)), "id": filter_id})
    except ValueError as error:
        return JSONResponse(content={"detail": str(error)}, status_code=400)
    item["builtin"] = False
    with MAIL_FILTERS_LOCK:
        MAIL_FILTERS = [item if existing["id"] == filter_id else existing for existing in MAIL_FILTERS]
    save_mail_filters()
    return JSONResponse(content={"item": item})


@app.delete("/api/admin/mail-filters/{filter_id}")
@app.delete("/api/admin/mail/filters/{filter_id}")
def delete_mail_filter(filter_id: str):
    global MAIL_FILTERS
    with MAIL_FILTERS_LOCK:
        current = next((item for item in MAIL_FILTERS if item["id"] == filter_id), None)
        if not current:
            return JSONResponse(content={"detail": "未找到收件设置"}, status_code=404)
        if current.get("builtin"):
            return JSONResponse(content={"detail": "OpenAI 内置收件设置不可删除"}, status_code=409)
        MAIL_FILTERS = [item for item in MAIL_FILTERS if item["id"] != filter_id]
    save_mail_filters()
    return JSONResponse(content={"ok": True})


@app.post("/api/admin/gmail/auth/start")
def start_gmail_admin_auth(account_name: Optional[str] = None):
    if account_name:
        existing = find_gmail_account(account_name)
        if not existing:
            return JSONResponse(content={"detail": f"未找到 Gmail 账号：{account_name}"}, status_code=404)
        cfg = dict(existing)
        if cfg.get("owner_group_id"):
            raise SiteAccountError("请在控制台选择所属小组后管理该邮箱", 403)
    else:
        cfg = next_gmail_account_config()

    if not OAUTH_CLIENTS and not os.path.exists(cfg["credential_file"]):
        return JSONResponse(
            content={"detail": f"Google OAuth 配置不存在：{cfg['credential_file']}"},
            status_code=400,
        )
    try:
        session = create_auth_session(cfg, managed=True)
        session["managed_action"] = "reauth" if account_name else "add"
    except Exception as e:  # noqa: BLE001
        log_exception(f"发起 Gmail 授权 account={cfg['name']}", e)
        return JSONResponse(content={"detail": format_google_auth_error(e)}, status_code=400)
    return RedirectResponse(url=str(session["auth_url"]), status_code=303)


@app.post("/api/admin/gmail/auth/complete")
async def complete_gmail_admin_auth(request: FastAPIRequest):
    body = await request.body()
    if len(body) > 16384:
        return JSONResponse(content={"detail": "Google 授权返回链接过长"}, status_code=413)
    try:
        payload = json.loads(body.decode("utf-8"))
        callback = parse_google_callback_link(
            str(payload.get("callback_url") or "") if isinstance(payload, dict) else ""
        )
    except (UnicodeDecodeError, json.JSONDecodeError, GoogleCallbackLinkError) as error:
        return JSONResponse(content={"detail": str(error)}, status_code=400)

    with AUTH_SESSION_LOCK:
        session = AUTH_SESSIONS.get(callback.state)
    if not session:
        return JSONResponse(
            content={"detail": "授权会话不存在或已完成，请重新点击添加或重新授权"},
            status_code=404,
        )

    try:
        cfg = await run_in_threadpool(finish_google_auth_session, session, callback)
    except Exception as error:  # noqa: BLE001
        log_exception(
            f"提交 Google OAuth 返回链接 account={session.get('account_name') or 'unknown'}",
            error,
        )
        detail = fail_google_auth_session(session, error)
        return JSONResponse(content={"detail": detail}, status_code=400)

    content: Dict[str, Any] = {
        "ok": True,
        "detail": (
            "Google 授权完成，账号已开始监听"
            if cfg
            else "Google 授权链接已提交，后台正在保存 token"
        ),
    }
    if cfg:
        content["item"] = sanitize_mail_account(cfg)
    return JSONResponse(
        content=content,
        headers={"Cache-Control": "no-store, private", "Pragma": "no-cache"},
    )


@app.post("/api/admin/outlook/auth/start")
def start_outlook_admin_auth(account_name: Optional[str] = None):
    if account_name:
        existing = find_outlook_account(account_name)
        if not existing:
            return outlook_callback_page(
                False, f"未找到 Outlook 账号：{account_name}", 404,
            )
        cfg = dict(existing)
        if cfg.get("owner_group_id"):
            raise SiteAccountError("请在控制台选择所属小组后管理该邮箱", 403)
        action = "reauth"
    else:
        cfg = next_outlook_account_config()
        action = "add"

    try:
        settings = load_outlook_settings(
            f"{APP_BASE_URL}/api/admin/outlook/auth/callback"
        )
        state = base64_url_no_pad(secrets.token_bytes(32))
        storage = {"oauth_files": OAUTH_FILES} if OAUTH_FILES else {}
        authorization = OutlookAuthorization(settings, str(cfg["token_file"]), **storage)
        flow = authorization.start(state)
        session = {
            "state": state,
            "cfg": cfg,
            "managed_action": action,
            "authorization": authorization,
            "flow": flow,
            "created_at": now_iso(),
        }
        with OUTLOOK_AUTH_SESSION_LOCK:
            OUTLOOK_AUTH_SESSIONS[state] = session
    except OutlookConfigurationError as error:
        log_exception(f"发起 Outlook 授权 account={cfg['name']}", error)
        return outlook_callback_page(False, str(error), 503, setup_required=True)
    except Exception as error:  # noqa: BLE001
        log_exception(
            f"发起 Outlook 授权 account={cfg['name']}",
            error,
        )
        return outlook_callback_page(False, str(error), 400)
    return RedirectResponse(url=str(flow["auth_uri"]), status_code=303)


def outlook_callback_page(
    ok: bool, message: str, status_code: int, setup_required: bool = False,
    redirect_url: str = "/admin",
) -> HTMLResponse:
    title = "Outlook 配置未完成" if setup_required else ("Outlook 授权完成" if ok else "Outlook 授权失败")
    setup_help = ""
    if setup_required:
        setup_help = """
            <p>请由部署管理员完成以下一次性设置，再返回控制台添加邮箱：</p>
            <ol>
              <li>打开 <a href="https://entra.microsoft.com/" target="_blank" rel="noopener noreferrer">Microsoft Entra 管理中心</a>，在“应用注册”中新建应用，支持的账号类型选择包含个人 Microsoft 账号的选项。</li>
              <li>在“身份验证”中添加 Web 平台，登记回调地址：<code>https://你的公网域名/api/admin/outlook/auth/callback</code>，必须与下面的配置完全一致。</li>
              <li>在“API 权限”中添加 Microsoft Graph <strong>委托权限</strong>：<code>User.Read</code> 和 <code>Mail.ReadWrite</code>。</li>
              <li>从“概述”复制“应用程序(客户端) ID”；在“证书和密码”中新建客户端密码，复制密码的<strong>值</strong>，不是密码 ID。</li>
              <li>在服务器项目根目录的 <code>.env</code> 中填写下列配置，然后重启服务。</li>
            </ol>
            <pre>OUTLOOK_CLIENT_ID=应用程序客户端ID
OUTLOOK_CLIENT_SECRET=客户端密码值
OUTLOOK_TENANT=common
OUTLOOK_OAUTH_REDIRECT_URI=https://你的公网域名/api/admin/outlook/auth/callback</pre>
            <p>本地调试可使用 <code>http://localhost:8001/api/admin/outlook/auth/callback</code>，前提是浏览器能通过该地址访问本服务，并在 Microsoft 中登记相同地址。</p>
            <p>无需开启 POP/IMAP。配置完成后点击“添加 Outlook”，登录目标邮箱并同意授权；程序才会开始读取验证码邮件。</p>
            <p><a href="https://learn.microsoft.com/graph/auth-register-app-v2" target="_blank" rel="noopener noreferrer">Microsoft 官方应用注册说明</a></p>
        """
    color = "#15803d" if ok else "#b91c1c"
    redirect_script = (
        f'<script>setTimeout(() => {{ window.location.href = {json.dumps(redirect_url)}; }}, 1200);</script>'
        if ok
        else ""
    )
    return HTMLResponse(
        f"""
        <!doctype html>
        <html lang="zh-CN">
        <head>
          <meta charset="UTF-8" />
          <meta name="viewport" content="width=device-width,initial-scale=1" />
          <title>{title}</title>
          <style>
            body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 0; padding: 32px; background: #f5f7fa; color: #1f2937; }}
            main {{ max-width: 560px; margin: 60px auto; padding: 24px; background: #fff; border: 1px solid #dfe3e8; border-radius: 8px; }}
            h1 {{ margin: 0 0 12px; color: {color}; font-size: 22px; }}
            p {{ line-height: 1.6; }}
            li {{ line-height: 1.6; margin-bottom: 8px; }}
            pre {{ white-space: pre-wrap; overflow-wrap: anywhere; padding: 12px; background: #f5f7fa; }}
            code {{ overflow-wrap: anywhere; }}
            a {{ color: #2563eb; }}
          </style>
        </head>
        <body>
          <main>
            <h1>{title}</h1>
            <p>{html.escape(message)}</p>
            {setup_help}
            <p><a href="{html.escape(redirect_url, quote=True)}">返回控制台</a></p>
          </main>
          {redirect_script}
        </body>
        </html>
        """,
        status_code=status_code,
        headers={"Cache-Control": "no-store, private", "Pragma": "no-cache"},
    )


@app.api_route(
    "/api/admin/outlook/auth/callback",
    methods=["GET", "POST"],
    response_class=HTMLResponse,
)
async def complete_outlook_admin_auth(request: FastAPIRequest):
    if request.method == "POST":
        body = await request.body()
        if len(body) > 16384:
            return outlook_callback_page(False, "Outlook 授权回调内容过长", 413)
        try:
            response = dict(
                urllib.parse.parse_qsl(
                    body.decode("utf-8"),
                    keep_blank_values=True,
                )
            )
        except UnicodeDecodeError:
            return outlook_callback_page(False, "Outlook 授权回调编码无效", 400)
    else:
        response = dict(request.query_params)
    state = str(response.get("state") or "").strip()
    if not state:
        return outlook_callback_page(False, "授权回调缺少 state", 400)

    with OUTLOOK_AUTH_SESSION_LOCK:
        session = OUTLOOK_AUTH_SESSIONS.pop(state, None)
    if not session:
        return outlook_callback_page(
            False,
            "授权会话不存在或已完成，请重新点击添加或重新授权。",
            404,
        )

    try:
        cfg = complete_managed_outlook_auth(session, response)
    except Exception as error:  # noqa: BLE001
        raw_cfg = session.get("cfg")
        account_name = (
            str(raw_cfg.get("name") or "unknown")
            if isinstance(raw_cfg, dict)
            else "unknown"
        )
        log_exception(
            f"Outlook OAuth 回调 account={account_name}",
            error,
        )
        return outlook_callback_page(False, str(error), 400)
    return outlook_callback_page(
        True,
        f"{cfg['email']} 已授权并开始监听验证码。",
        200,
        redirect_url="/admin" + ("?" + urllib.parse.urlencode({"group_id": cfg["owner_group_id"]}) if cfg.get("owner_group_id") else ""),
    )


@app.put("/api/admin/mail/accounts/{account_name}/note")
async def set_mailbox_note(account_name: str, request: FastAPIRequest):
    require_public_mailbox_management(account_name)
    payload = await read_payload(request, {"note"})
    note = payload.get("note")
    if not isinstance(note, str) or len(note.strip()) > 500:
        return JSONResponse({"detail": "接码说明须为不超过 500 个字符的文本"}, status_code=400)
    with MAIL_ACCOUNTS_LOCK:
        cfg = next((item for item in ACCOUNTS if item["name"] == account_name), None)
        if cfg is None:
            return JSONResponse({"detail": "未找到邮箱"}, status_code=404)
        cfg["note"] = note.strip()
    save_mail_accounts()
    return JSONResponse({"item": {"name": cfg["name"], "note": cfg["note"]}})


@app.put("/api/admin/mail/accounts/{account_name}/listing")
async def set_mailbox_listing(account_name: str, request: FastAPIRequest):
    require_public_mailbox_management(account_name)
    payload = await read_payload(request, {"listed"})
    if not isinstance(payload.get("listed"), bool):
        return JSONResponse({"detail": "上架状态必须为布尔值"}, status_code=400)
    with MAIL_ACCOUNTS_LOCK:
        cfg = next((item for item in ACCOUNTS if item["name"] == account_name), None)
        if cfg is None:
            return JSONResponse({"detail": "未找到邮箱"}, status_code=404)
        mailbox_resource_key(cfg)
        cfg["listed"] = payload["listed"]
    save_mail_accounts()
    return JSONResponse({"item": sanitize_mail_account(cfg)})


@app.post("/api/admin/mail/accounts/{account_name}/enable")
@app.post("/api/admin/gmail/accounts/{account_name}/enable")
def enable_mail_account(account_name: str):
    require_public_mailbox_management(account_name)
    cfg = find_mail_account(account_name)
    if not cfg:
        return JSONResponse(content={"detail": f"未找到邮箱账号：{account_name}"}, status_code=404)
    cfg["enabled"] = True
    save_mail_accounts()
    start_mail_watcher(cfg)
    return JSONResponse(content={"item": sanitize_mail_account(cfg)})


@app.post("/api/admin/mail/accounts/{account_name}/disable")
@app.post("/api/admin/gmail/accounts/{account_name}/disable")
def disable_mail_account(account_name: str):
    require_public_mailbox_management(account_name)
    cfg = find_mail_account(account_name)
    if not cfg:
        return JSONResponse(content={"detail": f"未找到邮箱账号：{account_name}"}, status_code=404)
    cfg["enabled"] = False
    save_mail_accounts()
    stop_mail_watcher(account_name)
    save_state(account_name, {"status": "已停用"})
    return JSONResponse(content={"item": sanitize_mail_account(cfg)})


@app.delete("/api/admin/mail/accounts/{account_name}")
@app.delete("/api/admin/gmail/accounts/{account_name}")
def delete_mail_account(account_name: str):
    require_public_mailbox_management(account_name)
    cfg = find_mail_account(account_name)
    if not cfg:
        return JSONResponse(content={"detail": f"未找到邮箱账号：{account_name}"}, status_code=404)
    ensure_gpt_pool()
    CREDENTIAL_STORE.detach_mailbox(account_name)
    stop_mail_watcher(account_name)
    with MAIL_ACCOUNTS_LOCK:
        ACCOUNTS[:] = [item for item in ACCOUNTS if item["name"] != account_name]
    save_mail_accounts()
    with STATE_LOCK:
        STATE.pop(account_name, None)
    with HISTORY_LOCK:
        CODE_HISTORY.pop(account_name, None)
    credentials_deleted = delete_unlinked_credentials(cfg["email"])
    return JSONResponse(
        content={
            "ok": True,
            "account": account_name,
            "data_preserved": True,
            "gpt_password_deleted": credentials_deleted,
            "totp_secret_deleted": credentials_deleted,
        }
    )


def parse_codex_login_addr() -> tuple:
    raw = CODEX_LOGIN_ADDR or urllib.parse.urlparse(CODEX_OAUTH_REDIRECT_BASE).netloc
    if "://" in raw:
        raw = urllib.parse.urlparse(raw).netloc
    host, separator, port_text = raw.rpartition(":")
    if not separator:
        return raw or "localhost", 1455
    return host or "localhost", int(port_text)


def codex_callback_result(params: Dict[str, str]) -> tuple:
    error_code = params.get("error", "").strip()
    error_description = params.get("error_description", "").strip()
    if error_code:
        detail = error_description or error_code
        return False, f"Codex 授权失败：{detail}", 400

    code = params.get("code", "").strip()
    state = params.get("state", "").strip()
    if not code or not state:
        return False, "Codex 授权回调缺少 code 或 state", 400

    try:
        imported = complete_codex_oauth_callback(code, state)
    except CodexCallbackLinkError as e:
        log_exception("Codex OAuth 账号关联校验", e)
        return False, f"Codex 授权导入失败：{e}", 400
    except Exception as e:  # noqa: BLE001
        log_exception("Codex OAuth 回调", e)
        return False, f"Codex 授权导入失败：{e}", 500

    label = imported[0].get("label") if imported else "Codex 账号"
    return True, f"{label} 已导入，auth 文件已保存到 {CODEX_AUTH_DIR}/", 200


class CodexLoginHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True


class CodexLoginCallbackHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/auth/callback":
            self.send_error(404)
            return

        params = dict(urllib.parse.parse_qsl(parsed.query))
        if AccountCodexOAuth.scoped(params.get("state", "")):
            body, status_code = manual_callback_html(), 200
        else:
            ok, message, status_code = codex_callback_result(params)
            body = codex_callback_html(ok, message, redirect_url=APP_BASE_URL if ok else None)
        data = body.encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store, private")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)


def ensure_codex_login_server() -> None:
    global CODEX_LOGIN_SERVER
    with CODEX_LOGIN_SERVER_LOCK:
        if CODEX_LOGIN_SERVER is not None:
            return
        host, port = parse_codex_login_addr()
        try:
            server = CodexLoginHTTPServer((host, port), CodexLoginCallbackHandler)
        except OSError as error:
            raise RuntimeError(
                f"Codex 登录回调端口 {host}:{port} 无法监听：{error}。"
                "请确认没有其他程序占用，或设置 CODEX_LOGIN_ADDR/CODEX_OAUTH_REDIRECT_BASE。"
            ) from error
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        CODEX_LOGIN_SERVER = server
        print(f"Codex 授权回调监听中：http://{host}:{port}/auth/callback")


@app.post("/api/codex/auth/start")
def start_codex_auth(request: FastAPIRequest):
    reason = request.query_params.get("reason", "import").strip() or "import"
    account_id = request.query_params.get("account_id", "").strip()
    target_account = None
    if account_id:
        with CODEX_ACCOUNTS_LOCK:
            existing = CODEX_ACCOUNTS.get(account_id)
            target_account = dict(existing) if existing else None
        if not target_account:
            return JSONResponse(
                content={"detail": f"未找到 Codex 账号：{account_id}"},
                status_code=404,
            )
        if not str(target_account.get("email") or "").strip():
            return JSONResponse(
                content={"detail": "目标 Codex 账号缺少邮箱，无法进行关联授权"},
                status_code=409,
            )
    try:
        ensure_codex_login_server()
    except Exception as error:  # noqa: BLE001
        log_exception("启动 Codex OAuth 回调服务", error)
        return JSONResponse(content={"detail": str(error)}, status_code=500)
    session = create_codex_auth_session(reason, target_account, gpt_history_actor(request))
    headers = {"Cache-Control": "no-store, private", "Pragma": "no-cache"}
    if request.query_params.get("format") == "json":
        return JSONResponse(content={"auth_url": session["auth_url"]}, headers=headers)
    return RedirectResponse(url=str(session["auth_url"]), status_code=303, headers=headers)


@app.post("/api/codex/auth/complete")
async def complete_codex_auth_link(request: FastAPIRequest):
    body = await request.body()
    if len(body) > 16384:
        return JSONResponse(content={"detail": "Codex 授权返回链接过长"}, status_code=413)
    try:
        payload = json.loads(body.decode("utf-8"))
        callback = parse_codex_callback_link(
            str(payload.get("callback_url") or "") if isinstance(payload, dict) else ""
        )
    except (UnicodeDecodeError, json.JSONDecodeError, CodexCallbackLinkError) as error:
        return JSONResponse(content={"detail": str(error)}, status_code=400)

    with CODEX_AUTH_SESSION_LOCK:
        session = CODEX_AUTH_SESSIONS.get(callback.state)
    if not session:
        return JSONResponse(
            content={"detail": "授权会话不存在或已完成，请重新点击导入或重新授权"},
            status_code=404,
        )

    ok, message, status_code = codex_callback_result(callback.params)
    content: Dict[str, Any] = {"ok": ok, "detail": message}
    if ok:
        content["target_email"] = str(session.get("target_email") or "")
    return JSONResponse(content=content, status_code=status_code)


@app.get("/auth/callback", response_class=HTMLResponse)
def codex_auth_callback(request: FastAPIRequest):
    if AccountCodexOAuth.scoped(request.query_params.get("state", "")):
        return HTMLResponse(manual_callback_html(), headers={"Cache-Control": "no-store, private", "Referrer-Policy": "no-referrer"})
    ok, message, status_code = codex_callback_result(dict(request.query_params))
    return codex_callback_page(ok, message, status_code=status_code)


def codex_callback_html(ok: bool, message: str, redirect_url: Optional[str] = "/") -> str:
    title = "Codex 授权完成" if ok else "Codex 授权失败"
    color = "#166534" if ok else "#b91c1c"
    escaped_message = html.escape(message)
    redirect_script = (
        f"<script>setTimeout(() => {{ window.location.href = {json.dumps(redirect_url)}; }}, 1200);</script>"
        if ok and redirect_url
        else ""
    )
    return f"""
        <!doctype html>
        <html lang="zh-CN">
        <head>
          <meta charset="UTF-8" />
          <meta name="viewport" content="width=device-width,initial-scale=1" />
          <title>{title}</title>
          <style>
            body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f5f7fa; color: #1f2937; margin: 0; padding: 32px; }}
            .card {{ max-width: 560px; margin: 60px auto; background: #fff; border-radius: 12px; padding: 24px; box-shadow: 0 8px 20px rgba(0, 0, 0, 0.08); }}
            h1 {{ color: {color}; margin: 0 0 12px; font-size: 22px; }}
            p {{ line-height: 1.6; }}
            a {{ color: #0ea5e9; }}
          </style>
        </head>
        <body>
          <div class="card">
            <h1>{title}</h1>
            <p>{escaped_message}</p>
            <p><a href="/">返回验证码页面</a></p>
          </div>
          {redirect_script}
        </body>
        </html>
        """


def codex_callback_page(ok: bool, message: str, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(codex_callback_html(ok, message), status_code=status_code)


def delete_unlinked_credentials(email: str) -> bool:
    if CREDENTIAL_STORE.account_for_login(email):
        return False
    CREDENTIAL_STORE.delete(email)
    return True


def ensure_gpt_pool() -> None:
    if CREDENTIAL_STORE.pool_ready or READ_ONLY.get():
        return
    with MAIL_ACCOUNTS_LOCK:
        mail_accounts = [cfg for cfg in ACCOUNTS if not cfg.get('owner_group_id')]
    with CODEX_ACCOUNTS_LOCK:
        codex_accounts = [dict(item) for item in CODEX_ACCOUNTS.values()]
    CREDENTIAL_STORE.migrate_pool(mail_accounts, codex_accounts)


def account_groups() -> List[Dict[str, Any]]:
    ensure_gpt_pool()
    with MAIL_ACCOUNTS_LOCK:
        mail_accounts = [cfg for cfg in ACCOUNTS if not cfg.get('owner_group_id')]
    with CODEX_ACCOUNTS_LOCK:
        codex_accounts = [dict(item) for item in CODEX_ACCOUNTS.values()]
    result = []
    for account in CREDENTIAL_STORE.list_accounts():
        identity = CREDENTIAL_STORE.get(account["login"], "codex_email")
        mailboxes = CREDENTIAL_STORE.linked_mailbox_ids(account["login"], mail_accounts)
        item = {
            **account, "email": account["login"], "codex": [], "mail": [],
            **login_credentials(account["login"]),
        }
        item["codex"] = [sanitize_codex_account(record) for record in codex_accounts
                         if AccountCredentialStore.email_key(record.get("email")) == identity]
        for cfg in mail_accounts:
            if cfg["name"] in mailboxes:
                mailbox = {**sanitize_mail_account(cfg), **public_mailbox(cfg, gpt_only=True)}
                item["mail"].append(mailbox)
        result.append(item)
    return result


@app.get("/api/accounts")
def get_accounts(request: FastAPIRequest):
    items = account_groups()
    items = [item for item in items if can_access_account(request, item["email"])]
    if request.query_params.get("include_groups") == "1":
        with MAIL_ACCOUNTS_LOCK:
            mailboxes = [dict(cfg) for cfg in ACCOUNTS if cfg.get("owner_group_id")]
        for group in visible_groups(request, is_user_preview):
            pool = request.app.state.group_gpt_pools.get(group["id"])
            with pool.edit_lock():
                for account in pool.list_accounts():
                    key = f'group:{group["id"]}:{account["key"]}'
                    items.append({**account, "key": key, "email": account["login"],
                                  "private_group_id": group["id"], "private_group_name": group["name"],
                                  "private_account_key": account["key"],
                                  "gpt_password_account": key, "totp_secret_account": key,
                                  "codex": [sanitize_codex_account(record, include_login=False) for record in pool.codex_records(account["key"]).values()],
                                  "mail": [public_mailbox(cfg, gpt_only=True) for cfg in mailboxes
                                           if cfg["owner_group_id"] == group["id"] and cfg["name"] in account["mailbox_ids"]]})
    return JSONResponse(content={"items": items, "server_time": time.time()}, headers={"Cache-Control": "no-store, private"})


@app.post("/api/accounts/gpt/{account_key}/codex/{account_id}/quota")
def refresh_member_codex_quota(account_key: str, account_id: str, request: FastAPIRequest):
    def visible():
        account = CREDENTIAL_STORE.account_by_key(account_key)
        if not account or not can_access_account(request, account["login"]):
            return False
        identity = CREDENTIAL_STORE.get(account["login"], "codex_email")
        with CODEX_ACCOUNTS_LOCK:
            record = CODEX_ACCOUNTS.get(account_id)
            return bool(identity and record and AccountCredentialStore.email_key(record.get("email")) == identity)

    ensure_gpt_pool()
    if not visible():
        return JSONResponse({"detail": "未找到可用的 Codex 账号"}, status_code=404)
    if not EXTERNAL_WATCHERS:
        return JSONResponse({"detail": "当前环境未启用外部额度查询"}, status_code=409)
    record = refresh_codex_quota_once(account_id, manual=True)
    if record is None or not visible():
        return JSONResponse({"detail": "未找到可用的 Codex 账号"}, status_code=404)
    return JSONResponse({"item": sanitize_codex_account(record)}, headers={"Cache-Control": "no-store, private"})


CODEX_TIPS_LOCK = threading.Lock()
DEFAULT_CODEX_TIP = {
    "id": "device-limit",
    "title": "遇到“设备数量已达上限”怎么办？",
    "body": "如遇到“设备数量已达上限”报错，请用指纹浏览器或浏览器无痕模式打开登陆链接登陆使用。",
}


def read_codex_tips():
    try:
        with open(CODEX_TIPS_FILE, encoding="utf-8") as source:
            items = json.load(source)["items"]
    except FileNotFoundError:
        items = [DEFAULT_CODEX_TIP]
    return [{**item, "blocks": item.get("blocks", legacy_blocks(item.get("body", "")))} for item in items]


async def read_codex_tip_payload(request):
    payload = await read_payload(request, {"title", "body", "blocks"})
    raw_title = payload.get("title")
    title = raw_title.strip() if isinstance(raw_title, str) else ""
    if not title or len(title) > 120 or len(title.splitlines()) != 1:
        raise SiteAccountError("标题须为 1–120 个字符的单行文本")
    try:
        title.encode("utf-8")
    except UnicodeEncodeError:
        raise SiteAccountError("标题包含无效字符") from None
    item = {"title": title}
    if "blocks" in payload:
        item["blocks"], item["body"] = await run_in_threadpool(
            validate_blocks, payload["blocks"], image_directory(CODEX_TIPS_FILE),
        )
    else:
        body = payload.get("body")
        if not isinstance(body, str) or not body.strip() or len(body) > 8000:
            raise SiteAccountError("正文须为 1–8000 个字符")
        try:
            body.encode("utf-8")
        except UnicodeEncodeError:
            raise SiteAccountError("正文包含无效字符") from None
        item["blocks"], item["body"] = legacy_blocks(body.strip()), body.strip()
    return item


def change_codex_tip(tip_id, content):
    with CODEX_TIPS_LOCK:
        items = {item["id"]: item for item in read_codex_tips()}
        if tip_id is None:
            item = {"id": secrets.token_hex(16), **content}
            items = {item["id"]: item, **items}
        elif tip_id not in items:
            raise SiteAccountError("未找到 Codex 使用提示", 404)
        elif content is None:
            del items[tip_id]
            item = None
        else:
            item = {"id": tip_id, **content}
            items[tip_id] = item
        write_json_atomic(CODEX_TIPS_FILE, {"items": list(items.values())})
        return item


@app.get("/api/codex-tips")
def get_codex_tips():
    return {"items": read_codex_tips()}


@app.post("/api/admin/codex-tips", status_code=201)
async def create_codex_tip(request: FastAPIRequest):
    payload = await read_codex_tip_payload(request)
    return {"item": await run_in_threadpool(change_codex_tip, None, payload)}


@app.put("/api/admin/codex-tips/{tip_id}")
async def update_codex_tip(tip_id: str, request: FastAPIRequest):
    payload = await read_codex_tip_payload(request)
    return {"item": await run_in_threadpool(change_codex_tip, tip_id, payload)}


@app.delete("/api/admin/codex-tips/{tip_id}")
def delete_codex_tip(tip_id: str):
    change_codex_tip(tip_id, None)
    return {"ok": True}


@app.post("/api/admin/codex-tip-images", status_code=201)
async def upload_codex_tip_image(image: UploadFile = File(...)):
    try:
        raw = await image.read(MAX_IMAGE_BYTES + 1)
        return await run_in_threadpool(save_content_upload, raw, image_directory(CODEX_TIPS_FILE))
    finally:
        await image.close()


@app.get("/api/codex-tip-images/{filename}")
def get_codex_tip_image(filename: str):
    path = image_file(image_directory(CODEX_TIPS_FILE), filename)
    return FileResponse(path, media_type="image/webp")


async def save_gpt_account(request: FastAPIRequest, account_key: Optional[str] = None):
    ensure_gpt_pool()
    if account_key and CREDENTIAL_STORE.account_by_key(account_key) is None:
        return JSONResponse({"detail": "未找到 GPT 账号"}, status_code=404)
    payload = await read_payload(request, ACCOUNT_FIELDS | {"listed", "mailbox_ids", "revision", "password_reason"})
    password_reason = payload.pop("password_reason", None)
    if password_reason not in {None, "external_backfill"}:
        return JSONResponse({"detail": "未知密码修改来源"}, status_code=400)
    if password_reason == "external_backfill" and request_access_role(request) != "admin":
        return JSONResponse({"detail": "只有 admin 可以标记外部密码回填"}, status_code=403)
    with MAIL_ACCOUNTS_LOCK:
        valid_mailboxes = {cfg["name"]: cfg["email"] for cfg in ACCOUNTS if not cfg.get("owner_group_id")}
    try:
        with CREDENTIAL_STORE.edit_lock():
            if account_key and "revision" in payload:
                editable_gpt_account(request, account_key, payload["revision"])
            payload.pop("revision", None)
            item = CREDENTIAL_STORE.save_account(
                account_key, payload, valid_mailboxes, actor=gpt_history_actor(request),
                password_change_reason=password_reason,
            )
    except AccountPasswordError as error:
        return JSONResponse({"detail": str(error)}, status_code=400)
    return JSONResponse({"item": item}, status_code=200 if account_key else 201)


@app.post("/api/admin/gpt/accounts")
async def create_gpt_account(request: FastAPIRequest):
    return await save_gpt_account(request)


@app.put("/api/admin/gpt/accounts/{account_key}")
async def update_gpt_account(account_key: str, request: FastAPIRequest):
    return await save_gpt_account(request, account_key)


def editable_gpt_account(request, account_key, revision):
    account = CREDENTIAL_STORE.account_by_key(account_key)
    if (not account or is_user_preview(request) or (
            request_access_role(request) != "admin"
            and (not account["listed"] or not can_access_resource(request, "gpt:" + account_key)))):
        raise SiteAccountError("未找到可编辑的 GPT 账号", 404)
    if not isinstance(revision, str) or revision != account["revision"]:
        raise SiteAccountError("账号信息已更新，请重新打开编辑窗口", 409)
    return account


@app.put("/api/accounts/gpt/{account_key}/info")
async def edit_gpt_account_info(account_key: str, request: FastAPIRequest):
    ensure_gpt_pool()
    payload = await read_payload(request, (ACCOUNT_FIELDS - {"subscription_started_on"}) | {"revision"})
    revision = payload.pop("revision", None)
    with CREDENTIAL_STORE.edit_lock():
        editable_gpt_account(request, account_key, revision)
        try:
            item = CREDENTIAL_STORE.save_account(account_key, payload, {}, actor=gpt_history_actor(request))
        except AccountPasswordError as error:
            raise SiteAccountError(str(error)) from None
    return JSONResponse({"item": item}, headers={"Cache-Control": "no-store, private"})


@app.put("/api/accounts/gpt/{account_key}/codex-auth")
async def edit_gpt_codex_auth(account_key: str, request: FastAPIRequest):
    ensure_gpt_pool()
    payload = await read_payload(request, {"auth_json", "revision"})
    revision = payload.get("revision")
    editable_gpt_account(request, account_key, revision)
    raw = payload.get("auth_json")
    if not isinstance(raw, str) or not raw.strip():
        raise SiteAccountError("请选择 Codex auth.json 文件")
    try:
        tokens = await run_in_threadpool(verify_scoped_codex_auth, raw)
    except jwt.PyJWKClientConnectionError:
        raise SiteAccountError("暂时无法获取 Codex 签名公钥，请稍后再试", 503) from None
    except (jwt.PyJWTError, ValueError, RecursionError):
        raise SiteAccountError("无法验证 Codex 授权文件，请上传完整且未过期的 auth.json") from None

    save_public_gpt_codex_auth(request, account_key, revision, tokens)
    return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store, private"})


def save_public_gpt_codex_auth(request, account_key, revision, tokens, codex_id=""):
    record = build_codex_account_record(tokens)
    email = record["email"]
    with CODEX_ACCOUNTS_LOCK, CREDENTIAL_STORE.edit_lock():
        account = editable_gpt_account(request, account_key, revision)
        bound_email = CREDENTIAL_STORE.get(account["login"], "codex_email")
        expected_email = bound_email or (account["login"] if "@" in account["login"] else "")
        owner = CREDENTIAL_STORE.account_for_codex_email(email)
        if (not email or (expected_email and email != AccountCredentialStore.email_key(expected_email))
                or (owner and owner["key"] != account_key)):
            raise SiteAccountError("授权邮箱与当前账号不匹配，或已关联其他 GPT 账号", 409)
        if codex_id and record["id"] != codex_id:
            raise SiteAccountError("授权工作区与选中的 Codex 工作区不一致", 409)
        existing = CODEX_ACCOUNTS.get(record["id"])
        if existing and (AccountCredentialStore.email_key(existing.get("email")) != email
                         or (existing.get("subject") and record["subject"] != existing["subject"])):
            raise SiteAccountError("授权文件与已关联的 Codex 账号不匹配", 409)
        if not existing and any(AccountCredentialStore.email_key(value.get("email")) == email
                                for value in CODEX_ACCOUNTS.values()):
            raise SiteAccountError("请选择当前 GPT 账号已关联工作区的授权文件", 409)
        record = build_codex_account_record(tokens, existing)
        record["validate_token_identity"] = True
        mark_codex_authorization_change(existing, record)
        save_codex_record_auth_file(record)
        CODEX_ACCOUNTS[record["id"]] = record
        CREDENTIAL_STORE.bind_codex_email(account_key, email)
        record_codex_changes(existing, record, actor=gpt_history_actor(request))
    save_codex_accounts()


def resolve_gpt_codex_target(request, group_id, account_key, revision, codex_id=None):
    site = request.app.state.site_accounts
    session_user = site.session_user(request.cookies.get(SESSION_COOKIE, ""))
    if not session_user or session_user["id"] != request.state.site_user["id"]:
        raise SiteAccountError("网站登录已失效，请重新登录后再授权", 401)
    user = site.get_user(session_user["id"], include_status=True)
    if not user or user.get("status", "active") != "active":
        raise SiteAccountError("账户权限已变化，请重新登录", 401)
    request.state.site_user = user
    if not isinstance(revision, str):
        raise SiteAccountError("请重新加载账号后再授权", 409)
    if codex_id is not None and not isinstance(codex_id, str):
        raise SiteAccountError("请选择有效的 Codex 工作区")
    if group_id:
        store = authorized_group_pool(request, group_id, write=True, is_preview=is_user_preview)
        with store.edit_lock():
            account = store.require_account(account_key, revision)
            records = store.codex_records(account_key)
            email = next((record["email"] for record in records.values()), "")
    else:
        ensure_gpt_pool()
        with CREDENTIAL_STORE.edit_lock():
            account = editable_gpt_account(request, account_key, revision)
            email = CREDENTIAL_STORE.get(account["login"], "codex_email") or ""
        with CODEX_ACCOUNTS_LOCK:
            records = {key: record for key, record in CODEX_ACCOUNTS.items()
                       if email and AccountCredentialStore.email_key(record.get("email")) == email}
    if codex_id and codex_id not in records:
        raise SiteAccountError("选中的 Codex 授权不属于当前 GPT 账号", 404)
    return {"group_id": group_id, "key": account_key, "revision": account["revision"],
            "codex_id": codex_id or "", "email": email or (account["login"] if "@" in account["login"] else "")}


def save_gpt_codex_oauth_tokens(request, target, tokens):
    try:
        if not all(tokens.get(field) for field in ("access_token", "id_token", "refresh_token")):
            raise ValueError("Incomplete authorization")
        email, _, _, _ = scoped_codex_identity(tokens["access_token"], tokens["id_token"])
    except (ValueError, KeyError):
        raise SiteAccountError("Codex 未返回完整且一致的账号身份，请重新登录授权") from None
    try:
        validate_codex_account_email(target["email"], email)
    except CodexCallbackLinkError as error:
        raise SiteAccountError(str(error), 409) from None
    payload = {**tokens, "email": email}
    if not target["group_id"]:
        save_public_gpt_codex_auth(request, target["key"], target["revision"], payload, target["codex_id"])
        return
    store = authorized_group_pool(request, target["group_id"], write=True, is_preview=is_user_preview)
    record = build_codex_account_record(payload)
    if target["codex_id"] and record["id"] != target["codex_id"]:
        raise SiteAccountError("授权工作区与选中的 Codex 工作区不一致", 409)
    record["validate_token_identity"] = True
    store.put_codex(target["key"], target["revision"], record, gpt_history_actor(request))


@app.get("/api/admin/gpt/accounts/{account_key}/changes")
def get_gpt_changes(account_key: str, q: str = Query("", max_length=200),
                    source: str = Query("", max_length=16), offset: int = Query(0, ge=0)):
    ensure_gpt_pool()
    if not CREDENTIAL_STORE.account_by_key(account_key):
        return JSONResponse({"detail": "未找到 GPT 账号"}, status_code=404)
    if source and source not in SOURCE_LABELS:
        return JSONResponse({"detail": "未知修改记录标签"}, status_code=400)
    return JSONResponse(CREDENTIAL_STORE.history(account_key, q, source, offset),
                        headers={"Cache-Control": "no-store, private"})


@app.post("/api/admin/gpt/accounts/{account_key}/changes/{event_id}/review")
def review_gpt_change(account_key: str, event_id: str, request: FastAPIRequest):
    if not CREDENTIAL_STORE.account_by_key(account_key) or not CREDENTIAL_STORE.review_change(
        account_key, event_id, gpt_history_actor(request),
    ):
        return JSONResponse({"detail": "未找到可审核的修改记录"}, status_code=404)
    return JSONResponse({"ok": True})


def restore_codex_authorization(account_key, event_id, field, actor):
    with CODEX_ACCOUNTS_LOCK, CREDENTIAL_STORE.edit_lock():
        snapshot = CREDENTIAL_STORE.restore_snapshot(account_key, event_id, field)
        account_id = field.removeprefix("codex:")
        current = CODEX_ACCOUNTS.get(account_id)
        previous = snapshot["before"]
        email = snapshot["email"]
        owner = CREDENTIAL_STORE.account_for_codex_email(email)
        if (not owner or owner["key"] != account_key
                or codex_authorization_version(current) != snapshot["version"]
                or (current and AccountCredentialStore.email_key(current.get("email")) != email)):
            raise AccountRestoreError("Codex 关联或授权已变化，请刷新修改记录")
        restored = None
        if previous:
            restored = {**previous, "auth_revision": secrets.token_hex(16),
                        "status": "已恢复", "updated_at": now_iso()}

        def write_authorization(target, replaced):
            if target is not None:
                save_codex_record_auth_file(target)
                CODEX_ACCOUNTS[account_id] = target
            else:
                delete_codex_record_auth_files(replaced, strict=True)
                CODEX_ACCOUNTS.pop(account_id, None)
            save_codex_accounts()

        try:
            write_authorization(restored, current)
            undo = {"before": current, "email": email, "version": codex_authorization_version(restored)}
            state = "已配置" if restored else "未配置"
            CREDENTIAL_STORE.record_codex_change(
                account_key, actor, field, undo, f"恢复了 Codex 授权文件到修改前（{state}）", restore_of=event_id,
            )
        except (OSError, AccountRestoreError):
            write_authorization(current, restored)
            raise


@app.post("/api/admin/gpt/accounts/{account_key}/changes/{event_id}/restore")
async def restore_gpt_change(account_key: str, event_id: str, request: FastAPIRequest):
    if is_user_preview(request):
        raise SiteAccountError("预览模式无法恢复账号信息", 403)
    payload = await read_payload(request, {"field"})
    field = payload.get("field")
    if not isinstance(field, str) or not field:
        raise SiteAccountError("请选择要恢复的字段")
    if not CREDENTIAL_STORE.account_by_key(account_key):
        raise SiteAccountError("未找到 GPT 账号", 404)
    actor = gpt_history_actor(request)
    try:
        if field.startswith("codex:"):
            await run_in_threadpool(restore_codex_authorization, account_key, event_id, field, actor)
        elif field in {"login", "password", "secret", "subscription"}:
            CREDENTIAL_STORE.restore_account_field(account_key, event_id, field, actor)
        else:
            raise SiteAccountError("请选择要恢复的字段")
    except AccountRestoreError as error:
        raise SiteAccountError(str(error), 409) from None
    return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store, private"})


@app.get("/api/admin/gpt/accounts/{account_key}/mailboxes")
def gpt_mailbox_choices(account_key: str):
    ensure_gpt_pool()
    account = CREDENTIAL_STORE.account_by_key(account_key)
    if account is None:
        return JSONResponse({"detail": "未找到 GPT 账号"}, status_code=404)
    with MAIL_ACCOUNTS_LOCK:
        mailboxes = [cfg for cfg in ACCOUNTS if not cfg.get('owner_group_id')]
    owners = {}
    for candidate in CREDENTIAL_STORE.list_accounts():
        linked = CREDENTIAL_STORE.linked_mailbox_ids(candidate["login"], mailboxes)
        for mailbox in mailboxes:
            if mailbox["name"] in linked:
                owners[AccountCredentialStore.email_key(mailbox["email"])] = candidate
    selected = CREDENTIAL_STORE.linked_mailbox_ids(account["login"], mailboxes)
    login = AccountCredentialStore.email_key(account["login"])
    items = []
    for mailbox in mailboxes:
        email = AccountCredentialStore.email_key(mailbox["email"])
        owner = owners.get(email)
        items.append({
            **sanitize_mail_account(mailbox),
            "selected": mailbox["name"] in selected,
            "recommended": login == email or ("@" not in login and login == email.split("@", 1)[0]),
            "assigned_to": owner["login"] if owner and owner["key"] != account_key else None,
        })
    items.sort(key=lambda item: (not item["recommended"], bool(item["assigned_to"]), item["email"].lower()))
    return JSONResponse({"items": items})


async def resource_payload(request: FastAPIRequest, label: str) -> Dict[str, Any]:
    body = await request.body()
    if len(body) > 8192:
        raise ResourceStoreError(f"{label}内容过长")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ResourceStoreError(f"{label}必须是 JSON") from error
    if not isinstance(payload, dict):
        raise ResourceStoreError(f"{label}格式无效")
    return payload


def resource_list_response(store: ResourceStore, request: FastAPIRequest, kind: str) -> JSONResponse:
    items = [item for item in store.list_public() if can_access_resource(request, kind + ":" + item["id"])]
    if kind == "coding-plan":
        for item in items:
            auth = store.get_coding_plan_auth(item["id"])
            if auth and auth[0]:
                snapshot, refresh_due = CODING_PLAN_QUOTAS.status(item["id"], *auth)
                item["quota_query_enabled"] = EXTERNAL_WATCHERS
                item["quota_refresh_due"] = EXTERNAL_WATCHERS and refresh_due
                item["quota"] = snapshot
    elif kind == "relay-account":
        with MAIL_ACCOUNTS_LOCK:
            mailboxes = {mailbox_resource_key(cfg): cfg["email"] for cfg in ACCOUNTS}
        rule_names = {rule["id"]: rule["name"] for rule in MAIL_FILTERS}
        administrator = request_access_role(request) == "admin" and not is_user_preview(request)
        for item in items:
            key = item.pop("mailbox_key")
            rule_id = item.pop("mail_rule_id")
            item["has_mailbox"] = key in mailboxes and rule_id in rule_names
            if administrator:
                item.update(mailbox_key=key, mailbox_email=mailboxes.get(key, ""),
                            mail_rule_id=rule_id, mail_rule_name=rule_names.get(rule_id, ""))
    return JSONResponse(
        content={"items": items, "updated_at": now_iso()},
        headers={"Cache-Control": "no-store, private", "Pragma": "no-cache"},
    )


@app.get("/api/coding-plans")
def get_coding_plans(request: FastAPIRequest):
    return resource_list_response(CODING_PLAN_STORE, request, "coding-plan")


@app.get("/api/relay-accounts")
def get_relay_accounts(request: FastAPIRequest):
    return resource_list_response(RELAY_ACCOUNT_STORE, request, "relay-account")


def find_mailbox_by_resource_key(key: str) -> Optional[AccountConfig]:
    with MAIL_ACCOUNTS_LOCK:
        return next((cfg for cfg in ACCOUNTS if mailbox_resource_key(cfg) == key), None)


@app.get("/api/relay-accounts/{account_id}/mailbox")
def get_relay_mailbox(account_id: str, request: FastAPIRequest):
    relay = RELAY_ACCOUNT_STORE.get_public(account_id) if can_access_resource(request, "relay-account:" + account_id) else None
    cfg = find_mailbox_by_resource_key(relay["mailbox_key"]) if relay and relay["mailbox_key"] else None
    if cfg is None:
        return JSONResponse({"detail": "接码邮箱不可用或分组权限已变更"}, status_code=404)
    rule_id = relay["mail_rule_id"]
    if not rule_id or not any(rule["id"] == rule_id for rule in MAIL_FILTERS):
        return JSONResponse({"detail": "请在控制台为此中转站配置有效的收件规则"}, status_code=404)
    return JSONResponse(
        {"item": public_mailbox(cfg, rule_id=rule_id), "history": mailbox_history(cfg, rule_id=rule_id)},
        headers={"Cache-Control": "no-store, private"},
    )


@app.get("/api/coding-plans/{plan_id}/api-key")
@app.post("/api/coding-plans/{plan_id}/api-key")
def get_coding_plan_api_key(plan_id: str, request: FastAPIRequest):
    value = CODING_PLAN_STORE.get_secret(plan_id) if can_access_resource(request, "coding-plan:" + plan_id) else None
    if value is None:
        return JSONResponse(content={"detail": "未找到 Coding Plan"}, status_code=404)
    return JSONResponse(
        content={"api_key": value},
        headers={"Cache-Control": "no-store, private", "Pragma": "no-cache"},
    )


@app.post("/api/coding-plans/{plan_id}/quota")
def refresh_coding_plan_quota(plan_id: str, request: FastAPIRequest):
    resource_key = "coding-plan:" + plan_id
    auth = CODING_PLAN_STORE.get_coding_plan_auth(plan_id) if can_access_resource(request, resource_key) else None
    if auth is None:
        return JSONResponse({"detail": "未找到 Coding Plan"}, status_code=404)
    if not auth[0]:
        return JSONResponse({"detail": "请在管理页设置 Coding Plan 平台"}, status_code=409)
    if not EXTERNAL_WATCHERS:
        return JSONResponse({"detail": "当前环境未启用外部额度查询"}, status_code=409)

    quota = CODING_PLAN_QUOTAS.refresh(plan_id, *auth)
    if CODING_PLAN_STORE.get_coding_plan_auth(plan_id) != auth:
        return JSONResponse({"detail": "Coding Plan 配置已变更，请重新查询"}, status_code=409)
    return JSONResponse({"quota": quota})


@app.get("/api/relay-accounts/{account_id}/password")
@app.post("/api/relay-accounts/{account_id}/password")
def get_relay_account_password(account_id: str, request: FastAPIRequest):
    value = RELAY_ACCOUNT_STORE.get_secret(account_id) if can_access_resource(request, "relay-account:" + account_id) else None
    if not value:
        return JSONResponse(content={"detail": "未找到中转站账号"}, status_code=404)
    return JSONResponse(
        content={"password": value},
        headers={"Cache-Control": "no-store, private", "Pragma": "no-cache"},
    )


@app.post("/api/admin/coding-plans")
async def create_coding_plan(request: FastAPIRequest):
    try:
        item = CODING_PLAN_STORE.create(await resource_payload(request, "Coding Plan"))
    except ResourceStoreError as error:
        return JSONResponse(content={"detail": str(error)}, status_code=400)
    return JSONResponse(content={"item": item}, status_code=201)


@app.put("/api/admin/coding-plans/{plan_id}")
async def update_coding_plan(plan_id: str, request: FastAPIRequest):
    try:
        item = CODING_PLAN_STORE.update(plan_id, await resource_payload(request, "Coding Plan"))
    except ResourceStoreError as error:
        return JSONResponse(content={"detail": str(error)}, status_code=400)
    if item is None:
        return JSONResponse(content={"detail": "未找到 Coding Plan"}, status_code=404)
    return JSONResponse(content={"item": item})


@app.delete("/api/admin/coding-plans/{plan_id}")
def delete_coding_plan(plan_id: str):
    if not CODING_PLAN_STORE.delete(plan_id):
        return JSONResponse(content={"detail": "未找到 Coding Plan"}, status_code=404)
    CODING_PLAN_QUOTAS.discard(plan_id)
    return JSONResponse(content={"ok": True})


async def relay_account_payload(request: FastAPIRequest) -> Dict[str, Any]:
    payload = await resource_payload(request, "中转站账号")
    if "mailbox_key" in payload:
        key = payload["mailbox_key"]
        if not isinstance(key, str) or (key and find_mailbox_by_resource_key(key) is None):
            raise ResourceStoreError("请选择邮箱池中的接码邮箱")
    if "mail_rule_id" in payload:
        rule_id = payload["mail_rule_id"]
        if not isinstance(rule_id, str) or (rule_id and not any(rule["id"] == rule_id for rule in MAIL_FILTERS)):
            raise ResourceStoreError("请选择现有收件规则")
    return payload


@app.post("/api/admin/relay-accounts")
async def create_relay_account(request: FastAPIRequest):
    try:
        item = RELAY_ACCOUNT_STORE.create(await relay_account_payload(request))
    except ResourceStoreError as error:
        return JSONResponse(content={"detail": str(error)}, status_code=400)
    return JSONResponse(content={"item": item}, status_code=201)


@app.put("/api/admin/relay-accounts/{account_id}")
async def update_relay_account(account_id: str, request: FastAPIRequest):
    try:
        item = RELAY_ACCOUNT_STORE.update(account_id, await relay_account_payload(request))
    except ResourceStoreError as error:
        return JSONResponse(content={"detail": str(error)}, status_code=400)
    if item is None:
        return JSONResponse(content={"detail": "未找到中转站账号"}, status_code=404)
    return JSONResponse(content={"item": item})


@app.delete("/api/admin/relay-accounts/{account_id}")
def delete_relay_account(account_id: str):
    if not RELAY_ACCOUNT_STORE.delete(account_id):
        return JSONResponse(content={"detail": "未找到中转站账号"}, status_code=404)
    return JSONResponse(content={"ok": True})


@app.put("/api/admin/accounts/{account_name}/listing")
async def set_account_listing(account_name: str, request: FastAPIRequest):
    cfg = find_login_account(account_name)
    if not cfg:
        return JSONResponse(content={"detail": "未找到账号"}, status_code=404)
    body = await request.body()
    if len(body) > 8192:
        return JSONResponse(content={"detail": "请求内容过长"}, status_code=413)
    try:
        payload = json.loads(body.decode("utf-8"))
        listed = payload.get("listed") if isinstance(payload, dict) else None
        CREDENTIAL_STORE.set(cfg["email"], "listed", listed)
    except (UnicodeDecodeError, json.JSONDecodeError, AccountPasswordError) as error:
        return JSONResponse(content={"detail": str(error)}, status_code=400)
    return JSONResponse(
        content={"ok": True, "listed": listed},
        headers={"Cache-Control": "no-store, private"},
    )


@app.delete("/api/admin/accounts/{account_name}")
def delete_chatgpt_account(account_name: str, request: FastAPIRequest):
    groups = account_groups()
    group = next((item for item in groups if item["key"] == account_name), None)
    if group is None:
        return JSONResponse(content={"detail": "未找到账号"}, status_code=404)
    for item in group["codex"]:
        response = delete_codex_account(item["id"], request)
        if response.status_code != 200:
            return response
    CREDENTIAL_STORE.delete(group["email"], actor=gpt_history_actor(request))
    return JSONResponse(content={"ok": True})


@app.get("/api/codex/accounts")
def get_codex_accounts():
    with CODEX_ACCOUNTS_LOCK:
        items = [sanitize_codex_account(item) for item in CODEX_ACCOUNTS.values()]
    items.sort(key=lambda item: str(item.get("label") or item.get("id") or ""))
    return JSONResponse(content={"items": items, "updated_at": now_iso()})


@app.post("/api/codex/accounts")
async def import_codex_accounts(request: FastAPIRequest):
    body = (await request.body()).decode("utf-8", errors="replace").strip()
    if not body:
        return JSONResponse(content={"detail": "请求内容为空"}, status_code=400)

    raw_text = body
    try:
        payload = json.loads(body)
        if isinstance(payload, dict):
            raw_value = (
                payload.get("auth_json")
                or payload.get("session_json")
                or payload.get("content")
                or payload.get("data")
            )
            if isinstance(raw_value, str) and raw_value.strip():
                raw_text = raw_value.strip()
            else:
                raw_text = json.dumps(payload)
        elif isinstance(payload, str):
            raw_text = payload.strip()
    except Exception:
        pass

    try:
        ensure_gpt_pool()
        imported = import_codex_auth_json(raw_text, actor=gpt_history_actor(request), save_auth=True)
    except Exception as e:  # noqa: BLE001
        log_exception("导入 Codex auth 内容", e)
        return JSONResponse(content={"detail": str(e)}, status_code=400)

    return JSONResponse(content={"items": imported, "updated_at": now_iso()})


@app.post("/api/codex/accounts/{account_id}/refresh")
def refresh_codex_account(account_id: str):
    if not EXTERNAL_WATCHERS:
        return JSONResponse(
            content={
                "detail": (
                    "测试模式未连接外部 Codex 接口，当前使用启动时的数据快照"
                    if IS_TEST
                    else "外部监听未启用，当前未连接 Codex 接口"
                )
            },
            status_code=409,
        )
    record = refresh_codex_quota_once(account_id, manual=True)
    if record is None:
        return JSONResponse(
            content={"detail": f"未找到 Codex 账号：{account_id}"},
            status_code=404,
        )

    return JSONResponse(content={"item": sanitize_codex_account(record), "updated_at": now_iso()})


@app.delete("/api/codex/accounts/{account_id}")
def delete_codex_account(account_id: str, request: FastAPIRequest):
    ensure_gpt_pool()
    with CODEX_ACCOUNTS_LOCK:
        existed = CODEX_ACCOUNTS.get(account_id)
        if not existed:
            return JSONResponse({"detail": f"未找到 Codex 账号：{account_id}"}, status_code=404)
        delete_unlinked_credentials(str(existed.get("email") or ""))
        delete_codex_record_auth_files(existed)
        CODEX_ACCOUNTS.pop(account_id)
        CODEX_QUOTA_SCHEDULE.discard(account_id)
        record_codex_changes(existed, None, actor=gpt_history_actor(request))
    save_codex_accounts()
    return JSONResponse(content={"ok": True, "account": account_id})


@app.get("/api/history/{account_name}")
def get_history(account_name: str, request: FastAPIRequest, scope: str = "gpt"):
    if scope not in {"gpt", "mailbox"}:
        return JSONResponse({"detail": "无效的收件范围"}, status_code=400)
    cfg = find_mail_account(account_name)
    if not cfg or not (can_access_mailbox_resource(request, cfg) if scope == "mailbox" else can_access_mailbox(request, account_name)):
        return JSONResponse(content={"detail": "未找到账号"}, status_code=404)
    records = mailbox_history(cfg, gpt_only=scope == "gpt")
    return JSONResponse(
        content={
            "account": account_name,
            "items": records,
        },
        headers={"Cache-Control": "no-store, private"},
    )


@app.delete("/api/history/{account_name}")
def clear_history(account_name: str):
    require_public_mailbox_management(account_name)
    if account_name not in CODE_HISTORY:
        return JSONResponse(
            content={"detail": f"未找到账号：{account_name}"},
            status_code=404,
        )

    clear_code_history(account_name)
    save_state(
        account_name,
        {
            "last_code": None,
            "result_type": "code",
            "result_value": None,
            "rule_name": None,
            "rule_id": None,
            "message_id": None,
            "subject": "（历史已清空）",
            "updated_at": now_iso(),
            "status": "历史已清空",
        },
    )
    return JSONResponse(content={"ok": True, "account": account_name})


def resource_catalog() -> List[Dict[str, Any]]:
    items = []
    for item in account_groups():
        automatic = next((account["subscription"]["expires_at"] for account in item["codex"]
                          if account["subscription"]["available"]), None)
        items.append({"key": "gpt:" + item["key"], "kind": "gpt", "name": item["email"], "listed": item["listed"],
                      "subscription_expires_at": automatic,
                      "subscription_expires_on": item["subscription_expires_on"] or item["subscription_ends_on"]})
    with MAIL_ACCOUNTS_LOCK:
        items.extend({"key": mailbox_resource_key(cfg), "kind": "mailbox", "name": cfg["email"],
                      "listed": cfg.get("listed") is True} for cfg in ACCOUNTS if not cfg.get("owner_group_id"))
    for kind, store in (("coding-plan", CODING_PLAN_STORE), ("relay-account", RELAY_ACCOUNT_STORE)):
        items.extend({"key": kind + ":" + item["id"], "kind": kind, "name": item["name"]} for item in store.list_public())
    return items


def log_admin_login_failure(reason: str) -> None:
    ERROR_LOGGER.error("admin_login_failure %s", reason)


TEST_FEATURE_STORE = None
if WORKSPACE_ENABLED:
    from .test_features import install_test_features

    TEST_FEATURE_STORE = install_test_features(app, STATIC_DIR, DATA_DIR, CREDENTIAL_KEYRING)

    def resource_health_provider():
        from .resource_health import health_observations
        plans = CODING_PLAN_STORE.list_public()
        for plan in plans:
            auth = CODING_PLAN_STORE.get_coding_plan_auth(plan['id'])
            if auth and auth[0]:
                plan['quota'], _ = CODING_PLAN_QUOTAS.status(plan['id'], *auth)
        return health_observations(account_groups(), plans)

    def operation_resource_allowed(user, key):
        # Recheck current assignment and publication on every read, not the
        # permissions that happened to exist when the notice was generated.
        item = next((row for row in resource_catalog() if row['key'] == key), None)
        return bool(item and (user['role'] in ADMIN_ROLES or
                    (item.get('listed', True) and app.state.site_accounts.resource_allowed(user['id'], key))))

    app.state.resource_health_provider = resource_health_provider
    app.state.operation_resource_allowed = operation_resource_allowed
    from .operational_backup_status import configure as configure_backup_status
    configure_backup_status(app)


def stop_group_mailboxes(group_id):
    with MAIL_ACCOUNTS_LOCK:
        names = [cfg["name"] for cfg in ACCOUNTS if cfg.get("owner_group_id") == group_id]
    for name in names:
        stop_mail_watcher(name)


app.include_router(create_account_router(STATIC_DIR, resource_catalog, on_admin_failure=log_admin_login_failure,
                                        on_group_deleted=stop_group_mailboxes))
from .account_security_http import create_security_router
app.include_router(create_security_router())
app.include_router(create_group_gpt_router(
    verify_auth=verify_scoped_codex_auth, build_codex=build_codex_account_record,
    public_codex=lambda record: sanitize_codex_account(record, include_login=False),
    refresh_codex=lambda record: refresh_codex_account_record(record, record_security_events=False),
    external_watchers=lambda: EXTERNAL_WATCHERS, is_preview=is_user_preview,
    mail_service=GroupMailService(globals()),
))
ACCOUNT_CODEX_OAUTH = AccountCodexOAuth(
    authorize_url=lambda challenge, state: build_codex_authorize_url(challenge, state),
    exchange_tokens=lambda code, verifier: exchange_codex_code_for_tokens(code, verifier),
    resolve_target=resolve_gpt_codex_target, save_tokens=save_gpt_codex_oauth_tokens,
)
app.include_router(create_account_codex_oauth_router(ACCOUNT_CODEX_OAUTH))
app.add_middleware(UICompressionMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(LoginAuditMiddleware, logger=configure_login_audit(
    ERROR_LOG_DIR, f"mailapi.{APP_MODE}.login", ERROR_LOG_MAX_BYTES, ERROR_LOG_BACKUP_COUNT,
))


def run() -> None:
    import uvicorn

    trusted_proxies = [value.strip() for value in _setting("MAILAPI_TRUSTED_PROXY_IPS").split(",") if value.strip()]
    loopback = APP_HOST in {"127.0.0.1", "::1", "localhost"}
    server = app
    if IS_TEST:
        if not loopback:
            raise ValueError("测试版必须绑定回环地址")
        app.router.add_event_handler("shutdown", _cleanup_test_data)
    elif trusted_proxies:
        server = ProxyIngress(app, APP_BASE_URL, trusted_proxies)
    elif not loopback:
        raise ValueError("非回环监听必须配置 MAILAPI_TRUSTED_PROXY_IPS 和 HTTPS APP_BASE_URL")

    uvicorn.run(
        server,
        host=APP_HOST,
        port=APP_PORT,
        proxy_headers=False,
        access_log=False,
        limit_concurrency=128,
    )
