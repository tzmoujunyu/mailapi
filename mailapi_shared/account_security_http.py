"""Small HTTP boundary for test-only account security and WebAuthn ceremonies."""
from functools import partial
import re
import secrets
import sqlite3
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .accounts import PASSKEY_COOKIE, SESSION_COOKIE, read_payload
from .account_security import digest
from .site_accounts import SESSION_SECONDS, SiteAccountError
from .user_preview import is_preview
from .web_security import LoginThrottle, client_ip, same_origin


def create_security_router():
    router = APIRouter()
    checks = LoginThrottle()
    lookups = LoginThrottle(account_limit=30, ip_limit=300)

    def service(request):
        result = getattr(request.app.state.site_accounts, "account_security", None)
        if result is None:
            raise SiteAccountError("账户安全功能尚未启用", 404)
        if is_preview(request):
            raise SiteAccountError("只读用户预览不提供验证方式、恢复码或安全操作", 403)
        return result

    def token(request):
        return request.cookies.get(SESSION_COOKIE, "")

    def origin_matches(request, svc):
        return same_origin(svc.origin, request.url.scheme, request.headers.get("host", ""))

    def require_origin(request, svc):
        if not origin_matches(request, svc):
            raise SiteAccountError(f"当前网址与通行密钥域名不一致。请通过 {svc.origin}/account#security 重新登录后继续。", 409, code="passkey_origin_mismatch")

    def response(request, result):
        result = dict(result)
        session_token = result.pop("token", None)
        reply = JSONResponse(result, headers={"Cache-Control": "no-store, private", "Pragma": "no-cache"})
        if session_token:
            user = service(request).session_user(session_token)
            result["user"] = user
            request.state.login_user_id = user["id"]
            request.state.login_username = user["username"]
            request.state.login_reason = "verification_pending" if user.get("security_limited") else "authenticated"
            # Rebuild after adding the public user; raw bearer tokens never enter JSON.
            reply = JSONResponse(result, headers={"Cache-Control": "no-store, private"})
            reply.set_cookie(SESSION_COOKIE, session_token, httponly=True, samesite="lax",
                             secure=request.url.scheme == "https", max_age=SESSION_SECONDS)
        return reply

    def audit(request, action, outcome, target_id=""):
        svc = service(request)
        actor = getattr(request.state, "site_actor", None) or getattr(request.state, "site_user", None) or {}
        try:
            with svc.store._connect() as db, db:
                db.execute("""CREATE TABLE IF NOT EXISTS account_security_audit (
                    id INTEGER PRIMARY KEY, at REAL NOT NULL, user_id TEXT, action TEXT NOT NULL,
                    outcome TEXT NOT NULL, reported_ip TEXT NOT NULL, target_id TEXT NOT NULL)""")
                db.execute("INSERT INTO account_security_audit(at,user_id,action,outcome,reported_ip,target_id) VALUES(?,?,?,?,?,?)",
                           (time.time(), actor.get("id") or getattr(request.state, "login_user_id", None), action, outcome, client_ip(request.scope), target_id))
        except sqlite3.Error:
            raise SiteAccountError("安全日志暂时无法保存，请稍后重试", 503) from None

    async def operation(request, action, call, target_id=""):
        svc = service(request)
        user = getattr(request.state, "site_user", None) or {}
        reservation, retry = checks.begin(client_ip(request.scope), user.get("id") or "browser-" + digest(request.cookies.get(PASSKEY_COOKIE, "")))
        if reservation is None:
            raise SiteAccountError(f"验证过于频繁，请 {retry} 秒后重试", 429)
        failed = True
        try:
            # Durable intent is written before credentials can change; no secret payloads.
            await run_in_threadpool(audit, request, action, "attempt", target_id)
            result = await run_in_threadpool(call)
            failed = False
            if result.get("token"):
                signed_in = svc.session_user(result["token"])
                request.state.login_user_id = signed_in["id"]
            await run_in_threadpool(audit, request, action, "success", target_id)
            return response(request, result)
        except SiteAccountError:
            await run_in_threadpool(audit, request, action, "denied", target_id)
            raise
        finally:
            checks.finish(reservation, failed=failed)

    @router.post('/api/auth/login/start')
    async def start_login(request: Request):
        body = await read_payload(request, {'username', 'autofill'})
        svc = service(request)
        require_origin(request, svc)
        if not isinstance(body.get('autofill', False), bool):
            raise SiteAccountError('登录请求格式无效')
        binding = request.cookies.get(PASSKEY_COOKIE) or secrets.token_urlsafe(32)
        lookup_key = 'autofill-' + digest(binding)[:55] if body.get('autofill') else body.get('username')
        reservation, retry = lookups.begin(client_ip(request.scope), lookup_key)
        if reservation is None:
            raise SiteAccountError(f'查询过于频繁，请 {retry} 秒后重试', 429)
        try:
            result = await run_in_threadpool(partial(svc.begin_login, body.get('username'), binding,
                                                    autofill=body.get('autofill', False)))
        finally:
            if reservation is not None:
                # Identifier queries have their own budget, separate from failed passwords.
                lookups.finish(reservation, failed=True)
        reply = response(request, result)
        reply.set_cookie(PASSKEY_COOKIE, binding, httponly=True, samesite='strict',
                         secure=request.url.scheme == 'https', max_age=300)
        return reply

    @router.get('/api/auth/login/state')
    def login_state(request: Request):
        svc = service(request)
        return response(request, svc.resume_login(request.cookies.get(PASSKEY_COOKIE, ''), token(request)))

    @router.post('/api/auth/login/cancel')
    async def cancel_login(request: Request):
        body = await read_payload(request, {'flow_id'})
        svc = service(request)
        require_origin(request, svc)
        # Missing ids never mean "cancel every account" on this public endpoint.
        if not isinstance(body.get('flow_id'), str) or not body['flow_id']:
            raise SiteAccountError('登录步骤无效', 400)
        revoked = await run_in_threadpool(svc.cancel_login, request.cookies.get(PASSKEY_COOKIE, ''), body['flow_id'])
        reply = response(request, {'ok': True})
        if digest(token(request)) in revoked:
            reply.delete_cookie(SESSION_COOKIE)
        return reply

    def finish_flow(request, svc, body, operation):
        with svc.store._lock:
            flow_id = body.get('flow_id')
            if flow_id is not None:
                flow = svc.login_flow(flow_id, request.cookies.get(PASSKEY_COOKIE, ''), token(request))
                if not flow.get('context'):
                    raise SiteAccountError('请先验证密码', 403)
            result = operation()
            if flow_id is not None:
                svc.finish_login(flow_id)
            return result

    @router.get("/api/auth/security")
    def status(request: Request):
        svc = service(request)
        return response(request, {**svc.status(token(request)), "origin_matches": origin_matches(request, svc)})

    @router.get("/api/auth/security/sessions")
    def sessions(request: Request):
        return response(request, service(request).list_sessions(token(request)))

    @router.post("/api/auth/security/sessions/revoke")
    async def revoke_sessions(request: Request):
        svc = service(request)
        require_origin(request, svc)
        body = await read_payload(request, {"target", "verification_ticket"})
        target = body.get("target")
        if target != "others" and not (isinstance(target, str) and re.fullmatch(r"[0-9a-f]{64}", target)):
            raise SiteAccountError("请选择需要退出的登录设备")
        action = "sessions.revoke_others" if target == "others" else "sessions.revoke_one"
        return await operation(request, action,
                               partial(svc.revoke_sessions, token(request), body.get("verification_ticket"), target))

    @router.post("/api/auth/security/verify")
    async def verify(request: Request):
        body = await read_payload(request, {"method", "value", "purpose", "target"})
        svc = service(request)
        return await operation(request, "verify." + str(body.get("purpose", ""))[:32], lambda: {
            "verification_ticket": svc.verify(token(request), body.get("method"), body.get("value"),
                                               body.get("purpose"), body.get("target", ""))})

    @router.post("/api/auth/security/totp/options")
    async def totp_options(request: Request):
        body = await read_payload(request, {"verification_ticket"})
        svc = service(request)
        return await operation(request, "totp.begin", partial(svc.begin_totp, token(request), body.get("verification_ticket")))

    @router.post("/api/auth/security/totp/verify")
    async def totp_verify(request: Request):
        body = await read_payload(request, {"setup_id", "code"})
        svc = service(request)
        return await operation(request, "totp.bind", partial(svc.finish_totp, token(request), body.get("setup_id"), body.get("code")))

    @router.post("/api/auth/security/complete")
    async def complete(request: Request):
        body = await read_payload(request, {"code", "flow_id"})
        svc = service(request)
        reply = await operation(request, "totp.login", lambda: finish_flow(request, svc, body,
            partial(svc.complete_totp, token(request), body.get('code'))))
        request.state.login_reason = "authenticated"
        return reply

    @router.post("/api/auth/security/recover")
    async def recover(request: Request):
        body = await read_payload(request, {"code", "flow_id"})
        svc = service(request)
        return await operation(request, "recovery.begin", lambda: finish_flow(request, svc, body,
            partial(svc.recovery, token(request), body.get('code'))))

    @router.post("/api/auth/security/manage")
    async def manage(request: Request):
        body = await read_payload(request, {"verification_ticket", "action", "credential_id"})
        svc = service(request)
        return await operation(request, "security." + str(body.get("action", ""))[:32], partial(svc.manage, token(request), body.get("verification_ticket"),
                                                                   body.get("action"), body.get("credential_id")))

    @router.post("/api/auth/security/reset-user")
    async def reset_user(request: Request):
        body = await read_payload(request, {"verification_ticket", "target_id", "identity_checked"})
        svc = service(request)
        if body.get("identity_checked") is not True or not isinstance(body.get("target_id"), str) or len(body["target_id"]) > 64:
            raise SiteAccountError("请先人工核验用户身份，并确认需要重置的账户")
        return await operation(request, "security.reset", partial(svc.reset_other, token(request), body.get("verification_ticket"), body["target_id"]), body["target_id"])

    @router.post("/api/auth/passkey/options")
    async def passkey_options(request: Request):
        body = await read_payload(request, {"purpose", "verification_ticket", "name", "target", "flow_id"})
        svc = service(request)
        require_origin(request, svc)
        binding = request.cookies.get(PASSKEY_COOKIE) or secrets.token_urlsafe(32)
        options = await run_in_threadpool(partial(svc.passkey_options, token(request), purpose=body.get("purpose", "login"),
            ticket=body.get("verification_ticket"), name=body.get("name", "通行密钥"), target=body.get("target", ""), binding=binding,
            login_flow_id=body.get('flow_id')))
        reply = response(request, {**options, "origin": svc.origin})
        reply.set_cookie(PASSKEY_COOKIE, binding, httponly=True, samesite="strict",
                         secure=request.url.scheme == "https", max_age=120)
        return reply

    @router.post("/api/auth/passkey/verify")
    async def passkey_verify(request: Request):
        body = await read_payload(request, {"challenge_id", "credential"})
        svc = service(request)
        require_origin(request, svc)
        reply = await operation(request, "passkey.verify", partial(svc.passkey_verify, token(request), body.get("challenge_id"),
            body.get("credential"), binding=request.cookies.get(PASSKEY_COOKIE, "")))
        request.state.login_reason = "authenticated" if "mailapi_session=" in reply.headers.get("set-cookie", "") else "identity_verified"
        return reply

    return router
