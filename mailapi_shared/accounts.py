"""Login, website-account and group HTTP endpoints."""
import json
from functools import partial
from html import escape
import os
import re
import secrets
from typing import Optional

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from .site_accounts import SESSION_SECONDS, SiteAccountError
from .web_security import LoginThrottle, client_ip
from .workspace_config import workspace_enabled
from .user_preview import is_preview


SESSION_COOKIE = "mailapi_session"
PASSKEY_COOKIE = "mailapi_passkey"
LOGIN_FAILURE_MESSAGES = {
    "totp_missing": "请输入验证器中的 6 位动态验证码。",
    "totp_bad_format": "动态验证码需为 6 位数字。",
    "totp_mismatch": "动态验证码无效或已过期，请使用最新验证码，并检查验证器设备的时间。",
    "totp_replayed": "该动态验证码已使用，请等待验证码更新后再试。若刚才已登录，可直接打开网站首页。",
    "totp_not_configured": "账户的动态验证尚未配置，请联系管理员。",
    "credentials_changed": "账户登录信息已变更，请重新登录。",
}


def themed_page(page, request):
    user = getattr(request.state, "site_user", None)
    preview = getattr(request.state, 'user_preview', None)
    if getattr(request.app.state.site_accounts, "account_security", None):
        if user and user.get('security_limited'):
            page = page.replace('<html ', '<html data-security-limited="' + escape(user['security_limited'], quote=True) + '" ', 1)
        origin = request.app.state.site_accounts.account_security.origin
        page = page.replace('<html ', '<html data-account-security="enabled" data-passkey-origin="' + escape(origin, quote=True) + '" ', 1)
        page = page.replace('</head>', '<script src="/static/vendor/passkeys/passkeys.js" defer></script><script src="/static/account-identity.js" defer></script></head>', 1)
    if preview:
        page = page.replace('<html ', '<html data-user-preview-id="' + escape(preview['user_id'], quote=True)
                            + '" data-user-preview-name="' + escape(preview['username'], quote=True) + '" ', 1)
    theme = request.app.state.site_accounts.preferences(user["id"])["theme"] if user else "system"
    page = page.replace('data-theme="system"', f'data-theme="{theme}"', 1).replace(
        'data-theme-account=""', 'data-theme-account="signed-in"' if user else 'data-theme-account=""', 1,
    )
    if workspace_enabled():
        test_mode = os.getenv("MAILAPI_MODE", "test").strip().lower() == "test"
        path = request.url.path
        page_name = "home" if path in {"/", "/preview"} else "admin" if path == "/admin" else "access" if path == "/admin/access" else "login" if path == "/login" else "features" if path == "/test-features" else "profile" if path == "/account" else ""
        if page_name in {"home", "admin", "access", "features", "profile"}:
            from .test_navigation import prepare_workspace_page
            page = prepare_workspace_page(page, page_name, performance_monitor=test_mode)
            page = page.replace('data-test-view="' + page_name + '"',
                                'data-test-view="' + page_name + '" data-test-account-id="' + escape(user["id"], quote=True)
                                + '" data-test-account-role="' + escape(user["role"], quote=True) + '"', 1)
            if preview:
                page = page.replace('data-test-view="' + page_name + '"',
                                    'data-test-view="' + page_name + '" data-test-preview-user="' + escape(user['id'], quote=True) + '"', 1)
        language = request.app.state.site_accounts.interface_preferences(user["id"])["language"] if user else "zh-CN"
        page = page.replace('lang="zh-CN"', f'lang="{language}" data-interface-language="{language}"', 1)
        page = page.replace("<head>", '<head><script src="/static/test-i18n-en.js" defer></script><script src="/static/test-i18n.js" defer></script>', 1)
        if page_name:
            def add_body_classes(match):
                attrs = match.group(1) or ""
                classes = f"test-ui-page test-ui-{page_name}"
                class_match = re.search(r'class="([^"]*)"', attrs)
                if class_match:
                    attrs = attrs[:class_match.start(1)] + class_match.group(1) + " " + classes + attrs[class_match.end(1):]
                else:
                    attrs += f' class="{classes}"'
                return f"<body{attrs}>"

            page = re.sub(r"<body([^>]*)>", add_body_classes, page, count=1)
        if page_name in {"home", "admin", "access", "features", "profile"}:
            management_link = (
                '<a href="/admin/access" aria-label="账户" title="账户"><span aria-hidden="true">▦</span><span class="test-ui-nav-label">账户</span></a>'
                if user and user.get("role") in {"admin", "manager"} else ""
            )
            resource_link = '<a href="/admin" aria-label="控制台" title="控制台"><span aria-hidden="true">⚙</span><span class="test-ui-nav-label">控制台</span></a>'
            sidebar = (
                '<aside class="test-ui-sidebar" aria-label="测试版导航">'
                '<div class="test-ui-logo" aria-label="MailAPI 测试版">M</div>'
                '<nav class="test-ui-nav">'
                '<a href="/test-features#view-overview" aria-label="主页" title="主页"><span aria-hidden="true">▦</span><span class="test-ui-nav-label">主页</span></a>'
                '<a href="/" aria-label="资源" title="资源"><span aria-hidden="true">◈</span><span class="test-ui-nav-label">资源</span></a>'
                + management_link + resource_link +
                '<a href="/test-features#view-api2api" aria-label="API" title="API"><span aria-hidden="true">⌁</span><span class="test-ui-nav-label">API</span></a>'
                '<a href="/test-features#view-finance" aria-label="财务" title="财务"><span aria-hidden="true">¥</span><span class="test-ui-nav-label">财务</span></a>'
                '</nav><div class="test-ui-sidebar-footer"><a href="/login" aria-label="重新登录" title="登录">↻</a></div></aside>'
            )
            body_end = page.find(">", page.find("<body"))
            if body_end >= 0:
                page = page[:body_end + 1] + sidebar + page[body_end + 1:]
        if page_name == "login":
            page = page.replace('<form id="login-form" method="post" action="/login">', '<form id="login-form" method="post" action="/login"><div class="test-ui-login-brand" aria-hidden="true" style="display:grid;width:50px;height:50px;place-items:center;margin-bottom:22px;border-radius:16px;background:#4f24ea;color:#fff;font-size:28px;font-weight:800;box-shadow:0 10px 24px #4f24ea33;">M</div>', 1)
        if page_name in {"home", "admin", "access", "features"}:
            shared_editor = '<script src="/static/view-preferences.js" defer></script><script src="/static/operations-notices.js" defer></script><script src="/static/shared-announcement-editor.js" defer></script>'
            if '/static/codex-tips.css' not in page:
                shared_editor += '<link rel="stylesheet" href="/static/codex-tips.css">'
            page = page.replace('</head>', shared_editor + '</head>', 1)
        router_script = '<script src="/static/test-router.js" type="module"></script>' if page_name in {"home", "admin", "access", "features", "profile"} else ""
        page = page.replace(
            "</head>",
            '<link rel="stylesheet" href="/static/test-ui.css"><script src="/static/test-ui.js" defer></script><link rel="stylesheet" href="/static/test-header.css"><script src="/static/test-header.js" defer></script><script src="/static/test-notifications.js" defer></script>' + router_script + '</head>',
            1,
        )
        if not test_mode:
            page = page.replace('<title>MailAPI 测试版</title>', '<title>MILVLG</title>')
            page = page.replace('aria-label="测试版导航"', 'aria-label="网站导航"').replace('aria-label="MailAPI 测试版"', 'aria-label="MILVLG"')
            page = page.replace('<p class="api-hint">测试版 API：请确认渠道配置，模拟上游数据仅供功能验证。</p>', '')
    if preview:
        page = page.replace('<head>', '<head><script src="/static/user-preview.js" defer></script><link rel="stylesheet" href="/static/user-preview.css">', 1)
    if 'data-account-first' in page:
        page = page.replace('</head>', '<link rel="stylesheet" href="/static/login-security.css"><script src="/static/login-security.js" defer></script></head>', 1)
    return page


async def read_payload(request, fields):
    body = await request.body()
    if len(body) > 65536:
        raise SiteAccountError("请求内容过长", 413)
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
        raise SiteAccountError("请求必须是 JSON 对象") from error
    if not isinstance(payload, dict) or set(payload) - fields:
        raise SiteAccountError("请求包含无效字段")
    return payload


def create_account_router(static_dir, resource_catalog, *, on_admin_failure=None, on_group_deleted=None):
    router = APIRouter()
    throttle = LoginThrottle()
    password_checks = LoginThrottle()

    def store(request):
        return request.app.state.site_accounts

    def user_id(request):
        user = request.state.site_user
        if not user:
            raise SiteAccountError("请先使用网站账户登录", 401)
        return user["id"]

    async def password_operation(request, operation):
        reservation, retry = password_checks.begin(client_ip(request.scope), user_id(request))
        if reservation is None:
            raise HTTPException(429, "密码验证过于频繁，请稍后重试", headers={"Retry-After": str(retry)})
        failed = False
        try:
            return await run_in_threadpool(operation)
        except SiteAccountError as error:
            failed = error.code == "password_mismatch" or (error.status_code == 403 and not error.code)
            raise
        finally:
            password_checks.finish(reservation, failed=failed)

    async def verify_password(request, payload, *, finance=False):
        if is_preview(request):
            raise SiteAccountError("只读预览不提供个人财务信息", 403)
        password = payload.pop("current_password", None)
        if not isinstance(password, str) or not password:
            raise SiteAccountError("请验证当前密码后继续", 403, code="finance_reauth_required" if finance else "reauth_required")
        return await password_operation(request, partial(
            store(request).verify_sensitive_password, request.cookies.get(SESSION_COOKIE, ""),
            user_id(request), password, finance=finance,
        ))

    async def verify_identity(request, payload, purpose, *, finance=False):
        security = getattr(store(request), "account_security", None)
        if not security:
            return await verify_password(request, payload, finance=finance), None
        ticket = payload.pop("verification_ticket", None)
        password = payload.pop("current_password", None)
        if ticket and password is not None:
            raise SiteAccountError("请使用一种验证方式")
        if not ticket and isinstance(password, str) and password:
            ticket = await password_operation(request, partial(security.verify,
                request.cookies.get(SESSION_COOKIE, ""), "password", password, purpose))
        if not ticket:
            raise SiteAccountError("请先确认身份后继续", 403, code="finance_reauth_required" if finance else "reauth_required")
        context = await run_in_threadpool(partial(security.consume, request.cookies.get(SESSION_COOKIE, ""), ticket, purpose, finance=finance))
        return context["password_version"], context

    async def audit(request, action, target_id="", **metadata):
        await run_in_threadpool(request.app.state.finance_audit.record, request, action, target_id, **metadata)

    def login_error(request, browser, message, status, headers=None):
        reason = getattr(request.state, "login_reason", "credentials_invalid")
        request_id = getattr(request.state, "login_request_id", "")
        if browser:
            modern = getattr(store(request), 'account_security', None)
            page = (static_dir / ('login-security.html' if modern else 'login.html')).read_text(encoding='utf-8')
            page = page.replace("<!-- LOGIN_ERROR -->", escape(message))
            page = page.replace("<!-- LOGIN_REFERENCE -->", "排查编号：" + request_id if request_id else "")
            page = page.replace("<!-- LOGIN_USERNAME -->", escape(getattr(request.state, "login_username", ""), quote=True))
            page = page.replace("<!-- LOGIN_MFA -->", "true" if reason.startswith("totp_") else "false")
            return HTMLResponse(themed_page(page, request), status_code=status, headers=headers)
        code = "credentials_invalid" if reason == "password_mismatch" else reason
        return JSONResponse({"detail": message, "code": code, "request_id": request_id}, status_code=status, headers=headers)

    def login_username(request, username):
        name = username.strip().lower()[:64] if isinstance(username, str) else ""
        request.state.login_username = "".join(character for character in name if character.isprintable())

    def login_response(request, username, password, totp_code, *, browser=False, flow_id=None):
        login_username(request, username)
        reservation, retry_after = throttle.begin(client_ip(request.scope), username)
        if retry_after:
            request.state.login_reason = "rate_limited"
            return login_error(request, browser, f"登录请求暂时受限，请在 {retry_after} 秒后重试。", 429, {"Retry-After": str(retry_after)})

        def failure(reason):
            request.state.login_reason = reason

        failed = False
        try:
            result = store(request).login(username, password, totp_code, on_admin_failure=on_admin_failure, on_failure=failure)
            failed = result is None
        finally:
            throttle.finish(reservation, failed=failed)
        if result is None:
            reason = getattr(request.state, "login_reason", "credentials_invalid")
            request.state.login_reason = reason
            return login_error(request, browser, LOGIN_FAILURE_MESSAGES.get(reason, "用户名或密码错误，请核对后重试。"), 401)
        token, user = result
        progress = None
        if flow_id:
            security = store(request).account_security
            progress = security.bind_login_password(flow_id, request.cookies.get(PASSKEY_COOKIE, ''), token)
        request.state.login_reason = "verification_pending" if user.get("security_limited") else "authenticated"
        request.state.login_user_id = user["id"]
        landing = "/account?change_password=1" if user.get("must_change_password") else "/account#security" if user.get("security_limited") else "/test-features#view-overview" if workspace_enabled() else "/"
        payload = {"user": user, **({"login": progress} if progress else {})}
        response = RedirectResponse(landing, status_code=303) if browser else JSONResponse(payload, status_code=202 if user.get("security_limited") else 200)
        response.set_cookie(SESSION_COOKIE, token, httponly=True, max_age=SESSION_SECONDS,
                            samesite="lax", secure=request.url.scheme == "https")
        return response

    @router.get("/login")
    def login_page(request: Request):
        if request.state.site_user and not request.state.site_user.get("security_limited"):
            return RedirectResponse("/", status_code=303)
        security = getattr(store(request), 'account_security', None)
        page = (static_dir / ("login-security.html" if security else "login.html")).read_text(encoding="utf-8")
        for marker in ("LOGIN_ERROR", "LOGIN_REFERENCE", "LOGIN_USERNAME", "LOGIN_MFA"):
            page = page.replace("<!-- " + marker + " -->", "")
        reply = HTMLResponse(themed_page(page, request), headers={'Cache-Control': 'no-store, private'})
        if security:
            reply.set_cookie(PASSKEY_COOKIE, request.cookies.get(PASSKEY_COOKIE) or secrets.token_urlsafe(32),
                             httponly=True, samesite='strict', secure=request.url.scheme == 'https', max_age=300)
        return reply

    @router.post("/login")
    def login_form(
        request: Request,
        username: Optional[str] = Form(None),
        password: Optional[str] = Form(None),
        totp_code: Optional[str] = Form(None),
    ):
        current_user = getattr(request.state, "site_user", None)
        if current_user and not current_user.get("security_limited") and isinstance(username, str) and username.strip().lower() == current_user["username"]:
            login_username(request, username)
            request.state.login_reason = "session_reused"
            request.state.login_user_id = current_user["id"]
            landing = "/account?change_password=1" if current_user.get("must_change_password") else "/account#security" if current_user.get("security_limited") else "/test-features#view-overview" if workspace_enabled() else "/"
            return RedirectResponse(landing, status_code=303)
        return login_response(request, username, password, totp_code, browser=True)

    @router.post("/api/auth/login")
    async def login_api(request: Request):
        payload = await read_payload(request, {"username", "password", "totp_code", "flow_id"})
        if 'flow_id' in payload:
            security = getattr(store(request), 'account_security', None)
            if not security:
                raise SiteAccountError('分步登录尚未启用', 404)
            def password_step():
                flow = security.login_flow(payload['flow_id'], request.cookies.get(PASSKEY_COOKIE, ''))
                if flow['autofill'] or flow.get('context') or payload.get('totp_code'):
                    raise SiteAccountError('请按当前登录步骤完成验证', 403)
                if payload.get('username', flow['username']) != flow['username']:
                    raise SiteAccountError('登录账户已变化，请重新开始', 403, code='login_flow_expired')
                # Password hashing stays outside the account lock; binding rechecks the attempt atomically.
                return login_response(request, flow['username'], payload.get('password'), None, flow_id=payload['flow_id'])
            return await run_in_threadpool(password_step)
        return await run_in_threadpool(
            login_response,
            request,
            payload.get("username"),
            payload.get("password"),
            payload.get("totp_code"),
        )

    @router.post("/api/auth/logout")
    @router.post("/logout")
    def logout(request: Request):
        store(request).logout(request.cookies.get(SESSION_COOKIE, ""))
        response = JSONResponse({"ok": True})
        response.delete_cookie(SESSION_COOKIE)
        return response

    @router.get("/api/auth/me")
    def me(request: Request):
        result = {"user": request.state.site_user, "groups": store(request).user_groups(user_id(request))}
        if is_preview(request):
            result['preview'] = request.state.user_preview
        return result

    @router.get("/api/auth/preferences")
    def preferences(request: Request):
        return store(request).preferences(user_id(request))

    @router.get("/account")
    def account_page(request: Request):
        return HTMLResponse(themed_page((static_dir / "account-profile.html").read_text(encoding="utf-8"), request))

    @router.get("/api/auth/profile")
    def profile(request: Request):
        restricted = is_preview(request) or request.state.site_user.get("must_change_password") or request.state.site_user.get("security_limited")
        finance = store(request).finance_profile(user_id(request)) if not restricted else {"hidden": True, "editable": False}
        return JSONResponse({"user": request.state.site_user, "groups": store(request).user_groups(user_id(request)),
                             "finance": finance, "read_only": bool(restricted)},
                            headers={"Cache-Control": "no-store, private"})

    @router.put("/api/auth/profile")
    async def update_profile(request: Request):
        payload = await read_payload(request, {"student_number", "bank_card_number", "bank_name", "revision", "current_password", "verification_ticket"})
        try:
            version, context = await verify_identity(request, payload, "profile.update")
        except SiteAccountError as error:
            await audit(request, "profile.update", user_id(request), outcome="denied", reason=error.code or "forbidden")
            raise
        await audit(request, "profile.update", user_id(request), fields=sorted(set(payload) - {"revision"}))
        kwargs = {"password_version": version}
        if context:
            kwargs["security_context"] = context
        finance = await run_in_threadpool(partial(store(request).save_finance_profile, user_id(request), payload, **kwargs))
        return JSONResponse({"finance": finance}, headers={"Cache-Control": "no-store, private"})

    @router.post("/api/auth/profile/bank-card")
    async def bank_card(request: Request):
        payload = await read_payload(request, {"current_password", "verification_ticket"})
        try:
            _, context = await verify_identity(request, payload, "bank.reveal")
        except SiteAccountError as error:
            await audit(request, "bank.reveal", user_id(request), outcome="denied", reason=error.code or "forbidden")
            raise
        finance = store(request).finance_profile(user_id(request), full=True)
        await audit(request, "bank.reveal", user_id(request))
        if context:
            with store(request)._lock:
                store(request).account_security.validate_context(store(request)._data, user_id(request), context)
        return JSONResponse({"bank_card_number": finance["bank_card_number"]}, headers={"Cache-Control": "no-store, private"})

    @router.get("/api/admin/finance/users/{target_id}/profile")
    def payer_profile(target_id: str, request: Request):
        if is_preview(request):
            raise SiteAccountError("只读预览不提供个人财务信息", 403)
        finance = store(request).finance_profile(target_id, actor_id=user_id(request))
        finance["editable"] = False
        return JSONResponse({"finance": finance}, headers={"Cache-Control": "no-store, private"})

    @router.post("/api/admin/finance/users/{target_id}/profile")
    async def reveal_payer_profile(target_id: str, request: Request):
        if is_preview(request):
            raise SiteAccountError("只读预览不提供个人财务信息", 403)
        payload = await read_payload(request, {"current_password", "verification_ticket"})
        service = store(request)
        try:
            service.finance_profile(target_id, actor_id=user_id(request))
            expiry = service.finance_reauth_expiry(request.cookies.get(SESSION_COOKIE, ""), user_id(request))
            if expiry is None or "current_password" in payload or "verification_ticket" in payload:
                await verify_identity(request, payload, "finance", finance=True)
                expiry = service.finance_reauth_expiry(request.cookies.get(SESSION_COOKIE, ""), user_id(request))
        except SiteAccountError as error:
            await audit(request, "payer.reveal", target_id, outcome="denied", reason=error.code or "forbidden")
            raise
        finance = service.finance_profile(target_id, full=True, actor_id=user_id(request))
        finance["editable"] = False
        await audit(request, "payer.reveal", target_id)
        return JSONResponse({"finance": finance, "reauth_expires_at": expiry}, headers={"Cache-Control": "no-store, private"})

    @router.put("/api/auth/preferences")
    async def update_preferences(request: Request):
        payload = await read_payload(request, {"theme"})
        return await run_in_threadpool(store(request).set_theme, user_id(request), payload.get("theme"))

    @router.post("/api/auth/password")
    async def change_password(request: Request):
        payload = await read_payload(request, {"current_password", "new_password"})
        await password_operation(request, partial(
            store(request).change_password, user_id(request), payload.get("current_password"), payload.get("new_password"),
        ))
        response = JSONResponse({"ok": True})
        response.delete_cookie(SESSION_COOKIE)
        return response

    @router.get("/admin/access")
    def access_page(request: Request):
        return HTMLResponse(themed_page((static_dir / "access.html").read_text(encoding="utf-8"), request))

    @router.get("/api/admin/users")
    def list_users(request: Request):
        return {"items": store(request).list_users(user_id(request))}

    @router.get("/api/admin/auth-artifact-versions")
    def list_auth_artifact_versions(request: Request):
        store(request).require_admin(user_id(request))
        return {"items": request.app.state.auth_artifact_versions.list_public()}

    @router.post("/api/admin/users", status_code=201)
    async def create_user(request: Request):
        payload = await read_payload(request, {"username", "password", "role", "note"})
        return {"item": await run_in_threadpool(
            store(request).create_user, user_id(request), payload.get("username"), payload.get("password"), payload.get("role", "user"),
            note=payload.get("note", ""),
        )}

    @router.post("/api/admin/users/batch", status_code=201)
    async def create_users_batch(request: Request):
        payload = await read_payload(request, {"usernames", "password", "role"})
        return {
            "items": await run_in_threadpool(
                store(request).create_users,
                user_id(request),
                payload.get("usernames"),
                payload.get("password"),
                payload.get("role", "user"),
                admin_only=True,
            )
        }

    @router.put("/api/admin/users/{target_id}")
    async def update_user(target_id: str, request: Request):
        payload = await read_payload(request, {"role", "password", "note"})
        return {"item": await run_in_threadpool(store(request).update_user, user_id(request), target_id, payload)}

    @router.post("/api/admin/users/initial-password-scan")
    async def scan_initial_password(request: Request):
        payload = await read_payload(request, {"password"})
        return await run_in_threadpool(
            store(request).scan_initial_password,
            user_id(request),
            payload.get("password"),
        )

    @router.delete("/api/admin/users/{target_id}")
    def delete_user(target_id: str, request: Request):
        store(request).delete_user(user_id(request), target_id)
        return {"ok": True}

    @router.get("/api/admin/groups")
    def list_groups(request: Request):
        return {"items": store(request).list_groups(user_id(request))}

    @router.get("/api/admin/resources")
    def list_resources():
        return {"items": resource_catalog()}

    @router.put("/api/admin/resource-groups")
    async def assign_resource_groups(request: Request):
        payload = await read_payload(request, {"resource_key", "group_ids"})
        return {"items": store(request).assign_resource_groups(
            user_id(request), payload.get("resource_key"), payload.get("group_ids"),
            {item["key"] for item in resource_catalog()},
        )}

    @router.post("/api/admin/groups", status_code=201)
    async def create_group(request: Request):
        payload = await read_payload(request, {"name", "member_ids", "resource_keys"})
        return {"item": store(request).save_group(user_id(request), None, payload, {item["key"] for item in resource_catalog()})}

    @router.put("/api/admin/groups/{group_id}")
    async def update_group(group_id: str, request: Request):
        payload = await read_payload(request, {"name", "member_ids", "resource_keys"})
        return {"item": store(request).save_group(user_id(request), group_id, payload, {item["key"] for item in resource_catalog()})}

    @router.delete("/api/admin/groups/{group_id}")
    def delete_group(group_id: str, request: Request):
        store(request).delete_group(user_id(request), group_id)
        if on_group_deleted:
            on_group_deleted(group_id)
        return {"ok": True}

    return router
