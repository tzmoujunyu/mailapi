"""Administrator-only adapter for the single-gateway admission extension."""
from copy import deepcopy

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from .accounts import read_payload


def install_api_admission(app, store, gateway, require_admin):
    router = APIRouter()

    def identities(request):
        origin = gateway.config()['base_url'][:-3]
        result = {}
        for identity in store.gateway_identities(origin):
            account = request.app.state.site_accounts.get_user(identity['user_id'])
            if account:
                remote = str(identity['remote_id'])
                if remote in result:
                    raise HTTPException(502,'网关用户关联重复，请检查配置')
                result[remote] = account
        return result

    def public(document, linked):
        result = deepcopy(document)
        config = result['config']
        overrides = config.get('user_limits') or {}
        config['user_limits'] = {account['id']:overrides[remote] for remote,account in linked.items() if remote in overrides}
        users = result.pop('users',{})
        result['users'] = [{'id':account['id'], 'username':account['username'],
                           'limit':overrides.get(remote), **users.get(remote,{'active':0,'waiting':0})}
                          for remote,account in linked.items()]
        return JSONResponse(result,headers={'Cache-Control':'no-store, private'})

    @router.get('/api/admin/api2api/admission')
    async def get_admission(request: Request):
        require_admin(request)
        linked = identities(request)
        return public(await gateway.admission(),linked)

    @router.put('/api/admin/api2api/admission')
    async def put_admission(request: Request):
        require_admin(request)
        payload = await read_payload(request,{'expected_revision','config'})
        config = payload.get('config')
        if type(payload.get('expected_revision')) is not int or payload['expected_revision']<0 or not isinstance(config,dict):
            raise HTTPException(400,'并发设置必须包含有效版本和配置')
        fields = {'enabled','user_limit','user_limits','queue_limit','user_queue_limit','wait_ms','pools'}
        if set(config)!=fields or not isinstance(config.get('user_limits'),dict):
            raise HTTPException(400,'并发设置字段无效')
        if type(config['enabled']) is not bool or any(type(config[name]) is not int for name in ('user_limit','queue_limit','user_queue_limit','wait_ms')):
            raise HTTPException(400,'并发上限和排队参数须为整数')
        linked = identities(request)
        remote_for = {account['id']:remote for remote,account in linked.items()}
        if any(user_id not in remote_for or type(limit) is not int or not 0<=limit<=1000 for user_id,limit in config['user_limits'].items()):
            raise HTTPException(400,'用户上限须属于当前已关联的网站账户，范围为 0–1000；0 表示不限制')
        current = await gateway.admission()
        overrides = {remote:limit for remote,limit in (current['config'].get('user_limits') or {}).items() if remote not in linked}
        overrides.update({remote_for[user_id]:limit for user_id,limit in config['user_limits'].items()})
        config = {**config,'user_limits':overrides}
        result = await gateway.admission({'expected_revision':payload['expected_revision'],'config':config})
        return public(result,linked)

    app.include_router(router)
