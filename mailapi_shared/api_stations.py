"""Station-centred administration over the existing price ledger and gateway."""
import asyncio
from contextlib import closing
import hashlib
import json
import secrets
from urllib.parse import urlsplit

from fastapi import Request

from .api_operations import ApiOperationsError, normalize_rule, text
from .newapi_gateway import NewAPIError


SCHEMA = '''
CREATE TABLE IF NOT EXISTS api_station_settings (
 supplier_id TEXT NOT NULL, origin TEXT NOT NULL, base_url TEXT NOT NULL DEFAULT '',
 revision INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(supplier_id,origin)
);
CREATE TABLE IF NOT EXISTS api_station_keys (
 id TEXT PRIMARY KEY, supplier_id TEXT NOT NULL, origin TEXT NOT NULL, name TEXT NOT NULL,
 credential TEXT, enabled INTEGER NOT NULL DEFAULT 1, legacy_channel INTEGER,
 priority INTEGER NOT NULL DEFAULT 0, weight INTEGER NOT NULL DEFAULT 1, gateway_group TEXT NOT NULL DEFAULT 'default'
);
CREATE TABLE IF NOT EXISTS api_station_models (
 id TEXT PRIMARY KEY, supplier_id TEXT NOT NULL, origin TEXT NOT NULL, account_id TEXT NOT NULL,
 name TEXT NOT NULL, upstream_model TEXT NOT NULL, base_url TEXT NOT NULL, type INTEGER NOT NULL,
 key_ids TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS api_station_groups (
 id TEXT PRIMARY KEY, supplier_id TEXT NOT NULL, origin TEXT NOT NULL, key_id TEXT NOT NULL,
 account_id TEXT NOT NULL, channel_id INTEGER, base_url TEXT NOT NULL, type INTEGER NOT NULL,
 error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS api_station_writes (
 id TEXT PRIMARY KEY, supplier_id TEXT NOT NULL, origin TEXT NOT NULL, digest TEXT NOT NULL,
 target_id TEXT NOT NULL
);
'''


def identity(*values):
    return hashlib.sha256(json.dumps(values,ensure_ascii=False).encode()).hexdigest()[:32]


class ApiStations:
    def __init__(self, operations, gateway):
        self.ops=operations;self.store=operations.store;self.gateway=gateway;self.locks={}
        with self.store._lock,closing(self.store._connect()) as db,db:db.executescript(SCHEMA)

    @staticmethod
    def kind(url):
        host=urlsplit(url).hostname or ''
        domains={'qiqi':'key77qiqi.xyz','autodl':'autodl.art','qianwen':'qianwenai.com'}
        return next((kind for kind,domain in domains.items() if host==domain or host.endswith('.'+domain)),'manual')

    def default_account(self, db, supplier):
        row=db.execute('SELECT id FROM api_supplier_accounts WHERE supplier_id=? ORDER BY rowid LIMIT 1',(supplier,)).fetchone()
        if row:return row['id']
        identifier=secrets.token_hex(16)
        db.execute('INSERT INTO api_supplier_accounts(id,supplier_id,name) VALUES (?,?,?)',(identifier,supplier,'默认'))
        return identifier

    def station(self, db, supplier, origin):
        row=db.execute('''SELECT s.*,c.base_url,c.revision AS station_revision FROM api_suppliers s
            JOIN api_station_settings c ON c.supplier_id=s.id WHERE s.id=? AND c.origin=?''',(supplier,origin)).fetchone()
        if not row:raise ApiOperationsError('中转站不存在',404)
        return row

    def adopt(self, origin, channels):
        """Add local references only; never edit existing gateway channels or prices."""
        with self.store._lock,closing(self.store._connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            for supplier in db.execute('SELECT id FROM api_suppliers').fetchall():
                db.execute('INSERT OR IGNORE INTO api_station_settings(supplier_id,origin) VALUES (?,?)',(supplier['id'],origin))
            known={r[0] for r in db.execute('SELECT channel_id FROM api_station_groups WHERE origin=?',(origin,))}
            for channel in channels:
                if channel['id'] in known or channel.get('managed_ref'):continue
                binding=db.execute('''SELECT a.id,a.supplier_id FROM api_supplier_channels c
                    JOIN api_supplier_accounts a ON a.id=c.account_id WHERE c.origin=? AND c.channel_id=?''',(origin,channel['id'])).fetchone()
                base=channel.get('base_url') or ''
                if binding:supplier,account=binding['supplier_id'],binding['id']
                else:
                    supplier=next((r['id'] for r in db.execute('SELECT id,website FROM api_suppliers')
                                   if r['website'] and base and urlsplit(r['website']).netloc and urlsplit(r['website']).netloc==urlsplit(base).netloc),None)
                    if not supplier:
                        same=db.execute('SELECT supplier_id FROM api_station_settings WHERE origin=? AND base_url=?',(origin,base)).fetchone()
                        supplier=same['supplier_id'] if same else None
                    if not supplier:
                        supplier=secrets.token_hex(16)
                        label=(channel.get('name') or urlsplit(base).hostname or '已有接入').replace('Coding Plan · ','').removesuffix('-2')
                        website=base if base.startswith('https://') else ''
                        db.execute('INSERT INTO api_suppliers(id,name,kind,website) VALUES (?,?,?,?)',(supplier,label,self.kind(website),website))
                    account=self.default_account(db,supplier)
                    db.execute('INSERT INTO api_supplier_channels VALUES (?,?,?,1)',(origin,channel['id'],account))
                db.execute('INSERT OR IGNORE INTO api_station_settings(supplier_id,origin,base_url) VALUES (?,?,?)',(supplier,origin,base))
                key=identity(origin,'legacy-key',channel['id']);group=identity(origin,'legacy-group',channel['id'])
                db.execute('INSERT OR IGNORE INTO api_station_keys(id,supplier_id,origin,name,enabled,legacy_channel,priority,weight,gateway_group) VALUES (?,?,?,?,?,?,?,?,?)',
                           (key,supplier,origin,channel.get('name') or 'API Key',int(channel.get('status')==1),channel['id'],channel.get('priority') or 0,channel.get('weight') or 0,channel.get('group') or 'default'))
                db.execute('INSERT OR IGNORE INTO api_station_groups(id,supplier_id,origin,key_id,account_id,channel_id,base_url,type) VALUES (?,?,?,?,?,?,?,?)',
                           (group,supplier,origin,key,account,channel['id'],base,channel.get('type') or 1))
                try:mapping=json.loads(channel.get('model_mapping') or '{}')
                except (ValueError,TypeError):mapping={}
                for model in (channel.get('models') or '').split(','):
                    if not model:continue
                    duplicate=db.execute('''SELECT * FROM api_station_models WHERE supplier_id=? AND origin=? AND account_id=?
                        AND name=? AND upstream_model=? AND base_url=? AND type=?''',(supplier,origin,account,model,mapping.get(model,model),base,channel.get('type') or 1)).fetchone()
                    if duplicate:
                        keys=json.loads(duplicate['key_ids'])
                        if key not in keys:db.execute('UPDATE api_station_models SET key_ids=? WHERE id=?',(json.dumps(keys+[key]),duplicate['id']))
                    else:
                        db.execute('INSERT INTO api_station_models VALUES (?,?,?,?,?,?,?,?,?,?)',
                                   (identity(origin,'legacy-model',channel['id'],model),supplier,origin,account,model,mapping.get(model,model),base,channel.get('type') or 1,json.dumps([key]),int(channel.get('status')==1)))

    def overview(self, origin):
        with self.store._lock,closing(self.store._connect()) as db:
            rows=[]
            for row in db.execute('''SELECT s.id,s.name,s.kind,s.website,c.base_url,c.revision FROM api_suppliers s
                JOIN api_station_settings c ON c.supplier_id=s.id WHERE c.origin=? ORDER BY s.rowid''',(origin,)):
                keys=[dict(r) for r in db.execute('SELECT id,name,enabled,credential IS NOT NULL AS has_saved_key FROM api_station_keys WHERE supplier_id=? AND origin=?',(row['id'],origin))]
                models=[dict(r) for r in db.execute('SELECT * FROM api_station_models WHERE supplier_id=? AND origin=?',(row['id'],origin))]
                for model in models:
                    model['key_ids']=json.loads(model['key_ids'])
                    price=self.ops.price_for_account(model['account_id'],model['upstream_model'])
                    model['price']=price
                errors=[dict(r) for r in db.execute("SELECT id,error FROM api_station_groups WHERE supplier_id=? AND origin=? AND error<>''",(row['id'],origin))]
                account=db.execute('SELECT id,billing_group,sync_enabled,last_sync,sync_error FROM api_supplier_accounts WHERE supplier_id=? ORDER BY rowid LIMIT 1',(row['id'],)).fetchone()
                rows.append({**dict(row),'keys':keys,'models':models,'errors':errors,'quote_account':dict(account) if account else None})
            return {'items':rows}

    def save_station(self, actor, origin, payload, identifier=None):
        if set(payload)-{'name','base_url','revision','request_id'}:raise ApiOperationsError('中转站字段无效')
        name=text(payload.get('name'),'中转站名称',80)
        base=text(payload.get('base_url',''),'默认 Base URL',500,empty=True)
        if base and not identifier:self.validate_url(base)
        with self.store._lock,closing(self.store._connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            if identifier:
                row=self.station(db,identifier,origin)
                if base and base!=row['base_url']:self.validate_url(base)
                if payload.get('revision')!=row['station_revision']:raise ApiOperationsError('中转站已更新，请刷新后重试',409)
                db.execute('UPDATE api_suppliers SET name=?,revision=revision+1 WHERE id=?',(name,identifier))
                db.execute('UPDATE api_station_settings SET base_url=?,revision=revision+1 WHERE supplier_id=? AND origin=?',(base,identifier,origin))
            else:
                identifier=self.request_id(payload)
                previous=db.execute('SELECT name FROM api_suppliers WHERE id=?',(identifier,)).fetchone()
                if previous:
                    row=self.station(db,identifier,origin)
                    if row['name']!=name or row['base_url']!=base:raise ApiOperationsError('中转站已保存，请刷新后编辑',409)
                    return identifier
                db.execute('INSERT INTO api_suppliers(id,name,kind,website) VALUES (?,?,?,?)',(identifier,name,self.kind(base),base if base.startswith('https://') else ''))
                db.execute('INSERT INTO api_station_settings(supplier_id,origin,base_url) VALUES (?,?,?)',(identifier,origin,base))
            self.default_account(db,identifier);self.ops.audit(db,actor,'station.saved',identifier)
        return identifier

    @staticmethod
    def request_id(payload):
        value=payload.get('request_id','')
        if not isinstance(value,str) or len(value)!=32 or any(c not in '0123456789abcdef' for c in value):raise ApiOperationsError('保存标识无效，请重新打开表单')
        return value

    @staticmethod
    def validate_url(base):
        try:parsed=urlsplit(base)
        except ValueError:raise ApiOperationsError('Base URL 格式无效') from None
        if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or (parsed.scheme!='https' and not (parsed.scheme=='http' and parsed.hostname in {'127.0.0.1','localhost','::1'})):
            raise ApiOperationsError('Base URL 须为不含密钥的 HTTPS 地址，本机测试除外')

    def save(self, actor, origin, supplier, kind, payload, identifier=None):
        common={'request_id','revision','enabled'}
        fields={'name','api_key','model_ids'} if kind=='key' else {'name','upstream_model','base_url','type','key_ids','rule','source'}
        if set(payload)-common-fields:raise ApiOperationsError('保存字段无效')
        token=self.request_id(payload);digest=identity(kind,identifier,payload)
        enabled=payload.get('enabled',True)
        if type(enabled) is not bool:raise ApiOperationsError('启用状态无效')
        table='api_station_keys' if kind=='key' else 'api_station_models'
        with self.store._lock,closing(self.store._connect()) as db,db:
            db.execute('BEGIN IMMEDIATE');station=self.station(db,supplier,origin)
            previous=db.execute('SELECT * FROM api_station_writes WHERE id=?',(token,)).fetchone()
            if previous:
                if (previous['supplier_id'],previous['origin'],previous['digest'])!=(supplier,origin,digest):raise ApiOperationsError('保存请求已变化，请重新打开表单',409)
                return previous['target_id']
            if payload.get('revision')!=station['station_revision']:raise ApiOperationsError('中转站已更新，请刷新后重试',409)
            old=db.execute('SELECT * FROM '+table+' WHERE id=? AND supplier_id=? AND origin=?',(identifier,supplier,origin)).fetchone() if identifier else None
            if identifier and not old:raise ApiOperationsError('记录不存在',404)
            identifier=identifier or token
            name=text(payload.get('name'),'名称',120)
            if kind=='key':
                secret=payload.get('api_key','')
                if not isinstance(secret,str) or len(secret)>4096 or any(c in secret for c in '\r\n'):raise ApiOperationsError('API Key 格式无效')
                if not old and not secret:raise ApiOperationsError('请填写上游 API Key')
                credential=self.store.seal_gateway_secret(secret,'station-key:'+origin+':'+identifier) if secret else old['credential']
                selected=payload.get('model_ids',[])
                models=db.execute('SELECT id,key_ids FROM api_station_models WHERE supplier_id=? AND origin=?',(supplier,origin)).fetchall()
                if not isinstance(selected,list) or any(mid not in {m['id'] for m in models} for mid in selected):raise ApiOperationsError('请选择此中转站的模型')
                if old:db.execute('UPDATE api_station_keys SET name=?,credential=?,enabled=? WHERE id=?',(name,credential,int(enabled),identifier))
                else:db.execute('INSERT INTO api_station_keys(id,supplier_id,origin,name,credential,enabled) VALUES (?,?,?,?,?,?)',(identifier,supplier,origin,name,credential,int(enabled)))
                for model in models:
                    keys=json.loads(model['key_ids']);keys=[k for k in keys if k!=identifier]
                    if model['id'] in selected:keys.append(identifier)
                    db.execute('UPDATE api_station_models SET key_ids=? WHERE id=?',(json.dumps(keys),model['id']))
            else:
                upstream=text(payload.get('upstream_model') or name,'上游 model name',120)
                if ',' in name or ',' in upstream:raise ApiOperationsError('一个模型卡片只填写一个 model name')
                base=text(payload.get('base_url'),'Base URL',500)
                adapter=payload.get('type',1)
                legacy=old and old['type']==adapter and old['base_url']==base
                if not legacy:self.validate_url(base)
                if base.rstrip('/').removesuffix('/v1')==self.gateway.config()['base_url'].removesuffix('/v1'):
                    raise ApiOperationsError('上游地址不能指向本站网关')
                if type(adapter) is not int or (adapter not in {1,14,24} and not legacy):raise ApiOperationsError('请选择有效的接口协议')
                selected=payload.get('key_ids',[])
                keys={k['id'] for k in db.execute('SELECT id FROM api_station_keys WHERE supplier_id=? AND origin=?',(supplier,origin))}
                if not isinstance(selected,list) or not selected or any(k not in keys for k in selected):raise ApiOperationsError('请至少选择一把此中转站的 API Key')
                account=old['account_id'] if old else self.default_account(db,supplier)
                if station['kind']=='manual' and not station['website'] and self.kind(base)!='manual':
                    db.execute('UPDATE api_suppliers SET kind=?,website=?,revision=revision+1 WHERE id=?',(self.kind(base),base,supplier))
                if old:db.execute('UPDATE api_station_models SET name=?,upstream_model=?,base_url=?,type=?,key_ids=?,enabled=? WHERE id=?',(name,upstream,base,adapter,json.dumps(list(dict.fromkeys(selected))),int(enabled),identifier))
                else:db.execute('INSERT INTO api_station_models VALUES (?,?,?,?,?,?,?,?,?,?)',(identifier,supplier,origin,account,name,upstream,base,adapter,json.dumps(list(dict.fromkeys(selected))),int(enabled)))
            db.execute('UPDATE api_station_settings SET revision=revision+1 WHERE supplier_id=? AND origin=?',(supplier,origin))
            db.execute('INSERT INTO api_station_writes VALUES (?,?,?,?,?)',(token,supplier,origin,digest,identifier))
            self.ops.audit(db,actor,'station.'+kind+'.saved',identifier)
        return identifier

    async def apply(self, actor, origin, supplier):
        with self.store._lock,closing(self.store._connect()) as db:
            self.station(db,supplier,origin)
            keys=[dict(r) for r in db.execute('SELECT * FROM api_station_keys WHERE supplier_id=? AND origin=?',(supplier,origin))]
            models=[dict(r) for r in db.execute('SELECT * FROM api_station_models WHERE supplier_id=? AND origin=?',(supplier,origin))]
            previous=[dict(r) for r in db.execute('SELECT * FROM api_station_groups WHERE supplier_id=? AND origin=?',(supplier,origin))]
        plans=[];used=set();errors=[]
        for key in keys:
            if not key['enabled']:
                for group in previous:
                    if group['key_id']!=key['id'] or not group['channel_id']:continue
                    used.add(group['id'])
                    try:
                        await self.gateway.station_status(group['channel_id'],False)
                        with self.store._lock,closing(self.store._connect()) as db,db:db.execute("UPDATE api_station_groups SET error='' WHERE id=?",(group['id'],))
                    except NewAPIError:
                        message='API Key 停用未完成，请重新应用连接。';errors.append(message)
                        with self.store._lock,closing(self.store._connect()) as db,db:db.execute('UPDATE api_station_groups SET error=? WHERE id=?',(message,group['id']))
                continue
            grouped={}
            for model in models:
                if model['enabled'] and key['id'] in json.loads(model['key_ids']):grouped.setdefault((model['base_url'],model['type'],model['account_id']),[]).append(model)
            existing=[p for p in previous if p['key_id']==key['id'] and p['channel_id']]
            if not key['credential'] and len(grouped)>len(existing):
                message='此历史 Key 添加新地址前，请在编辑中补填一次密钥。';errors.append(message)
                with self.store._lock,closing(self.store._connect()) as db,db:
                    for group in existing:
                        used.add(group['id']);db.execute('UPDATE api_station_groups SET error=? WHERE id=?',(message,group['id']))
                continue
            for (base,adapter,account),items in grouped.items():
                exact=next((p for p in previous if p['key_id']==key['id'] and (p['base_url'],p['type'],p['account_id'])==(base,adapter,account) and p['id'] not in used),None)
                if not exact:exact=next((p for p in previous if p['key_id']==key['id'] and p['id'] not in used),None)
                gid=exact['id'] if exact else identity(origin,key['id'],base,adapter,account)
                used.add(gid)
                with self.store._lock,closing(self.store._connect()) as db,db:
                    db.execute('INSERT INTO api_station_groups(id,supplier_id,origin,key_id,account_id,base_url,type) VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET account_id=excluded.account_id,base_url=excluded.base_url,type=excluded.type',
                               (gid,supplier,origin,key['id'],account,base,adapter))
                plans.append({'id':gid,'key':key,'base':base,'type':adapter,'account':account,'models':items,'channel_id':exact['channel_id'] if exact else None})
        ready=[]
        for plan in plans:
            try:
                key=plan['key'];secret=self.store.open_gateway_secret(key['credential'],'station-key:'+origin+':'+key['id']) if key['credential'] else ''
                if not secret and not plan['channel_id']:raise ApiOperationsError('请编辑此历史 API Key 并补填密钥，之后可用于新的 Base URL。')
                mapping={m['name']:m['upstream_model'] for m in plan['models'] if m['name']!=m['upstream_model']}
                payload={'name':key['name'],'base_url':plan['base'].rstrip('/').removesuffix('/v1'),'type':plan['type'],'models':','.join(m['name'] for m in plan['models']),
                         'model_mapping':json.dumps(mapping,separators=(',',':')),'priority':key['priority'],'weight':key['weight'],'group':key['gateway_group']}
                channel=await self.gateway.station_route(plan['id'],payload,secret,plan['channel_id'])
                with self.store._lock,closing(self.store._connect()) as db,db:
                    db.execute("UPDATE api_station_groups SET channel_id=?,error='' WHERE id=?",(channel,plan['id']))
                    binding=db.execute('SELECT account_id,revision FROM api_supplier_channels WHERE origin=? AND channel_id=?',(origin,channel)).fetchone()
                if not binding or binding['account_id']!=plan['account']:self.ops.bind(actor,origin,channel,plan['account'],binding['revision'] if binding else 0)
                ready.append((plan,channel))
            except (NewAPIError,ApiOperationsError):
                message='连接尚未就绪，请检查模型地址、协议和 Key 后重试。'
                if not plan['key']['credential'] and not plan['channel_id']:message='此历史 Key 添加新地址前，请在编辑中补填一次密钥。'
                errors.append(message)
                with self.store._lock,closing(self.store._connect()) as db,db:db.execute('UPDATE api_station_groups SET error=? WHERE id=?',(message,plan['id']))
        # Newly created channels remain disabled until their ledger source and pool are ready.
        if ready:
            try:
                await self.gateway.station_capacity([channel for _,channel in ready],[p['channel_id'] for p in previous if p['channel_id']])
                for plan,channel in ready:await self.gateway.station_status(channel,bool(plan['key']['enabled']))
            except NewAPIError:
                message='配置已保存；共享并发规则尚未就绪，请检查高级设置后重新应用。';errors.append(message)
                with self.store._lock,closing(self.store._connect()) as db,db:
                    for plan,_ in ready:db.execute('UPDATE api_station_groups SET error=? WHERE id=?',(message,plan['id']))
        for group in previous:
            if group['id'] not in used and group['channel_id']:
                try:
                    await self.gateway.station_status(group['channel_id'],False)
                    with self.store._lock,closing(self.store._connect()) as db,db:db.execute("UPDATE api_station_groups SET error='' WHERE id=?",(group['id'],))
                except NewAPIError:errors.append('部分旧连接停用未完成，请重新应用。')
        return list(dict.fromkeys(errors))


def install_api_stations(router, operations, gateway, require_admin, read_payload, origin, run, result):
    service=ApiStations(operations,gateway)

    async def prepare():
        config=service.store.api2api_config_public()
        if config.get('configured') and config.get('engine')=='newapi':
            channels=await gateway.station_channels()
            await run(service.adopt,origin(),channels)
        else:await run(service.adopt,origin(),[])

    def targets_site(value,request):
        try:return isinstance(value,str) and urlsplit(value).netloc==request.url.netloc
        except ValueError:raise ApiOperationsError('Base URL 格式无效') from None

    @router.get('/stations')
    async def stations(request: Request):
        require_admin(request);await prepare()
        return result(await run(service.overview,origin()))

    @router.post('/stations')
    @router.put('/stations/{identifier}')
    async def station(request: Request,identifier: str=None):
        actor=require_admin(request);payload=await read_payload(request)
        if targets_site(payload.get('base_url'),request):raise ApiOperationsError('中转站地址不能指向本站')
        async with service.locks.setdefault((origin(),identifier or payload.get('request_id')),asyncio.Lock()):
            identifier=await run(service.save_station,actor['id'],origin(),payload,identifier)
        return result({'id':identifier},201 if request.method=='POST' else 200)

    @router.post('/stations/{supplier}/keys')
    @router.put('/stations/{supplier}/keys/{identifier}')
    @router.post('/stations/{supplier}/models')
    @router.put('/stations/{supplier}/models/{identifier}')
    async def save(request: Request,supplier: str,identifier: str=None):
        actor=require_admin(request);payload=await read_payload(request)
        kind='key' if '/keys' in request.url.path else 'model'
        if kind=='model' and targets_site(payload.get('base_url'),request):raise ApiOperationsError('上游地址不能指向本站')
        if kind=='model':
            rule=normalize_rule(payload['rule']) if payload.get('rule') is not None else None
            source=text(payload.get('source') or '管理员确认','计价依据',1800)
        async with service.locks.setdefault((origin(),supplier),asyncio.Lock()):
            identifier=await run(service.save,actor['id'],origin(),supplier,kind,payload,identifier)
            if kind=='model' and rule and rule['mode']!='unpriced':
                with service.store._lock,closing(service.store._connect()) as db:row=db.execute('SELECT account_id,upstream_model FROM api_station_models WHERE id=?',(identifier,)).fetchone()
                current=await run(operations.price_for_account,row['account_id'],row['upstream_model'])
                if not current or current['rule']!=rule or current['source']!='手动确认 · '+source:
                    await run(operations.add_price,actor['id'],row['account_id'],row['upstream_model'],rule,'手动确认 · '+source,approve=True)
            errors=await service.apply(actor['id'],origin(),supplier)
        return result({'id':identifier,'errors':errors},201 if request.method=='POST' else 200)

    @router.post('/stations/{supplier}/apply')
    async def apply(supplier: str,request: Request):
        actor=require_admin(request)
        async with service.locks.setdefault((origin(),supplier),asyncio.Lock()):errors=await service.apply(actor['id'],origin(),supplier)
        return result({'errors':errors})

    return service
