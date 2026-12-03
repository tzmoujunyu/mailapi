"""Authenticated supplier, price and account policy administration."""
import asyncio
from contextlib import closing
from functools import partial

import anyio
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .api_operations import ApiOperations, ApiOperationsError
from .api_price_sources import PriceSources


def install_api_operations(app, store, gateway, current_user, require_admin, read_payload):
    operations=ApiOperations(store)
    from .api_cost_routes import install_api_costs
    ledger=install_api_costs(app,operations,gateway,current_user,require_admin,read_payload)
    sources=PriceSources()
    app.state.api_operations=operations
    app.state.api_price_sources=sources
    router=APIRouter(prefix='/api/admin/api2api/operations')
    locks={}

    @app.exception_handler(ApiOperationsError)
    async def failure(request, error):
        return JSONResponse({'detail':str(error)},status_code=error.status_code,headers={'Cache-Control':'no-store, private'})

    def origin():
        return store.api2api_config_public().get('base_url','').removesuffix('/v1')

    def result(value, status=200):return JSONResponse(value,status_code=status,headers={'Cache-Control':'no-store, private'})

    async def run(function, *args, **kwargs):
        return await anyio.to_thread.run_sync(partial(function,*args,**kwargs))

    async def sync(actor, identifier):
        lock=locks.setdefault(identifier,asyncio.Lock())
        if lock.locked():raise ApiOperationsError('该账号报价正在同步，请稍后刷新',409)
        async with lock:
            try:
                account=await run(operations.source_account,identifier)
                rows,source=await sources.fetch(account)
                return await run(operations.import_quotes,actor,identifier,rows,source)
            except ApiOperationsError as error:
                await run(operations.sync_error,identifier,str(error))
                raise

    @router.get('')
    async def overview(request: Request):
        require_admin(request)
        data=await run(operations.overview,origin())
        data['metering']=await run(ledger.settings,origin())
        config=store.api2api_config_public()
        data['channels']=await gateway.channels() if config.get('configured') and config.get('engine')=='newapi' else []
        return result(data)

    @router.post('/suppliers',status_code=201)
    @router.put('/suppliers/{identifier}')
    async def save_supplier(request: Request, identifier: str=None):
        actor=require_admin(request)
        return result({'item':await run(operations.supplier,actor['id'],await read_payload(request),identifier)},200 if identifier else 201)

    @router.post('/accounts',status_code=201)
    @router.put('/accounts/{identifier}')
    async def save_account(request: Request, identifier: str=None):
        actor=require_admin(request)
        return result({'item':await run(operations.account,actor['id'],await read_payload(request),identifier)},200 if identifier else 201)

    @router.put('/channels/{channel_id}/binding')
    async def bind_channel(channel_id: int, request: Request):
        actor=require_admin(request);payload=await read_payload(request)
        if set(payload)!={'account_id','revision'}:raise ApiOperationsError('渠道归属字段无效')
        channels=await gateway.channels()
        if not any(channel['id']==channel_id for channel in channels):raise ApiOperationsError('当前网关渠道不存在',404)
        await run(operations.bind,actor['id'],origin(),channel_id,payload['account_id'],payload['revision'])
        return result({'ok':True})

    @router.put('/channels/{channel_id}')
    async def edit_channel(channel_id: int,request: Request):
        actor=require_admin(request);payload=await read_payload(request)
        from urllib.parse import urlsplit
        try:target=urlsplit(str(payload.get('base_url','')))
        except ValueError:raise ApiOperationsError('上游地址格式无效') from None
        if target.netloc==request.url.netloc:raise ApiOperationsError('上游不能指向网站自身')
        data=await gateway.edit_channel(channel_id,payload)
        with store._lock,closing(store._connect()) as db,db:operations.audit(db,actor['id'],'channel.updated',str(channel_id))
        return result(data)

    @router.put('/channels/{channel_id}/enabled')
    async def toggle_channel(channel_id: int,request: Request):
        actor=require_admin(request)
        data=await gateway.toggle_channel(channel_id,await read_payload(request))
        with store._lock,closing(store._connect()) as db,db:operations.audit(db,actor['id'],'channel.status',str(channel_id))
        return result(data)

    @router.get('/accounts/{identifier}/prices')
    async def prices(identifier: str, request: Request):
        require_admin(request);await run(operations.source_account,identifier)
        return result({'items':await run(operations.prices,identifier),'quotes':await run(operations.quotes,identifier)})

    @router.post('/accounts/{identifier}/sync')
    async def synchronize(identifier: str, request: Request):
        actor=require_admin(request)
        return result(await sync(actor['id'],identifier))

    @router.post('/accounts/{identifier}/prices')
    async def save_price(identifier: str, request: Request):
        actor=require_admin(request);payload=await read_payload(request)
        if set(payload)!={'model','rule','source'}:raise ApiOperationsError('价格字段无效')
        source='手动确认 · '+payload['source'] if isinstance(payload['source'],str) else ''
        price_id=await run(operations.add_price,actor['id'],identifier,payload['model'],payload['rule'],source,approve=True)
        return result({'id':price_id})

    @router.post('/accounts/{identifier}/import')
    async def import_prices(identifier: str, request: Request):
        actor=require_admin(request);payload=await read_payload(request)
        if set(payload)!={'items','source'} or not isinstance(payload['items'],list) or len(payload['items'])>5000:raise ApiOperationsError('请导入包含 items、source 的报价 JSON')
        from .api_operations import text
        source=text(payload['source'],'价格来源',2000)
        rows=[]
        for row in payload['items']:
            if not isinstance(row,dict) or set(row)!={'model','rule'}:raise ApiOperationsError('每条导入报价须包含 model、rule')
            rows.append({**row,'raw':row})
        return result(await run(operations.import_quotes,actor['id'],identifier,rows,source))

    @router.post('/prices/{identifier}/confirm')
    async def confirm_price(identifier: str, request: Request):
        actor=require_admin(request);payload=await read_payload(request)
        if set(payload)!={'track'} or type(payload['track']) is not bool:raise ApiOperationsError('请选择是否自动跟踪报价')
        return result({'id':await run(operations.confirm_price,actor['id'],identifier,track=payload['track'])})

    @router.get('/users/{identifier}/limits')
    @router.put('/users/{identifier}/limits')
    async def user_limits(identifier: str, request: Request):
        actor=require_admin(request)
        if not request.app.state.site_accounts.get_user(identifier):raise ApiOperationsError('账户不存在',404)
        if request.method=='PUT':return result(await run(operations.set_limits,actor['id'],identifier,await read_payload(request)))
        return result(await run(operations.limits,identifier))

    from .api_stations import install_api_stations
    app.state.api_stations=install_api_stations(router,operations,gateway,require_admin,read_payload,origin,run,result)
    app.include_router(router)
    task=None

    async def refresh_enabled():
        while True:
            await asyncio.sleep(3600)
            data=await run(operations.overview,origin())
            for account in data['accounts']:
                if account['sync_enabled']:
                    try:await sync('system',account['id'])
                    except ApiOperationsError:pass

    @app.on_event('startup')
    async def start():
        nonlocal task
        task=asyncio.create_task(refresh_enabled())

    @app.on_event('shutdown')
    async def close():
        if task:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
        await sources.close()

    return operations
