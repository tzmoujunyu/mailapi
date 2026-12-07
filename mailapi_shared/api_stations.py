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
from .api_model_discovery import connection, kind_for_url, model_entry, autodl_entry, parse_import, normalise_endpoint
from .api_price_sources import PriceSources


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
        return kind_for_url(url)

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
        with self.store._lock,closing(self.store._connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            return self._save(db,actor,origin,supplier,kind,payload,identifier)

    def _save(self, db, actor, origin, supplier, kind, payload, identifier=None):
        common={'request_id','revision','enabled'}
        fields={'name','api_key','model_ids'} if kind=='key' else {'name','upstream_model','base_url','type','key_ids','rule','source'}
        if set(payload)-common-fields:raise ApiOperationsError('保存字段无效')
        token=self.request_id(payload);digest=identity(kind,identifier,payload)
        enabled=payload.get('enabled',True)
        if type(enabled) is not bool:raise ApiOperationsError('启用状态无效')
        table='api_station_keys' if kind=='key' else 'api_station_models'
        station=self.station(db,supplier,origin)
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

    def batch(self, actor, origin, supplier, kind, payload):
        allowed={'request_id','revision','keys','model_ids'} if kind=='keys' else {'request_id','revision','models','key_ids','accept_prices'}
        if set(payload)-allowed:raise ApiOperationsError('批量接入字段无效')
        token=self.request_id(payload);digest=identity('batch-'+kind,payload)
        rows=payload.get(kind)
        if not isinstance(rows,list) or not 1<=len(rows)<=(50 if kind=='keys' else 200):
            raise ApiOperationsError('每次最多添加 50 把 Key 或接入 200 个模型')
        with self.store._lock,closing(self.store._connect()) as db,db:
            db.execute('BEGIN IMMEDIATE');station=self.station(db,supplier,origin)
            previous=db.execute('SELECT * FROM api_station_writes WHERE id=?',(token,)).fetchone()
            if previous:
                if (previous['supplier_id'],previous['origin'],previous['digest'])!=(supplier,origin,digest):raise ApiOperationsError('批量请求已变化，请重新预览',409)
                return json.loads(previous['target_id'])
            if payload.get('revision')!=station['station_revision']:raise ApiOperationsError('中转站已更新，请重新获取模型',409)
            ids=[];added=0;skipped=0
            if kind=='keys':
                known={}
                for key in db.execute('SELECT id,credential FROM api_station_keys WHERE supplier_id=? AND origin=?',(supplier,origin)):
                    if key['credential']:
                        secret=self.store.open_gateway_secret(key['credential'],'station-key:'+origin+':'+key['id'])
                        known[identity(secret)]=key['id']
                model_ids=payload.get('model_ids',[])
                permitted={m['id'] for m in db.execute('SELECT id FROM api_station_models WHERE supplier_id=? AND origin=?',(supplier,origin))}
                if not isinstance(model_ids,list) or any(mid not in permitted for mid in model_ids):raise ApiOperationsError('请选择此中转站的模型')
            else:
                if type(payload.get('accept_prices',False)) is not bool:raise ApiOperationsError('请确认是否采用本次报价')
                key_ids=payload.get('key_ids',[])
                permitted={k['id'] for k in db.execute('SELECT id FROM api_station_keys WHERE supplier_id=? AND origin=?',(supplier,origin))}
                if not isinstance(key_ids,list) or not key_ids or any(k not in permitted for k in key_ids):raise ApiOperationsError('请选择此中转站的 API Key')
            for index,row in enumerate(rows):
                if not isinstance(row,dict):raise ApiOperationsError('批量接入内容格式无效')
                revision=self.station(db,supplier,origin)['station_revision']
                common={'request_id':identity(token,index),'revision':revision,'enabled':True}
                if kind=='keys':
                    if set(row)-{'name','api_key'}:raise ApiOperationsError('API Key 字段无效')
                    secret=row.get('api_key')
                    if not isinstance(secret,str) or not secret.strip() or len(secret)>4096 or any(c in secret for c in '\r\n'):raise ApiOperationsError('每行填写一把有效的 API Key')
                    secret=secret.strip();fingerprint=identity(secret)
                    if fingerprint in known:ids.append(known[fingerprint]);skipped+=1;continue
                    identifier=self._save(db,actor,origin,supplier,'key',{**common,'name':row.get('name') or f'Key {len(known)+1}',
                        'api_key':secret,'model_ids':model_ids})
                    known[fingerprint]=identifier;added+=1
                else:
                    if set(row)-{'name','upstream_model','base_url','type','key_ids','rule','source','existing_id','update_existing'}:raise ApiOperationsError('模型接入字段无效')
                    upstream=text(row.get('upstream_model'),'model name',120)
                    if type(row.get('update_existing',False)) is not bool:raise ApiOperationsError('请确认是否替换现有地址')
                    candidates=db.execute('SELECT * FROM api_station_models WHERE supplier_id=? AND origin=? AND upstream_model=?',(supplier,origin,upstream)).fetchall()
                    existing_id=row.get('existing_id')
                    if existing_id:
                        old=next((m for m in candidates if m['id']==existing_id),None)
                        if not old:raise ApiOperationsError('现有模型配置已变化，请重新获取',409)
                    else:
                        exact=[m for m in candidates if m['base_url']==row.get('base_url') and m['type']==row.get('type',1)]
                        matches=exact or candidates
                        if len(matches)>1:raise ApiOperationsError('同名模型有多个配置，请在模型卡片中单独处理')
                        old=matches[0] if matches else None
                    selected=row.get('key_ids',key_ids)
                    if not isinstance(selected,list) or not selected or any(k not in key_ids for k in selected):raise ApiOperationsError('模型的 Key 必须来自本次所选 Key')
                    values={'name':row.get('name') or upstream,'upstream_model':upstream,
                        'base_url':row.get('base_url') or station['base_url'],'type':row.get('type',1),'key_ids':selected}
                    if old:
                        values['name']=old['name'];values['key_ids']=list(dict.fromkeys(json.loads(old['key_ids'])+selected))
                        common['enabled']=bool(old['enabled'])
                        if not row.get('update_existing'):
                            values.update(base_url=old['base_url'],type=old['type'])
                        if all(values[k]==old[k] for k in ('name','upstream_model','base_url','type')) and values['key_ids']==json.loads(old['key_ids']):
                            ids.append(old['id']);skipped+=1;continue
                    # Price validation happens before any write; price activation is separate.
                    if row.get('rule') is not None:normalize_rule(row['rule'])
                    identifier=self._save(db,actor,origin,supplier,'model',{**common,**values},old['id'] if old else None)
                    if not old:added+=1
                ids.append(identifier)
            response={'ids':ids,'added':added,'skipped':skipped,'updated':len(ids)-added-skipped}
            db.execute('INSERT INTO api_station_writes VALUES (?,?,?,?,?)',(token,supplier,origin,digest,json.dumps(response)))
            self.ops.audit(db,actor,'station.batch.'+kind,supplier)
        return response

    async def discover(self, origin, supplier, payload):
        if set(payload)-{'key_ids','base_url','type','mode','billing_group','content'}:raise ApiOperationsError('模型获取字段无效')
        with self.store._lock,closing(self.store._connect()) as db:
            station=dict(self.station(db,supplier,origin))
            keys=[dict(r) for r in db.execute('SELECT * FROM api_station_keys WHERE supplier_id=? AND origin=?',(supplier,origin))]
        selected=payload.get('key_ids',[])
        if not isinstance(selected,list) or not selected or len(selected)>50 or any(k not in {row['id'] for row in keys} for k in selected):raise ApiOperationsError('请选择此中转站的 API Key')
        selected=list(dict.fromkeys(selected));keys=[key for key in keys if key['id'] in selected]
        raw_base=payload.get('base_url') or station['base_url'] or station['website']
        base,adapter,kind=connection(raw_base,payload.get('mode','auto'),payload.get('type',1))
        self.validate_url(base)
        if base.rstrip('/').removesuffix('/v1')==self.gateway.config()['base_url'].removesuffix('/v1'):
            raise ApiOperationsError('获取模型的地址不能指向本站网关')
        rows=[];warnings=[]
        async def fetch(key):
            try:
                if key['credential']:
                    secret=self.store.open_gateway_secret(key['credential'],'station-key:'+origin+':'+key['id'])
                    names=await self.gateway.station_models(base_url=normalise_endpoint(base,adapter),adapter=adapter,secret=secret)
                elif key['legacy_channel']:
                    with self.store._lock,closing(self.store._connect()) as db:
                        previous=db.execute('SELECT base_url,type FROM api_station_groups WHERE key_id=? AND origin=? AND channel_id=?',(key['id'],origin,key['legacy_channel'])).fetchone()
                    if not previous or normalise_endpoint(previous['base_url'],previous['type']).removesuffix('/v1')!=normalise_endpoint(base,adapter).removesuffix('/v1') or previous['type']!=adapter:
                        raise NewAPIError('历史 Key 改用其他地址前，需在编辑中补填一次密钥')
                    names=await self.gateway.station_models(channel_id=key['legacy_channel'])
                else:raise NewAPIError('请补填此 Key 后重试')
                return [model_entry(name,normalise_endpoint(base,adapter),adapter,source='此 Key 返回的模型目录（未执行模型调用）',key_ids=[key['id']]) for name in names],''
            except (NewAPIError,ApiOperationsError):return [],'部分 Key 未能获取模型目录；可检查连接或使用配置导入。'
        # Keep directory retrieval bounded even when many keys are selected.
        async def fetch_keys():
            found_rows=[];messages=[]
            for start in range(0,len(keys),4):
                for found,warning in await asyncio.gather(*(fetch(key) for key in keys[start:start+4])):
                    found_rows.extend(found)
                    if warning:messages.append(warning)
            return found_rows,messages
        if payload.get('content'):
            rows=parse_import(payload['content'],base,adapter)
            for row in rows:row['key_ids']=selected
        elif kind=='autodl':
            listed,messages=await fetch_keys();warnings.extend(messages)
            group=payload.get('billing_group','')
            if group not in {'','discount','enterprise'}:raise ApiOperationsError('AutoDL 令牌类型无效')
            sources=PriceSources();catalog_rows={}
            try:
                for choice in ([group] if group else ['discount','enterprise']):
                    try:catalog,source=await sources.fetch({'kind':'autodl','billing_group':choice},allow_empty=True)
                    except ApiOperationsError:
                        warnings.append('部分公开目录或报价暂不可用；已保留其他获取结果，缺少的价格保持待确认。');continue
                    if not catalog:warnings.append(('企业' if choice=='enterprise' else '标准')+'令牌暂无公开目录，已保留其他结果；也可使用 Key 目录或配置导入。')
                    for item in catalog:
                        if item['raw'].get('status')!='enabled':continue
                        item={**item,'source':source};catalog_rows.setdefault(item['model'],item)
                if listed:
                    for item in listed:
                        catalog=catalog_rows.get(item['upstream_model']) or {'model':item['upstream_model'],'raw':{},'rule':None,'source':'Key 返回的目录'}
                        row=autodl_entry(catalog,item['key_ids']);row['source']=catalog['source']+' · '+row['source']
                        if row['supported']:row['note']='此 Key 返回的目录；尚未执行模型调用'+('；此系列建议使用 Responses 接口' if item['upstream_model'].lower().startswith('gpt') else '')
                        if not group:row['rule']=None
                        rows.append(row)
                else:
                    for item in catalog_rows.values():
                        row=autodl_entry(item,selected);row['source']=item['source']+' · '+row['source']
                        if not group:row['rule']=None
                        rows.append(row)
            finally:await sources.close()
            if not group:warnings.append('尚未选择 AutoDL 令牌类型：已获取模型目录，价格保持待确认。')
        else:
            found,messages=await fetch_keys();rows.extend(found);warnings.extend(messages)
            if not rows and kind=='qianwen':
                sources=PriceSources()
                try:
                    catalog,source=await sources.fetch({'kind':'qianwen'})
                    rows=[model_entry(item['model'],base,adapter,source=source,key_ids=selected) for item in catalog]
                    for row in rows:row['note']='公开目录，尚未验证此 Key 是否已开通；套餐支持范围请核对'
                finally:await sources.close()
        unique={}
        for row in rows:
            row['base_url']=normalise_endpoint(row['base_url'],row['type']);self.validate_url(row['base_url'])
            key=(row['upstream_model'],row['base_url'],row['type'])
            if key in unique:unique[key]['key_ids']=list(dict.fromkeys(unique[key]['key_ids']+row['key_ids']))
            else:unique[key]=row
        if len(unique)>5000:raise ApiOperationsError('模型目录过大，请分批导入')
        with self.store._lock,closing(self.store._connect()) as db:
            if self.station(db,supplier,origin)['station_revision']!=station['station_revision']:raise ApiOperationsError('中转站已变化，请重新获取模型',409)
            models=db.execute('SELECT * FROM api_station_models WHERE supplier_id=? AND origin=?',(supplier,origin)).fetchall()
            account_row=db.execute('SELECT id FROM api_supplier_accounts WHERE supplier_id=? ORDER BY rowid LIMIT 1',(supplier,)).fetchone()
            account=account_row['id'] if account_row else None
            for row in unique.values():
                matches=[m for m in models if m['upstream_model']==row['upstream_model']]
                exact=[m for m in matches if m['base_url']==row['base_url'] and m['type']==row['type']]
                matches=exact or matches
                row['state']='new';row['existing_id']=None
                if len(matches)==1:
                    old=matches[0];row['existing_id']=old['id'];row['state']='existing' if exact else 'changed'
                    row['existing_base_url']=old['base_url'];row['existing_type']=old['type']
                    row['current_price']=self.ops.price_for_account(old['account_id'],old['upstream_model'])
                elif matches:row.update(state='conflict',supported=False,note='同名模型有多个现有配置，请单独编辑')
                else:row['current_price']=self.ops.price_for_account(account,row['upstream_model']) if account else None
        return {'items':list(unique.values()),'revision':station['station_revision'],'base_url':base,'type':adapter,
                'kind':kind,'warnings':list(dict.fromkeys(warnings)),'inference_tested':False}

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
        require_admin(request)
        from .user_preview import is_preview
        if not is_preview(request):
            await prepare()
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

    @router.post('/stations/{supplier}/discover')
    async def discover(supplier: str,request: Request):
        require_admin(request);payload=await read_payload(request)
        if targets_site(payload.get('base_url'),request):raise ApiOperationsError('获取模型的地址不能指向本站')
        try:preview=await asyncio.wait_for(service.discover(origin(),supplier,payload),45)
        except TimeoutError:raise ApiOperationsError('获取模型超时，请减少所选 Key 或使用配置导入',504) from None
        for row in preview['items']:
            if targets_site(row['base_url'],request):raise ApiOperationsError('导入的上游地址不能指向本站')
        return result(preview)

    @router.post('/stations/{supplier}/keys/batch')
    @router.post('/stations/{supplier}/models/batch')
    async def batch(supplier: str,request: Request):
        actor=require_admin(request);payload=await read_payload(request)
        kind='keys' if '/keys/' in request.url.path else 'models'
        if kind=='models':
            for row in payload.get('models',[]) if isinstance(payload.get('models'),list) else []:
                if not isinstance(row,dict):raise ApiOperationsError('模型列表格式无效')
                if targets_site(row.get('base_url'),request):raise ApiOperationsError('导入的上游地址不能指向本站')
                if row.get('rule') is not None:normalize_rule(row['rule'])
                text(row.get('source') or '批量接入','价格来源',1800)
        async with service.locks.setdefault((origin(),supplier),asyncio.Lock()):
            saved=await run(service.batch,actor['id'],origin(),supplier,kind,payload)
            if kind=='models':
                for identifier,row in zip(saved['ids'],payload['models']):
                    rule=normalize_rule(row['rule']) if row.get('rule') is not None else None
                    if not rule:continue
                    with service.store._lock,closing(service.store._connect()) as db:
                        model=db.execute('SELECT account_id,upstream_model FROM api_station_models WHERE id=?',(identifier,)).fetchone()
                    current=await run(operations.price_for_account,model['account_id'],model['upstream_model'])
                    # Sync never replaces an existing confirmed price or its historical ledger.
                    approve=bool(payload.get('accept_prices') and not current and rule['mode']!='unpriced')
                    source='批量获取 · '+(row.get('source') or '批量接入')
                    with service.store._lock,closing(service.store._connect()) as db:
                        known=db.execute('SELECT rule_json,source FROM api_supplier_prices WHERE account_id=? AND model=?',(model['account_id'],model['upstream_model'])).fetchall()
                    if approve or not any(json.loads(price['rule_json'])==rule and price['source']==source for price in known):
                        await run(operations.add_price,actor['id'],model['account_id'],model['upstream_model'],rule,
                                  source,approve=approve)
            errors=await service.apply(actor['id'],origin(),supplier)
        return result({**saved,'errors':errors})

    return service
