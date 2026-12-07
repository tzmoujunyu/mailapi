"""Server-side adapter for a separately running NewAPI engine.

The website remains the identity authority. Each linked engine account has only
the normal-user role and an independent random credential, encrypted by the
test keyring. Website passwords, TOTP seeds and sessions never leave MailAPI.
"""
import asyncio
import hashlib
import json
import logging
import math
import secrets
import time
from urllib.parse import urlsplit

import httpx
import anyio

from .user_preview import read_only


class NewAPIError(ValueError):
    def __init__(self, message, status_code=502):
        super().__init__(message)
        self.status_code = status_code


class NewAPIGateway:
    @staticmethod
    def limits_revision(token, caller_ips='', key_name=''):
        fields = {name:token.get(name) for name in ('expired_time','model_limits_enabled','model_limits','allow_ips',
                                                   'unlimited_quota','allow_user_quota_query')}
        fields['caller_ip_allowlist'] = caller_ips
        fields['key_name'] = key_name
        return hashlib.sha256(json.dumps(fields,sort_keys=True,separators=(',',':')).encode()).hexdigest()

    def __init__(self, store, *, client=None):
        self.store = store
        self.client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(15, connect=5), follow_redirects=False, trust_env=False,
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
        )
        self.sessions = {}
        self.locks = {}
        self.flow_cache = {}
        self.channel_cache = None

    async def close(self):
        await self.client.aclose()
        self.sessions.clear()
        self.flow_cache.clear()

    def config(self):
        config = self.store.api2api_config()
        if not config or config.get('engine') != 'newapi' or not config['enabled']:
            raise NewAPIError('网关尚未启用', 503)
        return config

    def management(self, config):
        return {'origin':config['base_url'][:-3], 'username':config['management_username'],
                'password':config['management_password']}

    async def session(self, credential, *, renew=False):
        cache_key = (credential['origin'],credential['username'],hashlib.sha256(credential['password'].encode()).digest())
        lock = self.locks.setdefault(('session',cache_key),asyncio.Lock())
        async with lock:
            previous = self.sessions.get(cache_key, {})
            if not renew and previous.get('expires',0) > time.time()+30:
                return previous
            response = None
            try:
                if previous.get('cookie'):
                    parsed = urlsplit(credential['origin'])
                    response = await self.client.post(credential['origin']+'/api/user/auth/refresh',
                        headers={'Cookie':previous['cookie'], 'Origin':f'{parsed.scheme}://{parsed.netloc}'})
                    if response.status_code != 200 or not response.json().get('success'):
                        response = None
                if response is None:
                    response = await self.client.post(credential['origin']+'/api/user/login',
                        headers={'Cookie':''}, json={'username':credential['username'],'password':credential['password']})
                data = response.json().get('data') or {}
                token = data.get('access_token')
                if response.status_code != 200 or not token:
                    raise NewAPIError('网关管理或关联账户认证失败，请检查独立管理凭据')
                cookie = response.cookies.get('new_api_refresh')
                result = {'token':token, 'expires':float(data.get('access_expires_at') or time.time()+600),
                          'cookie':('new_api_refresh='+cookie) if cookie else previous.get('cookie',''),
                          'user_id':int((data.get('user') or {}).get('id') or previous.get('user_id',0))}
                self.sessions[cache_key] = result
                return result
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
                if isinstance(error, NewAPIError):
                    raise
                raise NewAPIError('无法连接或认证网关，请检查网关连接') from None

    async def request(self, credential, method, path, *, json=None, params=None, envelope=False):
        for attempt in range(2):
            session = await self.session(credential,renew=attempt>0)
            try:
                response = await self.client.request(method,credential['origin']+path,
                    headers={'Authorization':'Bearer '+session['token'],'Cookie':''},json=json,params=params)
                if response.status_code == 401 and attempt == 0:
                    continue
                data = response.json()
                if response.status_code >= 400 or data.get('success') is not True:
                    raise NewAPIError('网关操作失败，请检查网关配置、权限或额度')
                return data if envelope else data.get('data')
            except (httpx.HTTPError, ValueError, TypeError) as error:
                if isinstance(error, NewAPIError):
                    raise
                raise NewAPIError('网关暂时不可用，请稍后重试') from None

    async def verify(self):
        config = self.config()
        await self.request(self.management(config),'GET','/api/user/self')
        return {'ok':True,'engine':'newapi'}

    async def identity(self, user_id):
        config = self.config()
        origin = config['base_url'][:-3]
        if read_only():
            user = self.store.gateway_user(origin, user_id, create=False)
            if not user or not user['initialized']:
                raise NewAPIError('该账户尚无网关身份，只读预览不会初始化账户', 409)
            return user
        lock = self.locks.setdefault(('identity',origin,user_id),asyncio.Lock())
        async with lock:
            user = self.store.gateway_user(origin,user_id)
            if not user['initialized']:
                management = self.management(config)
                try:
                    await self.request(management,'POST','/api/user/',json={
                        'username':user['username'],'password':user['password'],
                        'display_name':user['username'],'role':1})
                except NewAPIError:
                    # An earlier attempt may have committed before losing its
                    # response. Only our stored random credential can adopt it.
                    await self.session(user)
                session = await self.session(user)
                await self.request(management,'POST','/api/user/manage',json={
                    'id':session['user_id'],'action':'add_quota','mode':'override','value':config['initial_quota']})
                self.store.finish_gateway_user(origin,user_id,session['user_id'])
            return user

    async def key_settings(self, user, payload, current=None):
        models = payload.get('models',[]) if current is None else payload.get('models')
        expires = payload.get('expired_at',-1) if current is None else payload.get('expired_at')
        if not isinstance(models,list) or len(models)>100 or any(not isinstance(name,str) or not name or len(name)>120 or ',' in name or '\n' in name for name in models):
            raise NewAPIError('模型限制须为有效模型名称列表',400)
        if type(expires) is not int or (expires!=-1 and (expires<0 or expires>253402300799 or (expires<=time.time() and (current is None or expires!=current.get('expired_time'))))):
            raise NewAPIError('请选择有效的未来到期时间，或设为永不过期',400)
        allowed = self.config()['model_allowlist']
        if models:
            available = await self.request(user,'GET','/api/user/models')
            if any(name not in available or (allowed and name not in allowed) for name in models):
                raise NewAPIError('模型不在当前可用范围内',400)
        models = list(dict.fromkeys(models)) or allowed
        settings = {'expired_time':expires,'model_limits_enabled':bool(models),'model_limits':','.join(models)}
        if current is None:
            settings.update(unlimited_quota=True,remain_quota=0,allow_user_quota_query=True)
        for field in ('unlimited_quota','allow_user_quota_query'):
            if field in payload:
                if type(payload[field]) is not bool:
                    raise NewAPIError('密钥开关须为布尔值',400)
                settings[field] = payload[field]
        if 'remaining_quota' in payload:
            quota = payload['remaining_quota']
            if type(quota) is not int or not 0<=quota<=9007199254740991:
                raise NewAPIError('剩余额度须为有效的非负整数',400)
            if current is not None:
                expected = payload.get('expected_remaining_quota')
                if type(expected) is not int:
                    raise NewAPIError('剩余额度须为有效的非负整数',400)
                if current.get('remain_quota',0)!=expected:
                    raise NewAPIError('密钥余额已变化，请刷新后重新设置额度',409)
            settings['remain_quota'] = quota
        ledger=getattr(self,'cost_ledger',None)
        if ledger and (await anyio.to_thread.run_sync(ledger.settings,self.config()['base_url'][:-3]))['enabled']:
            settings.update(unlimited_quota=True,allow_user_quota_query=False)
        return settings

    async def create_key(self, user_id, name, payload=None):
        name = self.store._text(name,'API Key 名称',80,required=True)
        payload = payload or {}
        caller_ips = self.store.normalize_api_key_ips(payload.get('allowed_ips',''))
        user = await self.identity(user_id)
        settings = await self.key_settings(user,payload)
        item_id = secrets.token_hex(12)
        remote_name = 'mw_'+item_id
        await self.request(user,'POST','/api/token/',json={
            **settings,'name':remote_name,'group':'default'})
        found = await self.request(user,'GET','/api/token/search',params={'keyword':remote_name,'size':100})
        matches = [row for row in found['items'] if row['name']==remote_name]
        if len(matches) != 1:
            raise NewAPIError('无法确认网关新密钥，请检查网关中的未关联令牌')
        remote_id = int(matches[0]['id'])
        try:
            result = await self.request(user,'POST',f'/api/token/{remote_id}/key')
            raw = result['key']
            if not raw.startswith('sk-'):
                raw = 'sk-'+raw
            if not raw or len(raw)>260:
                raise NewAPIError('网关返回了无效密钥')
            return self.store.register_gateway_key(user_id,name,item_id,remote_id,user['origin'],raw,caller_ips)
        except Exception:
            try:
                await self.request(user,'DELETE',f'/api/token/{remote_id}')
            except NewAPIError:
                logging.getLogger(__name__).warning('Unlinked NewAPI token requires cleanup: id=%s',remote_id)
            raise

    async def list_keys(self, user_id):
        config = self.config()
        origin = config['base_url'][:-3]
        rows = self.store.list_api_keys(user_id)
        own = [row for row in rows if row['provider']=='newapi' and row['engine_origin']==origin]
        remote = {}
        linked = self.store.gateway_user(origin, user_id, create=False) if read_only() else None
        if own and (not read_only() or (linked and linked['initialized'])):
            user = await self.identity(user_id)
            for page in range(1,11):
                data = await self.request(user,'GET','/api/token/',params={'p':page,'page_size':100})
                remote.update({int(row['id']):row for row in data['items']})
                if len(data['items'])<100:
                    break
        result = []
        for row in rows:
            current = remote.get(row['remote_id']) if row['provider']=='newapi' and row['engine_origin']==origin else None
            item = {key:value for key,value in row.items() if key not in {'remote_id','engine_origin','user_id'}}
            item['enabled'] = bool(row['enabled'] and not row['revoked'] and current and current.get('status')==1)
            item['available_here'] = row['provider']=='newapi' and row['engine_origin']==origin
            item['revoke_pending'] = bool(row['revoked'] and current)
            item['revocable'] = bool(not row['revoked'] or item['revoke_pending'])
            item['can_copy'] = bool(item['available_here'] and current and not row['revoked'])
            item['can_toggle'] = bool(item['available_here'] and current and not row['revoked'])
            item['can_edit'] = item['can_toggle']
            if read_only():
                item.update(can_copy=False, can_toggle=False, can_edit=False, revocable=False)
            item['pause_pending'] = bool(not row['enabled'] and not row['revoked'] and current and current.get('status')==1)
            if current:
                item.update(remote_status=current.get('status'),used_quota=current.get('used_quota',0),remaining_quota=current.get('remain_quota',0),
                            unlimited=bool(current.get('unlimited_quota')),expired_at=current.get('expired_time',-1),
                            model_limits=current.get('model_limits','') if current.get('model_limits_enabled') else '',
                            allow_user_quota_query=bool(current.get('allow_user_quota_query',True)),
                            gateway_allowed_ips=current.get('allow_ips') or '',limits_revision=self.limits_revision(current,row['allowed_ips'],row['name']))
            result.append(item)
        return result

    async def revoke_key(self, key_id, user_id=None):
        async with self.locks.setdefault(('key',key_id),asyncio.Lock()):
            row = self.store.gateway_key(key_id,user_id)
            if not row:
                raise NewAPIError('未找到 API Key',404)
            self.store.revoke_api_key(key_id,row['user_id'])
            if row['provider'] != 'newapi':
                return
            config = self.config()
            if row['engine_origin'] != config['base_url'][:-3]:
                raise NewAPIError('本站已停用密钥；请连接原网关完成上游撤销',409)
            try:
                user = await self.identity(row['user_id'])
                await self.request(user,'DELETE',f'/api/token/{row["remote_id"]}')
            except NewAPIError:
                raise NewAPIError('本站已停用密钥，网关撤销暂未完成，请重试') from None

    def own_key(self, key_id, user_id):
        row = self.store.gateway_key(key_id,user_id)
        if not row:
            raise NewAPIError('未找到 API Key',404)
        if row['revoked']:
            raise NewAPIError('密钥已撤销，无法恢复或复制',409)
        config = self.config() if row['provider']=='newapi' else self.store.api2api_config_public()
        expected = config['base_url'][:-3] if config.get('engine')=='newapi' else ''
        if row['provider'] != config.get('engine','legacy') or (row['provider']=='newapi' and row['engine_origin'] != expected):
            raise NewAPIError('密钥不属于当前网关模式',409)
        return row

    async def reveal_key(self, key_id, user_id):
        async with self.locks.setdefault(('key',key_id),asyncio.Lock()):
            row = self.own_key(key_id,user_id)
            if row['provider'] != 'newapi':
                raise NewAPIError('旧共享模式密钥只保存哈希，无法再次复制，请创建新的网关密钥',409)
            user = await self.identity(user_id)
            data = await self.request(user,'POST',f'/api/token/{row["remote_id"]}/key')
            raw = data.get('key') if isinstance(data,dict) else None
            if not isinstance(raw,str) or not raw or len(raw)>260:
                raise NewAPIError('网关返回了无效密钥')
            raw = raw if raw.startswith('sk-') else 'sk-'+raw
            if hashlib.sha256(raw.encode()).hexdigest() != row['key_hash']:
                raise NewAPIError('网关密钥与本站记录不匹配，请重新创建',409)
            return raw

    async def set_key_enabled(self, key_id, user_id, enabled):
        if type(enabled) is not bool:
            raise NewAPIError('启用状态必须是布尔值',400)
        async with self.locks.setdefault(('key',key_id),asyncio.Lock()):
            row = self.own_key(key_id,user_id)
            self.store.set_api_key_enabled(key_id,user_id,False)
            if row['provider']=='newapi':
                user = await self.identity(user_id)
                try:
                    await self.request(user,'PUT','/api/token/',params={'status_only':'true'},
                                       json={'id':row['remote_id'],'status':1 if enabled else 2})
                except NewAPIError:
                    raise NewAPIError('网关启用失败，密钥保持停用' if enabled else '本站已停用密钥，网关同步失败，请重试') from None
            if enabled and not self.store.set_api_key_enabled(key_id,user_id,True):
                raise NewAPIError('密钥状态已变化，请刷新',409)

    async def update_key_limits(self, key_id, user_id, payload):
        async with self.locks.setdefault(('key',key_id),asyncio.Lock()):
            row = self.own_key(key_id,user_id)
            user = await self.identity(user_id)
            current = await self.request(user,'GET',f'/api/token/{row["remote_id"]}')
            if payload.get('revision')!=self.limits_revision(current,row['caller_ip_allowlist'],row['name']):
                raise NewAPIError('密钥设置已变化，请刷新后重试',409)
            name = self.store._text(payload.get('name',row['name']),'API Key 名称',80,required=True)
            caller_ips = self.store.normalize_api_key_ips(payload.get('allowed_ips',row['caller_ip_allowlist']))
            settings = await self.key_settings(user,payload,current)
            update = {name:current[name] for name in ('id','name','remain_quota','unlimited_quota','allow_ips','group',
                                                      'cross_group_retry','auto_groups','allow_user_quota_query') if name in current}
            update.update(settings)
            await self.request(user,'PUT','/api/token/',json=update)
            if not self.store.update_api_key_settings(key_id,user_id,name,caller_ips,expected=row):
                raise NewAPIError('密钥设置已变化，请刷新后重试',409)
            return {'ok':True}

    async def info(self, user_id):
        config = self.config()
        user = self.store.gateway_user(config['base_url'][:-3],user_id,create=False)
        if not user or not user['initialized']:
            return {'engine':'newapi','linked':False,'models':config['model_allowlist']}
        end = int(time.time())
        account, models, series = await asyncio.gather(self.request(user,'GET','/api/user/self'),
            self.request(user,'GET','/api/user/models'),
            self.request(user,'GET','/api/data/self',params={'start_timestamp':end-29*86400,'end_timestamp':end}))
        return {'engine':'newapi','linked':True,'quota':int(account['quota']),
                'used_quota':int(account['used_quota']),'requests':int(account.get('request_count',0)),
                'series':[{'created_at':row['created_at'],'model':row['model_name'],'requests':row['count'],
                           'tokens':row['token_used'],'quota':row['quota']} for row in (series or [])],
                'models':[name for name in models if not config['model_allowlist'] or name in config['model_allowlist']]}

    async def models(self, user_id):
        from .api_catalog import catalog
        config = self.config()
        existing = self.store.gateway_user(config['base_url'][:-3], user_id, create=False) if read_only() else None
        if read_only() and (not existing or not existing['initialized']):
            # The engine exposes this catalog publicly; viewing a new account must not
            # create an identity, allocate quota or borrow another website user's key.
            try:
                response = await self.client.get(config['base_url'][:-3] + '/api/pricing', headers={'Authorization': '', 'Cookie': ''})
                response.raise_for_status()
                pricing = response.json()
                if not isinstance(pricing, dict) or pricing.get('success') is not True or not isinstance(pricing.get('data'), list):
                    raise ValueError()
            except (httpx.HTTPError, ValueError, TypeError):
                raise NewAPIError('模型目录暂时不可用，请稍后重试') from None
            groups = pricing.get('usable_group') or {}
            names = [row['model_name'] for row in pricing['data'] if isinstance(row, dict)
                     and isinstance(row.get('model_name'), str)
                     and set(row.get('enable_groups') or []).intersection({*groups, 'all'})]
            return catalog(names, groups, pricing, {}, {}, config['model_allowlist'])
        user = await self.identity(user_id)
        names, groups = await asyncio.gather(self.request(user,'GET','/api/user/models'), self.request(user,'GET','/api/user/self/groups'))
        pricing, status, performance = await asyncio.gather(
            self.request(user,'GET','/api/pricing',envelope=True),self.request(user,'GET','/api/status'),
            self.request(user,'GET','/api/perf-metrics/summary',params={'hours':24}),return_exceptions=True)
        return catalog(names,groups,pricing,status,performance,self.config()['model_allowlist'])

    async def model_performance(self, user_id, name):
        from .api_catalog import performance_details
        existing = self.store.gateway_user(self.config()['base_url'][:-3], user_id, create=False) if read_only() else None
        if read_only() and (not existing or not existing['initialized']):
            data = await self.models(user_id)
            model = next((item for item in data['items'] if item['id'] == name), None)
            if model is None:
                raise NewAPIError('未找到可用模型', 404)
            return {'id': name, 'summary': None, 'groups': [], 'series': []}
        user = await self.identity(user_id)
        names, groups = await asyncio.gather(self.request(user,'GET','/api/user/models'),self.request(user,'GET','/api/user/self/groups'))
        allowed = self.config()['model_allowlist']
        if name not in names or (allowed and name not in allowed):
            raise NewAPIError('未找到可用模型',404)
        data = await self.request(user,'GET','/api/perf-metrics',params={'model':name,'hours':24})
        result = performance_details(data,name,list(groups) if isinstance(groups,dict) else [])
        if result is None:
            raise NewAPIError('模型性能响应无效')
        return result

    async def log_page(self, user_id, filters, page, page_size, *, include_summary=True):
        config = self.config()
        user = self.store.gateway_user(config['base_url'][:-3],user_id,create=False)
        empty = {'items':[],'total':0,'page':page,'page_size':page_size,'groups':[],
                 'stats':None,'display':{'unit':'points','divisor':1,'symbol':''}}
        if not user or not user['initialized']:
            return empty
        params = {**filters,'p':page,'page_size':page_size,'username':user['username']}
        keys = self.store.list_api_keys(user_id)
        owned = {row['remote_id']:row for row in keys if row['provider']=='newapi' and row['engine_origin']==user['origin']}
        key_id = params.pop('key_id','')
        if key_id:
            key = next((row for row in owned.values() if row['id']==key_id),None)
            if not key:
                raise NewAPIError('未找到 API Key',404)
            params['token_name'] = 'mw_'+key_id
        manager = self.management(config)
        # Root log queries have no rolling self-service lookback limit. The
        # website fixes the exact linked username, then verifies every owner.
        # No caller-supplied username or user id can reach this query.
        if include_summary:
            data, status, groups = await asyncio.gather(
                self.request(manager,'GET','/api/log/',params=params),
                self.request(manager,'GET','/api/status'),
                self.request(user,'GET','/api/user/self/groups'))
        else:
            data = await self.request(manager,'GET','/api/log/',params=params)
            status, groups = {}, {}
        if not isinstance(data,dict) or not isinstance(data.get('items'),list) or type(data.get('total')) is not int or data['total']<0:
            raise NewAPIError('网关日志响应无效')
        raw = data.get('items',[])
        if len(raw)>page_size or any(not isinstance(row,dict) or row.get('user_id')!=user['remote_id'] or row.get('username')!=user['username'] for row in raw):
            raise NewAPIError('日志归属校验失败，未返回任何记录')
        items = []
        for row in raw:
            try:
                other = json.loads(row.get('other') or '{}')
            except (ValueError,TypeError):
                other = {}
            if not isinstance(other,dict):
                other = {}
            billing = {name:value for name,value in other.items()
                       if name in {'frt','model_ratio','completion_ratio','group_ratio','user_group_ratio','model_price',
                                   'cache_tokens','cache_ratio','cache_creation_tokens','cache_creation_ratio'}
                       and type(value) in {int,float} and math.isfinite(value) and value>=0}
            key = owned.get(row.get('token_id'))
            item = {name:row.get(name) for name in ('id','created_at','type','model_name','quota','prompt_tokens',
                                                   'completion_tokens','use_time','is_stream','group','request_id','upstream_request_id')}
            item.update(token_name=key['name'] if key else '历史密钥',key_id=key['id'] if key else '',billing=billing)
            items.append(item)
        display = empty['display']
        per_unit = status.get('quota_per_unit')
        mode = status.get('quota_display_type')
        if type(per_unit) in {int,float} and math.isfinite(per_unit) and per_unit>0 and mode in {'USD','CNY','CUSTOM'}:
            rate = 1 if mode=='USD' else status.get('usd_exchange_rate') if mode=='CNY' else status.get('custom_currency_exchange_rate')
            if type(rate) in {int,float} and math.isfinite(rate) and rate>0:
                display = {'unit':'currency','divisor':per_unit/rate,
                           'symbol':'$' if mode=='USD' else '¥' if mode=='CNY' else str(status.get('custom_currency_symbol') or '¤')[:8]}
        stats = None
        if include_summary and not filters.get('request_id') and not filters.get('upstream_request_id'):
            result = await self.request(manager,'GET','/api/log/stat',params=params)
            stats = {name:result.get(name) for name in ('quota','rpm','tpm')}
        return {'items':items,'total':data['total'],'page':page,'page_size':page_size,
                'groups':list(groups) if isinstance(groups,dict) else [],'stats':stats,'display':display}

    async def _channel_rows(self):
        config = self.config()
        rows = []
        for page in range(1,101):
            data = await self.request(self.management(config),'GET','/api/channel/',params={'p':page,'page_size':100})
            if not isinstance(data,dict) or not isinstance(data.get('items'),list) or type(data.get('total')) is not int or data['total']<0:
                raise NewAPIError('网关渠道列表格式无效')
            rows.extend(data['items'])
            if len(rows)>=data['total']:
                break
            if not data['items']:
                raise NewAPIError('网关渠道列表不完整，请重试')
        else:
            raise NewAPIError('网关渠道过多，请在网关中管理')
        return rows

    async def channels(self):
        rows=await self._channel_rows()
        safe=[{key:row.get(key) for key in ('id','name','base_url','models','status','response_time','type','group','priority','weight','model_mapping')} for row in rows]
        return [{**row,'revision':self.channel_revision(row)} for row in safe]

    async def station_channels(self):
        rows=await self._channel_rows()
        fields=('id','name','base_url','models','status','type','group','priority','weight','model_mapping')
        return [{**{k:row.get(k) for k in fields},'managed_ref':str(row.get('remark') or '').removeprefix('mailapi-station:') if str(row.get('remark') or '').startswith('mailapi-station:') else None} for row in rows]

    async def station_models(self, *, base_url='', adapter=1, secret='', channel_id=None):
        """Only fetch a directory; legacy keys stay inside the native gateway."""
        credential=self.management(self.config())
        try:
            if channel_id is not None:
                data=await asyncio.wait_for(self.request(credential,'GET',f'/api/channel/fetch_models/{channel_id}'),30)
            else:
                data=await asyncio.wait_for(self.request(credential,'POST','/api/channel/fetch_models',json={
                    'base_url':base_url.rstrip('/').removesuffix('/v1'),'type':adapter,'key':secret}),30)
        except (NewAPIError,TimeoutError):
            raise NewAPIError('模型目录获取失败；请检查地址、协议和 Key，或导入官网配置',502) from None
        if not isinstance(data,list) or len(data)>5000 or any(not isinstance(name,str) for name in data):
            raise NewAPIError('模型目录格式无法识别，请使用配置导入',502)
        return list(dict.fromkeys(data))

    async def station_route(self, marker, payload, secret, channel_id=None):
        """Idempotently configure an upstream; new channels start disabled."""
        credential=self.management(self.config())
        rows=await self._channel_rows()
        previous=next((r for r in rows if r.get('id')==channel_id),None) if channel_id else next((r for r in rows if r.get('remark')=='mailapi-station:'+marker),None)
        if previous:
            fields=('name','base_url','type','models','model_mapping','priority','weight','group')
            unchanged=all((previous.get(k) or (0 if k in {'priority','weight'} else ''))==(payload.get(k) or (0 if k in {'priority','weight'} else '')) for k in fields)
            convert=payload.get('type') in {14,24} or bool(json.loads(payload.get('model_mapping') or '{}'))
            managed=str(previous.get('remark') or '').startswith('mailapi-station:')
            setting_changed=managed and convert and json.loads(previous.get('setting') or '{}').get('pass_through_body_enabled') is True
            if not unchanged or secret or setting_changed:
                # Start from the gateway record so protocol-specific settings survive.
                current=await self.request(credential,'GET',f"/api/channel/{previous['id']}")
                channel={**current,**payload,'key':secret,'id':previous['id']}
                # Status has a separate endpoint; native channel edits reject it.
                channel.pop('status',None)
                if convert:
                    setting=json.loads(current.get('setting') or '{}')
                    # Passthrough skips both protocol conversion and model-name translation.
                    channel['setting']=json.dumps({**setting,'pass_through_body_enabled':False})
                await self.request(credential,'PUT','/api/channel/',json=channel)
                self.channel_cache=None
            return previous['id']
        if not secret:raise NewAPIError('新增连接需要补填上游 Key',409)
        passthrough=payload.get('type')==1 and not bool(json.loads(payload.get('model_mapping') or '{}'))
        await self.request(credential,'POST','/api/channel/',json={'mode':'single','channel':{
            **payload,'key':secret,'status':2,'remark':'mailapi-station:'+marker,
            'setting':json.dumps({'pass_through_body_enabled':passthrough})}})
        self.channel_cache=None
        matches=[r for r in await self._channel_rows() if r.get('remark')=='mailapi-station:'+marker]
        if len(matches)!=1:raise NewAPIError('连接保存结果待确认，请重新应用',502)
        return matches[0]['id']

    async def station_status(self, identifier, enabled):
        credential=self.management(self.config())
        current=await self.request(credential,'GET',f'/api/channel/{identifier}')
        desired=1 if enabled else 2
        if current.get('status')!=desired:
            await self.request(credential,'POST',f'/api/channel/{identifier}/status',json={'status':desired})
            self.channel_cache=None

    async def station_capacity(self, channels, previous):
        document=await self.admission()
        config=document['config']
        if not config['enabled']:return
        assigned={identifier:pool for pool in config['pools'] for identifier in pool['channels']}
        missing=[identifier for identifier in channels if identifier not in assigned]
        if not missing:return
        pools={assigned[identifier]['id']:assigned[identifier] for identifier in previous if identifier in assigned}
        if len(pools)!=1:raise NewAPIError('请先确认此中转站的共享并发上限',409)
        pool=next(iter(pools.values()));pool['channels']=list(dict.fromkeys(pool['channels']+missing))
        await self.admission({'expected_revision':document['revision'],'config':config})

    @staticmethod
    def channel_revision(row):
        fields={key:row.get(key) for key in ('id','name','base_url','models','status','type','group','priority','weight','model_mapping')}
        return hashlib.sha256(json.dumps(fields,sort_keys=True,separators=(',',':')).encode()).hexdigest()

    async def edit_channel(self, identifier, payload):
        allowed={'revision','name','base_url','type','models','model_mapping','priority','weight','api_key'}
        if set(payload)-allowed:raise NewAPIError('渠道字段无效',400)
        origin=self.config()['base_url'][:-3]
        async with self.locks.setdefault(('channel_edit',origin,identifier),asyncio.Lock()):
            credential=self.management(self.config())
            previous=await self.request(credential,'GET',f'/api/channel/{identifier}')
            if not isinstance(previous,dict) or previous.get('id')!=identifier:raise NewAPIError('渠道不存在',404)
            if payload.get('revision')!=self.channel_revision(previous):raise NewAPIError('渠道配置已变化，请刷新后重试',409)
            channel=self.channel_fields(payload,require_key=False)
            channel.update(id=identifier,group=previous.get('group') or 'default')
            await self.request(credential,'PUT','/api/channel/',json=channel)
            self.channel_cache=None
        return {'ok':True}

    async def toggle_channel(self, identifier, payload):
        if set(payload)!={'enabled','revision'} or type(payload['enabled']) is not bool:raise NewAPIError('渠道状态字段无效',400)
        origin=self.config()['base_url'][:-3]
        async with self.locks.setdefault(('channel_edit',origin,identifier),asyncio.Lock()):
            credential=self.management(self.config())
            previous=await self.request(credential,'GET',f'/api/channel/{identifier}')
            if not isinstance(previous,dict) or previous.get('id')!=identifier:raise NewAPIError('渠道不存在',404)
            if payload['revision']!=self.channel_revision(previous):raise NewAPIError('渠道配置已变化，请刷新重试',409)
            await self.request(credential,'POST',f'/api/channel/{identifier}/status',json={'status':1 if payload['enabled'] else 2})
            self.channel_cache=None
        return {'ok':True}

    async def cost_channels(self, *, refresh=False):
        origin=self.config()['base_url'][:-3]
        cached=self.channel_cache
        if not refresh and cached and cached[0]==origin and time.monotonic()-cached[1]<30:
            return cached[2]
        lock=self.locks.setdefault(('cost_channels',origin),asyncio.Lock())
        async with lock:
            cached=self.channel_cache
            if not refresh and cached and cached[0]==origin and time.monotonic()-cached[1]<30:return cached[2]
            channels=await self.channels()
            self.channel_cache=(origin,time.monotonic(),channels)
            return channels

    async def cost_bridge(self, payload=None):
        return await self.request(self.management(self.config()),'GET' if payload is None else 'PUT','/api/option/milvlg_cost_bridge',json=payload)

    async def cost_logs(self, *, request_id=None):
        params={'p':1,'page_size':100}
        if request_id:params['request_id']=request_id
        data=await self.request(self.management(self.config()),'GET','/api/log/',params=params)
        if not isinstance(data,dict) or not isinstance(data.get('items'),list) or len(data['items'])>100:
            raise NewAPIError('计量日志响应无效')
        rows=[]
        for item in data['items']:
            if not isinstance(item,dict):raise NewAPIError('计量日志格式无效')
            try:other=json.loads(item.get('other') or '{}')
            except (ValueError,TypeError):other={}
            if not isinstance(other,dict):other={}
            allowed={'usage_semantic','input_tokens_total','cache_tokens','cache_write_tokens','cache_creation_tokens',
                     'cache_creation_tokens_5m','cache_creation_tokens_1h','cache_creation_tokens_12h','image','audio_input_seperate_price','upstream_model_name'}
            safe={key:value for key,value in other.items() if key in allowed and (type(value) in {int,bool} or isinstance(value,str))}
            if other.get('tool_surcharges'):safe['tool_surcharges']=True
            rows.append({**{key:item.get(key) for key in ('id','user_id','token_id','channel','type','created_at','request_id','upstream_request_id','prompt_tokens','completion_tokens')},
                         'other':json.dumps(safe,separators=(',',':'))})
        return rows

    async def admission(self, payload=None):
        manager = self.management(self.config())
        for attempt in range(2):
            session = await self.session(manager, renew=attempt>0)
            try:
                response = await self.client.request('GET' if payload is None else 'PUT',
                    manager['origin']+'/api/option/milvlg_admission',
                    headers={'Authorization':'Bearer '+session['token'], 'Cookie':''}, json=payload)
                if response.status_code == 401 and attempt == 0:
                    continue
                if response.status_code == 404:
                    raise NewAPIError('当前网关尚未安装并发管理扩展',503)
                if response.status_code != 200:
                    messages = {400:'并发设置无效，请检查数值及渠道归属',
                                409:'配置已变化，或待移动渠道仍有请求，请刷新后重试'}
                    raise NewAPIError(messages.get(response.status_code,'无法读取或保存网关并发设置'),
                                      response.status_code if response.status_code in messages else 503)
                document = response.json()
                data = document.get('data')
                if document.get('success') is not True or not isinstance(data,dict) or type(data.get('revision')) is not int or not isinstance(data.get('config'),dict):
                    raise NewAPIError('网关并发设置格式无效')
                return data
            except (httpx.HTTPError, ValueError, TypeError) as error:
                if isinstance(error,NewAPIError):
                    raise
                raise NewAPIError('并发管理暂不可用，请稍后重试') from None

    async def flow(self, period, user_for_id):
        from .api_flow import build_flow, PERIOD_HOURS
        config = self.config()
        manager = self.management(config)
        source = (manager['origin'], manager['username'], hashlib.sha256(manager['password'].encode()).digest())
        async with self.locks.setdefault(('flow', period), asyncio.Lock()):
            cached = self.flow_cache.get(period)
            if cached and cached['source'] == source and cached['expires'] > time.monotonic():
                return cached['data']
            end = int(time.time())
            start = (end // 3600 - PERIOD_HOURS[period] + 1) * 3600
            account, rows = await asyncio.gather(self.request(manager, 'GET', '/api/user/self'),
                self.request(manager, 'GET', '/api/data/flow', params={'start_timestamp':start, 'end_timestamp':end}))
            if not isinstance(account, dict) or type(account.get('role')) is not int or account['role'] < 100:
                raise NewAPIError('网关管理账户缺少完整流向统计权限', 503)
            channels = []
            for page in range(1, 101):
                data = await self.request(manager, 'GET', '/api/channel/', params={'p':page, 'page_size':100})
                if not isinstance(data, dict) or not isinstance(data.get('items'), list) or type(data.get('total')) is not int:
                    raise NewAPIError('网关渠道统计格式无效')
                channels.extend(data['items'])
                if len(channels) >= data['total']:
                    break
                if not data['items']:
                    raise NewAPIError('网关渠道列表不完整，请重试')
            else:
                raise NewAPIError('网关渠道过多，暂时无法构建流向')
            identities = self.store.gateway_identities(manager['origin'])
            result = build_flow(rows, channels, self.store.list_api_keys(), identities, user_for_id, manager['origin'])
            result.update(period=period, start_timestamp=start, end_timestamp=end,
                          generated_at=end, granularity='hour')
            self.flow_cache[period] = {'source':source, 'expires':time.monotonic()+45, 'data':result}
            return result

    def channel_fields(self, payload, *, require_key=True):
        config = self.config()
        base = self.store._base_url(payload.get('base_url'))
        if base.endswith('/v1'):
            base = base[:-3]
        parsed = urlsplit(base)
        if parsed.scheme != 'https' and parsed.hostname not in {'localhost','127.0.0.1','::1'}:
            raise NewAPIError('上游地址须使用 HTTPS，本机回环测试除外',400)
        if base == config['base_url'][:-3]:
            raise NewAPIError('上游不能指向网关自身',400)
        name = self.store._text(payload.get('name'),'渠道名称',80,required=True)
        key = payload.get('api_key')
        if not isinstance(key,str) or not (1 if require_key else 0) <= len(key) <= 4096 or '\n' in key or '\r' in key:
            raise NewAPIError('请填写上游 API Key',400)
        models = payload.get('models')
        if not isinstance(models,list) or not 1 <= len(models) <= 100:
            raise NewAPIError('请填写 1–100 个模型名称',400)
        models = [self.store._text(value,'模型名',120,required=True) for value in models]
        if any(',' in model or '\n' in model or '\r' in model for model in models):raise NewAPIError('每个模型名称须单独填写，不能包含逗号或换行',400)
        models=list(dict.fromkeys(models))
        adapter=payload.get('type',1)
        if type(adapter) is not int or adapter not in {1,14,24}:raise NewAPIError('请选择 OpenAI、Anthropic 或 Gemini 适配类型',400)
        mapping=payload.get('model_mapping',{})
        if not isinstance(mapping,dict) or len(mapping)>100 or any(not isinstance(k,str) or not isinstance(v,str) or not k or not v or len(k)>120 or len(v)>120 for k,v in mapping.items()):
            raise NewAPIError('模型映射须为模型名到上游模型名的 JSON 对象',400)
        priority,weight=payload.get('priority',0),payload.get('weight',1)
        if any(type(value) is not int or not 0<=value<=10000 for value in (priority,weight)):raise NewAPIError('优先级与权重须为 0–10000 的整数',400)
        return {'type':adapter,'name':name,'key':key,'base_url':base,'models':','.join(models),
                'priority':priority,'weight':weight,'model_mapping':json.dumps(mapping,separators=(',',':'))}

    async def add_channel(self, payload):
        channel=self.channel_fields(payload)
        await self.request(self.management(self.config()),'POST','/api/channel/',json={
            'mode':'single','channel':{**channel,'group':'default','setting':'{"pass_through_body_enabled":true}'}})
        self.channel_cache=None
        return {'ok':True}

    async def set_quota(self, user_id, value):
        if type(value) is not int or not 0 <= value <= 1_000_000_000:
            raise NewAPIError('额度须为 0–1000000000 的整数',400)
        user = await self.identity(user_id)
        session = await self.session(user)
        await self.request(self.management(self.config()),'POST','/api/user/manage',json={
            'id':session['user_id'],'action':'add_quota','mode':'override','value':value})
        return {'ok':True}
