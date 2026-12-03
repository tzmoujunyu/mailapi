"""Read-only model directories and non-executing configuration import."""
import csv
import io
import json
import re
import shlex
from urllib.parse import urlsplit, urlunsplit

from .api_operations import ApiOperationsError, text


MAX_MODELS = 5000
PROTOCOLS = {1: 'OpenAI 兼容', 14: 'Anthropic Messages', 24: 'Gemini'}
AUTODL_DOCS = 'https://autodl.art/docs/cherry_studio/'


def kind_for_url(url):
    host = urlsplit(url).hostname or ''
    for kind, domains in {
        'autodl': ('autodl.art',), 'qiqi': ('key77qiqi.xyz',),
        'qianwen': ('qianwenai.com', 'qianwenaiapi.com'),
    }.items():
        if any(host == domain or host.endswith('.' + domain) for domain in domains):
            return kind
    return 'manual'


def connection(base, mode='auto', adapter=1):
    """Resolve documented website presets; preserve explicitly entered API paths."""
    base = text(base, '中转站地址', 500).rstrip('/')
    parsed = urlsplit(base)
    kind = kind_for_url(base)
    if mode not in {'auto', 'payg', 'subscription'}:
        raise ApiOperationsError('请选择有效的接入方案')
    if type(adapter) is not int or adapter not in PROTOCOLS:
        raise ApiOperationsError('请选择接口协议')
    if kind == 'autodl' and parsed.path in {'', '/docs'}:
        base = 'https://www.autodl.art/api/v1'
    elif kind == 'qianwen' and parsed.hostname in {'platform.qianwenai.com', 'www.qianwenai.com', 'qianwenai.com'}:
        if mode == 'auto':
            raise ApiOperationsError('请选择按量计费或 Token Plan，以匹配你的 API Key')
        host = 'token-plan.maas.qianwenaiapi.com' if mode == 'subscription' else 'maas.qianwenaiapi.com'
        base = 'https://' + host + '/compatible-mode/v1'
    elif not parsed.path:
        base += '/v1'
    if '/anthropic' in urlsplit(base).path:
        adapter = 14
    elif '/gemini' in urlsplit(base).path:
        adapter = 24
    return base, adapter, kind


def model_entry(model, base, adapter=1, *, name=None, source='', rule=None, key_ids=None):
    model = text(model, 'model name', 120)
    if any(c in model for c in ',\r\n$`'):
        raise ApiOperationsError('model name 不能包含逗号、换行或未替换的变量')
    return {'name': text(name or model, '模型名称', 120), 'upstream_model': model,
            'base_url': base, 'type': adapter, 'source': source, 'rule': rule,
            'key_ids': key_ids or [], 'note': '', 'supported': True}


def autodl_entry(row, key_ids):
    raw = row['raw']; name = row['model']; lower = name.lower()
    tags = ' '.join(str(tag.get('name', '')) for tag in raw.get('unified_tags', []) if isinstance(tag, dict))
    if lower.startswith('claude'):
        base, adapter = 'https://www.autodl.art/api/v1/anthropic', 14
    elif lower.startswith('gemini'):
        base, adapter = 'https://www.autodl.art/api/v1/gemini', 24
    else:
        base, adapter = 'https://www.autodl.art/api/v1', 1
    entry = model_entry(name, base, adapter, source=AUTODL_DOCS, rule=row['rule'], key_ids=key_ids)
    entry['note'] = '公开模型目录，尚未验证此 Key 的模型权限'
    if lower.startswith(('gpt','o1','o3','o4')):
        entry['note'] += '；此系列建议使用 Responses 接口'
    # These need task-specific request shapes and cost settlement, not a guessed chat route.
    if any(tag in tags for tag in ('视频', '生图', '语音', '音频', '3D')) or lower.startswith(('gpt-image', 'wan', 'vidu', 'kling', 'hailuo', 'sora', 'flux')):
        entry.update(supported=False, note='此模型需要专用接口，请单独配置；不会按对话模型自动接入')
    elif not lower.startswith(('claude', 'gemini', 'gpt', 'o1', 'o3', 'o4', 'deepseek', 'glm', 'qwen', 'kimi', 'minimax', 'hy', 'mimo')):
        entry.update(supported=False, note='调用方式尚未确认，请导入官网调用示例或单独配置')
    return entry


def normalise_endpoint(base, adapter):
    """Convert a complete request URL into the SDK-style base used by station routes."""
    parsed = urlsplit(text(base, 'Base URL', 500))
    path = parsed.path.rstrip('/')
    if adapter == 14:
        path = re.sub(r'/v1/messages$', '', path)
        path = path.removesuffix('/v1')
    elif adapter == 24:
        path = re.sub(r'/v1(?:beta)?/models/[^/]+:(?:streamGenerateContent|generateContent)$', '', path)
        path = re.sub(r'/v1(?:beta)?$', '', path)
    else:
        path = re.sub(r'/(?:chat/completions|responses|models)$', '', path)
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment))


def parse_import(content, default_base, adapter=1):
    if not isinstance(content,str) or not content.strip() or len(content)>300_000 or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]',content):
        raise ApiOperationsError('导入内容格式无效')
    content=content.strip()
    rows = None
    if content.startswith('curl '):
        try: words = shlex.split(content.replace('\\\n', ' '))
        except ValueError: raise ApiOperationsError('调用示例的引号不完整') from None
        url = next((word for word in words if word.startswith(('https://', 'http://'))), '')
        body = next((words[i+1] for i, word in enumerate(words[:-1]) if word in {'-d', '--data', '--data-raw', '--data-binary'}), '')
        try: payload = json.loads(body)
        except (ValueError, TypeError): raise ApiOperationsError('调用示例需要包含 JSON 格式的 model 字段') from None
        if not isinstance(payload, dict) or not url:
            raise ApiOperationsError('未找到调用地址或 model 字段')
        adapter = 14 if urlsplit(url).path.endswith('/messages') else 24 if ':generateContent' in url or ':streamGenerateContent' in url else 1
        model = payload.get('model')
        if adapter == 24:
            match = re.search(r'/models/([^/:]+):', urlsplit(url).path)
            model = match[1] if match else model
        parsed=urlsplit(url)
        rows = [{'model': model, 'base_url': urlunsplit((parsed.scheme,parsed.netloc,parsed.path,'','')), 'type': adapter}]
    elif content.startswith(('[', '{')):
        try: value = json.loads(content)
        except ValueError: raise ApiOperationsError('配置 JSON 格式无效') from None
        if isinstance(value, dict):
            default_base = value.get('base_url') or value.get('baseURL') or value.get('baseUrl') or default_base
            rows = value.get('models') or value.get('data') or [value]
        else: rows = value
    elif any(c in content.splitlines()[0] for c in ',\t') and re.search(r'(?:^|[,\t])\s*(?:model|model_name|upstream_model|model name|模型|模型名称|模型名)\s*(?:[,\t]|$)',content.splitlines()[0],re.I):
        rows = list(csv.DictReader(io.StringIO(content), delimiter='\t' if '\t' in content.splitlines()[0] else ','))
    else:
        rows = [line.strip() for line in content.splitlines() if line.strip()]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_MODELS:
        raise ApiOperationsError('请导入 1–5000 个模型')
    result = []
    for row in rows:
        if isinstance(row, str): row = {'model': row}
        if not isinstance(row, dict): raise ApiOperationsError('模型列表格式无效')
        fields={'模型':'model','模型名称':'model','模型名':'model','model name':'model_name','modelname':'model_name',
                'baseurl':'base_url','base url':'base_url','接口地址':'base_url','协议':'protocol','调用方式':'protocol','接口协议':'protocol'}
        row={fields.get(str(key).strip().lower(),str(key).strip().lower()):value for key,value in row.items()}
        model = row.get('upstream_model') or row.get('model_name') or row.get('model') or row.get('id')
        base = row.get('base_url') or row.get('baseURL') or row.get('baseUrl') or row.get('url') or default_base
        protocol = row.get('type') or row.get('protocol') or adapter
        if isinstance(protocol,str):protocol=protocol.strip().lower()
        aliases = {'openai': 1, 'openai 兼容':1,'openai兼容':1,'responses': 1, 'anthropic': 14,'anthropic messages':14,'claude':14,
                   'gemini': 24, '1': 1, '14': 14, '24': 24}
        protocol = aliases.get(protocol, protocol) if isinstance(protocol, (str, int)) else None
        if type(protocol) is not int or protocol not in PROTOCOLS:
            raise ApiOperationsError('导入的接口协议无法识别')
        result.append(model_entry(model, normalise_endpoint(base, protocol), protocol, name=row.get('name'), source='导入配置（未执行调用示例）'))
    return result
