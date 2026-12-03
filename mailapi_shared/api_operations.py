"""Supplier metadata and versioned purchase prices, independent of gateway quota."""
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import secrets
from zoneinfo import ZoneInfo


PRESETS = {
    'qiqi': {'name': '七七 AI', 'website': 'https://api.key77qiqi.xyz'},
    'autodl': {'name': 'AutoDL.Art', 'website': 'https://www.autodl.art'},
    'qianwen': {'name': '千问AI平台', 'website': 'https://platform.qianwenai.com'},
    'manual': {'name': '其他服务商', 'website': ''},
    'coding_plan': {'name': 'Coding Plan', 'website': ''},
}
SCHEMA = '''
CREATE TABLE IF NOT EXISTS api_suppliers (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, website TEXT NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 1, revision INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS api_supplier_accounts (
 id TEXT PRIMARY KEY, supplier_id TEXT NOT NULL REFERENCES api_suppliers(id), name TEXT NOT NULL,
 billing_group TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL DEFAULT 1,
 sync_enabled INTEGER NOT NULL DEFAULT 0, last_sync TEXT, sync_error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS api_supplier_channels (
 origin TEXT NOT NULL, channel_id INTEGER NOT NULL, account_id TEXT NOT NULL REFERENCES api_supplier_accounts(id),
 revision INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(origin,channel_id)
);
CREATE TABLE IF NOT EXISTS api_supplier_prices (
 id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES api_supplier_accounts(id), model TEXT NOT NULL,
 rule_json TEXT NOT NULL, source TEXT NOT NULL, observed_at TEXT NOT NULL, fingerprint TEXT NOT NULL,
 approved INTEGER NOT NULL DEFAULT 0, UNIQUE(account_id,model,fingerprint)
);
CREATE TABLE IF NOT EXISTS api_supplier_quotes (
 account_id TEXT NOT NULL REFERENCES api_supplier_accounts(id), model TEXT NOT NULL,
 raw_json TEXT NOT NULL, source TEXT NOT NULL, observed_at TEXT NOT NULL,
 PRIMARY KEY(account_id,model)
);
CREATE INDEX IF NOT EXISTS idx_supplier_prices_model ON api_supplier_prices(account_id,model,observed_at);
CREATE TABLE IF NOT EXISTS api_supplier_price_heads (
 account_id TEXT NOT NULL, model TEXT NOT NULL, price_id TEXT NOT NULL REFERENCES api_supplier_prices(id),
 PRIMARY KEY(account_id,model)
);
CREATE TABLE IF NOT EXISTS api_supplier_price_activations (
 id INTEGER PRIMARY KEY AUTOINCREMENT, account_id TEXT NOT NULL, model TEXT NOT NULL,
 price_id TEXT NOT NULL REFERENCES api_supplier_prices(id), activated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS api_supplier_price_tracking (
 account_id TEXT NOT NULL, model TEXT NOT NULL, source TEXT NOT NULL,
 PRIMARY KEY(account_id,model)
);
CREATE TABLE IF NOT EXISTS api_account_usage_limits (
 user_id TEXT PRIMARY KEY, token_limit INTEGER, amount_limit INTEGER, revision INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS api_channel_costs (
 origin TEXT NOT NULL, log_id INTEGER NOT NULL, user_id TEXT NOT NULL, key_id TEXT NOT NULL,
 channel_id INTEGER NOT NULL, model TEXT NOT NULL, price_id TEXT REFERENCES api_supplier_prices(id),
 input_tokens INTEGER, output_tokens INTEGER, total_tokens INTEGER, amount INTEGER,
 state TEXT NOT NULL, occurred_at TEXT NOT NULL, detail_json TEXT NOT NULL,
 PRIMARY KEY(origin,log_id)
);
CREATE INDEX IF NOT EXISTS idx_channel_costs_user_time ON api_channel_costs(user_id,occurred_at);
CREATE TABLE IF NOT EXISTS api_operations_audit (
 id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id TEXT NOT NULL, action TEXT NOT NULL,
 target_id TEXT NOT NULL, created_at TEXT NOT NULL
);
'''
NANO = Decimal(1_000_000_000)
RATE_FIELDS = {'input', 'output', 'cache_read', 'cache_write_5m', 'cache_write_1h'}


class ApiOperationsError(ValueError):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def text(value, label, limit=120, *, empty=False):
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()) or any(ord(c)<32 for c in value):
        raise ApiOperationsError(label+'格式无效')
    return value.strip()


def decimal(value):
    try:
        result = Decimal(str(value))
        if type(value) is bool or not result.is_finite() or result < 0 or result > 1_000_000_000:
            raise ValueError()
        return result
    except (InvalidOperation, ValueError):
        raise ApiOperationsError('价格或金额须为有效的非负数') from None


def money(value):
    return int((decimal(value)*NANO).to_integral_value(rounding=ROUND_HALF_UP))


def amount(value):
    return None if value is None else format(Decimal(value)/NANO, 'f')


def month_window(at=None):
    at = (at or datetime.now(timezone.utc)).astimezone(ZoneInfo('Asia/Shanghai'))
    start = at.replace(day=1,hour=0,minute=0,second=0,microsecond=0)
    end = start.replace(year=start.year+1,month=1) if start.month==12 else start.replace(month=start.month+1)
    return tuple(point.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00','Z') for point in (start,end))


def normalize_rule(raw, _depth=0):
    if _depth>1 or not isinstance(raw,dict) or set(raw)-{'mode','tiers','request_price','currency','note','timezone','periods','default'}:
        raise ApiOperationsError('价格规则格式无效')
    mode = raw.get('mode')
    if mode not in {'token','request','subscription','unpriced','scheduled'} or raw.get('currency','CNY')!='CNY':
        raise ApiOperationsError('价格规则须使用人民币，未知规则请标为待确认')
    if _depth and mode not in {'token','request'}:raise ApiOperationsError('分时价格须明确每个时段的 Token 或按次价格')
    rule = {'mode':mode,'currency':'CNY','note':text(raw.get('note',''),'价格说明',1000,empty=True)}
    if mode=='request':
        rule['request_price'] = str(decimal(raw.get('request_price')))
    elif mode=='scheduled':
        if _depth or raw.get('timezone')!='Asia/Shanghai':raise ApiOperationsError('分时规则须使用已确认的北京时间')
        periods=raw.get('periods')
        if not isinstance(periods,list) or not 1<=len(periods)<=128:raise ApiOperationsError('分时时段格式无效')
        rule.update(timezone='Asia/Shanghai',periods=[],default=normalize_rule(raw.get('default'),1))
        for period in periods:
            if not isinstance(period,dict) or set(period)!={'weekdays','start_minute','end_minute','rule'}:raise ApiOperationsError('分时时段字段无效')
            days,start,end=period['weekdays'],period['start_minute'],period['end_minute']
            if not isinstance(days,list) or not days or len(set(days))!=len(days) or any(type(day) is not int or not 1<=day<=7 for day in days) or type(start) is not int or type(end) is not int or not 0<=start<end<=1440:raise ApiOperationsError('分时时段范围无效')
            if any(set(days)&set(old['weekdays']) and max(start,old['start_minute'])<min(end,old['end_minute']) for old in rule['periods']):raise ApiOperationsError('分时时段不能重叠')
            rule['periods'].append({'weekdays':days,'start_minute':start,'end_minute':end,'rule':normalize_rule(period['rule'],1)})
    elif mode=='token':
        tiers = raw.get('tiers')
        if not isinstance(tiers,list) or not 1<=len(tiers)<=32:
            raise ApiOperationsError('Token 价格须包含 1–32 档')
        previous = 0
        rule['tiers'] = []
        for index, tier in enumerate(tiers):
            if not isinstance(tier,dict) or set(tier)!={'max_input_tokens','rates'}:
                raise ApiOperationsError('价格阶梯格式无效')
            maximum, rates = tier['max_input_tokens'], tier['rates']
            if maximum is None:
                if index!=len(tiers)-1:raise ApiOperationsError('无限档只能位于最后')
            elif type(maximum) is not int or not previous<maximum<=2**53-1:
                raise ApiOperationsError('价格档位须按输入 Token 递增')
            else:previous=maximum
            if not isinstance(rates,dict) or set(rates)-RATE_FIELDS or not {'input','output'}<=set(rates):
                raise ApiOperationsError('请填写输入、输出单价；缓存价格须单独确认')
            rule['tiers'].append({'max_input_tokens':maximum,'rates':{key:str(decimal(value)) for key,value in rates.items()}})
    return rule


def calculate(rule, usage, *, at=None):
    """Usage is normalized: input excludes cached read/write categories."""
    if rule['mode'] in {'subscription','unpriced'}:
        return None
    if rule['mode']=='scheduled':
        clock=(at or datetime.now(timezone.utc)).astimezone(ZoneInfo(rule['timezone']))
        minute=clock.hour*60+clock.minute
        selected=next((row['rule'] for row in rule['periods'] if clock.isoweekday() in row['weekdays'] and row['start_minute']<=minute<row['end_minute']),rule['default'])
        return calculate(selected,usage,at=clock)
    if rule['mode']=='request':return money(rule['request_price'])
    counts = {}
    for name in RATE_FIELDS:
        value = usage.get(name,0)
        if type(value) is not int or value<0 or value>2**53-1:raise ApiOperationsError('用量格式无效')
        counts[name]=value
    input_total = sum(value for key,value in counts.items() if key!='output')
    tier = next((row for row in rule['tiers'] if row['max_input_tokens'] is None or input_total<=row['max_input_tokens']),None)
    if not tier:return None
    if any(value and key not in tier['rates'] for key,value in counts.items()):return None
    result = sum(Decimal(value)*decimal(tier['rates'].get(key,0)) for key,value in counts.items())/1_000_000
    return money(result)


class ApiOperations:
    def __init__(self, store):
        self.store=store
        with store._lock, closing(store._connect()) as db, db:db.executescript(SCHEMA)

    @staticmethod
    def audit(db, actor, action, target):
        db.execute('INSERT INTO api_operations_audit(actor_id,action,target_id,created_at) VALUES (?,?,?,?)',
                   (actor,action,target,now()))

    @staticmethod
    def revision(db, table, identifier, expected):
        row=db.execute('SELECT * FROM '+table+' WHERE id=?',(identifier,)).fetchone()
        if not row:raise ApiOperationsError('记录不存在',404)
        if type(expected) is not int or row['revision']!=expected:raise ApiOperationsError('配置已变化，请刷新后重试',409)
        return row

    def overview(self, origin):
        with self.store._lock, closing(self.store._connect()) as db:
            return {'suppliers':[dict(row) for row in db.execute('SELECT * FROM api_suppliers ORDER BY rowid')],
                    'accounts':[dict(row) for row in db.execute('SELECT * FROM api_supplier_accounts ORDER BY rowid')],
                    'bindings':[dict(row) for row in db.execute('SELECT channel_id,account_id,revision FROM api_supplier_channels WHERE origin=?',(origin,))],
                    'presets':PRESETS}

    def supplier(self, actor, payload, identifier=None):
        if set(payload)-{'name','kind','website','enabled','revision'}:raise ApiOperationsError('服务商字段无效')
        kind=payload.get('kind')
        if kind not in PRESETS:raise ApiOperationsError('请选择服务商类型')
        name=text(payload.get('name'),'服务商名称',80)
        website=text(payload.get('website',''),'官网',500,empty=True)
        if website:
            from urllib.parse import urlsplit
            try:url=urlsplit(website)
            except ValueError:raise ApiOperationsError('官网地址格式无效') from None
            if url.scheme!='https' or not url.hostname or url.username or url.password or url.query or url.fragment:
                raise ApiOperationsError('官网须为不含凭据的 HTTPS 地址')
        enabled=payload.get('enabled',True)
        if type(enabled) is not bool:raise ApiOperationsError('启用状态无效')
        with self.store._lock, closing(self.store._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if identifier:
                previous=self.revision(db,'api_suppliers',identifier,payload.get('revision'))
                if previous['kind']!=kind and db.execute('SELECT 1 FROM api_supplier_accounts WHERE supplier_id=? LIMIT 1',(identifier,)).fetchone():
                    raise ApiOperationsError('已有账号的服务商不能变更类型，请新建服务商记录')
                db.execute('UPDATE api_suppliers SET name=?,kind=?,website=?,enabled=?,revision=revision+1 WHERE id=?',(name,kind,website,int(enabled),identifier))
            else:
                identifier=secrets.token_hex(16)
                db.execute('INSERT INTO api_suppliers(id,name,kind,website,enabled) VALUES (?,?,?,?,?)',(identifier,name,kind,website,int(enabled)))
            self.audit(db,actor,'supplier.saved',identifier)
            return dict(db.execute('SELECT * FROM api_suppliers WHERE id=?',(identifier,)).fetchone())

    def account(self, actor, payload, identifier=None):
        if set(payload)-{'supplier_id','name','billing_group','sync_enabled','revision'}:raise ApiOperationsError('账号字段无效')
        name=text(payload.get('name'),'账号别名',80)
        group=text(payload.get('billing_group',''),'计费档位',120,empty=True)
        enabled=payload.get('sync_enabled',False)
        if type(enabled) is not bool:raise ApiOperationsError('同步状态无效')
        with self.store._lock, closing(self.store._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            supplier=db.execute('SELECT id,kind FROM api_suppliers WHERE id=?',(payload.get('supplier_id'),)).fetchone()
            if not supplier:raise ApiOperationsError('服务商不存在',404)
            if enabled and supplier['kind'] not in {'autodl','qianwen'}:raise ApiOperationsError('此来源暂不支持公开报价自动同步，请导入或手动确认')
            if identifier:
                previous=self.revision(db,'api_supplier_accounts',identifier,payload.get('revision'))
                if previous['supplier_id']!=payload['supplier_id']:raise ApiOperationsError('已有账号不能改属其他服务商')
                if previous['billing_group']!=group and db.execute('SELECT 1 FROM api_supplier_prices WHERE account_id=? LIMIT 1',(identifier,)).fetchone():
                    raise ApiOperationsError('已有报价的计费档位须新建账号记录，保留原档位历史')
                db.execute('UPDATE api_supplier_accounts SET name=?,billing_group=?,sync_enabled=?,revision=revision+1 WHERE id=?',(name,group,int(enabled),identifier))
            else:
                identifier=secrets.token_hex(16)
                db.execute('INSERT INTO api_supplier_accounts(id,supplier_id,name,billing_group,sync_enabled) VALUES (?,?,?,?,?)',(identifier,payload['supplier_id'],name,group,int(enabled)))
            self.audit(db,actor,'account.saved',identifier)
            return dict(db.execute('SELECT * FROM api_supplier_accounts WHERE id=?',(identifier,)).fetchone())

    def bind(self, actor, origin, channel_id, account_id, expected):
        if type(channel_id) is not int or channel_id<1:raise ApiOperationsError('渠道无效')
        with self.store._lock, closing(self.store._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM api_supplier_accounts WHERE id=?',(account_id,)).fetchone():raise ApiOperationsError('账号不存在',404)
            row=db.execute('SELECT revision FROM api_supplier_channels WHERE origin=? AND channel_id=?',(origin,channel_id)).fetchone()
            if type(expected) is not int or expected!=(row['revision'] if row else 0):raise ApiOperationsError('渠道归属已变化，请刷新后重试',409)
            db.execute('INSERT INTO api_supplier_channels VALUES (?,?,?,1) ON CONFLICT(origin,channel_id) DO UPDATE SET account_id=excluded.account_id,revision=revision+1',(origin,channel_id,account_id))
            self.audit(db,actor,'channel.bound',str(channel_id))

    def prices(self, account_id):
        with self.store._lock, closing(self.store._connect()) as db:
            rows=db.execute('''SELECT p.*,h.price_id=p.id AS current FROM api_supplier_prices p
                LEFT JOIN api_supplier_price_heads h ON h.account_id=p.account_id AND h.model=p.model
                WHERE p.account_id=? ORDER BY p.observed_at DESC LIMIT 5000''',(account_id,)).fetchall()
            return [{**dict(row),'rule':json.loads(row['rule_json'])} for row in rows]

    def quotes(self, account_id):
        with self.store._lock, closing(self.store._connect()) as db:
            return [{**dict(row),'raw':json.loads(row['raw_json'])} for row in db.execute('SELECT * FROM api_supplier_quotes WHERE account_id=? ORDER BY model',(account_id,))]

    def source_account(self, identifier):
        with self.store._lock, closing(self.store._connect()) as db:
            row=db.execute('SELECT a.*,s.kind,s.enabled FROM api_supplier_accounts a JOIN api_suppliers s ON s.id=a.supplier_id WHERE a.id=?',(identifier,)).fetchone()
            if not row:raise ApiOperationsError('账号不存在',404)
            if not row['enabled']:raise ApiOperationsError('服务商已停用',409)
            return dict(row)

    def import_quotes(self, actor, account_id, rows, source):
        if not rows:raise ApiOperationsError('报价源未返回可识别模型，已保留原报价',502)
        if len(rows)>5000:raise ApiOperationsError('报价模型数量超限',502)
        self.source_account(account_id)
        # Validate the complete response before making any changes.
        prepared=[]
        for row in rows:
            model=text(row['model'],'模型 ID',120)
            raw=json.dumps(row['raw'],ensure_ascii=False,separators=(',',':'))
            if len(raw)>65536:raise ApiOperationsError('单模型报价规则过长',502)
            rule=normalize_rule(row['rule'])
            prepared.append((model,raw,rule))
        with self.store._lock, closing(self.store._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            for model,raw,rule in prepared:
                db.execute('INSERT INTO api_supplier_quotes VALUES (?,?,?,?,?) ON CONFLICT(account_id,model) DO UPDATE SET raw_json=excluded.raw_json,source=excluded.source,observed_at=excluded.observed_at',
                    (account_id,model,raw,source,now()))
                encoded=json.dumps(rule,ensure_ascii=False,sort_keys=True,separators=(',',':'))
                fingerprint=hashlib.sha256((encoded+'\n'+source).encode()).hexdigest()
                db.execute('INSERT OR IGNORE INTO api_supplier_prices VALUES (?,?,?,?,?,?,?,0)',
                    (secrets.token_hex(16),account_id,model,encoded,source,now(),fingerprint))
                tracking=db.execute('SELECT source FROM api_supplier_price_tracking WHERE account_id=? AND model=?',(account_id,model)).fetchone()
                if tracking and tracking['source']==source and rule['mode']!='unpriced':
                    price=db.execute('SELECT id FROM api_supplier_prices WHERE account_id=? AND model=? AND fingerprint=?',(account_id,model,fingerprint)).fetchone()
                    head=db.execute('SELECT price_id FROM api_supplier_price_heads WHERE account_id=? AND model=?',(account_id,model)).fetchone()
                    if not head or head['price_id']!=price['id']:
                        db.execute('UPDATE api_supplier_prices SET approved=1 WHERE id=?',(price['id'],))
                        db.execute('INSERT INTO api_supplier_price_heads VALUES (?,?,?) ON CONFLICT(account_id,model) DO UPDATE SET price_id=excluded.price_id',(account_id,model,price['id']))
                        db.execute('INSERT INTO api_supplier_price_activations(account_id,model,price_id,activated_at) VALUES (?,?,?,?)',(account_id,model,price['id'],now()))
            db.execute('UPDATE api_supplier_accounts SET last_sync=?,sync_error=? WHERE id=?',(now(),'',account_id))
            self.audit(db,actor,'quotes.synced',account_id)
        return {'models':len(prepared),'recognized':sum(rule['mode'] not in {'unpriced'} for _,_,rule in prepared),'confirmed':False}

    def sync_error(self, account_id, message):
        with self.store._lock, closing(self.store._connect()) as db, db:
            db.execute('UPDATE api_supplier_accounts SET sync_error=? WHERE id=?',(message[:500],account_id))

    def confirm_price(self, actor, identifier, *, track=False):
        with self.store._lock, closing(self.store._connect()) as db:
            row=db.execute('SELECT * FROM api_supplier_prices WHERE id=?',(identifier,)).fetchone()
            if not row:raise ApiOperationsError('报价不存在',404)
        return self.add_price(actor,row['account_id'],row['model'],json.loads(row['rule_json']),row['source'],approve=True,track=track)

    def add_price(self, actor, account_id, model, rule, source, *, approve=False, track=False):
        model=text(model,'模型 ID',120)
        rule=normalize_rule(rule)
        source=text(source,'价格来源',2000)
        if approve and rule['mode']=='unpriced':raise ApiOperationsError('未知规则不能确认为已定价')
        encoded=json.dumps(rule,ensure_ascii=False,sort_keys=True,separators=(',',':'))
        fingerprint=hashlib.sha256((encoded+'\n'+source).encode()).hexdigest()
        with self.store._lock, closing(self.store._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM api_supplier_accounts WHERE id=?',(account_id,)).fetchone():raise ApiOperationsError('账号不存在',404)
            db.execute('INSERT OR IGNORE INTO api_supplier_prices VALUES (?,?,?,?,?,?,?,0)',
                (secrets.token_hex(16),account_id,model,encoded,source,now(),fingerprint))
            row=db.execute('SELECT id FROM api_supplier_prices WHERE account_id=? AND model=? AND fingerprint=?',(account_id,model,fingerprint)).fetchone()
            if approve:
                db.execute('UPDATE api_supplier_prices SET approved=1 WHERE id=?',(row['id'],))
                db.execute('INSERT INTO api_supplier_price_heads VALUES (?,?,?) ON CONFLICT(account_id,model) DO UPDATE SET price_id=excluded.price_id',(account_id,model,row['id']))
                db.execute('INSERT INTO api_supplier_price_activations(account_id,model,price_id,activated_at) VALUES (?,?,?,?)',(account_id,model,row['id'],now()))
                if track:db.execute('INSERT INTO api_supplier_price_tracking VALUES (?,?,?) ON CONFLICT(account_id,model) DO UPDATE SET source=excluded.source',(account_id,model,source))
                else:db.execute('DELETE FROM api_supplier_price_tracking WHERE account_id=? AND model=?',(account_id,model))
            self.audit(db,actor,'price.confirmed' if approve else 'price.imported',row['id'])
            return row['id']

    def price(self, origin, channel_id, model, *, at=None):
        with self.store._lock, closing(self.store._connect()) as db:
            row=db.execute('''SELECT p.* FROM api_supplier_channels c JOIN api_supplier_accounts a ON a.id=c.account_id
                JOIN api_suppliers s ON s.id=a.supplier_id JOIN api_supplier_price_activations v ON v.account_id=c.account_id
                JOIN api_supplier_prices p ON p.id=v.price_id
                WHERE c.origin=? AND c.channel_id=? AND p.model=? AND p.approved=1 AND s.enabled=1
                AND v.activated_at<=? ORDER BY v.id DESC LIMIT 1''',(origin,channel_id,model,at or now())).fetchone()
            return {**dict(row),'rule':json.loads(row['rule_json'])} if row else None

    def price_for_account(self, account_id, model):
        with self.store._lock, closing(self.store._connect()) as db:
            row=db.execute('''SELECT p.* FROM api_supplier_price_heads h JOIN api_supplier_prices p ON p.id=h.price_id
                WHERE h.account_id=? AND h.model=?''',(account_id,model)).fetchone()
            return {**dict(row),'rule':json.loads(row['rule_json'])} if row else None

    def limits(self, user_id):
        with self.store._lock, closing(self.store._connect()) as db:
            row=db.execute('SELECT * FROM api_account_usage_limits WHERE user_id=?',(user_id,)).fetchone()
            return {**dict(row),'amount_limit':amount(row['amount_limit'])} if row else {'user_id':user_id,'token_limit':None,'amount_limit':None,'revision':0}

    def set_limits(self, actor, user_id, payload):
        if set(payload)!={'token_limit','amount_limit','revision'}:raise ApiOperationsError('使用上限字段无效')
        tokens=payload['token_limit']
        if tokens is not None and (type(tokens) is not int or not 0<=tokens<=2**53-1):raise ApiOperationsError('Token 上限须为非负整数或不限')
        limit=None if payload['amount_limit'] is None else money(payload['amount_limit'])
        with self.store._lock, closing(self.store._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT revision FROM api_account_usage_limits WHERE user_id=?',(user_id,)).fetchone()
            if type(payload['revision']) is not int or payload['revision']!=(row['revision'] if row else 0):raise ApiOperationsError('使用上限已变化，请刷新后重试',409)
            db.execute('''INSERT INTO api_account_usage_limits VALUES (?,?,?,1) ON CONFLICT(user_id) DO UPDATE SET
                token_limit=excluded.token_limit,amount_limit=excluded.amount_limit,revision=revision+1''',(user_id,tokens,limit))
            self.audit(db,actor,'limit.saved',user_id)
        return self.limits(user_id)
