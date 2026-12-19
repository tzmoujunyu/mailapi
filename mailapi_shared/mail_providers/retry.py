"""Classify transient mail failures without exposing provider response bodies."""
import errno
import socket
import ssl
import urllib.error

import httplib2
from google.auth.exceptions import RefreshError, TransportError
from googleapiclient.errors import HttpError
from requests import exceptions as requests_errors

from .outlook import OutlookAPIError


def mail_retry_reason(error: Exception) -> str:
    # Graph wraps URLError, and token refresh can wrap the original TLS failure.
    while error is not None:
        detail = str(error).lower()
        if (isinstance(error, ssl.SSLCertVerificationError)
                or "certificate_verify_failed" in detail or "self-signed certificate" in detail):
            return "HTTPS 证书校验失败"
        status = None
        if isinstance(error, HttpError):
            status = error.resp.status
        elif isinstance(error, OutlookAPIError):
            status = error.status
        elif isinstance(error, requests_errors.HTTPError) and error.response is not None:
            status = error.response.status_code
        elif isinstance(error, urllib.error.HTTPError):
            status = error.code
        elif isinstance(error, ValueError):
            # MSAL hides discovery 4xx responses inside a configuration ValueError.
            discovery = str(error.__context__)
            if discovery.startswith("OIDC Discovery failed") and "HTTP status: 429," in discovery:
                status = 429
        if status is not None:
            return f"服务暂时不可用 (HTTP {status})" if status in (408, 429) or 500 <= status < 600 else ""
        if isinstance(error, RefreshError) and error.retryable:
            return "授权服务暂时不可用"
        if isinstance(error, (ConnectionError, TimeoutError, socket.gaierror, ssl.SSLError,
                              urllib.error.URLError, httplib2.ServerNotFoundError, TransportError,
                              requests_errors.ConnectionError, requests_errors.Timeout)):
            return "网络暂时异常"
        if isinstance(error, OSError) and error.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN):
            return "网络暂时异常"
        error = error.__cause__
    return ""
