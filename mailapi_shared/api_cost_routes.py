"""Internal metering activation, private usage and background gateway settlement."""
import asyncio
import hashlib
import logging
import secrets
from functools import partial

import anyio
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .api_cost_ledger import CostLedger
from .api_operations import ApiOperationsError
from .newapi_gateway import NewAPIError


def install_api_costs(app, operations, gateway, current_user, require_admin, read_payload):
    ledger=CostLedger(operations);store=operations.store
    gateway.cost_ledger=ledger
    app.state.api_cost_ledger=ledger
    router=APIRouter();activation_lock=asyncio.Lock()
    settlement_lock=asyncio.Lock()
    logger=logging.getLogger(__name__)
    task=None

    def origin():return store.api2api_config_public().get('base_url','').removesuffix('/v1')
    def result(value):return JSONResponse(value,headers={'Cache-Control':'no-store, private'})
    async def run(function,*args,**kwargs):return await anyio.to_thread.run_sync(partial(function,*args,**kwargs))

    @router.put('/api/admin/api2api/operations/metering')
    async def activate(request: Request):
        actor=require_admin(request);payload=await read_payload(request)
        if set(payload)!={'enabled','revision'} or type(payload['enabled']) is not bool or type(payload['revision']) is not int:
            raise ApiOperationsError('计量设置格式无效')
        async with activation_lock:
            target=origin();previous=await run(ledger.settings,target,private=True)
            if payload['revision']!=previous['revision']:raise ApiOperationsError('计量设置已变化，请刷新重试',409)
            pending=await run(ledger.bridge_intent,target)
            if pending and (pending['revision']!=payload['revision'] or bool(pending['enabled'])!=payload['enabled']):
                raise ApiOperationsError('上次计量设置尚待核对，请先重试上次操作',409)
            remote=await gateway.cost_bridge()
            expected=hashlib.sha256(previous['secret'].encode()).hexdigest() if previous['enabled'] else ''
            secret=pending['secret'] if pending else previous.get('secret') or secrets.token_urlsafe(48)
            updated=hashlib.sha256(secret.encode()).hexdigest() if payload['enabled'] else ''
            acceptable={expected,updated} if pending else {expected}
            if not isinstance(remote,dict) or remote.get('version')!=1 or remote.get('token_hash') not in acceptable:
                raise ApiOperationsError('网关计量配置与本站不一致，请先核对测试网关',409)
            if not pending:
                await run(ledger.bridge_intent,target,{**payload,'secret':secret,'expected_hash':expected,'next_hash':updated})
            if remote['token_hash']!=updated:
                try:await gateway.cost_bridge({'expected_hash':expected,'token_hash':updated})
                except NewAPIError:
                    confirmed=await gateway.cost_bridge()
                    if confirmed.get('token_hash')!=updated:raise
            try:settings=await run(ledger.configure,actor['id'],target,payload['enabled'],payload['revision'],secret)
            except BaseException:
                with anyio.CancelScope(shield=True):
                    await gateway.cost_bridge({'expected_hash':updated,'token_hash':expected})
                    await run(ledger.clear_bridge_intent,target)
                raise
            return result(settings)

    @router.get('/api/api2api/costs')
    async def own_costs(request: Request,page: int=1,page_size: int=50):
        user=current_user(request)
        return result({'settings':await run(ledger.settings,origin()),'summary':await run(ledger.summary,user['id']),
                       'records':await run(ledger.page,user['id'],page,page_size)})

    @router.get('/api/admin/api2api/operations/users')
    async def users(request: Request):
        actor=require_admin(request)
        users=request.app.state.site_accounts.list_users(actor['id'])
        return result({'items':[{'id':user['id'],'username':user['username'],'note':user.get('note',''),
                                 'usage':await run(ledger.summary,user['id'])} for user in users]})

    @router.get('/api/admin/api2api/operations/users/{identifier}/costs')
    async def user_costs(identifier: str,request: Request,page: int=1,page_size: int=50):
        require_admin(request)
        if not request.app.state.site_accounts.get_user(identifier):raise ApiOperationsError('账户不存在',404)
        return result({'summary':await run(ledger.summary,identifier),'records':await run(ledger.page,identifier,page,page_size)})

    @router.get('/api/admin/api2api/operations/pending')
    async def pending(request: Request):
        require_admin(request)
        return result({'items':await run(ledger.unresolved,origin())})

    @router.post('/api/admin/api2api/operations/costs/{log_id}/reconcile')
    async def reconcile(log_id: int,request: Request):
        actor=require_admin(request)
        payload=await read_payload(request);target=payload.pop('origin',origin())
        if not isinstance(target,str) or len(target)>500:raise ApiOperationsError('网关归属无效')
        await run(ledger.reconcile,actor['id'],target,log_id,payload)
        return result({'ok':True})

    @router.get('/api/api2api/model-sources')
    async def model_sources(request: Request):
        user=current_user(request)
        identity=await gateway.identity(user['id'])
        available=set(await gateway.request(identity,'GET','/api/user/models'))
        allowed=store.api2api_config_public().get('model_allowlist',[])
        if allowed:available.intersection_update(allowed)
        channels=await gateway.cost_channels()
        items=[]
        for model in sorted(available):
            for channel,snapshot in (await run(ledger.snapshots,origin(),model,channels)).items():
                items.append({'model':model,'channel_id':int(channel),**snapshot})
        return result({'items':items})

    async def settle():
        if settlement_lock.locked():return
        async with settlement_lock:
            target=origin()
            pending=await run(ledger.pending,target,100)
            if not pending:return
            recent=await gateway.cost_logs();by_trace={}
            for row in recent:by_trace.setdefault(row.get('request_id'),[]).append(row)
            missed=0
            for request in pending:
                rows=by_trace.get(request['id'],[])
                if not rows and missed<5:
                    rows=await gateway.cost_logs(request_id=request['id']);missed+=1
                try:
                    if rows:await run(ledger.ingest,request['id'],rows)
                finally:await run(ledger.checked,request['id'])

    app.state.api_cost_settle=settle

    async def worker():
        while True:
            await asyncio.sleep(2)
            try:await settle()
            except (ApiOperationsError,NewAPIError):logger.warning('API settlement delayed; pending records retained')

    @app.on_event('startup')
    async def start():
        nonlocal task
        await run(ledger.recover)
        task=asyncio.create_task(worker())

    @app.on_event('shutdown')
    async def stop():
        if task:
            task.cancel();await asyncio.gather(task,return_exceptions=True)

    app.include_router(router)
    return ledger
