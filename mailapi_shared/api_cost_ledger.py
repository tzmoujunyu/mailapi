"""Account-based cost metering using authenticated gateway settlement logs."""
from contextlib import closing
from datetime import datetime, timezone
import json
import secrets
from zoneinfo import ZoneInfo

from .api_operations import ApiOperationsError, amount, calculate, month_window, now


SCHEMA='''
CREATE TABLE IF NOT EXISTS api_cost_bridge (
 origin TEXT PRIMARY KEY, enabled INTEGER NOT NULL, secret TEXT NOT NULL, revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS api_cost_bridge_pending (
 origin TEXT PRIMARY KEY, secret TEXT NOT NULL, expected_hash TEXT NOT NULL, next_hash TEXT NOT NULL,
 enabled INTEGER NOT NULL, revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS api_cost_requests (
 id TEXT PRIMARY KEY, origin TEXT NOT NULL, user_id TEXT NOT NULL, key_id TEXT NOT NULL,
 remote_user_id INTEGER NOT NULL, remote_token_id INTEGER NOT NULL, model TEXT NOT NULL,
 started_at TEXT NOT NULL, finished_at TEXT, status INTEGER, snapshots_json TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'active'
);
CREATE INDEX IF NOT EXISTS idx_cost_requests_pending ON api_cost_requests(origin,state,started_at);
CREATE TABLE IF NOT EXISTS api_cost_log_checks (request_id TEXT PRIMARY KEY, checked_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS api_cost_reconciliations (
 id INTEGER PRIMARY KEY AUTOINCREMENT, origin TEXT NOT NULL, log_id INTEGER NOT NULL,
 actor_id TEXT NOT NULL, amount INTEGER NOT NULL, total_tokens INTEGER, note TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cost_reconciliations_log ON api_cost_reconciliations(origin,log_id,id);
CREATE VIEW IF NOT EXISTS api_effective_costs AS SELECT c.*,
 COALESCE((SELECT r.amount FROM api_cost_reconciliations r WHERE r.origin=c.origin AND r.log_id=c.log_id ORDER BY r.id DESC LIMIT 1),c.amount) AS effective_amount,
 COALESCE((SELECT r.total_tokens FROM api_cost_reconciliations r WHERE r.origin=c.origin AND r.log_id=c.log_id ORDER BY r.id DESC LIMIT 1),c.total_tokens) AS effective_tokens,
 EXISTS(SELECT 1 FROM api_cost_reconciliations r WHERE r.origin=c.origin AND r.log_id=c.log_id) AS reconciled
 FROM api_channel_costs c;
'''


def integer(value):
    if type(value) is not int or not 0<=value<=2**53-1:raise ApiOperationsError('网关用量数据无效',502)
    return value


def normalized_usage(row, other):
    prompt,output=integer(row.get('prompt_tokens')),integer(row.get('completion_tokens'))
    read=integer(other.get('cache_tokens',0))
    write5=integer(other.get('cache_creation_tokens_5m',0));write1=integer(other.get('cache_creation_tokens_1h',0))
    total_write=integer(other.get('cache_write_tokens',other.get('cache_creation_tokens',0)))
    if write5+write1>total_write:raise ApiOperationsError('网关缓存分类不一致',502)
    unsupported=integer(other.get('cache_creation_tokens_12h',0))
    if not write5 and not write1:
        # Unsplit cache-write TTL cannot safely be priced as either 5m or 1h.
        unsupported=max(unsupported,total_write)
    semantic=other.get('usage_semantic')
    if semantic=='anthropic':ordinary=prompt
    else:
        input_total=integer(other.get('input_tokens_total',prompt))
        if read+total_write>input_total:raise ApiOperationsError('缓存 Token 超过输入总量',502)
        ordinary=input_total-read-total_write
    result={'input':ordinary,'output':output,'cache_read':read,'cache_write_5m':write5,'cache_write_1h':write1}
    total=ordinary+output+read+total_write
    return result,total,bool(unsupported or other.get('tool_surcharges') or other.get('image') or other.get('audio_input_seperate_price'))


class CostLedger:
    def __init__(self, operations):
        self.ops=operations;self.store=operations.store
        with self.store._lock,closing(self.store._connect()) as db,db:db.executescript(SCHEMA)

    def settings(self, origin, *, private=False):
        with self.store._lock,closing(self.store._connect()) as db:
            row=db.execute('SELECT * FROM api_cost_bridge WHERE origin=?',(origin,)).fetchone()
            if not row:return {'enabled':False,'revision':0}
            result={'enabled':bool(row['enabled']),'revision':row['revision']}
            if private and row['enabled']:
                result['secret']=self.store.open_gateway_secret(row['secret'],'cost-bridge:'+origin)
            return result

    def bridge_intent(self, origin, payload=None):
        scope='cost-bridge:'+origin
        with self.store._lock,closing(self.store._connect()) as db,db:
            if payload:
                db.execute('BEGIN IMMEDIATE')
                if db.execute("SELECT 1 FROM api_cost_requests WHERE origin=? AND state='active' LIMIT 1",(origin,)).fetchone():
                    raise ApiOperationsError('请等待当前调用结束后再切换计量方式',409)
                db.execute('INSERT INTO api_cost_bridge_pending VALUES (?,?,?,?,?,?)',
                    (origin,self.store.seal_gateway_secret(payload['secret'],scope),payload['expected_hash'],payload['next_hash'],int(payload['enabled']),payload['revision']))
            row=db.execute('SELECT * FROM api_cost_bridge_pending WHERE origin=?',(origin,)).fetchone()
        return {**dict(row),'secret':self.store.open_gateway_secret(row['secret'],scope)} if row else None

    def clear_bridge_intent(self, origin):
        with self.store._lock,closing(self.store._connect()) as db,db:db.execute('DELETE FROM api_cost_bridge_pending WHERE origin=?',(origin,))

    def configure(self, actor, origin, enabled, revision, secret):
        if type(enabled) is not bool or type(revision) is not int:raise ApiOperationsError('计量设置格式无效')
        encoded=self.store.seal_gateway_secret(secret,'cost-bridge:'+origin) if enabled else ''
        with self.store._lock,closing(self.store._connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            previous=db.execute('SELECT revision FROM api_cost_bridge WHERE origin=?',(origin,)).fetchone()
            if revision!=(previous['revision'] if previous else 0):raise ApiOperationsError('计量设置已变化，请刷新重试',409)
            db.execute('INSERT INTO api_cost_bridge VALUES (?,?,?,?) ON CONFLICT(origin) DO UPDATE SET enabled=excluded.enabled,secret=excluded.secret,revision=excluded.revision',
                (origin,int(enabled),encoded,revision+1))
            db.execute('DELETE FROM api_cost_bridge_pending WHERE origin=?',(origin,))
            self.ops.audit(db,actor,'metering.enabled' if enabled else 'metering.disabled',origin)
        return self.settings(origin)

    def summary(self, user_id, *, at=None):
        start,end=month_window(at)
        with self.store._lock,closing(self.store._connect()) as db:
            monthly=dict(db.execute('''SELECT COUNT(*) AS attempts,COALESCE(SUM(effective_tokens),0) AS tokens,
                COALESCE(SUM(effective_amount),0) AS amount,SUM(effective_amount IS NULL) AS unpriced
                FROM api_effective_costs WHERE user_id=? AND occurred_at>=? AND occurred_at<?''',(user_id,start,end)).fetchone())
            lifetime=dict(db.execute('SELECT COUNT(*) AS attempts,COALESCE(SUM(effective_tokens),0) AS tokens,COALESCE(SUM(effective_amount),0) AS amount,SUM(effective_amount IS NULL) AS unpriced FROM api_effective_costs WHERE user_id=?',(user_id,)).fetchone())
            active=db.execute("SELECT COUNT(*) FROM api_cost_requests WHERE user_id=? AND state='active'",(user_id,)).fetchone()[0]
            waiting=db.execute("SELECT COUNT(*) FROM api_cost_requests WHERE user_id=? AND state IN ('awaiting_log','needs_review') AND started_at>=? AND started_at<?",(user_id,start,end)).fetchone()[0]
        limits=self.ops.limits(user_id)
        for group in (monthly,lifetime):group['amount']=amount(group['amount']);group['unpriced']=group['unpriced'] or 0
        return {'month':(at or datetime.now(timezone.utc)).astimezone(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m'),
                'timezone':'Asia/Shanghai','period_start':start,'period_end':end,'monthly':monthly,'lifetime':lifetime,
                'active':active,'pending':waiting,'limits':limits}

    def snapshots(self, origin, model, channels):
        snapshots={}
        for channel in channels:
            if channel.get('status')!=1 or model not in (channel.get('models') or '').split(','):continue
            mapping=channel.get('model_mapping')
            try:mapping=json.loads(mapping) if isinstance(mapping,str) and mapping else mapping or {}
            except ValueError:continue
            if not isinstance(mapping,dict):continue
            upstream=mapping.get(model,model)
            if not isinstance(upstream,str):continue
            price=self.ops.price(origin,channel['id'],upstream)
            if price:
                with self.store._lock,closing(self.store._connect()) as db:
                    supplier=db.execute('''SELECT s.name FROM api_supplier_channels c JOIN api_supplier_accounts a ON a.id=c.account_id
                        JOIN api_suppliers s ON s.id=a.supplier_id WHERE c.origin=? AND c.channel_id=?''',(origin,channel['id'])).fetchone()
                snapshots[str(channel['id'])]={'price_id':price['id'],'model':upstream,'rule':price['rule'],
                    'source':price['source'],'supplier':supplier['name'] if supplier else '历史服务商'}
        return snapshots

    def begin(self, key, origin, model, channels, remote_user_id):
        settings=self.settings(origin,private=True)
        if not settings['enabled']:return None
        if type(remote_user_id) is not int or remote_user_id<=0 or type(key.get('remote_id')) is not int or key['remote_id']<=0:
            raise ApiOperationsError('网关账户关联未完成，请重新关联密钥',409)
        snapshots=self.snapshots(origin,model,channels)
        start,end=month_window()
        with self.store._lock,closing(self.store._connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM api_cost_bridge_pending WHERE origin=?',(origin,)).fetchone():
                raise ApiOperationsError('计量设置正在切换，请稍后重试',503)
            policy=db.execute('SELECT * FROM api_account_usage_limits WHERE user_id=?',(key['user_id'],)).fetchone()
            priced=[]
            if policy:
                usage=db.execute('''SELECT COALESCE(SUM(effective_tokens),0),COALESCE(SUM(effective_amount),0),SUM(effective_amount IS NULL),SUM(effective_tokens IS NULL)
                    FROM api_effective_costs WHERE user_id=? AND occurred_at>=? AND occurred_at<?''',(key['user_id'],start,end)).fetchone()
                if policy['token_limit'] is not None and usage[0]>=policy['token_limit']:
                    raise ApiOperationsError('本月 Token 使用上限已达到，请联系管理员',429)
                if policy['token_limit'] is not None and usage[3]:raise ApiOperationsError('存在待核对用量，请联系管理员',409)
                if policy['amount_limit'] is not None:
                    if usage[1]>=policy['amount_limit']:raise ApiOperationsError('本月人民币计价上限已达到，请联系管理员',429)
                    if usage[2]:raise ApiOperationsError('存在待核对费用，暂不能核验人民币上限，请联系管理员',409)
                    priced=[channel for channel,snapshot in snapshots.items() if snapshot['rule']['mode'] not in {'unpriced','subscription'}]
                    if not priced:raise ApiOperationsError('该模型尚无已确认价格，请联系管理员确认',503)
            trace='mw_'+secrets.token_hex(16)
            captured={channel:{k:v for k,v in snapshot.items() if k in {'price_id','model','supplier'}} for channel,snapshot in snapshots.items()}
            db.execute('INSERT INTO api_cost_requests(id,origin,user_id,key_id,remote_user_id,remote_token_id,model,started_at,snapshots_json) VALUES (?,?,?,?,?,?,?,?,?)',
                (trace,origin,key['user_id'],key['id'],remote_user_id,key['remote_id'],model,now(),json.dumps(captured,ensure_ascii=False)))
        headers={'X-Milvlg-Trace-Id':trace,'X-Milvlg-Metering-Proof':settings['secret']}
        if priced:headers['X-Milvlg-Priced-Channels']=','.join(priced)
        return {'id':trace,'headers':headers}

    def finish(self, trace, status):
        with self.store._lock,closing(self.store._connect()) as db,db:
            db.execute("UPDATE api_cost_requests SET finished_at=?,status=?,state='awaiting_log' WHERE id=? AND state='active'",(now(),status,trace))

    def recover(self):
        # A process restart cannot prove an in-flight supplier request was free.
        with self.store._lock,closing(self.store._connect()) as db,db:
            db.execute("UPDATE api_cost_requests SET finished_at=?,state='awaiting_log' WHERE state='active'",(now(),))

    def unresolved(self, origin):
        with self.store._lock,closing(self.store._connect()) as db:
            return [dict(row) for row in db.execute("SELECT id,origin,user_id,key_id,model,started_at,state,status FROM api_cost_requests WHERE origin=? AND state IN ('awaiting_log','needs_review') ORDER BY started_at LIMIT 100",(origin,))]

    def pending(self, origin, limit=30):
        with self.store._lock,closing(self.store._connect()) as db:
            return [dict(row) for row in db.execute("SELECT r.* FROM api_cost_requests r LEFT JOIN api_cost_log_checks c ON c.request_id=r.id WHERE r.origin=? AND r.state='awaiting_log' ORDER BY COALESCE(c.checked_at,''),r.started_at LIMIT ?",(origin,limit))]

    def checked(self, trace):
        with self.store._lock,closing(self.store._connect()) as db,db:
            db.execute('INSERT INTO api_cost_log_checks VALUES (?,?) ON CONFLICT(request_id) DO UPDATE SET checked_at=excluded.checked_at',(trace,now()))

    def ingest(self, trace, rows):
        with self.store._lock,closing(self.store._connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            request=db.execute('SELECT * FROM api_cost_requests WHERE id=?',(trace,)).fetchone()
            if not request:raise ApiOperationsError('请求计量记录不存在',404)
            snapshots=json.loads(request['snapshots_json'])
            # Validate every owner and trace before writing any returned attempt.
            if any(row.get('request_id')!=trace or row.get('user_id')!=request['remote_user_id'] or row.get('token_id')!=request['remote_token_id'] for row in rows):
                raise ApiOperationsError('计量日志归属校验失败',502)
            if not rows:return 0
            inserted=0;unsettled=False
            for row in rows:
                identifier=integer(row.get('id'));channel=integer(row.get('channel'))
                if db.execute('SELECT 1 FROM api_channel_costs WHERE origin=? AND log_id=?',(request['origin'],identifier)).fetchone():continue
                try:other=json.loads(row.get('other') or '{}')
                except (ValueError,TypeError):other={}
                if not isinstance(other,dict):other={}
                snapshot=snapshots.get(str(channel));price_id=snapshot['price_id'] if snapshot else None
                if snapshot:
                    price=db.execute('SELECT rule_json,source FROM api_supplier_prices WHERE id=?',(price_id,)).fetchone()
                    snapshot={**snapshot,'rule':json.loads(price['rule_json']),'source':price['source']}
                state='estimated';cost=None;usage=None;total=None
                try:completed=datetime.fromtimestamp(integer(row.get('created_at')),timezone.utc)
                except (ValueError,OverflowError):raise ApiOperationsError('网关结算时间无效',502) from None
                timestamp=datetime.fromisoformat(request['started_at'].replace('Z','+00:00'))
                occurred=request['started_at']
                if row.get('type')!=2:state='needs_review'
                else:
                    try:
                        usage,total,unsupported=normalized_usage(row,other)
                        if not total or unsupported:state='needs_review'
                        elif snapshot and other.get('upstream_model_name') and other['upstream_model_name']!=snapshot['model']:
                            state='source_changed'
                        elif snapshot:
                            cost=calculate(snapshot['rule'],usage,at=timestamp)
                            if cost is None:state='unpriced'
                        else:state='unpriced'
                    except (ApiOperationsError,ValueError,OverflowError):state='needs_review'
                detail={'request_id':trace,'upstream_request_id':str(row.get('upstream_request_id') or '')[:128],
                    'supplier':snapshot['supplier'] if snapshot else '来源待确认', 'source':snapshot['source'] if snapshot else '',
                    'usage':usage,'price_rule':snapshot['rule'] if snapshot else None,
                    'requested_model':request['model'],'upstream_model':other.get('upstream_model_name') or None,
                    'completed_at':completed.isoformat(timespec='microseconds').replace('+00:00','Z')}
                db.execute('INSERT INTO api_channel_costs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (request['origin'],identifier,request['user_id'],request['key_id'],channel,snapshot['model'] if snapshot else request['model'],price_id,
                     total-usage['output'] if usage and total is not None else None,usage['output'] if usage else None,
                     total,cost,state,occurred,json.dumps(detail,ensure_ascii=False)))
                inserted+=1;unsettled=unsettled or cost is None
            if request['finished_at']:
                unsettled=db.execute("SELECT COUNT(*) FROM api_effective_costs WHERE origin=? AND json_extract(detail_json,'$.request_id')=? AND (effective_amount IS NULL OR effective_tokens IS NULL)",(request['origin'],trace)).fetchone()[0]>0
                db.execute('UPDATE api_cost_requests SET state=? WHERE id=?',('needs_review' if unsettled else 'settled',trace))
            return inserted

    def page(self, user_id, page=1, size=50):
        if type(page) is not int or page<1 or type(size) is not int or size not in {20,50,100}:raise ApiOperationsError('分页参数无效')
        with self.store._lock,closing(self.store._connect()) as db:
            count=db.execute('SELECT COUNT(*) FROM api_channel_costs WHERE user_id=?',(user_id,)).fetchone()[0]
            rows=db.execute('''SELECT origin,log_id,key_id,channel_id,model,price_id,input_tokens,output_tokens,effective_tokens AS total_tokens,
                effective_amount AS amount,CASE WHEN reconciled THEN 'confirmed' ELSE state END AS state,occurred_at,detail_json
                FROM api_effective_costs WHERE user_id=? ORDER BY occurred_at DESC,log_id DESC LIMIT ? OFFSET ?''',(user_id,size,(page-1)*size)).fetchall()
            history={(row['origin'],row['log_id']):[{**dict(item),'amount':amount(item['amount'])} for item in db.execute('SELECT actor_id,amount,total_tokens,note,created_at FROM api_cost_reconciliations WHERE origin=? AND log_id=? ORDER BY id',(row['origin'],row['log_id']))] for row in rows}
        return {'items':[{**{key:row[key] for key in row.keys() if key not in {'detail_json','amount'}},'amount':amount(row['amount']),**json.loads(row['detail_json']),
                          'reconciliations':history[(row['origin'],row['log_id'])]} for row in rows],
                'page':page,'page_size':size,'total':count}

    def decorate_logs(self, user_id, origin, data):
        if not self.settings(origin)['enabled']:return data
        with self.store._lock,closing(self.store._connect()) as db:
            for row in data['items']:
                cost=db.execute('SELECT effective_amount,detail_json,state FROM api_effective_costs WHERE origin=? AND user_id=? AND log_id=?',
                                (origin,user_id,row['id'])).fetchone()
                row['cost_info']={'amount':amount(cost['effective_amount']) if cost else None,
                                  'state':cost['state'] if cost else 'pending',
                                  **(json.loads(cost['detail_json']) if cost else {})}
        data['display']['cost_metered']=True
        return data

    def decorate_keys(self, user_id, origin, rows):
        if not self.settings(origin)['enabled']:return rows
        with self.store._lock,closing(self.store._connect()) as db:
            totals={row['key_id']:row['tokens'] for row in db.execute('SELECT key_id,SUM(effective_tokens) AS tokens FROM api_effective_costs WHERE user_id=? GROUP BY key_id',(user_id,))}
        return [{**row,'internal_cost':True,'used_tokens':totals.get(row['id'],0)} for row in rows]

    def decorate_catalog(self, origin, channels, data):
        if not self.settings(origin)['enabled']:return data
        for model in data['items']:
            offers=self.snapshots(origin,model['id'],channels)
            model.update(internal_cost=True,cost_sources=list(offers.values()),prices={})
        data['internal_cost']=True
        return data

    def reconcile(self, actor, origin, log_id, payload):
        from .api_operations import money, text
        if set(payload)!={'amount','total_tokens','note'}:raise ApiOperationsError('核对字段无效')
        cost=money(payload['amount']);tokens=payload['total_tokens']
        if tokens is not None:integer(tokens)
        note=text(payload['note'],'核对依据',500)
        with self.store._lock,closing(self.store._connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT detail_json FROM api_channel_costs WHERE origin=? AND log_id=?',(origin,log_id)).fetchone()
            if not row:raise ApiOperationsError('计价记录不存在',404)
            db.execute('INSERT INTO api_cost_reconciliations(origin,log_id,actor_id,amount,total_tokens,note,created_at) VALUES (?,?,?,?,?,?,?)',
                (origin,log_id,actor,cost,tokens,note,now()))
            self.ops.audit(db,actor,'cost.reconciled',str(log_id))
            trace=json.loads(row['detail_json'])['request_id']
            pending=db.execute("SELECT COUNT(*) FROM api_effective_costs WHERE origin=? AND json_extract(detail_json,'$.request_id')=? AND (effective_amount IS NULL OR effective_tokens IS NULL)",(origin,trace)).fetchone()[0]
            if not pending:db.execute("UPDATE api_cost_requests SET state='settled' WHERE id=? AND finished_at IS NOT NULL",(trace,))

