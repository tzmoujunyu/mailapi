"""Exercise station administration against an isolated native gateway and fake upstream."""
import asyncio
from base64 import b64encode
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import secrets
import sys
import threading

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import FastAPI, Request
import uvicorn

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from mailapi_shared.credential_crypto import CredentialKeyring
from mailapi_shared.test_features import install_test_features
from scripts import verify_api_costs as harness
from scripts.verify_api_admission import free_port


class Upstream(BaseHTTPRequestHandler):
    seen={};stop=threading.Event()
    def log_message(self,*args):pass
    def do_POST(self):
        body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        tag=body['messages'][0]['content']
        self.seen[tag]={'model':body['model'],'path':self.path,'key':self.headers.get('Authorization')}
        usage={'prompt_tokens':3,'completion_tokens':5,'total_tokens':8}
        result={'id':'synthetic','object':'chat.completion','model':body['model'],'choices':[{'index':0,'message':{'role':'assistant','content':'OK'},'finish_reason':'stop'}],'usage':usage}
        stream=body.get('stream',False)
        raw=('data: '+json.dumps(result)+'\n\ndata: [DONE]\n\n').encode() if stream else json.dumps(result).encode()
        self.send_response(200);self.send_header('Content-Type','text/event-stream' if stream else 'application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)


async def verify(root,port,upstream,report):
    url=f'http://127.0.0.1:{port}';data=root/'data';data.mkdir()
    key=root/'key.json';key.write_text(json.dumps({'namespace':'station-fixture','active':'one','keys':{'one':b64encode(AESGCM.generate_key(bit_length=256)).decode()}}));key.chmod(0o600)
    users={name:{'id':name,'username':name,'role':'admin' if name=='admin' else 'user','status':'active'} for name in ('admin','alice','bob')}
    class Site:
        def get_user(self,uid,**kw):return users.get(uid)
        def list_users(self,actor):return list(users.values())
    app=FastAPI();app.state.site_accounts=Site()
    @app.middleware('http')
    async def user(request:Request,call_next):
        request.state.site_user=users.get(request.headers.get('x-fixture-user','alice'))
        return await call_next(request)
    store=install_test_features(app,Path(__file__).resolve().parents[1]/'mailapi_shared/static',data,CredentialKeyring(key,data_dirs=(data,)))
    password=secrets.token_urlsafe(32)
    async with httpx.AsyncClient(base_url=url,trust_env=False,timeout=20) as engine:
        for _ in range(100):
            try:
                if (await engine.get('/api/setup')).status_code==200:break
            except httpx.HTTPError:pass
            await asyncio.sleep(.1)
        r=await engine.post('/api/setup',json={'username':'station-test','password':password,'confirmPassword':password,'SelfUseModeEnabled':False,'DemoSiteEnabled':False})
        assert r.json()['success'],r.json().get('message','native setup failed')
    store.configure_api2api({'engine':'newapi','base_url':url+'/v1','management_username':'station-test','management_password':password,'enabled':True,'initial_quota':0})
    gateway=app.state.newapi_gateway
    native_key=await gateway.create_key('alice','Station workflow fixture')
    web_port=free_port();server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=web_port,log_level='error'))
    thread=threading.Thread(target=server.run,daemon=True);thread.start()
    try:
        for _ in range(100):
            if server.started:break
            await asyncio.sleep(.05)
        async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{web_port}',trust_env=False,timeout=25) as client:
            admin={'x-fixture-user':'admin'};base='/api/admin/api2api/operations/stations'
            async def write(method,path,payload):
                r=await client.request(method,path,headers=admin,json=payload)
                assert r.status_code in (200,201),r.text
                result=r.json();assert not result.get('errors'),result.get('errors');return result
            async def current():
                r=await client.get(base,headers=admin);assert r.status_code==200,r.text
                return r.json()['items'][0]
            await write('PUT','/api/admin/api2api/operations/metering',{'enabled':True,'revision':0})
            station=(await write('POST',base,{'request_id':secrets.token_hex(16),'name':'Synthetic station','base_url':f'http://127.0.0.1:{upstream}/v1'}))['id']
            keys=[]
            for index in (1,2):
                row=await current()
                result=await write('POST',base+'/'+station+'/keys',{'request_id':secrets.token_hex(16),'revision':row['revision'],'name':'Key '+str(index),'api_key':'fixture-station-'+str(index),'model_ids':[],'enabled':True})
                keys.append(result['id'])
            rule={'mode':'token','tiers':[{'max_input_tokens':None,'rates':{'input':'2','output':'8'}}]}
            model_ids=[]
            for name,address,selected in [('metered-model',f'http://127.0.0.1:{upstream}/v1',[keys[0]]),('mapped-model',f'http://127.0.0.1:{upstream}/alternate/v1',[keys[1]])]:
                row=await current()
                result=await write('POST',base+'/'+station+'/models',{'request_id':secrets.token_hex(16),'revision':row['revision'],'name':name,'upstream_model':'metered-model','base_url':address,'type':1,'key_ids':selected,'rule':rule,'source':'synthetic-only','enabled':True})
                model_ids.append(result['id'])
            row=await current();assert len(row['keys'])==2 and len(row['models'])==2
            assert 'fixture-station-' not in json.dumps(row),'station read leaked a key'
            headers={'Authorization':'Bearer '+native_key['api_key']}
            async def call(tag,model,stream=False):
                r=await client.post('/api/v1/chat/completions',headers=headers,json={'model':model,'messages':[{'role':'user','content':tag}],'stream':stream})
                assert r.status_code==200,r.text;return r
            await call('station-first','metered-model')
            response=await call('station-second','mapped-model',True);assert '[DONE]' in response.text
            assert Upstream.seen['station-first']['key']=='Bearer fixture-station-1'
            assert Upstream.seen['station-second']=={'model':'metered-model','path':'/alternate/v1/chat/completions','key':'Bearer fixture-station-2'},Upstream.seen['station-second']
            row=await current()
            await write('PUT',base+'/'+station+'/keys/'+keys[0],{'request_id':secrets.token_hex(16),'revision':row['revision'],'name':'Key 1','api_key':'','model_ids':[model_ids[0]],'enabled':False})
            denied=await client.post('/api/v1/chat/completions',headers=headers,json={'model':'metered-model','messages':[{'role':'user','content':'must-not-arrive'}]})
            assert denied.status_code>=400 and 'must-not-arrive' not in Upstream.seen
            await call('station-third','mapped-model')
            for _ in range(100):
                costs=(await client.get('/api/api2api/costs')).json()['records']
                if costs['total']==3:break
                await asyncio.sleep(.1)
            assert costs['total']==3 and all(r['amount']=='0.000046' for r in costs['items']),costs
            assert (await client.get(base)).status_code==403
            report.update(station_keys_models_and_automatic_binding='passed',native_endpoint_mapping_and_streaming='passed',key_stop_and_remaining_key_routing='passed',supplier_cost_and_secret_boundaries='passed',calls=3,total_tokens=24,amount='0.000138')
    finally:
        server.should_exit=True;thread.join(8)


if __name__=='__main__':
    harness.Upstream=Upstream;harness.verify=verify;harness.main()
