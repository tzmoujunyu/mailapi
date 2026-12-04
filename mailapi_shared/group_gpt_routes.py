"""Member console and APIs for group-private GPT pools."""
import json
import time

import jwt
import pyotp
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from .account_credentials import ACCOUNT_FIELDS
from .account_passwords import AccountPasswordError
from .accounts import read_payload, themed_page
from .site_accounts import SiteAccountError
from .group_mail_pools import install_group_mail_routes


PRIVATE_HEADERS = {"Cache-Control": "no-store, private", "Pragma": "no-cache"}


def create_group_gpt_router(static_dir, *, verify_auth, build_codex, public_codex,
                            refresh_codex, external_watchers, is_preview, mail_service):
    router = APIRouter()

    def groups(request):
        user = request.app.state.site_accounts.get_user(request.state.site_user["id"], include_status=True)
        if not user or user.get("status", "active") != "active":
            raise SiteAccountError("账户权限已变化，请重新登录", 401)
        request.state.site_user = user
        if is_preview(request) and user["role"] != "admin":
            raise SiteAccountError("只有 admin 可以预览小组私有资源", 403)
        if user["role"] == "admin" and not is_preview(request):
            return [{"id": item["id"], "name": item["name"]}
                    for item in request.app.state.site_accounts.list_groups(user["id"])]
        subject = request.query_params.get("user_id", user["id"]) if is_preview(request) else user["id"]
        return request.app.state.site_accounts.user_groups(subject)

    def authorize(request, group_id, *, write=False):
        if write and is_preview(request):
            raise SiteAccountError("预览模式无法管理小组账号", 403)
        if not any(item["id"] == group_id for item in groups(request)):
            raise SiteAccountError("未找到可访问的小组", 404)
        return request.app.state.group_gpt_pools.get(group_id)

    def actor(request):
        user = request.state.site_user
        return {"source": "admin" if user["role"] == "admin" else "user",
                "id": user["id"], "name": user["username"]}

    def public_account(store, key):
        return {**store.require_account(key),
                "codex": [public_codex(item) for item in store.codex_records(key).values()]}

    def valid_mailboxes(group_id):
        return {cfg["name"]: cfg["email"] for cfg in mail_service.configs(group_id)}

    def revision(payload):
        value = payload.pop("revision", None)
        if not isinstance(value, str):
            raise SiteAccountError("请重新加载账号后再保存", 409)
        return value

    @router.get("/group-console")
    def console(request: Request):
        page = (static_dir / "group-console.html").read_text(encoding="utf-8")
        admin_links = '<a href="/admin">全站控制台</a><a href="/admin/access">账户与分组</a>' if request.state.site_user["role"] == "admin" else ''
        return HTMLResponse(themed_page(page.replace('<!-- GROUP_ADMIN_LINK -->', admin_links), request),
                            headers=PRIVATE_HEADERS)

    @router.get("/api/group-gpt/groups")
    def list_groups(request: Request):
        return JSONResponse({"items": groups(request), "read_only": is_preview(request),
                             "can_manage_all": request.state.site_user["role"] == "admin" and not is_preview(request)},
                            headers=PRIVATE_HEADERS)

    @router.get("/api/group-gpt/{group_id}/accounts")
    def list_accounts(group_id: str, request: Request):
        store = authorize(request, group_id)
        with store.edit_lock():
            items = [public_account(store, account["key"]) for account in store.list_accounts()]
        return JSONResponse({"items": items}, headers=PRIVATE_HEADERS)

    @router.post("/api/group-gpt/{group_id}/accounts", status_code=201)
    async def create_account(group_id: str, request: Request):
        payload = await read_payload(request, (ACCOUNT_FIELDS - {"subscription_started_on"}) | {"mailbox_ids"})
        store = authorize(request, group_id, write=True)
        try:
            item = store.save_account(None, payload, valid_mailboxes(group_id), actor=actor(request))
        except AccountPasswordError as error:
            raise SiteAccountError(str(error)) from None
        return JSONResponse({"item": public_account(store, item["key"])}, status_code=201, headers=PRIVATE_HEADERS)

    @router.put("/api/group-gpt/{group_id}/accounts/{account_key}")
    async def edit_account(group_id: str, account_key: str, request: Request):
        payload = await read_payload(request, (ACCOUNT_FIELDS - {"subscription_started_on"}) | {"revision", "mailbox_ids"})
        expected = revision(payload)
        store = authorize(request, group_id, write=True)
        try:
            with store.edit_lock():
                store.require_account(account_key, expected)
                store.save_account(account_key, payload, valid_mailboxes(group_id), actor=actor(request))
                item = public_account(store, account_key)
        except AccountPasswordError as error:
            raise SiteAccountError(str(error)) from None
        return JSONResponse({"item": item}, headers=PRIVATE_HEADERS)

    @router.delete("/api/group-gpt/{group_id}/accounts/{account_key}")
    async def delete_account(group_id: str, account_key: str, request: Request):
        payload = await read_payload(request, {"revision"})
        expected = revision(payload)
        authorize(request, group_id, write=True).remove_account(account_key, expected)
        return JSONResponse({"ok": True}, headers=PRIVATE_HEADERS)

    @router.get("/api/group-gpt/{group_id}/accounts/{account_key}/history")
    def history(group_id: str, account_key: str, request: Request):
        store = authorize(request, group_id)
        store.require_account(account_key)
        return JSONResponse(store.history(account_key), headers=PRIVATE_HEADERS)

    @router.get("/api/group-gpt/{group_id}/accounts/{account_key}/credentials/{field}")
    def credential(group_id: str, account_key: str, field: str, request: Request):
        store = authorize(request, group_id)
        account = store.require_account(account_key)
        if field not in {"password", "totp-code"}:
            raise SiteAccountError("未找到凭据", 404)
        value = store.get(account["login"], "password" if field == "password" else "secret")
        if not value:
            raise SiteAccountError("尚未配置该凭据", 404)
        if field == "totp-code":
            return JSONResponse({"value": pyotp.TOTP(value).now(), "expires_at": (int(time.time()) // 30 + 1) * 30},
                                headers=PRIVATE_HEADERS)
        return JSONResponse({"value": value}, headers=PRIVATE_HEADERS)

    @router.delete("/api/group-gpt/{group_id}/accounts/{account_key}/credentials/{field}")
    async def clear_credential(group_id: str, account_key: str, field: str, request: Request):
        payload = await read_payload(request, {"revision"})
        expected = revision(payload)
        authorize(request, group_id, write=True).clear_credential(account_key, field, expected, actor(request))
        return JSONResponse({"ok": True}, headers=PRIVATE_HEADERS)

    @router.put("/api/group-gpt/{group_id}/accounts/{account_key}/codex-auth")
    async def upload_auth(group_id: str, account_key: str, request: Request):
        payload = await read_payload(request, {"revision", "auth_json"})
        expected = revision(payload)
        store = authorize(request, group_id, write=True)
        store.require_account(account_key, expected)
        raw = payload.get("auth_json")
        if not isinstance(raw, str) or not raw.strip() or len(raw.encode("utf-8")) > 60000:
            raise SiteAccountError("请选择小于 60 KB 的完整 Codex auth.json 文件")
        try:
            tokens = await run_in_threadpool(verify_auth, raw)
        except jwt.ExpiredSignatureError:
            raise SiteAccountError("授权文件中的令牌已过期，请重新登录 Codex 后导出 auth.json") from None
        except jwt.PyJWKClientConnectionError:
            raise SiteAccountError("暂时无法获取 Codex 签名公钥，请稍后再试", 503) from None
        except (jwt.PyJWTError, ValueError, RecursionError):
            raise SiteAccountError("授权文件格式、签名或账号身份校验失败，请选择完整的 auth.json") from None
        store = authorize(request, group_id, write=True)
        record = build_codex(tokens)
        record["validate_token_identity"] = True
        store.put_codex(account_key, expected, record, actor(request))
        return JSONResponse({"item": public_account(store, account_key)}, headers=PRIVATE_HEADERS)

    @router.delete("/api/group-gpt/{group_id}/accounts/{account_key}/codex/{codex_id}")
    async def remove_auth(group_id: str, account_key: str, codex_id: str, request: Request):
        payload = await read_payload(request, {"revision"})
        expected = revision(payload)
        authorize(request, group_id, write=True).remove_codex(account_key, codex_id, expected, actor(request))
        return JSONResponse({"ok": True}, headers=PRIVATE_HEADERS)

    @router.get("/api/group-gpt/{group_id}/accounts/{account_key}/codex/{codex_id}/auth")
    def download_auth(group_id: str, account_key: str, codex_id: str, request: Request):
        store = authorize(request, group_id)
        record = store.codex_records(account_key).get(codex_id)
        if record is None:
            raise SiteAccountError("未找到小组 Codex 授权", 404)
        return JSONResponse({"auth_mode": "chatgpt", "tokens": {**record["token"],
                             "account_id": record.get("workspace_id") or record.get("chatgpt_account_id")}},
                            headers={**PRIVATE_HEADERS, "Content-Disposition": 'attachment; filename="auth.json"'})

    @router.post("/api/group-gpt/{group_id}/accounts/{account_key}/codex/{codex_id}/quota")
    async def quota(group_id: str, account_key: str, codex_id: str, request: Request):
        store = authorize(request, group_id, write=True)
        before = store.codex_records(account_key).get(codex_id)
        if before is None:
            raise SiteAccountError("未找到小组 Codex 授权", 404)
        if not external_watchers():
            raise SiteAccountError("当前环境未启用外部额度查询", 409)
        if store.begin_quota_refresh(account_key, codex_id):
            try:
                updated = await run_in_threadpool(refresh_codex, before)
                store = authorize(request, group_id, write=True)
                store.update_codex_snapshot(account_key, codex_id, before, updated)
            finally:
                store.finish_quota_refresh(account_key, codex_id)
        return JSONResponse({"item": public_account(store, account_key)}, headers=PRIVATE_HEADERS)

    install_group_mail_routes(router, authorize, mail_service)
    return router
