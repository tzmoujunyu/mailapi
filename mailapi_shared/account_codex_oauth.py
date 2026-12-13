"""Short-lived Codex OAuth sessions bound to a website user and one GPT pool."""
import base64
import hashlib
import math
import secrets
import threading
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .accounts import read_payload
from .codex_oauth_callback import CodexCallbackLinkError, parse_codex_callback_link
from .site_accounts import SiteAccountError


PRIVATE_HEADERS = {"Cache-Control": "no-store, private", "Pragma": "no-cache"}


class AccountCodexOAuth:
    lifetime = 15 * 60

    def __init__(self, *, authorize_url, exchange_tokens, resolve_target, save_tokens):
        self.authorize_url = authorize_url
        self.exchange_tokens = exchange_tokens
        self.resolve_target = resolve_target
        self.save_tokens = save_tokens
        self.sessions = {}
        self.lock = threading.Lock()

    @staticmethod
    def scoped(state):
        return str(state).startswith("gpt.")

    def _prune(self):
        cutoff = time.monotonic() - self.lifetime
        self.sessions = {state: value for state, value in self.sessions.items() if value["created"] > cutoff}

    def start(self, request, group_id, account_key, payload):
        restart = payload.get("restart", False)
        if not isinstance(restart, bool):
            raise SiteAccountError("重新获取链接参数无效")
        target = self.resolve_target(request, group_id, account_key, payload.get("revision"), payload.get("codex_id"))
        owner = request.state.site_user["id"]
        with self.lock:
            self._prune()
            pending = next(((key, value) for key, value in self.sessions.items()
                            if value["owner"] == owner and value["target"] == target), None)
            resumed = pending is not None and not restart
            if resumed:
                state, session = pending
            else:
                if pending:
                    self.sessions.pop(pending[0])
                if sum(value["owner"] == owner for value in self.sessions.values()) >= 16 or len(self.sessions) >= 512:
                    raise SiteAccountError("待完成的授权过多，请完成已有授权或稍后重试", 429)
                state = "gpt." + secrets.token_urlsafe(32)
                session = {"owner": owner, "target": target, "verifier": secrets.token_urlsafe(64), "created": time.monotonic()}
                self.sessions[state] = session
            expires_in = max(1, math.ceil(self.lifetime - (time.monotonic() - session["created"])))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(session["verifier"].encode()).digest()).decode().rstrip("=")
        return {"auth_url": self.authorize_url(challenge, state), "target_email": target["email"],
                "expires_in": expires_in, "resumed": resumed}

    def complete(self, request, group_id, account_key, callback_url):
        try:
            callback = parse_codex_callback_link(callback_url)
        except CodexCallbackLinkError as error:
            raise SiteAccountError(str(error)) from None
        with self.lock:
            self._prune()
            session = self.sessions.get(callback.state)
            if (not session or session["owner"] != request.state.site_user["id"]
                    or session["target"]["group_id"] != group_id or session["target"]["key"] != account_key):
                raise SiteAccountError("授权链接已失效、已提交或不属于当前账号，请重新获取链接", 404)
            # Consume before exchanging the one-use code so concurrent requests cannot rotate twice.
            self.sessions.pop(callback.state)
        target = session["target"]
        self.resolve_target(request, group_id, account_key, target["revision"], target["codex_id"])
        if callback.params.get("error"):
            raise SiteAccountError("Codex 登录授权未完成，请重新获取链接后重试")
        if not callback.params.get("code", "").strip():
            raise SiteAccountError("返回链接缺少授权码，请重新获取登录链接")
        try:
            tokens = self.exchange_tokens(callback.params["code"], session["verifier"])
        except (OSError, RuntimeError, ValueError):
            raise SiteAccountError("Codex 授权交换失败，请重新获取登录链接后重试", 502) from None
        # Membership, listing and account revision may change while the provider responds.
        self.resolve_target(request, group_id, account_key, target["revision"], target["codex_id"])
        self.save_tokens(request, target, tokens)
        return {"ok": True, "detail": "Codex 授权已保存到当前账号"}


def create_account_codex_oauth_router(oauth):
    router = APIRouter()

    async def start(request, group_id, account_key):
        payload = await read_payload(request, {"revision", "codex_id", "restart"})
        return JSONResponse(oauth.start(request, group_id, account_key, payload), headers=PRIVATE_HEADERS)

    async def complete(request, group_id, account_key):
        payload = await read_payload(request, {"callback_url"})
        raw = payload.get("callback_url")
        if not isinstance(raw, str):
            raise SiteAccountError("请粘贴完整 Codex 授权返回链接")
        result = await run_in_threadpool(oauth.complete, request, group_id, account_key, raw)
        return JSONResponse(result, headers=PRIVATE_HEADERS)

    @router.post("/api/accounts/gpt/{account_key}/codex-oauth/start")
    async def public_start(account_key: str, request: Request):
        return await start(request, "", account_key)

    @router.post("/api/accounts/gpt/{account_key}/codex-oauth/complete")
    async def public_complete(account_key: str, request: Request):
        return await complete(request, "", account_key)

    @router.post("/api/group-gpt/{group_id}/accounts/{account_key}/codex-oauth/start")
    async def group_start(group_id: str, account_key: str, request: Request):
        return await start(request, group_id, account_key)

    @router.post("/api/group-gpt/{group_id}/accounts/{account_key}/codex-oauth/complete")
    async def group_complete(group_id: str, account_key: str, request: Request):
        return await complete(request, group_id, account_key)

    return router


def manual_callback_html():
    return """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>提交 Codex 返回链接</title><style>
body{font:16px/1.7 system-ui;background:#f4f6f8;color:#1f2937;margin:0;padding:24px}
main{max-width:640px;margin:8vh auto;background:white;border-radius:16px;padding:28px}
textarea{box-sizing:border-box;width:100%;height:110px;font:13px monospace}button{padding:8px 16px;margin-top:12px}
</style><main><h1>返回网站完成 Codex 授权</h1>
<p>请复制下方完整返回链接，回到刚才 GPT 账号的授权窗口提交。提交后才会核对账号和权限并保存授权。</p>
<textarea id="callback" aria-label="完整返回链接" readonly></textarea>
<button id="copy" type="button">复制返回链接</button><p id="message" role="status"></p></main>
<script>const field=document.getElementById('callback');field.value=location.href;
document.getElementById('copy').onclick=async()=>{try{await navigator.clipboard.writeText(field.value);
document.getElementById('message').textContent='已复制，请回到原账号授权窗口提交。';}
catch{field.select();document.getElementById('message').textContent='请复制选中的完整链接。';}};</script></html>"""
