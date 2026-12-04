"""Group mailbox management using the existing Gmail/Outlook listeners."""
import time

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .accounts import read_payload
from .site_accounts import SiteAccountError


def group_member_allowed(site_accounts, user, group_id):
    user = site_accounts.get_user(user["id"], include_status=True) if user else None
    if not user or user.get("status", "active") != "active":
        return False
    groups = site_accounts.list_groups(user["id"]) if user["role"] == "admin" else site_accounts.user_groups(user["id"])
    return any(group["id"] == group_id for group in groups)


class GroupMailService:
    def __init__(self, application):
        self.application = application

    def configs(self, group_id):
        ctx = self.application
        with ctx["MAIL_ACCOUNTS_LOCK"]:
            return [dict(item) for item in ctx["ACCOUNTS"] if item.get("owner_group_id") == group_id]

    def require(self, group_id, name):
        cfg = next((item for item in self.configs(group_id) if item["name"] == name), None)
        if cfg is None:
            raise SiteAccountError("未找到本组邮箱", 404)
        return cfg

    def public(self, cfg):
        ctx = self.application
        public = ctx["public_mailbox"](cfg)
        auth = ctx["sanitize_mail_account"](cfg)
        return {**public, "name": cfg["name"], "email": cfg["email"], "provider": cfg["provider"],
                "enabled": cfg.get("enabled", True), "note": cfg.get("note", ""),
                "authorized": auth["authorized"], "token_updated_at": auth["token_updated_at"]}

    def start(self, group_id, provider, account_name, user_id):
        ctx = self.application
        if provider not in {"gmail", "outlook"}:
            raise SiteAccountError("请选择 Gmail 或 Outlook")
        cfg = self.require(group_id, account_name) if account_name else ctx[f"next_{provider}_account_config"]()
        if cfg["provider"] != provider:
            raise SiteAccountError("邮箱类型不匹配")
        cfg.update(owner_group_id=group_id, listed=True)
        if provider == "gmail":
            session = ctx["create_auth_session"](cfg, managed=True)
            session["managed_action"] = "reauth" if account_name else "add"
            url = str(session["auth_url"])
        else:
            settings = ctx["load_outlook_settings"](f'{ctx["APP_BASE_URL"]}/api/admin/outlook/auth/callback')
            state = ctx["base64_url_no_pad"](ctx["secrets"].token_bytes(32))
            storage = {"oauth_files": ctx["OAUTH_FILES"]} if ctx["OAUTH_FILES"] else {}
            authorization = ctx["OutlookAuthorization"](settings, str(cfg["token_file"]), **storage)
            flow = authorization.start(state)
            session = {"state": state, "cfg": cfg, "authorization": authorization, "flow": flow,
                       "managed_action": "reauth" if account_name else "add", "created_at": ctx["now_iso"]()}
            url = str(flow["auth_uri"])
        session.update(group_actor_id=user_id, group_started_at=time.monotonic())
        if provider == "outlook":
            with ctx["OUTLOOK_AUTH_SESSION_LOCK"]:
                ctx["OUTLOOK_AUTH_SESSIONS"][session["state"]] = session
        return {"auth_url": url}

    def complete_google(self, group_id, callback_url, user_id):
        ctx = self.application
        try:
            callback = ctx["parse_google_callback_link"](callback_url)
        except ValueError as error:
            raise SiteAccountError(str(error)) from None
        with ctx["AUTH_SESSION_LOCK"]:
            session = ctx["AUTH_SESSIONS"].get(callback.state)
        if (not session or session.get("cfg", {}).get("owner_group_id") != group_id
                or session.get("group_actor_id") != user_id):
            raise SiteAccountError("未找到本人发起的本组授权，请重新发起授权", 404)
        cfg = ctx["finish_google_auth_session"](session, callback)
        return {"ok": True, "item": self.public(cfg)}

    def update(self, group_id, name, payload):
        self.require(group_id, name)
        ctx = self.application
        if "note" in payload and (not isinstance(payload["note"], str) or len(payload["note"].strip()) > 500):
            raise SiteAccountError("接码说明须为不超过 500 个字符的文本")
        if "enabled" in payload and not isinstance(payload["enabled"], bool):
            raise SiteAccountError("监听状态必须为布尔值")
        with ctx["MAIL_ACCOUNTS_LOCK"]:
            current = ctx["find_mail_account"](name)
            if not current or current.get("owner_group_id") != group_id:
                raise SiteAccountError("未找到本组邮箱", 404)
            before = dict(current)
            if "note" in payload:
                current["note"] = payload["note"].strip()
            if "enabled" in payload:
                current["enabled"] = payload["enabled"]
            try:
                ctx["save_mail_accounts"]()
            except Exception:
                current.clear()
                current.update(before)
                raise
        if "enabled" in payload:
            if current["enabled"]:
                ctx["start_mail_watcher"](current)
            else:
                ctx["stop_mail_watcher"](name)
                ctx["save_state"](name, {"status": "已停用"})
        return self.public(current)

    def remove(self, group_id, name):
        original = self.require(group_id, name)
        ctx = self.application
        ctx["stop_mail_watcher"](name)
        with ctx["MAIL_ACCOUNTS_LOCK"]:
            before = list(ctx["ACCOUNTS"])
            ctx["ACCOUNTS"][:] = [item for item in before if item["name"] != name]
            try:
                ctx["save_mail_accounts"]()
            except Exception:
                ctx["ACCOUNTS"][:] = before
                if original.get("enabled", True):
                    ctx["start_mail_watcher"](original)
                raise
        ctx["app"].state.group_gpt_pools.get(group_id).detach_mailbox(name)
        with ctx["STATE_LOCK"]:
            ctx["STATE"].pop(name, None)
        with ctx["HISTORY_LOCK"]:
            ctx["CODE_HISTORY"].pop(name, None)


def install_group_mail_routes(router, authorize, service):
    headers = {"Cache-Control": "no-store, private", "Pragma": "no-cache"}

    def mutate(request, group_id, action, *args):
        authorize(request, group_id, write=True)
        return action(group_id, *args)

    @router.get("/api/group-gpt/{group_id}/mailboxes")
    def mailboxes(group_id: str, request: Request):
        authorize(request, group_id)
        return JSONResponse({"items": [service.public(cfg) for cfg in service.configs(group_id)]}, headers=headers)

    @router.post("/api/group-gpt/{group_id}/mailboxes/auth/start")
    async def start(group_id: str, request: Request):
        payload = await read_payload(request, {"provider", "account_name"})
        authorize(request, group_id, write=True)
        if payload.get("account_name") is not None and not isinstance(payload["account_name"], str):
            raise SiteAccountError("邮箱标识无效")
        try:
            result = await run_in_threadpool(mutate, request, group_id, service.start, payload.get("provider"),
                                            payload.get("account_name"), request.state.site_user["id"])
        except SiteAccountError:
            raise
        except Exception:
            raise SiteAccountError("无法发起邮箱授权，请联系 admin 检查站点 OAuth 配置", 503) from None
        authorize(request, group_id, write=True)
        return JSONResponse(result, headers=headers)

    @router.post("/api/group-gpt/{group_id}/mailboxes/auth/complete")
    async def complete(group_id: str, request: Request):
        payload = await read_payload(request, {"callback_url"})
        authorize(request, group_id, write=True)
        callback = payload.get("callback_url")
        if not isinstance(callback, str) or len(callback) > 8192:
            raise SiteAccountError("请粘贴完整的 Google 授权返回链接")
        try:
            result = await run_in_threadpool(mutate, request, group_id, service.complete_google, callback, request.state.site_user["id"])
        except SiteAccountError:
            raise
        except Exception:
            raise SiteAccountError("邮箱授权未完成，请重新发起授权或联系 admin 检查连接", 400) from None
        authorize(request, group_id, write=True)
        return JSONResponse(result, headers=headers)

    @router.put("/api/group-gpt/{group_id}/mailboxes/{name}")
    async def update(group_id: str, name: str, request: Request):
        payload = await read_payload(request, {"enabled", "note"})
        authorize(request, group_id, write=True)
        item = await run_in_threadpool(mutate, request, group_id, service.update, name, payload)
        return JSONResponse({"item": item}, headers=headers)

    @router.delete("/api/group-gpt/{group_id}/mailboxes/{name}")
    async def remove(group_id: str, name: str, request: Request):
        authorize(request, group_id, write=True)
        await run_in_threadpool(mutate, request, group_id, service.remove, name)
        return JSONResponse({"ok": True}, headers=headers)

    @router.get("/api/group-gpt/{group_id}/mailboxes/{name}/history")
    def history(group_id: str, name: str, request: Request):
        authorize(request, group_id)
        cfg = service.require(group_id, name)
        return JSONResponse({"items": service.application["mailbox_history"](cfg)}, headers=headers)
