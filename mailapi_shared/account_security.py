"""Opt-in account security. Passwords, business identities and API keys stay unchanged."""
from collections import OrderedDict
from contextvars import ContextVar
from copy import deepcopy
import base64
import hashlib
import hmac
import io
import ipaddress
import json
import secrets
import threading
import time
from urllib.parse import urlsplit

import pyotp
import qrcode
from webauthn import (generate_authentication_options, generate_registration_options,
                      options_to_json, verify_authentication_response, verify_registration_response)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                    ResidentKeyRequirement, UserVerificationRequirement)

from .site_accounts import (DUMMY_PASSWORD_HASH, FINANCE_ADMIN_ROLES, SESSION_SECONDS,
                            SiteAccountError, password_hash, password_matches, timestamp_iso)
from .web_security import LoginThrottle


PURPOSES = {"sessions.revoke", "security.manage", "security.reset", "profile.update", "bank.reveal", "finance"}
CHALLENGE_SECONDS = 120
RECOVERY_SECONDS = 300
MAX_PASSKEYS = 10
ACTIVITY_INTERVAL = 300
# Propagated to worker threads for all login and factor-rotation paths.
SESSION_DEVICE = ContextVar("session_device", default=(None, None))


def device_labels(user_agent):
    """Display hints only. Never use these labels to authorize a request."""
    agent = user_agent[:1024].lower()
    browser = next((name for name, markers in (
        ("Edge", ("edg/", "edga/", "edgios/", "edge/")),
        ("Opera", ("opr/", "opios/")),
        ("Samsung Internet", ("samsungbrowser/",)),
        ("Firefox", ("firefox/", "fxios/")),
        ("Chrome", ("chrome/", "crios/")),
        ("Chromium", ("chromium/",)),
        ("Safari", ("safari/",)),
    ) if any(marker in agent for marker in markers)), None)
    if "ipad" in agent or ("macintosh" in agent and "mobile/" in agent):
        platform = "iPadOS"
    else:
        platform = next((name for marker, name in (
            ("iphone", "iOS"), ("ipod", "iOS"), ("android", "Android"),
            ("windows", "Windows"), ("cros ", "ChromeOS"), ("mac os x", "macOS"),
            ("linux", "Linux"),
        ) if marker in agent), None)
    return browser, platform


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest() if isinstance(value, str) and len(value) <= 4096 else ""


class AccountSecurity:
    def __init__(self, store, origin):
        parsed = urlsplit(origin)
        try:
            ipaddress.ip_address(parsed.hostname or "")
            ip_literal = True
        except ValueError:
            ip_literal = False
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or ip_literal
                or parsed.username or parsed.password or parsed.path not in {"", "/"}
                or parsed.query or parsed.fragment
                or (parsed.scheme != "https" and parsed.hostname != "localhost")):
            raise ValueError("账户安全需要固定的 HTTPS 域名；本地预览请使用 http://localhost")
        if not getattr(store, "_keyring", None) or not hasattr(store, "_connect"):
            raise ValueError("账户安全需要加密的 SQLite 账户库")
        self.store, self.origin, self.rp_id = store, origin.rstrip("/"), parsed.hostname
        self.pending = OrderedDict()
        self.pending_lock = threading.Lock()
        self.throttle = LoginThrottle()
        store.account_security = self

    @staticmethod
    def state(user):
        return user.get("account_security", {})

    @classmethod
    def version(cls, user):
        return cls.state(user).get("version", 0)

    @classmethod
    def factors(cls, user):
        return len(cls.state(user).get("passkeys", [])) + bool(user.get("totp_secret"))

    @classmethod
    def required(cls, user):
        return user["role"] in FINANCE_ADMIN_ROLES or bool(cls.state(user).get("enforced")) or bool(user.get("totp_secret"))

    def check_admin_setup(self):
        with self.store._lock:
            if not any(u["role"] == "admin" and self.factors(u) for u in self.store._data["users"].values()):
                raise SiteAccountError("请先通过服务器离线工具配置 admin 的验证器")

    def entry(self, data, token, *, limited=False):
        key = digest(token)
        session = data["sessions"].get(key)
        user = data["users"].get(session["user_id"]) if session else None
        if (not session or session["expires_at"] <= time.time() or not user
                or user.get("status", "active") != "active"
                or session.get("auth_version", 0) != self.version(user)):
            raise SiteAccountError("登录状态或验证方式已变化，请重新登录", 401)
        level = session.get("limited")
        if level != "recovery":
            level = ("mfa" if self.factors(user) else "setup") if self.required(user) and not session.get("mfa_verified") else None
        if not limited and level:
            raise SiteAccountError("请先完成账户安全验证", 403, code="security_setup_required")
        return key, session, user, level

    def session_user(self, token):
        with self.store._lock:
            try:
                _, _, user, level = self.entry(self.store._data, token, limited=True)
            except SiteAccountError:
                return None
            result = self.store._public(user, include_reminder=True)
            result.update(security_enabled=True, security_limited=level)
            return result

    def sensitive_session(self, data, token, user_id, *, finance=False):
        key, session, user, _ = self.entry(data, token)
        if user["id"] != user_id:
            raise SiteAccountError("账户不匹配", 403)
        if user.get("must_change_password"):
            raise SiteAccountError("请先修改初始密码", 403, code="password_change_required")
        if finance and user["role"] not in FINANCE_ADMIN_ROLES:
            raise SiteAccountError("需要财务管理权限", 403)
        return key, session, user

    def context(self, token, *, limited=False):
        _, _, user, _ = self.entry(self.store._data, token, limited=limited)
        return {"session": digest(token), "user_id": user["id"], "version": self.version(user),
                "password_version": user.get("password_version", 1)}

    def validate_context(self, data, user_id, context, *, limited=False):
        session = data["sessions"].get(context["session"])
        user = data["users"].get(user_id)
        if (not session or session["user_id"] != user_id or session["expires_at"] <= time.time()
                or not user or user.get("status", "active") != "active"
                or context["user_id"] != user_id or context["version"] != self.version(user)
                or session.get("auth_version", 0) != self.version(user)
                or context["password_version"] != user.get("password_version", 1)
                or (not limited and session.get("limited"))):
            raise SiteAccountError("账户凭据已变化，请重新验证", 401)
        return session, user

    def _session(self, data, user, *, strong=False, method="password", limited=None):
        token = secrets.token_urlsafe(32)
        data["sessions"] = {k: v for k, v in data["sessions"].items() if v["expires_at"] > time.time()}
        now = int(time.time())
        browser, platform = SESSION_DEVICE.get()
        session = {"user_id": user["id"], "created_at": now, "expires_at": now + SESSION_SECONDS,
                   "browser": browser, "os": platform, "last_active_at": now,
                   "mfa_verified": strong, "auth_method": method, "auth_version": self.version(user)}
        if limited:
            session["limited"] = limited
        if method.startswith("password"):
            session["password_verified_at"] = time.time()
        if limited == "recovery":
            session["recovery_verified_at"] = time.time()
            session["expires_at"] = int(time.time()) + RECOVERY_SECONDS
        data["sessions"][digest(token)] = session
        return token

    @staticmethod
    def _totp(user, code):
        if not isinstance(code, str) or not code.isascii() or not code.isdigit() or len(code) != 6:
            raise SiteAccountError("请输入 6 位动态验证码", 403, code="totp_bad_format")
        secret = user.get("totp_secret")
        if not secret:
            raise SiteAccountError("尚未配置验证器", 403, code="totp_not_configured")
        current = int(time.time()) // 30
        step = next((s for s in (current, current - 1, current + 1) if pyotp.TOTP(secret).at(s * 30) == code), None)
        if step is None:
            raise SiteAccountError("动态验证码无效或已过期", 403, code="totp_mismatch")
        if step <= user.get("totp_last_step", -1):
            raise SiteAccountError("此验证码已使用，请等待下一组验证码或改用通行密钥", 403, code="totp_replayed")
        user["totp_last_step"] = step

    def password_login(self, username, password, totp_code=None, *, on_admin_failure=None, on_failure=None):
        name = username.strip().lower() if isinstance(username, str) else ""
        with self.store._lock:
            found = next((deepcopy(u) for u in self.store._data["users"].values() if u["username"] == name), None)
        valid = password_matches(password, found["password_hash"] if found else DUMMY_PASSWORD_HASH)

        def fail(reason):
            self.store._record_login_failure(name)
            if on_failure:
                on_failure(reason)
            if found and found["role"] == "admin" and on_admin_failure:
                on_admin_failure(name)
            return None

        if not valid or not found or found.get("status", "active") != "active":
            return fail("password_mismatch")
        with self.store._lock:
            user = self.store._data["users"].get(found["id"])
            if (not user or any(user.get(field) != found.get(field) for field in
                    ("password_hash", "role", "status", "totp_secret", "password_version"))
                    or self.version(user) != self.version(found)):
                return fail("credentials_changed")
            try:
                with self.store._edit() as data:
                    user = data["users"][found["id"]]
                    strong = False
                    if totp_code:
                        self._totp(user, totp_code)
                        strong = True
                    if not user["password_hash"].startswith("$argon2id$"):
                        user["password_hash"] = password_hash(password)
                    level = ("mfa" if self.factors(user) else "setup") if self.required(user) and not strong else None
                    user["failed_login_count"] = 0
                    if not level:
                        user["last_login_at"] = timestamp_iso()
                    token = self._session(data, user, strong=strong, method="password+totp" if strong else "password", limited=level)
            except SiteAccountError as error:
                return fail(error.code or "totp_mismatch")
            return token, self.session_user(token)

    def _remember(self, kind, value):
        with self.pending_lock:
            now = time.time()
            self.pending = OrderedDict((k, v) for k, v in self.pending.items() if v["expires"] > now)
            if len(self.pending) >= 1024:
                raise SiteAccountError("验证请求繁忙，请稍后重试", 429)
            key = secrets.token_urlsafe(32)
            self.pending[digest(key)] = {**value, "kind": kind, "expires": now + CHALLENGE_SECONDS}
            return key

    def _take(self, key, kind):
        with self.pending_lock:
            value = self.pending.pop(digest(key), None)
        if not value or value["kind"] != kind or not time.time() < value["expires"]:
            raise SiteAccountError("验证已失效或已使用，请重新开始", 403, code="verification_expired")
        return value

    def login_flow(self, flow_id, binding, token=None):
        """Read a short-lived login attempt, never a caller-provided user id."""
        with self.store._lock, self.pending_lock:
            flow = self.pending.get(digest(flow_id))
            if (not flow or flow['kind'] != 'login' or flow['expires'] <= time.time()
                    or not binding or not hmac.compare_digest(flow['binding'], digest(binding))):
                raise SiteAccountError('登录步骤已失效，请重新输入用户名', 403, code='login_flow_expired')
            user = self.store._data['users'].get(flow.get('user_id'))
            if flow.get('user_id') and (not user or user.get('status', 'active') != 'active'
                    or self.version(user) != flow['version']
                    or user.get('password_version', 1) != flow['password_version']):
                raise SiteAccountError('登录信息已变化，请重新开始', 403, code='login_flow_expired')
            if flow.get('context'):
                if digest(token) != flow['context']['session']:
                    raise SiteAccountError('请在当前登录页面继续验证', 403, code='login_flow_expired')
                self.validate_context(self.store._data, flow['user_id'], flow['context'], limited=True)
            return deepcopy(flow)

    def cancel_login(self, binding, flow_id=None):
        """Revoke only incomplete attempts in this browser, including their MFA session."""
        revoked = set()
        with self.store._lock:
            with self.pending_lock:
                ids = [key for key, flow in self.pending.items() if flow['kind'] == 'login'
                       and flow['binding'] == digest(binding) and (flow_id is None or key == digest(flow_id))]
                for key in ids:
                    flow = self.pending.pop(key)
                    if flow.get('context'):
                        revoked.add(flow['context']['session'])
            if revoked:
                with self.store._edit() as data:
                    for key in revoked:
                        data['sessions'].pop(key, None)
        return revoked

    def begin_login(self, username, binding, *, autofill=False):
        if autofill and username != '':
            raise SiteAccountError('自动填充请求格式无效', 400)
        if not isinstance(username, str) or not username.strip() or len(username) > 64:
            if not (autofill and username == ''):
                raise SiteAccountError('请输入用户名', 400)
        name = username.strip().lower()
        with self.store._lock:
            self.cancel_login(binding)
            user = next((u for u in self.store._data['users'].values()
                         if u['username'] == name and u.get('status', 'active') == 'active'), None)
            flow_id = self._remember('login', {'binding': digest(binding), 'username': name,
                'autofill': bool(autofill and not name), 'user_id': user['id'] if user else None,
                'version': self.version(user) if user else 0,
                'password_version': user.get('password_version', 1) if user else 1, 'context': None})
            return self.login_step(flow_id, binding)

    def login_step(self, flow_id, binding, token=None):
        with self.store._lock:
            flow = self.login_flow(flow_id, binding, token)
            user = self.store._data['users'].get(flow['user_id'])
            has_key = bool(user and self.state(user).get('passkeys'))
            step = 'autofill' if flow['autofill'] else 'passkey' if has_key else 'password'
            result = {'flow_id': flow_id, 'username': flow['username'], 'step': step}
            if flow.get('context'):
                _, _, _, level = self.entry(self.store._data, token, limited=True)
                result.update(step='totp' if user.get('totp_secret') else 'passkey',
                              has_passkey=has_key, totp=bool(user.get('totp_secret')))
                if level != 'mfa':
                    result['step'] = 'setup' if level else 'done'
            return result

    def bind_login_password(self, flow_id, binding, token):
        with self.store._lock:
            try:
                flow = self.login_flow(flow_id, binding)
            except SiteAccountError:
                # A cancel or newer attempt may win while the expensive password hash runs.
                self.store.logout(token)
                raise
            user = self.session_user(token)
            if not user or user['id'] != flow['user_id']:
                self.store.logout(token)
                raise SiteAccountError('用户名或密码错误，请核对后重试', 401, code='credentials_invalid')
            context = self.context(token, limited=True)
            with self.pending_lock:
                self.pending[digest(flow_id)]['context'] = context
            if user.get('security_limited') == 'mfa':
                with self.store._edit() as data:
                    data['sessions'][digest(token)]['expires_at'] = min(
                        data['sessions'][digest(token)]['expires_at'], int(flow['expires']))
                return self.login_step(flow_id, binding, token)
            self.finish_login(flow_id)
            return {'step': 'setup' if user.get('security_limited') else 'done', 'username': user['username']}

    def finish_login(self, flow_id):
        with self.pending_lock:
            self.pending.pop(digest(flow_id), None)

    def resume_login(self, binding, token):
        with self.store._lock:
            with self.pending_lock:
                candidates = [(key, deepcopy(value)) for key, value in self.pending.items()
                              if value['kind'] == 'login' and value['binding'] == digest(binding)]
            for key, flow in candidates:
                if flow['expires'] <= time.time():
                    continue
                # Raw flow ids are not stored. Refresh reissues a fresh id after validating the context.
                if flow.get('context'):
                    if flow['context']['session'] != digest(token):
                        continue
                    self.validate_context(self.store._data, flow['user_id'], flow['context'], limited=True)
                    with self.pending_lock:
                        self.pending.pop(key, None)
                    new_id = self._remember('login', {k: v for k, v in flow.items() if k not in {'kind', 'expires'}})
                    return self.login_step(new_id, binding, token)
            user = self.session_user(token)
            if user and user.get('security_limited') in {'setup', 'recovery'}:
                return {'step': 'setup', 'username': user['username']}
            if user and not user.get('security_limited'):
                return {'step': 'done', 'user': user}
            return {'step': 'username'}

    def status(self, token):
        with self.store._lock:
            _, session, user, level = self.entry(self.store._data, token, limited=True)
            if level in {"mfa", "recovery"}:
                keys = []
            else:
                keys = [{k: key.get(k) for k in ("id", "name", "created_at", "last_used_at")} for key in self.state(user).get("passkeys", [])]
            return {"enabled": True, "required": user["role"] in FINANCE_ADMIN_ROLES,
                    "must_change_password": bool(user.get("must_change_password")),
                    "enforced": self.required(user), "limited": level, "passkeys": keys,
                    "has_passkey": bool(self.state(user).get("passkeys")), "totp": bool(user.get("totp_secret")),
                    "recovery_remaining": 0 if level else len(self.state(user).get("recovery_codes", [])),
                    "can_reset_accounts": user["role"] == "admin" and not level,
                    "password_allowed": not self.required(user) or (level == "setup" and not self.factors(user)),
                    "origin": self.origin, "method": session.get("auth_method", "password")}

    def note_activity(self, token):
        # Recheck after taking the lock: logout or session rotation may have won the race.
        with self.store._lock:
            try:
                key, session, user, _ = self.entry(self.store._data, token)
            except SiteAccountError:
                return
            now = int(time.time())
            if user.get("must_change_password") or now - session.get("last_active_at", 0) < ACTIVITY_INTERVAL:
                return
            with self.store._edit() as data:
                data["sessions"][key]["last_active_at"] = now

    def list_sessions(self, token):
        with self.store._lock:
            data = self.store._data
            current, _, user, _ = self.entry(data, token)
            if user.get("must_change_password"):
                raise SiteAccountError("请先修改初始密码", 403, code="password_change_required")
            now = time.time()
            items = []
            for key, session in data["sessions"].items():
                if (session["user_id"] != user["id"] or session["expires_at"] <= now
                        or session.get("auth_version", 0) != self.version(user)
                        or session.get("limited") or (self.required(user) and not session.get("mfa_verified"))):
                    continue
                items.append({"id": digest("device:" + key), "current": key == current,
                              "browser": session.get("browser"), "os": session.get("os"),
                              "last_active_at": session.get("last_active_at"),
                              "created_at": session.get("created_at")})
            items.sort(key=lambda item: (item["current"], item["last_active_at"] or item["created_at"] or 0), reverse=True)
            return {"items": items}

    def revoke_sessions(self, token, ticket, target):
        with self.store._lock:
            proof = self.consume(token, ticket, "sessions.revoke", target)
            with self.store._edit() as data:
                current, _, user = self.sensitive_session(data, token, proof["user_id"])
                keys = [key for key, session in data["sessions"].items()
                        if session["user_id"] == user["id"] and key != current and session["expires_at"] > time.time()
                        and (target == "others" or digest("device:" + key) == target)]
                if not keys and target != "others":
                    raise SiteAccountError("此登录已失效，请刷新设备列表", 404)
                for key in keys:
                    del data["sessions"][key]
                return {"revoked": len(keys)}

    def reset_other(self, token, ticket, target_id):
        with self.store._lock:
            context = self.consume(token, ticket, "security.reset", target_id)
            with self.store._edit() as data:
                _, actor = self.validate_context(data, context["user_id"], context)
                self.store._administrator(data, actor["id"], admin_only=True)
                user = data["users"].get(target_id)
                if not user or user["role"] == "admin":
                    raise SiteAccountError("admin 自身须通过服务器离线恢复；请选择其他用户", 403)
                user["account_security"] = {"version": self.version(user) + 1, "enforced": True,
                                            "passkeys": [], "recovery_codes": []}
                user.pop("totp_secret", None)
                user.pop("totp_last_step", None)
                self.store._revoke_user_sessions(data, target_id)
                return {"ok": True}

    def _ticket(self, token, purpose, target="", *, method):
        if purpose not in PURPOSES or not isinstance(target, str) or len(target) > 64:
            raise SiteAccountError("验证用途无效")
        return self._remember("proof", {"context": self.context(token, limited=True), "purpose": purpose,
                                        "target": target, "method": method})

    def verify(self, token, method, value, purpose, target=""):
        if not isinstance(method, str) or not isinstance(purpose, str) or purpose not in PURPOSES or not isinstance(target, str) or len(target) > 64:
            raise SiteAccountError("验证方式或用途无效")
        with self.store._lock:
            key, session, user, level = self.entry(self.store._data, token, limited=True)
            context = self.context(token, limited=True)
            expected = user["password_hash"]
            if purpose not in PURPOSES or (level and not (level in {"setup", "recovery"} and purpose == "security.manage")):
                raise SiteAccountError("请先完成登录验证", 403)
            if method == "password":
                if self.required(user) and not (level == "setup" and not self.factors(user)):
                    raise SiteAccountError("请使用通行密钥或验证器确认身份", 403)
            elif method == "recovery":
                if level != "recovery" or not 0 <= time.time() - session.get("recovery_verified_at", 0) < RECOVERY_SECONDS:
                    raise SiteAccountError("恢复状态已失效", 403)
                return self._ticket(token, purpose, method=method)
            elif method != "totp":
                raise SiteAccountError("验证方式无效")
        reservation, retry = self.throttle.begin(key, user["id"])
        if reservation is None:
            raise SiteAccountError(f"验证过于频繁，请 {retry} 秒后再试", 429)
        failed = True
        try:
            if method == "password" and not password_matches(value, expected):
                raise SiteAccountError("当前密码错误", 403, code="password_mismatch")
            with self.store._edit() as data:
                _, user = self.validate_context(data, context["user_id"], context, limited=True)
                if method == "totp":
                    self._totp(user, value)
                ticket = self._ticket(token, purpose, target, method=method)
            failed = False
            return ticket
        finally:
            self.throttle.finish(reservation, failed=failed)

    def consume(self, token, ticket, purpose, target="", *, finance=False):
        proof = self._take(ticket, "proof")
        with self.store._lock:
            current = self.context(token, limited=purpose == "security.manage")
            if proof["context"] != current or proof["purpose"] != purpose or proof["target"] != target:
                raise SiteAccountError("验证与当前操作不匹配，请重新验证", 403)
            if finance:
                with self.store._edit() as data:
                    _, session, user = self.sensitive_session(data, token, current["user_id"], finance=True)
                    session["finance_reauth_at"] = time.time()
                    session["finance_password_version"] = user.get("password_version", 1)
            return current

    @staticmethod
    def _codes(user):
        codes = []
        for _ in range(10):
            raw = secrets.token_hex(16)
            codes.append("-".join(raw[i:i + 8] for i in range(0, 32, 8)))
        user["account_security"]["recovery_codes"] = [digest(user["id"] + ":" + code.replace("-", "")) for code in codes]
        return codes

    def _changed(self, data, user, *, method, recovery=False):
        state = user.setdefault("account_security", {})
        state["version"] = self.version(user) + 1
        state["enforced"] = True
        codes = self._codes(user) if recovery or not state.get("recovery_codes") else None
        self.store._revoke_user_sessions(data, user["id"])
        token = self._session(data, user, strong=True, method=method)
        return {"token": token, "recovery_codes": codes}

    def begin_totp(self, token, proof):
        with self.store._lock:
            context = self.consume(token, proof, "security.manage")
            _, user = self.validate_context(self.store._data, context["user_id"], context, limited=True)
            secret = pyotp.random_base32()
            uri = pyotp.TOTP(secret).provisioning_uri(user["username"], issuer_name="MILVLG")
            image = io.BytesIO()
            qrcode.make(uri).save(image, format="PNG")
            setup = self._remember("totp", {"context": context, "secret": secret})
            return {"setup_id": setup, "secret": secret, "qr": "data:image/png;base64," + base64.b64encode(image.getvalue()).decode()}

    def finish_totp(self, token, setup_id, code):
        pending = self._take(setup_id, "totp")
        with self.store._edit() as data:
            context = self.context(token, limited=True)
            if pending["context"] != context:
                raise SiteAccountError("验证会话不匹配", 403)
            _, user = self.validate_context(data, context["user_id"], context, limited=True)
            temporary = {"totp_secret": pending["secret"]}
            self._totp(temporary, code)
            user.update(temporary)
            return self._changed(data, user, method="totp")

    def complete_totp(self, token, code):
        with self.store._edit() as data:
            key, session, user, level = self.entry(data, token, limited=True)
            if level != "mfa" or not 0 <= time.time() - session.get("password_verified_at", 0) < RECOVERY_SECONDS:
                raise SiteAccountError("请重新输入密码开始登录", 403)
            self._totp(user, code)
            del data["sessions"][key]
            user["last_login_at"] = timestamp_iso()
            return {"token": self._session(data, user, strong=True, method="password+totp")}

    def recovery(self, token, code):
        with self.store._edit() as data:
            _, session, user, level = self.entry(data, token, limited=True)
            if level != "mfa" or not 0 <= time.time() - session.get("password_verified_at", 0) < RECOVERY_SECONDS:
                raise SiteAccountError("请先输入密码登录，再使用恢复码", 403)
            normalized = str(code or "").replace("-", "").replace(" ", "").lower()
            candidate = digest(user["id"] + ":" + normalized)
            if len(normalized) != 32 or not any(hmac.compare_digest(candidate, stored) for stored in self.state(user).get("recovery_codes", [])):
                raise SiteAccountError("恢复码无效或已使用", 403)
            version = self.version(user) + 1
            user.pop("totp_secret", None)
            user.pop("totp_last_step", None)
            user["account_security"] = {"version": version, "enforced": True, "passkeys": [], "recovery_codes": []}
            self.store._revoke_user_sessions(data, user["id"])
            return {"token": self._session(data, user, limited="recovery", method="recovery")}

    def manage(self, token, ticket, action, credential_id=None):
        if not isinstance(action, str):
            raise SiteAccountError("安全操作无效")
        with self.store._lock:
            context = self.consume(token, ticket, "security.manage")
            with self.store._edit() as data:
                _, user = self.validate_context(data, context["user_id"], context)
                state = user.setdefault("account_security", {"version": 0})
                if action == "disable":
                    if user["role"] in FINANCE_ADMIN_ROLES:
                        raise SiteAccountError("管理员不能关闭强验证", 403)
                    user["account_security"] = {"version": self.version(user) + 1, "enforced": False,
                                                "passkeys": [], "recovery_codes": []}
                    user.pop("totp_secret", None)
                    user.pop("totp_last_step", None)
                    self.store._revoke_user_sessions(data, user["id"])
                    return {"token": self._session(data, user, method="verified")}
                if action == "recovery_codes":
                    if not self.factors(user):
                        raise SiteAccountError("请先绑定通行密钥或验证器", 403)
                    return self._changed(data, user, method="verified", recovery=True)
                if action == "remove_passkey":
                    keys = state.get("passkeys", [])
                    if not any(k["id"] == credential_id for k in keys):
                        raise SiteAccountError("未找到通行密钥", 404)
                    if self.required(user) and self.factors(user) <= 1:
                        raise SiteAccountError("请先添加另一种验证方式，不能移除最后一种强验证", 409)
                    state["passkeys"] = [k for k in keys if k["id"] != credential_id]
                elif action == "remove_totp":
                    if not user.get("totp_secret"):
                        raise SiteAccountError("尚未配置验证器", 404)
                    if self.required(user) and self.factors(user) <= 1:
                        raise SiteAccountError("请先添加通行密钥，再移除验证器", 409)
                    user.pop("totp_secret", None)
                    user.pop("totp_last_step", None)
                else:
                    raise SiteAccountError("安全操作无效")
                return self._changed(data, user, method="verified")

    def passkey_options(self, token=None, *, purpose="login", ticket=None, name="通行密钥", binding="", target="", login_flow_id=None):
        if not isinstance(purpose, str) or not isinstance(name, str) or not isinstance(target, str) or len(target) > 64:
            raise SiteAccountError("通行密钥请求格式无效")
        register = purpose == "register"
        with self.store._lock:
            context = None
            user = None
            if login_flow_id is not None:
                flow = self.login_flow(login_flow_id, binding, token)
                expected = 'complete' if flow.get('context') else 'login'
                if purpose != expected:
                    raise SiteAccountError('登录验证步骤不匹配', 403)
                user = self.store._data['users'].get(flow['user_id'])
                if not flow['autofill'] and not (user and self.state(user).get('passkeys')):
                    raise SiteAccountError('当前无法使用此验证方式，请使用其他方式', 403)
            if purpose != "login":
                context = self.context(token, limited=register or purpose == "complete")
                _, user = self.validate_context(self.store._data, context["user_id"], context, limited=True)
                if register:
                    self.consume(token, ticket, "security.manage")
                    if len(self.state(user).get("passkeys", [])) >= MAX_PASSKEYS:
                        raise SiteAccountError("最多可添加 10 把通行密钥")
                elif purpose == "complete":
                    _, session, _, level = self.entry(self.store._data, token, limited=True)
                    if level != "mfa" or not 0 <= time.time() - session.get("password_verified_at", 0) < RECOVERY_SECONDS:
                        raise SiteAccountError("请重新输入密码登录", 403)
                elif purpose not in PURPOSES:
                    raise SiteAccountError("验证用途无效")
            challenge = secrets.token_bytes(32)
            keys = [PublicKeyCredentialDescriptor(id=base64url_to_bytes(k["id"])) for k in self.state(user).get("passkeys", [])] if user else []
            if register:
                if not isinstance(name, str) or not 1 <= len(name.strip()) <= 64:
                    raise SiteAccountError("通行密钥名称须为 1–64 个字符")
                options = generate_registration_options(rp_id=self.rp_id, rp_name="MILVLG", user_name=user["username"],
                    user_id=user["id"].encode(), challenge=challenge, exclude_credentials=keys,
                    authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.REQUIRED,
                        user_verification=UserVerificationRequirement.REQUIRED))
            else:
                options = generate_authentication_options(rp_id=self.rp_id, challenge=challenge, allow_credentials=keys,
                    user_verification=UserVerificationRequirement.REQUIRED)
            key = self._remember("passkey", {"challenge": challenge, "context": context, "purpose": purpose,
                "binding": digest(binding), "name": name.strip(), "target": target, "login_flow_id": login_flow_id})
            return {"challenge_id": key, "publicKey": json.loads(options_to_json(options))}

    def passkey_verify(self, token, challenge_id, credential, *, binding=""):
        pending = self._take(challenge_id, "passkey")
        if not isinstance(credential, dict):
            raise SiteAccountError("通行密钥响应无效")
        with self.store._lock:
            context, purpose = pending["context"], pending["purpose"]
            flow_id = pending.get('login_flow_id')
            flow = self.login_flow(flow_id, binding, token) if flow_id else None
            if context:
                if context != self.context(token, limited=purpose in {"register", "complete"}):
                    raise SiteAccountError("验证会话不匹配", 403)
                _, user = self.validate_context(self.store._data, context["user_id"], context, limited=True)
            else:
                if not binding or not hmac.compare_digest(pending["binding"], digest(binding)):
                    raise SiteAccountError("请在发起登录的浏览器完成验证", 403)
                user = next((u for u in self.store._data["users"].values() if any(k["id"] == credential.get("id") for k in self.state(u).get("passkeys", []))), None)
                if not user or user.get("status", "active") != "active":
                    raise SiteAccountError("通行密钥登录失败", 403)
            if flow and not flow['autofill'] and user['id'] != flow['user_id']:
                raise SiteAccountError('通行密钥与当前登录账户不匹配，请重试或切换账号', 403)
            try:
                if purpose == "register":
                    verified = verify_registration_response(credential=credential, expected_challenge=pending["challenge"],
                        expected_rp_id=self.rp_id, expected_origin=self.origin, require_user_verification=True)
                    credential_id = bytes_to_base64url(verified.credential_id)
                    if any(k["id"] == credential_id for u in self.store._data["users"].values() for k in self.state(u).get("passkeys", [])):
                        raise SiteAccountError("此通行密钥已登记", 409)
                else:
                    key = next((k for k in self.state(user).get("passkeys", []) if k["id"] == credential.get("id")), None)
                    if not key:
                        raise SiteAccountError("通行密钥与账户不匹配", 403)
                    handle = credential.get("response", {}).get("userHandle")
                    if handle and base64url_to_bytes(handle) != user["id"].encode():
                        raise SiteAccountError("通行密钥与账户不匹配", 403)
                    verified = verify_authentication_response(credential=credential, expected_challenge=pending["challenge"],
                        expected_rp_id=self.rp_id, expected_origin=self.origin, credential_public_key=base64url_to_bytes(key["public_key"]),
                        credential_current_sign_count=key["sign_count"], require_user_verification=True)
            except SiteAccountError:
                raise
            except Exception as error:
                # Do not expose authenticator payloads or parser internals.
                raise SiteAccountError("通行密钥验证失败，请确认网站地址及设备验证后重试", 403) from error
            with self.store._edit() as data:
                user = data["users"][user["id"]]
                if purpose == "register":
                    user.setdefault("account_security", {}).setdefault("passkeys", []).append({"id": credential_id,
                        "public_key": bytes_to_base64url(verified.credential_public_key), "sign_count": verified.sign_count,
                        "name": pending["name"], "created_at": timestamp_iso(), "last_used_at": None})
                    return self._changed(data, user, method="passkey")
                key = next(k for k in self.state(user)["passkeys"] if k["id"] == credential["id"])
                key.update(sign_count=verified.new_sign_count, last_used_at=timestamp_iso())
                if purpose in {"login", "complete"}:
                    if context:
                        data["sessions"].pop(context["session"], None)
                    user["last_login_at"] = timestamp_iso()
                    if flow_id:
                        self.finish_login(flow_id)
                    return {"token": self._session(data, user, strong=True, method="passkey")}
                return {"verification_ticket": self._ticket(token, purpose, pending["target"], method="passkey")}
