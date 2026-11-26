"""Public, secret-free flow data derived from the gateway's metered aggregates."""
import hashlib
import json
import re
from urllib.parse import urlsplit

from .newapi_gateway import NewAPIError


PERIOD_HOURS = {'24h': 24, '7d': 168, '30d': 720}
KINDS = ('provider', 'upstream_key', 'user_key', 'user')
MAX_VALUE = 2**53 - 1


def label(value, fallback):
    value = re.sub(r'[\x00-\x1f\x7f]', ' ', str(value or ''))
    value = re.sub(r'(?:sk-|mk_)[A-Za-z0-9_-]{16,}', '[已隐藏]', value)
    return value.strip()[:96] or fallback


def unsigned(value):
    if type(value) is not int or not 0 <= value <= MAX_VALUE:
        raise NewAPIError('网关流向统计格式无效')
    return value


def provider(channel, channel_id):
    base = channel.get('base_url') or ''
    if not isinstance(base, str):
        base = ''
    presets = {'kimi-coding-plan': 'Kimi Coding Plan', 'glm-coding-plan': '智谱 Coding Plan'}
    if base in presets:
        return 'provider:' + base, presets[base]
    try:
        parsed = urlsplit(base)
        if parsed.scheme in {'http', 'https'} and parsed.hostname:
            host = parsed.hostname.lower()
            address = host + (':' + str(parsed.port) if parsed.port else '')
            identity = parsed.scheme.lower() + '://' + address
            return 'provider:' + hashlib.sha256(identity.encode()).hexdigest()[:20], label(address, '上游服务')
    except (ValueError, TypeError):
        pass
    return 'provider:historical:' + str(channel_id), '历史上游'


def build_flow(rows, channels, keys, identities, user_for_id, origin):
    if not isinstance(rows, list) or len(rows) > 20000 or not all(isinstance(row, dict) for row in rows):
        raise NewAPIError('流向统计记录过多或格式无效，请缩短统计时段')
    if not all(isinstance(row, dict) and type(row.get('id')) is int and row['id'] > 0 for row in channels):
        raise NewAPIError('网关渠道统计格式无效')
    linked = {row['remote_id']: row for row in identities if row['initialized']}
    owned = {row['remote_id']: row for row in keys
             if row['provider'] == 'newapi' and row['engine_origin'] == origin}
    channels = {row['id']: row for row in channels}
    nodes, paths, limitations = {}, {}, set()

    def node(node_id, kind, name, detail='', **extra):
        if node_id not in nodes:
            nodes[node_id] = {'id': node_id, 'kind': kind, 'label': label(name, '未知'),
                              'detail': label(detail, ''), **extra}
        return node_id

    for row in rows:
        user = linked.get(unsigned(row.get('user_id')))
        if not user:  # Native accounts not linked to this website are outside the shared view.
            continue
        if row.get('username') != user['username']:
            raise NewAPIError('流向统计归属校验失败')
        count, tokens = unsigned(row.get('count')), unsigned(row.get('token_used'))
        if count == 0:
            if tokens:
                raise NewAPIError('网关流向统计格式无效')
            continue
        token_id, channel_id = unsigned(row.get('token_id', 0)), unsigned(row.get('channel_id', 0))
        key = owned.get(token_id)
        if key and key['user_id'] != user['user_id']:
            raise NewAPIError('流向统计密钥归属校验失败')
        site_user = user_for_id(user['user_id'])
        user_node = node('user:' + user['user_id'], 'user',
                         site_user.get('username') if site_user else '已删除账户')
        if key:
            prefix = re.sub(r'[^A-Za-z0-9_-]', '', str(key.get('key_prefix', '')))[:12]
            key_node = node('user-key:' + key['id'], 'user_key', key['name'],
                            prefix + '…', revoked=bool(key['revoked']))
        else:
            limitations.add('historical_keys')
            key_node = node(f'historical-key:{user["user_id"]}:{token_id}', 'user_key',
                            '历史密钥', f'#{token_id}' if token_id else '关联未保留', historical=True)
        channel = channels.get(channel_id, {})
        provider_id, provider_name = provider(channel, channel_id)
        provider_node = node(provider_id, 'provider', provider_name)
        detail = f'渠道 #{channel_id}'
        if not channel:
            limitations.add('missing_channels')
            detail += ' · 关联未保留'
        info = channel.get('channel_info') or {}
        if isinstance(info, str):
            try:
                info = json.loads(info)
            except ValueError:
                info = {}
        multi_key = isinstance(info, dict) and info.get('is_multi_key') is True
        if multi_key:
            limitations.add('multi_key_pools')
            detail += ' · 多密钥池'
        upstream_node = node('upstream-key:' + str(channel_id), 'upstream_key',
                             channel.get('name') or f'历史上游密钥 · #{channel_id}', detail, multi_key=multi_key)
        path = (provider_node, upstream_node, key_node, user_node)
        totals = paths.setdefault(path, {'requests': 0, 'tokens': 0})
        totals['requests'] += count
        totals['tokens'] += tokens

    requests = sum(value['requests'] for value in paths.values())
    tokens = sum(value['tokens'] for value in paths.values())
    unsigned(requests)
    unsigned(tokens)
    return {'nodes': list(nodes.values()),
            'paths': [{'nodes': list(path), **totals} for path, totals in paths.items()],
            'totals': {'requests': requests, 'tokens': tokens}, 'limitations': sorted(limitations)}
