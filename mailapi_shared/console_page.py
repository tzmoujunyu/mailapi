"""Select a permitted resource scope inside the shared console template."""
from html import escape
import re

from .site_accounts import SiteAccountError


def prepare_console(page, request):
    site = request.app.state.site_accounts
    user = site.get_user(request.state.site_user["id"], include_status=True)
    if not user or user.get("status", "active") != "active":
        raise SiteAccountError("账户权限已变化，请重新登录", 401)
    if request.query_params.get("preview") == "1":
        raise SiteAccountError("预览模式不能配置资源", 403)
    administrator = user["role"] == "admin"
    groups = site.list_groups(user["id"]) if administrator else site.user_groups(user["id"])
    selected = request.query_params.get("group_id") or ("" if administrator else (groups[0]["id"] if groups else ""))
    group = next((item for item in groups if item["id"] == selected), None)
    if selected and not group:
        raise SiteAccountError("未找到可访问的小组", 404)
    private = not administrator or bool(group)
    options = ['<option value="">全站公共资源</option>'] if administrator else []
    options += [f'<option value="{escape(item["id"], quote=True)}"{ " selected" if item["id"] == selected else ""}>{escape(item["name"])}</option>' for item in groups]
    if not options:
        options = ['<option value="">暂未加入小组</option>']
    scope = (
        f'<form id="console-scope" class="console-scope" action="/admin" method="get" data-mode="{"private" if private else "public"}" '
        f'data-group-id="{escape(selected, quote=True)}" data-group-name="{escape(group["name"] if group else "", quote=True)}">'
        '<label for="console-scope-select">管理范围</label>'
        f'<select id="console-scope-select" name="group_id"{ " disabled" if not groups and not administrator else ""}>{"".join(options)}</select>'
        f'<span class="muted">{"仅本组成员共享" if group else "暂未加入小组，请联系管理员" if private else "网站公共资源"}</span></form>'
    )
    page = page.replace("<!-- CONSOLE_SCOPE -->", scope)
    if private:
        page = re.sub(r'(<[^>]+\bdata-console-public)([^>]*>)', r'\1 hidden\2', page)
        page = re.sub(r'(<[^>]+\bdata-console-private)\s+hidden([^>]*>)', r'\1\2', page)
        page = page.replace('<th data-mail-scope-header>上架状态</th>', '<th data-mail-scope-header>共享范围</th>')
    return page
