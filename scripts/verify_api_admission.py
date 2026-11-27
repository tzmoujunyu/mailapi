"""Exercise the extended gateway through a disposable website and local upstream.

No production configuration, accounts or model providers are used. Run locally
with uv and pass --binary, --build-info and --output. Failure logs stay private
in the printed temporary directory for diagnosis; successful fixtures are removed.
"""
import argparse
import asyncio
from base64 import b64encode
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import select
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import FastAPI, Request
import uvicorn

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mailapi_shared.credential_crypto import CredentialKeyring
from mailapi_shared.newapi_gateway import NewAPIGateway
from mailapi_shared.newapi_gateway import NewAPIError
from mailapi_shared.test_features import install_test_features


class MockUpstream(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    lock=threading.Lock();seen=[];seen_keys={};gates={};counts={};maximum={};stop=threading.Event()
    def log_message(self,*args):pass
    def handle(self):
        try:super().handle()
        except ConnectionResetError:pass
    def do_POST(self):
        body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        tag=body['messages'][0]['content'];key=self.headers.get('Authorization','').removeprefix('Bearer ')
        group='independent' if key in {'fixture-only-3','fixture-only-4'} else 'shared'
        stream=body.get('stream',False)
        with self.lock:
            self.seen.append(tag);self.seen_keys[tag]=key;self.counts[group]=self.counts.get(group,0)+1
            self.maximum[group]=max(self.maximum.get(group,0),self.counts[group])
        try:
            if tag=='upstream-error':
                raw=b'{"error":{"message":"fixture failure","type":"server_error"}}'
                self.send_response(500);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw);return
            if stream:
                self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Transfer-Encoding','chunked');self.end_headers()
            gate=self.gates.get(tag);end=time.monotonic()+(8 if gate else .04)
            while not self.stop.is_set() and time.monotonic()<end and not (gate and gate.is_set()):
                if stream:
                    event={'id':'fixture','object':'chat.completion.chunk','model':body['model'],'choices':[{'index':0,'delta':{'content':'.'}}]}
                    self.chunk(('data: '+json.dumps(event)+'\n\n').encode())
                elif select.select([self.connection],[],[],0)[0] and self.connection.recv(1,socket.MSG_PEEK)==b'':
                    return
                time.sleep(.025)
            usage={'prompt_tokens':3,'completion_tokens':5,'total_tokens':8}
            if stream:
                self.chunk(('data: '+json.dumps({'id':'fixture','object':'chat.completion.chunk','choices':[],'usage':usage})+'\n\ndata: [DONE]\n\n').encode());self.wfile.write(b'0\r\n\r\n');self.wfile.flush()
            else:
                raw=json.dumps({'id':'fixture','object':'chat.completion','model':body['model'],'choices':[{'index':0,'message':{'role':'assistant','content':'fixture-response'},'finish_reason':'stop'}],'usage':usage}).encode()
                self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        except (BrokenPipeError,ConnectionResetError):pass
        finally:
            with self.lock:self.counts[group]-=1
    def chunk(self,raw):
        self.wfile.write(f'{len(raw):x}\r\n'.encode()+raw+b'\r\n');self.wfile.flush()


def free_port():
    with socket.socket() as sock:sock.bind(('127.0.0.1',0));return sock.getsockname()[1]


async def run(work,engine_port,upstream_port,report,web_port):
    engine_url=f'http://127.0.0.1:{engine_port}'
    users={str(i):{'id':str(i),'username':'fixture'+str(i),'role':'user','status':'active'} for i in range(1,7)}
    users['admin']={'id':'admin','username':'admin','role':'admin','status':'active'}
    key_path=work/'key.json';data=work/'data';data.mkdir()
    key_path.write_text(json.dumps({'environment':'test','namespace':'admission-fixture','active':'one','keys':{'one':b64encode(AESGCM.generate_key(bit_length=256)).decode()}}));key_path.chmod(0o600)
    keyring=CredentialKeyring(key_path,data_dirs=(data,))
    app=FastAPI();app.state.site_accounts=type('Accounts',(),{'get_user':lambda _,uid,**kw:users.get(uid)})()
    @app.middleware('http')
    async def identity(request:Request,call_next):
        request.state.site_user=users.get(request.headers.get('x-fixture-user',''))
        return await call_next(request)
    store=install_test_features(app,Path(__file__).resolve().parents[1]/'mailapi_shared/static',str(data),keyring)
    async with httpx.AsyncClient(base_url=engine_url,trust_env=False,timeout=30) as client:
        for _ in range(150):
            try:
                if (await client.get('/api/setup')).status_code==200:break
            except httpx.HTTPError:pass
            await asyncio.sleep(.1)
        password=secrets.token_urlsafe(32)
        result=await client.post('/api/setup',json={'username':'mgr-fixture','password':password,'confirmPassword':password,'SelfUseModeEnabled':False,'DemoSiteEnabled':False})
        assert result.json()['success'], 'fresh fixture setup failed'
    store.configure_api2api({'engine':'newapi','base_url':engine_url+'/v1','management_username':'mgr-fixture','management_password':password,'enabled':True,'initial_quota':1000000})
    gateway=NewAPIGateway(store);keys={}
    try:
        credential=gateway.management(gateway.config())
        for index,model in enumerate(('gpt-4o-mini','gpt-4o','gpt-3.5-turbo'),1):
            await gateway.request(credential,'POST','/api/channel/',json={'mode':'single','channel':{'type':1,'name':'Fixture '+str(index),'key':'fixture-only-'+str(index),'base_url':f'http://127.0.0.1:{upstream_port}','models':model,'group':'default','setting':'{"pass_through_body_enabled":true}'}})
        for uid in ('1','2','3','4','5','6'):
            keys[uid]=(await gateway.create_key(uid,'Fixture primary'))['api_key']
        keys['alternate']=(await gateway.create_key('1','Fixture alternate'))['api_key']
    finally:await gateway.close()
    server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=web_port,log_level='error',limit_concurrency=128))
    thread=threading.Thread(target=server.run,daemon=True);thread.start()
    try:
        async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{web_port}',trust_env=False,timeout=20,limits=httpx.Limits(max_connections=110,max_keepalive_connections=0)) as client:
            for _ in range(150):
                if server.started:break
                await asyncio.sleep(.05)
            admin={'x-fixture-user':'admin'}
            async def state():
                response=await client.get('/api/admin/api2api/admission',headers=admin);assert response.status_code==200,response.text;return response.json()
            async def wait(condition):
                for _ in range(120):
                    value=await state()
                    if condition(value):return value
                    await asyncio.sleep(.025)
                raise AssertionError('fixture state did not converge')
            async def configure(**changes):
                current=await state();cfg=current['config'];cfg.update(changes)
                response=await client.put('/api/admin/api2api/admission',headers=admin,json={'expected_revision':current['revision'],'config':cfg})
                assert response.status_code==200,response.text;return response.json()
            async def call(uid,tag,model='gpt-4o-mini',stream=False):
                return await client.post('/v1/chat/completions',headers={'Authorization':'Bearer '+keys[uid]},json={'model':model,'messages':[{'role':'user','content':tag}],'stream':stream,'max_tokens':5})
            def block(tag):MockUpstream.gates[tag]=threading.Event()
            def release(tag):MockUpstream.gates[tag].set()
            async def seen(tag):
                for _ in range(120):
                    if tag in MockUpstream.seen:return
                    await asyncio.sleep(.025)
                raise AssertionError('upstream did not receive '+tag)
            pools=[{'id':'shared','name':'Two keys, one account','limit':1,'channels':[1,2]},{'id':'independent','name':'Independent account','limit':1,'channels':[3]}]
            await configure(enabled=True,user_limit=1,user_limits={},queue_limit=20,user_queue_limit=6,wait_ms=5000,pools=pools)
            assert (await client.get('/api/admin/api2api/admission',headers={'x-fixture-user':'1'})).status_code==403
            block('user-hold');a=asyncio.create_task(call('1','user-hold'));await seen('user-hold')
            b=asyncio.create_task(call('alternate','same-user-second-key','gpt-3.5-turbo'));await wait(lambda s:s['waiting']==1)
            assert 'same-user-second-key' not in MockUpstream.seen
            assert (await call('2','independent-progress','gpt-3.5-turbo')).status_code==200
            release('user-hold');assert (await a).status_code==200;assert (await b).status_code==200
            report['per_user_multikey_and_independent_pool']='passed'
            block('pool-hold');a=asyncio.create_task(call('1','pool-hold'));await seen('pool-hold')
            b=asyncio.create_task(call('2','other-upstream-key','gpt-4o'));await wait(lambda s:s['waiting']==1)
            assert 'other-upstream-key' not in MockUpstream.seen
            release('pool-hold');assert (await a).status_code==200;assert (await b).status_code==200
            assert MockUpstream.maximum['shared']==1
            report['shared_budget_across_channels']='passed'
            assert (await call('1','upstream-error')).status_code>=500
            await wait(lambda s:s['active']==0 and s['waiting']==0)
            assert (await call('2','after-upstream-error','gpt-4o')).status_code==200
            report['upstream_error_releases_capacity']='passed'
            block('fair-holder');holder=asyncio.create_task(call('6','fair-holder'));await seen('fair-holder')
            tasks=[]
            for i,(uid,tag) in enumerate([('1','A1'),('alternate','A2'),('1','A3'),('2','B1'),('3','C1')],1):
                tasks.append(asyncio.create_task(call(uid,tag)));await wait(lambda s:s['waiting']==i)
            release('fair-holder');assert (await holder).status_code==200
            assert all(r.status_code==200 for r in await asyncio.gather(*tasks))
            order=[tag for tag in MockUpstream.seen if tag in {'A1','A2','A3','B1','C1'}]
            assert order==['A1','B1','C1','A2','A3'],order
            report['fair_fifo_order']=order
            await configure(queue_limit=2,user_queue_limit=1,wait_ms=200)
            block('queue-holder');holder=asyncio.create_task(call('6','queue-holder'));await seen('queue-holder')
            queued=asyncio.create_task(call('1','queue-A'));await wait(lambda s:s['waiting']==1)
            rejected=await call('alternate','queue-A-overflow');assert rejected.status_code==429 and rejected.headers.get('retry-after')
            queued2=asyncio.create_task(call('2','queue-B'));await wait(lambda s:s['waiting']==2)
            assert (await call('3','queue-global-overflow')).status_code==429
            assert (await queued).status_code==429 and (await queued2).status_code==429
            release('queue-holder');assert (await holder).status_code==200
            report['bounded_queue_and_timeout']='passed'
            await configure(queue_limit=20,user_queue_limit=6,wait_ms=5000)
            block('stream-holder')
            stream=client.stream('POST','/v1/chat/completions',headers={'Authorization':'Bearer '+keys['6']},json={'model':'gpt-4o-mini','messages':[{'role':'user','content':'stream-holder'}],'stream':True,'max_tokens':5})
            response=await stream.__aenter__();assert response.status_code==200
            chunks=response.aiter_bytes()
            chunk=await anext(chunks);assert b'data:' in chunk
            assert (await state())['active']==1
            cancelled=asyncio.create_task(call('1','cancelled-before-upstream'));await wait(lambda s:s['waiting']==1)
            cancelled.cancel()
            try:await cancelled
            except asyncio.CancelledError:pass
            await wait(lambda s:s['waiting']==0)
            assert 'cancelled-before-upstream' not in MockUpstream.seen
            await stream.__aexit__(None,None,None);release('stream-holder');await wait(lambda s:s['active']==0)
            for _ in range(100):
                if not any(MockUpstream.counts.values()):break
                await asyncio.sleep(.025)
            report['stream_occupancy_and_client_disconnect']='passed'
            await configure(user_limit=4,queue_limit=64,user_queue_limit=4,wait_ms=5000,pools=[{**pools[0],'limit':3},{**pools[1],'limit':2}])
            timings=[]
            async def burst(i):
                start=time.perf_counter();response=await call(str(1+i%6),'burst-'+str(i));timings.append((time.perf_counter()-start)*1000);return response.status_code
            statuses=await asyncio.gather(*(burst(i) for i in range(100)))
            assert all(code in {200,429} for code in statuses),statuses
            final=await wait(lambda s:s['active']==0 and s['waiting']==0)
            report['burst_100']={'statuses':{str(code):statuses.count(code) for code in sorted(set(statuses))},'p50_ms':round(statistics.median(timings),1),'p95_ms':round(sorted(timings)[94],1),'max_shared_active':MockUpstream.maximum['shared'],'final_active':final['active'],'final_waiting':final['waiting']}
            assert MockUpstream.maximum['shared']<=3
            # Same-model peers span independent accounts. Private groups and
            # lower priorities must stay idle while all eligible pools fill.
            engine=NewAPIGateway(store)
            try:
                credential=engine.management(engine.config())
                for index,group,priority in ((4,'default',0),(5,'private',0),(6,'default',-1)):
                    await engine.request(credential,'POST','/api/channel/',json={'mode':'single','channel':{'type':1,'name':'Routing fixture '+str(index),'key':'fixture-only-'+str(index),'base_url':f'http://127.0.0.1:{upstream_port}','models':'gpt-4o-mini','group':group,'priority':priority,'setting':'{"pass_through_body_enabled":true}'}})
            finally:await engine.close()
            route_pools=[{'id':'shared','name':'Shared account, two keys','limit':6,'channels':[1,2]},
                         {'id':'independent','name':'Independent account','limit':2,'channels':[3,4]},
                         {'id':'private','name':'Other user group','limit':1,'channels':[5]},
                         {'id':'lower','name':'Lower priority, not automatic overflow','limit':1,'channels':[6]}]
            await configure(user_limit=0,user_limits={},queue_limit=64,user_queue_limit=16,wait_ms=5000,pools=route_pools)
            holders=[]
            for i in range(6):
                tag='borrow-idle-'+str(i);block(tag);holders.append(asyncio.create_task(call('1',tag,'gpt-4o')));await seen(tag)
            assert (await state())['active']==6
            assert (await call('1','borrow-independent')).status_code==200
            assert MockUpstream.seen_keys['borrow-independent']=='fixture-only-4'
            for i in range(6):release('borrow-idle-'+str(i))
            assert all(r.status_code==200 for r in await asyncio.gather(*holders))
            await wait(lambda s:s['active']==s['waiting']==0)
            report['unlimited_user_borrows_idle_capacity']='passed: six running calls plus an independent peer, one user'

            route_pools=[{**pool,'limit':1} for pool in route_pools]
            await configure(pools=route_pools)
            block('route-shared-holder');shared=asyncio.create_task(call('6','route-shared-holder','gpt-4o'));await seen('route-shared-holder')
            assert (await call('1','route-free-peer')).status_code==200
            assert MockUpstream.seen_keys['route-free-peer']=='fixture-only-4'
            block('route-independent-holder');independent=asyncio.create_task(call('5','route-independent-holder','gpt-3.5-turbo'));await seen('route-independent-holder')
            tasks=[]
            for i,(uid,tag) in enumerate((('1','route-A1'),('1','route-A2'),('2','route-B1')),1):
                tasks.append(asyncio.create_task(call(uid,tag)));await wait(lambda s:s['waiting']==i)
            release('route-independent-holder');assert (await independent).status_code==200
            assert all(r.status_code==200 for r in await asyncio.gather(*tasks))
            order=[tag for tag in MockUpstream.seen if tag in {'route-A1','route-A2','route-B1'}]
            assert order==['route-A1','route-B1','route-A2'],order
            assert all(MockUpstream.seen_keys[tag]=='fixture-only-4' for tag in order)
            assert (await state())['pools']['shared']['active']==1
            report['queued_cross_pool_routing_and_fairness']=order

            block('route-independent-again');independent=asyncio.create_task(call('5','route-independent-again','gpt-3.5-turbo'));await seen('route-independent-again')
            await configure(wait_ms=200)
            response=await call('3','no-private-or-lower-priority')
            assert response.status_code==429 and response.headers.get('retry-after')
            assert 'no-private-or-lower-priority' not in MockUpstream.seen
            assert all(key not in {'fixture-only-5','fixture-only-6'} for key in MockUpstream.seen_keys.values())
            release('route-shared-holder');release('route-independent-again')
            assert (await shared).status_code==200 and (await independent).status_code==200
            await wait(lambda s:s['active']==s['waiting']==0)
            report['native_groups_and_priority_preserved']='passed: unrelated free pools were not used'

            await configure(wait_ms=5000,user_queue_limit=64,pools=[{**pool,'limit':3 if pool['id']=='shared' else 2 if pool['id']=='independent' else 1} for pool in route_pools])
            with MockUpstream.lock:MockUpstream.maximum={}
            timings=[]
            statuses=await asyncio.gather(*(burst(i) for i in range(100)))
            assert all(code in {200,429} for code in statuses),statuses
            final=await wait(lambda s:s['active']==s['waiting']==0)
            assert 0<MockUpstream.maximum.get('shared',0)<=3 and 0<MockUpstream.maximum.get('independent',0)<=2
            report['routing_burst_100']={'statuses':{str(code):statuses.count(code) for code in sorted(set(statuses))},'p50_ms':round(statistics.median(timings),1),'p95_ms':round(sorted(timings)[94],1),'max_shared_active':MockUpstream.maximum['shared'],'max_independent_active':MockUpstream.maximum['independent'],'final_active':final['active'],'final_waiting':final['waiting']}
            # The persisted policy is verified after the next engine restart.
            report['persisted_revision']=final['revision']
    finally:
        MockUpstream.stop.set();server.should_exit=True;thread.join(8)


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--binary',type=Path,required=True);parser.add_argument('--build-info',type=Path,required=True);parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    metadata=json.loads(args.build_info.read_text())
    assert metadata['upstream_commit']=='c9c6da2786b6a0912215127e78e28fbc6650c85f'
    assert hashlib.sha256(args.binary.read_bytes()).hexdigest()==metadata['binary_sha256']
    os.umask(0o077);work=Path(tempfile.mkdtemp(prefix='mailapi-admission-verify-'));print('Private fixture:',work,flush=True)
    upstream=ThreadingHTTPServer(('127.0.0.1',0),MockUpstream);threading.Thread(target=upstream.serve_forever,daemon=True).start()
    port,web_port=free_port(),free_port();report={};success=False
    env={k:os.environ[k] for k in ('PATH','HOME','TMPDIR','LANG') if k in os.environ}
    env.update(HOST='127.0.0.1',PORT=str(port),SQLITE_PATH=str(work/'newapi.db'),SESSION_SECRET=secrets.token_urlsafe(48),TRUSTED_PROXIES='none',GIN_MODE='release',CRITICAL_RATE_LIMIT='1000',GLOBAL_API_RATE_LIMIT_ENABLE='false')
    process=subprocess.Popen([str(args.binary.resolve()),'--log-dir',str(work/'logs')],cwd=work,env=env,stdout=(work/'engine.log').open('wb'),stderr=subprocess.STDOUT)
    try:
        asyncio.run(run(work,port,upstream.server_port,report,web_port))
        process.terminate();process.wait(10)
        process=subprocess.Popen([str(args.binary.resolve()),'--log-dir',str(work/'logs')],cwd=work,env=env,stdout=(work/'engine.log').open('ab'),stderr=subprocess.STDOUT)
        # Use the persisted website credentials to read the restarted gateway policy.
        keyring=CredentialKeyring(work/'key.json',data_dirs=(work/'data',))
        from mailapi_shared.test_features import TestFeatureStore
        async def persisted():
            gateway=NewAPIGateway(TestFeatureStore(work/'data',keyring))
            try:
                for _ in range(100):
                    try:
                        state=await gateway.admission();assert state['revision']==report['persisted_revision'];assert state['config']['enabled'];assert state['active']==state['waiting']==0;return
                    except (httpx.HTTPError,NewAPIError):await asyncio.sleep(.1)
                raise AssertionError('Restarted gateway did not restore its policy')
            finally:await gateway.close()
        asyncio.run(persisted());report['restart_persistence']='passed';args.output.write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report),flush=True);success=True
    finally:
        MockUpstream.stop.set()
        if process.poll() is None:process.terminate();process.wait(10)
        upstream.shutdown();upstream.server_close()
        if success:shutil.rmtree(work)


if __name__=='__main__':main()
