"""Request-local, administrator-authorized read-only user views."""
from contextvars import ContextVar
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

from .site_accounts import SiteAccountError


READ_ONLY = ContextVar('mailapi_read_only_preview', default=False)


def is_preview(request):
    return bool(getattr(request.state, 'user_preview', None))


def read_only():
    return READ_ONLY.get()


def mail_metadata(value):
    if not read_only():
        return value
    result = dict(value)
    for field in ('code', 'last_code', 'result_value', 'value'):
        if result.get(field):
            result[field] = '••••••'
    if result.get('subject'):
        result['subject'] = '收件内容已隐藏'
    return result


def scoped_url(request, path):
    if not is_preview(request):
        return path
    parsed = urlsplit(path)
    if parsed.netloc and parsed.netloc != request.url.netloc:
        return path
    query = [(key, value) for key, value in parse_qsl(parsed.query) if key not in {'preview', 'user_id'}]
    query.extend([('preview', '1'), ('user_id', request.state.site_user['id'])])
    return parsed._replace(query=urlencode(query)).geturl()


def establish_preview(request):
    actor = request.state.site_user
    request.state.site_actor = actor
    query = list(request.query_params.multi_items())
    values = {}
    for name, value in query:
        values.setdefault(name, []).append(value)
    entry = request.url.path == '/preview'
    explicit = entry or 'preview' in values
    # Images, downloads and forgotten API wrappers must retain the page's scope too.
    # A full navigation without preview parameters is the explicit exit path.
    if not explicit and request.url.path.startswith('/api/'):
        referrer = urlsplit(request.headers.get('referer', ''))
        if (referrer.scheme, referrer.netloc) == (request.url.scheme, request.url.netloc):
            refer = dict(parse_qsl(referrer.query))
            if referrer.path == '/preview' or refer.get('preview') == '1':
                values = {name: [value] for name, value in refer.items() if name in {'preview', 'user_id'}}
                explicit = True
                entry = referrer.path == '/preview'
    if not explicit:
        return
    if not actor:
        raise SiteAccountError('请先登录后再预览', 401)
    if actor['role'] != 'admin':
        raise SiteAccountError('只有 admin 可以使用账户预览', 403)
    if entry and 'user_id' not in values:
        values['user_id'] = [actor['id']]
    if len(values.get('user_id', [])) != 1 or len(values.get('preview', ['1'])) != 1 or values.get('preview', ['1'])[0] != '1':
        raise SiteAccountError('请从账户管理选择一个预览账户', 400)
    target = request.app.state.site_accounts.get_user(values['user_id'][0], include_note=True, include_status=True)
    if not target or target.get('status', 'active') != 'active':
        raise SiteAccountError('预览账户不存在或已停用，请退出预览', 404)
    request.state.user_preview = {'user_id': target['id'], 'username': target['username'],
                                  'read_only': True, 'exit_url': '/admin/access'}
    request.state.site_user = target
    # These parameters are authorization context, never endpoint filters or payer IDs.
    request.scope['query_string'] = urlencode([(key, value) for key, value in query if key not in {'preview', 'user_id'}]).encode()
    request.__dict__.pop('_query_params', None)
    request.__dict__.pop('_url', None)


def reject_write_or_secret(request):
    if not is_preview(request):
        return
    path = request.url.path
    # The existing catalog POST is a read operation. Its handler suppresses provisioning.
    catalog = request.method == 'POST' and path == '/api/api2api/models'
    if request.method not in {'GET', 'HEAD', 'OPTIONS'} and not catalog:
        raise SiteAccountError('当前为只读预览，不能保存、提交、审批、授权或调用模型', 403)
    secret = (
        re.search(r'/(?:credentials/(?:password|secret|totp-code)|gpt-password|totp(?:-code|-secret)?|api-key|password|secret|auth-json)$', path)
        or (path.startswith('/api/codex/') and path.endswith('/auth'))
        or (path.startswith('/api/group-gpt/') and '/codex/' in path and path.endswith('/auth'))
        or (path.startswith('/api/accounts/') and '/codex/' in path and path.endswith('/auth'))
        or path == '/api/auth/profile/bank-card'
        or (path.startswith('/api/admin/finance/users/') and path.endswith('/profile'))
        or path.startswith(('/api/v1/', '/v1/', '/api2api/v1/'))
        or path in {'/auth/callback', '/api/admin/outlook/auth/callback'}
        or path.startswith('/oauth2callback/')
        or (path == '/' and request.query_params.get('state'))
    )
    if secret:
        raise SiteAccountError('只读预览不提供真实密码、密钥、验证码或授权文件', 403)
