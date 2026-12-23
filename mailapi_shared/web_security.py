"""Limits and ingress checks for the web application."""
import asyncio
import ipaddress
import math
import tempfile
import threading
import time
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders, UploadFile
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import JSONResponse
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from .finance_uploads import MAX_ATTACHMENTS, MAX_FILE_BYTES


LOGIN_WINDOW = 300
LOGIN_ATTEMPTS_PER_ACCOUNT = 8
LOGIN_ATTEMPTS_PER_IP = 30
MAX_LOGIN_BUCKETS = 10_000
SMALL_BODY_LIMIT = 8192
BODY_LIMIT = 1024 * 1024
FINANCE_BODY_LIMIT = 3 * MAX_ATTACHMENTS * MAX_FILE_BYTES + 2 * 1024 * 1024


def client_ip(scope):
    """Use the ASGI address verified by ProxyIngress/ProxyHeadersMiddleware.

    Direct connections use their socket peer. Forwarded headers are never
    interpreted here, so untrusted clients cannot choose audit/throttle IPs.
    """
    client = scope.get("client")
    return client[0] if client else ""


def is_ui_asset(path):
    return (path.startswith('/static/') and path.endswith(('.js', '.css', '.svg', '.woff', '.woff2'))) or path in {
        '/api/test-ui/views/home.js', '/api/test-ui/views/features.js', '/api/test-ui/views/access.js',
        '/api/test-ui/views/admin.js', '/api/test-ui/views/editor.js',
    }


class UICompressionMiddleware:
    """Compress UI code only; never buffer model streams or private API payloads."""
    def __init__(self, app):
        self.app = app
        self.compressed = GZipMiddleware(app, minimum_size=1024, compresslevel=5)

    async def __call__(self, scope, receive, send):
        target = self.compressed if scope['type'] == 'http' and is_ui_asset(scope['path']) else self.app
        await target(scope, receive, send)


class LoginThrottle:
    def __init__(self, *, account_limit=LOGIN_ATTEMPTS_PER_ACCOUNT, ip_limit=LOGIN_ATTEMPTS_PER_IP):
        self._lock = threading.Lock()
        self._buckets = {}
        self.account_limit, self.ip_limit = account_limit, ip_limit

    def begin(self, address, username):
        name = username.strip().lower()[:64] if isinstance(username, str) else ""
        limits = (("ip", address, self.ip_limit), ("user", name, self.account_limit))
        now = time.monotonic()
        with self._lock:
            pending = {}
            for kind, value, limit in limits:
                key = (kind, value)
                expires, failures, active = self._buckets.get(key, (now, 0, 0))
                if expires <= now:
                    expires, failures, active = now + LOGIN_WINDOW, 0, 0
                if failures >= limit:
                    return None, max(1, math.ceil(expires - now))
                if failures + active >= limit:
                    return None, 1
                pending[key] = (expires, failures, active + 1)
            if len(self._buckets) + len(pending) > MAX_LOGIN_BUCKETS:
                self._buckets = {key: bucket for key, bucket in self._buckets.items() if bucket[0] > now}
                if len(self._buckets.keys() | pending.keys()) > MAX_LOGIN_BUCKETS:
                    return None, LOGIN_WINDOW
            self._buckets.update(pending)
        return {key: bucket[0] for key, bucket in pending.items()}, 0

    def finish(self, reservation, *, failed):
        with self._lock:
            for key, window in reservation.items():
                expires, failures, active = self._buckets.get(key, (0, 0, 0))
                if expires != window:
                    continue
                active -= 1
                failures += int(failed)
                if failures or active:
                    self._buckets[key] = (expires, failures, active)
                else:
                    del self._buckets[key]


def same_origin(origin, scheme, host):
    try:
        parsed = urlsplit(origin)
        return (parsed.scheme == scheme and parsed.netloc.lower() == host.lower()
                and not (parsed.path or parsed.query or parsed.fragment))
    except ValueError:
        return False


class BodyLimitMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in {"GET", "HEAD", "OPTIONS"}:
            await self.app(scope, receive, send)
            return
        limit = SMALL_BODY_LIMIT if scope["path"] in {"/login", "/api/auth/login"} else BODY_LIMIT
        if scope["path"] == "/api/admin/codex-tip-images":
            limit = 9 * 1024 * 1024
        elif scope["path"] in {"/api/finance/invoices/analyze", "/api/finance/invoices/preview"}:
            limit = 11 * 1024 * 1024
        elif ((scope["method"] == "POST" and scope["path"] in {"/api/finance/applications", "/api/admin/finance/applications"})
              or (scope["method"] == "PUT" and scope["path"].startswith(("/api/finance/applications/", "/api/finance/drafts/"))
                  and scope["path"].count("/") == 4)):
            limit = FINANCE_BODY_LIMIT
        length = Headers(scope=scope).get("content-length")
        if length is not None:
            try:
                size = int(length)
                if size < 0:
                    raise ValueError
            except ValueError:
                await JSONResponse({"detail": "请求长度无效"}, 400)(scope, receive, send)
                return
            if size > limit:
                await JSONResponse({"detail": "请求内容过长"}, 413)(scope, receive, send)
                return
        # Large batches spill to a private temporary file and replay in chunks.
        with tempfile.SpooledTemporaryFile(max_size=BODY_LIMIT) as stream:
            await self._buffer(scope, receive, send, limit, UploadFile(stream, size=0))

    async def _buffer(self, scope, receive, send, limit, body):
        try:
            async with asyncio.timeout(120 if limit == FINANCE_BODY_LIMIT else 15):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    chunk = message.get("body", b"")
                    if body.size + len(chunk) > limit:
                        await JSONResponse({"detail": "请求内容过长"}, 413)(scope, receive, send)
                        return
                    await body.write(chunk)
                    if not message.get("more_body"):
                        break
        except TimeoutError:
            await JSONResponse({"detail": "请求读取超时"}, 408)(scope, receive, send)
            return

        await body.seek(0)
        remaining = body.size

        async def replay():
            nonlocal remaining
            if remaining is None:
                return await receive()
            data = await body.read(min(remaining, BODY_LIMIT))
            remaining = (remaining - len(data)) or None
            return {"type": "http.request", "body": data, "more_body": remaining is not None}

        await self.app(scope, replay, send)


class SecurityHeadersMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if (scope['method'] in {'GET', 'HEAD'} and is_ui_asset(scope['path'])
                        and message['status'] in {200, 304} and 'etag' in headers):
                    # Always revalidate after authentication, including after a release or logout.
                    headers['Cache-Control'] = 'private, no-cache'
                    if 'pragma' in headers:
                        del headers['pragma']
                    if not headers['etag'].startswith('W/'):
                        headers['ETag'] = 'W/' + headers['etag']
                else:
                    headers["Cache-Control"] = "no-store, private"
                    headers["Pragma"] = "no-cache"
                headers["X-Content-Type-Options"] = "nosniff"
                path = scope["path"]
                callback = path.endswith("/callback") or path.startswith("/oauth2callback/") or (
                    path == "/" and scope.get("query_string")
                )
                headers["Referrer-Policy"] = "no-referrer" if callback else "same-origin"
                headers["X-Frame-Options"] = "DENY"
                headers["Content-Security-Policy"] = "frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
                if scope["scheme"] == "https":
                    headers["Strict-Transport-Security"] = "max-age=31536000"
            await send(message)

        await self.app(scope, receive, send_with_headers)


class ProxyIngress:
    """Check the socket peer before accepting any forwarded headers."""

    def __init__(self, app, public_url, trusted_proxies):
        parsed = urlsplit(public_url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.path or parsed.query or parsed.fragment):
            raise ValueError("APP_BASE_URL 必须是 HTTPS 网站根地址")
        self.public_host = parsed.netloc.lower()
        self.trusted_proxies = {str(ipaddress.ip_address(value)) for value in trusted_proxies}
        if not self.trusted_proxies:
            raise ValueError("必须配置可信反代 IP")
        self.app = app
        self.forwarded_app = ProxyHeadersMiddleware(app, trusted_hosts=list(self.trusted_proxies))

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        peer = client[0] if client else ""
        if peer in self.trusted_proxies:
            headers = Headers(scope=scope)
            if headers.get("host", "").lower() != self.public_host or headers.get("x-forwarded-proto") != "https":
                await JSONResponse({"detail": "反向代理必须转发站点域名和 HTTPS 协议"}, 403)(scope, receive, send)
                return
            await self.forwarded_app(scope, receive, send)
            return
        if peer in {"127.0.0.1", "::1"}:
            await self.app(scope, receive, send)
            return
        await JSONResponse({"detail": "源站仅接受受信任的反向代理连接"}, 403)(scope, receive, send)
