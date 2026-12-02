"""Verify internal supplier costs against a disposable native gateway and fake upstream."""
import argparse
import asyncio
from base64 import b64encode
import hashlib
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import FastAPI, Request
import uvicorn

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mailapi_shared.credential_crypto import CredentialKeyring
from mailapi_shared.newapi_gateway import NewAPIGateway
from mailapi_shared.test_features import install_test_features
from scripts.verify_api_admission import MockUpstream, free_port


class Upstream(MockUpstream):
    leaked=False
    def do_POST(self):
        if any(name.lower().startswith('x-milvlg-') for name in self.headers):type(self).leaked=True
        super().do_POST()


async def verify(root,port,upstream,report):
    url=f'http://127.0.0.1:{port}';data=root/'data';data.mkdir()
    key=root/'key.json';key.write_text(json.dumps({'namespace':'cost-fixture','active':'one','keys':{'one':b64encode(AESGCM.generate_key(bit_length=256)).decode()}}));key.chmod(0o600)
    users={name:{'id':name,'username':name,'role':'admin' if name=='admin' else 'user','status':'active'} for name in ('admin','alice','bob')}
    class Site:
        def get_user(self,uid,**kw):return users.get(uid)
        def list_users(self,actor):return list(users.values())
    app=FastAPI();app.state.site_accounts=Site()
    @app.middleware('http')
    async def identity(request:Request,call_next):
        request.state.site_user=users.get(request.headers.get('x-fixture-user','alice'))
        return await call_next(request)
    store=install_test_features(app,Path(__file__).resolve().parents[1]/'mailapi_shared/static',data,CredentialKeyring(key,data_dirs=(data,)))
    password=secrets.token_urlsafe(32)
    async with httpx.AsyncClient(base_url=url,trust_env=False,timeout=20) as client:
        for _ in range(100):
            try:
                if (await client.get('/api/setup')).status_code==200:break
            except httpx.HTTPError:pass
            await asyncio.sleep(.1)
        result=await client.post('/api/setup',json={'username':'cost-fixture','password':password,'confirmPassword':password,'SelfUseModeEnabled':False,'DemoSiteEnabled':False})
        assert result.json()['success'],'fixture setup failed'
    store.configure_api2api({'engine':'newapi','base_url':url+'/v1','management_username':'cost-fixture','management_password':password,'enabled':True,'initial_quota':0})
    gateway=NewAPIGateway(store);credential=gateway.management(gateway.config())
    for identifier in (1,2):
        await gateway.add_channel({'name':f'Synthetic {identifier}','base_url':f'http://127.0.0.1:{upstream}',
                                   'api_key':f'fixture-only-{identifier}','models':['metered-model','unknown-model']})
    native_key=await gateway.create_key('alice','Metered fixture')
    channel=(await gateway.channels())[0]
    await gateway.close()
    ops=app.state.api_operations;ledger=app.state.api_cost_ledger
    supplier=ops.supplier('admin',{'name':'Synthetic supplier','kind':'manual'})
    account=ops.account('admin',{'supplier_id':supplier['id'],'name':'Synthetic purchase'})
    ops.bind('admin',url,1,account['id'],0)
    rule={'mode':'token','tiers':[{'max_input_tokens':None,'rates':{'input':'2','output':'8'}}]}
    ops.add_price('admin',account['id'],'metered-model',rule,'fixture-only-confirmed-price',approve=True)
    web_port=free_port();server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=web_port,log_level='error'))
    thread=threading.Thread(target=server.run,daemon=True);thread.start()
    try:
        for _ in range(100):
            if server.started:break
            await asyncio.sleep(.05)
        async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{web_port}',trust_env=False,timeout=20) as client:
            admin={'x-fixture-user':'admin'};headers={'Authorization':'Bearer '+native_key['api_key']}
            activated=await client.put('/api/admin/api2api/operations/metering',headers=admin,json={'enabled':True,'revision':0})
            assert activated.status_code==200,activated.text
            edited=await client.put('/api/admin/api2api/operations/channels/'+str(channel['id']),headers=admin,
                json={'name':channel['name'],'base_url':channel['base_url'],'models':channel['models'].split(','),'type':1,
                      'model_mapping':{},'priority':0,'weight':1,'api_key':'','revision':channel['revision']})
            assert edited.status_code==200,edited.text
            ops.set_limits('admin','alice',{'token_limit':None,'amount_limit':'1','revision':0})
            async def call(tag,stream=False,model='metered-model'):
                return await client.post('/v1/chat/completions',headers=headers,json={'model':model,'messages':[{'role':'user','content':tag}],'stream':stream,'max_tokens':5})
            async def settled(count):
                for _ in range(100):
                    result=(await client.get('/api/api2api/costs')).json()['records']
                    if result['total']>=count:return result
                    await asyncio.sleep(.1)
                raise AssertionError('settlement did not complete')
            denied=await call('unknown-price-must-not-reach-upstream',model='unknown-model')
            assert denied.status_code==503,denied.text
            assert 'unknown-price-must-not-reach-upstream' not in Upstream.seen
            for index in range(4):
                response=await call('cost-routing-'+str(index),stream=index%2==1)
                assert response.status_code==200,response.text
                if index%2:assert '[DONE]' in response.text
            records=await settled(4)
            assert all(row['channel_id']==1 and row['amount']=='0.000046' and row['total_tokens']==8 for row in records['items']),records
            assert all(Upstream.seen_keys['cost-routing-'+str(i)]=='fixture-only-1' for i in range(4))
            assert not Upstream.leaked,'internal metering credentials leaked upstream'
            assert ledger.summary('alice')['lifetime']['amount']=='0.000184'
            assert ledger.summary('bob')['lifetime']['tokens']==0
            logs=await client.get('/api/api2api/logs')
            assert logs.status_code==200,logs.text
            assert all(row['cost_info']['amount']=='0.000046' for row in logs.json()['items'] if row['request_id'].startswith('mw_'))
            await asyncio.sleep(1.1)  # Exports freeze a completed second, so this includes the final fixture log.
            exported=await client.get('/api/api2api/logs/export?format=csv')
            assert exported.status_code==200,exported.text
            assert 'CNY' in exported.text and '0.000046' in exported.text and 'fixture-only-confirmed-price' in exported.text
            report['stream_nonstream_zero_wallet_and_priced_routing']='passed'
            report['native_channel_edit_and_cny_log_export']='passed'
            report['internal_headers_removed_and_owner_isolation']='passed'
            Upstream.gates['hold-price-snapshot']=threading.Event()
            pending=asyncio.create_task(call('hold-price-snapshot',stream=True))
            for _ in range(100):
                if 'hold-price-snapshot' in Upstream.seen:break
                await asyncio.sleep(.025)
            rule['tiers'][0]['rates']['input']='9';ops.add_price('admin',account['id'],'metered-model',rule,'new-fixture-price',approve=True)
            ops.set_limits('admin','alice',{'token_limit':1,'amount_limit':None,'revision':1})
            blocked=await call('quota-blocked')
            assert blocked.status_code==429,blocked.text
            Upstream.gates['hold-price-snapshot'].set();completed=await pending
            assert completed.status_code==200,completed.text
            records=await settled(5)
            assert all(row['amount']=='0.000046' for row in records['items'])
            before=ledger.summary('alice')['lifetime']
            deleted=await client.delete('/api/api2api/keys/'+native_key['id'])
            assert deleted.status_code==200,deleted.text
            assert ledger.summary('alice')['lifetime']==before
            assert not store.authenticate_api_key(native_key['api_key'])
            report['snapshot_limits_inflight_completion_and_key_deletion']='passed'
            assert (await client.get('/api/admin/api2api/operations',headers={'x-fixture-user':'bob'})).status_code==403
            assert (await client.get('/api/api2api/costs',headers={'x-fixture-user':'bob'})).json()['records']['total']==0
            report['cost_records']=records['total'];report['total_tokens']=before['tokens'];report['supplier_cny']=before['amount']
    finally:
        Upstream.stop.set();server.should_exit=True;thread.join(8)


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--binary',type=Path,required=True);parser.add_argument('--build-info',type=Path,required=True);parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    info=json.loads(args.build_info.read_text());assert hashlib.sha256(args.binary.read_bytes()).hexdigest()==info['binary_sha256']
    os.umask(0o077);root=Path(tempfile.mkdtemp(prefix='mailapi-cost-verify-'));print('Private fixture:',root,flush=True)
    upstream=ThreadingHTTPServer(('127.0.0.1',0),Upstream);threading.Thread(target=upstream.serve_forever,daemon=True).start()
    port=free_port();env={k:os.environ[k] for k in ('PATH','HOME','TMPDIR','LANG') if k in os.environ}
    env.update(HOST='127.0.0.1',PORT=str(port),SQLITE_PATH=str(root/'newapi.db'),SESSION_SECRET=secrets.token_urlsafe(48),TRUSTED_PROXIES='none',GIN_MODE='release',CRITICAL_RATE_LIMIT='1000',GLOBAL_API_RATE_LIMIT_ENABLE='false')
    process=subprocess.Popen([str(args.binary.resolve()),'--log-dir',str(root/'logs')],cwd=root,env=env,stdout=(root/'engine.log').open('wb'),stderr=subprocess.STDOUT)
    success=False
    try:
        report={};asyncio.run(verify(root,port,upstream.server_port,report));args.output.write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report));success=True
    finally:
        if process.poll() is None:process.terminate();process.wait(10)
        Upstream.stop.set();upstream.shutdown();upstream.server_close()
        if success:shutil.rmtree(root)


if __name__=='__main__':main()
