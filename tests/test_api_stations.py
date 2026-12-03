import asyncio
from base64 import b64encode
import copy
import json
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import httpx

from mailapi_shared.credential_crypto import CredentialKeyring
from tests.test_newapi_gateway import EngineFixture
from tests import test_test_features_http as fixtures


BASE='/api/admin/api2api/operations/stations'


class StationEngine(EngineFixture):
    def __init__(self):
        super().__init__();self.channels={};self.next_id=1;self.drop_create=False;self.status_changes=[]
        self.catalogs={};self.directory_calls=[]
        self.admission={'revision':1,'config':{'enabled':False,'pools':[],'user_limit':0,'user_limits':{},'queue_limit':64,'user_queue_limit':4,'wait_ms':5000}}

    async def __call__(self, request):
        path=request.url.path;body=json.loads(request.content) if request.content else {}
        if path.startswith('/api/channel/'):
            assert request.headers.get('authorization')=='Bearer auth-1'
            if '/fetch_models' in path:
                secret=body.get('key') if request.method=='POST' else self.channels[int(path.rsplit('/',1)[-1])]['key']
                self.directory_calls.append((path,body))
                return self.response(self.catalogs.get(secret,['auto-model']))
            if path=='/api/channel/':
                if request.method=='GET':return self.response({'items':list(self.channels.values()),'total':len(self.channels)})
                if request.method=='POST':
                    row={**body['channel'],'id':self.next_id};self.channels[self.next_id]=row;self.next_id+=1
                    if self.drop_create:self.drop_create=False;return httpx.Response(503)
                    return self.response()
                if request.method=='PUT':
                    if 'status' in body:return self.response(success=False)
                    previous=self.channels[body['id']]
                    self.channels[body['id']]={**previous,**body,'key':body.get('key') or previous['key']}
                    return self.response()
            identifier=int(path.split('/')[3])
            if path.endswith('/status'):
                self.status_changes.append((identifier,body['status']));self.channels[identifier]['status']=body['status'];return self.response()
            return self.response(self.channels[identifier])
        if 'milvlg_admission' in path:
            if request.method=='PUT':self.admission={'revision':self.admission['revision']+1,'config':body['config']}
            return self.response(copy.deepcopy(self.admission))
        return await super().__call__(request)


class ApiStationTests(unittest.TestCase):
    def setUp(self):
        fixtures.FinanceFeatureHttpTests.setUp(self)
        key=Path(self.enterContext(tempfile.TemporaryDirectory()))/'key.json'
        key.write_text(json.dumps({'namespace':'station-test','active':'one','keys':{'one':b64encode(AESGCM.generate_key(bit_length=256)).decode()}}));key.chmod(0o600)
        self.store.keyring=CredentialKeyring(key,data_dirs=(self.store.root,))
        self.store.configure_api2api({'engine':'newapi','base_url':'http://127.0.0.1:3001/v1','management_username':'manager','management_password':'management-secret','enabled':True})
        self.engine=StationEngine();client=httpx.AsyncClient(transport=httpx.MockTransport(self.engine),trust_env=False)
        self.addCleanup(lambda:asyncio.run(client.aclose()))
        self.enterContext(patch.object(self.app.state.newapi_gateway,'client',client))
        self.site.users['finance']={'id':'finance','username':'finance','role':'finance_manager'}

    def stations(self):
        r=self.client.get(BASE);self.assertEqual(r.status_code,200,r.text);return r.json()['items']

    def station(self):
        r=self.client.post(BASE,json={'request_id':secrets.token_hex(16),'name':'七七测试','base_url':'https://relay.example/v1'})
        self.assertEqual(r.status_code,201,r.text);return r.json()['id']

    def key(self, station, name='Key 1'):
        current=next(s for s in self.stations() if s['id']==station)
        r=self.client.post(BASE+'/'+station+'/keys',json={'request_id':secrets.token_hex(16),'revision':current['revision'],'name':name,'api_key':'fixture-secret-'+name,'model_ids':[m['id'] for m in current['models']],'enabled':True})
        self.assertEqual(r.status_code,201,r.text);return r.json()['id']

    def model(self, station, keys, name='model-a', base='https://relay.example/v1', **extra):
        current=next(s for s in self.stations() if s['id']==station)
        payload={'request_id':secrets.token_hex(16),'revision':current['revision'],'name':name,'upstream_model':name,'base_url':base,'type':1,'key_ids':keys,'rule':{'mode':'token','tiers':[{'max_input_tokens':None,'rates':{'input':'1','output':'2'}}]},'source':'confirmed supplier page','enabled':True,**extra}
        r=self.client.post(BASE+'/'+station+'/models',json=payload);self.assertEqual(r.status_code,201,r.text)
        return r,payload

    def test_station_key_model_workflow_automatically_binds_and_keeps_secrets_encrypted(self):
        station=self.station();key=self.key(station);r,_=self.model(station,[key])
        self.assertEqual(r.json()['errors'],[])
        channel=next(iter(self.engine.channels.values()))
        self.assertEqual((channel['base_url'],channel['models'],channel['status']),('https://relay.example','model-a',1))
        with self.store._connect() as db:
            account=db.execute('SELECT account_id FROM api_supplier_channels WHERE channel_id=?',(channel['id'],)).fetchone()[0]
        self.assertEqual(self.app.state.api_operations.price_for_account(account,'model-a')['rule']['tiers'][0]['rates']['input'],'1')
        self.assertNotIn('fixture-secret',json.dumps(self.stations()))
        disk=b''.join(p.read_bytes() for p in self.store.root.iterdir() if p.is_file())
        self.assertNotIn(b'fixture-secret',disk)
        self.assertEqual(self.engine.status_changes,[(channel['id'],1)])

    def test_many_keys_and_model_specific_addresses_do_not_share_wrong_credentials(self):
        station=self.station();one=self.key(station,'A');two=self.key(station,'B')
        self.model(station,[one,two]);self.model(station,[two],'model-b','https://other.example/api/v1')
        rows=list(self.engine.channels.values());self.assertEqual(len(rows),3)
        other=next(r for r in rows if r['base_url']=='https://other.example/api')
        self.assertEqual((other['models'],other['key']),('model-b','fixture-secret-B'))

    def test_autodl_key_without_sk_prefix_saves_before_models_and_is_forwarded_unchanged(self):
        response=self.client.post(BASE,json={'request_id':secrets.token_hex(16),'name':'AutoDL','base_url':'https://www.autodl.art/api/v1'})
        self.assertEqual(response.status_code,201,response.text);station=response.json()['id']
        secret='00000000-1234-5678-abcd-000000000000'
        response=self.client.post(BASE+'/'+station+'/keys',json={'request_id':secrets.token_hex(16),'revision':1,
            'name':'AutoDL Key','api_key':secret,'model_ids':[],'enabled':True})
        self.assertEqual(response.status_code,201,response.text);key=response.json()['id']
        self.assertEqual(response.json()['errors'],[]);self.assertEqual(self.engine.channels,{})
        self.assertNotIn(secret,json.dumps(self.stations()))
        self.model(station,[key],base='https://www.autodl.art/api/v1')
        channel=next(iter(self.engine.channels.values()))
        self.assertEqual(channel['key'],secret);self.assertEqual(channel['base_url'],'https://www.autodl.art/api')

    def test_retry_after_create_response_loss_reuses_disabled_channel(self):
        station=self.station();key=self.key(station);self.engine.drop_create=True
        r,payload=self.model(station,[key]);self.assertTrue(r.json()['errors'])
        self.assertEqual(next(iter(self.engine.channels.values()))['status'],2)
        replay=self.client.post(BASE+'/'+station+'/models',json=payload)
        self.assertEqual(replay.status_code,201,replay.text);self.assertEqual(replay.json()['errors'],[])
        self.assertEqual(len(self.engine.channels),1);self.assertEqual(len(self.stations()[0]['models']),1)

    def test_existing_special_protocol_and_prices_survive_adoption_without_gateway_writes(self):
        self.engine.channels[1]={'id':1,'name':'Coding Plan · KIMI','base_url':'kimi-coding-plan','type':25,'key':'old-private-fixture','models':'kimi-for-coding','status':1,'priority':0,'weight':0,'group':'default','model_mapping':'{}','setting':'private protocol fixture'}
        self.engine.next_id=2;before=copy.deepcopy(self.engine.channels)
        station=self.stations()[0];self.assertEqual(station['models'][0]['type'],25)
        self.assertEqual(self.engine.channels,before);self.assertEqual(self.engine.status_changes,[])
        self.assertEqual(self.stations(),self.stations())
        self.assertNotIn('old-private-fixture',json.dumps(self.stations()))
        applied=self.client.post(BASE+'/'+station['id']+'/apply')
        self.assertEqual(applied.json()['errors'],[])
        self.assertEqual(self.engine.channels,before)

    def test_key_can_be_disabled_and_reenabled_without_reentering_the_secret(self):
        station=self.station();key=self.key(station);created,_=self.model(station,[key]);model=created.json()['id']
        for enabled in (False,True):
            row=next(s for s in self.stations() if s['id']==station)
            r=self.client.put(BASE+'/'+station+'/keys/'+key,json={'name':'Key 1','api_key':'','model_ids':[model],'enabled':enabled,'revision':row['revision'],'request_id':secrets.token_hex(16)})
            self.assertEqual(r.json()['errors'],[]);self.assertEqual(next(iter(self.engine.channels.values()))['status'],1 if enabled else 2)
        self.assertEqual(len(self.engine.channels),1)

    def test_replaying_model_save_does_not_duplicate_price_activation(self):
        station=self.station();key=self.key(station);_,payload=self.model(station,[key])
        self.client.post(BASE+'/'+station+'/models',json=payload)
        with self.store._connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM api_supplier_price_activations').fetchone()[0],1)

    def test_existing_bindings_and_historical_prices_are_not_reassigned(self):
        self.engine.channels[1]={'id':1,'name':'Original','key':'old-fixture','base_url':'https://old.example','type':1,'models':'model-old','status':1,'group':'default','priority':0,'weight':1,'model_mapping':'{}'}
        ops=self.app.state.api_operations
        supplier=ops.supplier('admin',{'name':'Original supplier','kind':'manual'})
        account=ops.account('admin',{'supplier_id':supplier['id'],'name':'Original account','billing_group':'original'})
        ops.bind('admin','http://127.0.0.1:3001',1,account['id'],0)
        price=ops.add_price('admin',account['id'],'model-old',{'mode':'request','request_price':'0.1'},'original',approve=True)
        self.stations();self.stations()
        row=ops.price('http://127.0.0.1:3001',1,'model-old')
        self.assertEqual((row['id'],row['account_id']),(price,account['id']))

    def test_stale_revision_other_roles_and_cross_station_keys_are_rejected(self):
        station=self.station();one=self.key(station);other=self.station();foreign=self.key(other)
        current=next(s for s in self.stations() if s['id']==station)
        payload={'request_id':secrets.token_hex(16),'revision':current['revision'],'name':'foreign','base_url':'https://relay.example/v1','type':1,'key_ids':[foreign]}
        self.assertEqual(self.client.post(BASE+'/'+station+'/models',json=payload).status_code,400)
        payload.update(request_id=secrets.token_hex(16),key_ids=[one],revision=0)
        self.assertEqual(self.client.post(BASE+'/'+station+'/models',json=payload).status_code,409)

    def test_ordinary_and_finance_users_cannot_read_or_change_station_keys(self):
        station=self.station()
        for user in ('alice-id','finance'):
            for method,path,payload in [('GET',BASE,None),('POST',BASE+'/'+station+'/keys',{}),('POST',BASE+'/'+station+'/apply',{})]:
                r=self.client.request(method,path,json=payload,headers={'x-test-user':user});self.assertEqual(r.status_code,403)

    def test_unknown_price_is_not_confirmed_as_zero(self):
        station=self.station();key=self.key(station);r,_=self.model(station,[key],rule=None)
        self.assertFalse(r.json()['errors']);self.assertIsNone(self.stations()[0]['models'][0]['price'])

    def test_invalid_station_url_returns_validation_error(self):
        for address in (True,{'url':'https://invalid.example'},'https://[invalid'):
            result=self.client.post(BASE,json={'request_id':secrets.token_hex(16),'name':'Invalid','base_url':address})
            self.assertEqual(result.status_code,400)

    def test_price_adapter_is_detected_from_model_url_without_a_platform_form(self):
        result=self.client.post(BASE,json={'request_id':secrets.token_hex(16),'name':'AutoDL'})
        station=result.json()['id'];key=self.key(station)
        self.model(station,[key],base='https://api.autodl.art/v1')
        self.assertEqual(next(s for s in self.stations() if s['id']==station)['kind'],'autodl')

    def test_key_rotation_updates_every_endpoint_and_preserves_status_separation(self):
        station=self.station();key=self.key(station)
        self.model(station,[key]);self.model(station,[key],'model-b','https://other.example/v1')
        row=self.stations()[0]
        result=self.client.put(BASE+'/'+station+'/keys/'+key,json={'name':'Rotated','api_key':'rotated-fixture-secret','model_ids':[m['id'] for m in row['models']],'enabled':True,'revision':row['revision'],'request_id':secrets.token_hex(16)})
        self.assertEqual(result.json()['errors'],[])
        self.assertEqual(len(self.engine.channels),2)
        self.assertTrue(all(c['key']=='rotated-fixture-secret' and c['status']==1 for c in self.engine.channels.values()))

    def test_new_key_inherits_existing_shared_pool_without_changing_limits(self):
        station=self.station();one=self.key(station);self.model(station,[one])
        original=next(iter(self.engine.channels))
        self.engine.admission['config'].update(enabled=True,pools=[{'id':'station-pool','limit':6,'channels':[original]}])
        config=copy.deepcopy(self.engine.admission['config']);self.key(station,'Second')
        updated=self.engine.admission['config']
        self.assertEqual(updated['pools'][0]['channels'],list(self.engine.channels))
        updated['pools'][0]['channels']=[original]
        self.assertEqual(updated,config)

    def test_missing_shared_budget_keeps_new_connection_disabled_until_retry(self):
        station=self.station();key=self.key(station)
        self.engine.admission['config']['enabled']=True
        result,_=self.model(station,[key]);self.assertTrue(result.json()['errors'])
        channel=next(iter(self.engine.channels));self.assertEqual(self.engine.channels[channel]['status'],2)
        self.engine.admission['config']['pools']=[{'id':'confirmed','limit':6,'channels':[channel]}]
        retried=self.client.post(BASE+'/'+station+'/apply')
        self.assertEqual(retried.json()['errors'],[])
        self.assertEqual((len(self.engine.channels),self.engine.channels[channel]['status']),(1,1))

    def test_bulk_keys_are_atomic_encrypted_deduplicated_and_idempotent(self):
        station=self.station();one=self.key(station)
        current=self.stations()[0]
        payload={'request_id':secrets.token_hex(16),'revision':current['revision'],'model_ids':[],
            'keys':[{'api_key':'fixture-secret-Key 1'},{'api_key':'synthetic-new-bulk-key'},{'api_key':'synthetic-new-bulk-key'}]}
        result=self.client.post(f'{BASE}/{station}/keys/batch',json=payload)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual((result.json()['added'],result.json()['skipped']),(1,2))
        self.assertEqual(result.json()['ids'][0],one)
        revision=self.stations()[0]['revision']
        replay=self.client.post(f'{BASE}/{station}/keys/batch',json=payload)
        self.assertEqual(replay.json(),result.json());self.assertEqual(self.stations()[0]['revision'],revision)
        self.assertEqual(len(self.stations()[0]['keys']),2)
        self.assertNotIn('synthetic-new-bulk-key',str(self.stations()))
        payload['keys'][1]['api_key']='changed-secret'
        self.assertEqual(self.client.post(f'{BASE}/{station}/keys/batch',json=payload).status_code,409)
        bad={'request_id':secrets.token_hex(16),'revision':revision,'model_ids':[],
            'keys':[{'api_key':'must-roll-back'},{'api_key':''}]}
        self.assertEqual(self.client.post(f'{BASE}/{station}/keys/batch',json=bad).status_code,400)
        self.assertEqual((len(self.stations()[0]['keys']),self.stations()[0]['revision']),(2,revision))
        self.assertNotIn(b'synthetic-new-bulk-key',b''.join(p.read_bytes() for p in self.store.root.iterdir() if p.is_file()))

    def test_directory_preview_merges_key_permissions_without_writes_or_inference(self):
        station=self.station();one=self.key(station,'One');two=self.key(station,'Two')
        self.engine.catalogs={'fixture-secret-One':['shared','first'],'fixture-secret-Two':['shared','second']}
        before=self.stations();response=self.client.post(f'{BASE}/{station}/discover',json={'key_ids':[one,two]})
        self.assertEqual(response.status_code,200,response.text);rows={r['upstream_model']:r for r in response.json()['items']}
        self.assertEqual(set(rows),{'shared','first','second'});self.assertEqual(set(rows['shared']['key_ids']),{one,two})
        self.assertEqual(rows['first']['key_ids'],[one]);self.assertFalse(response.json()['inference_tested'])
        self.assertEqual(self.engine.channels,{});self.assertEqual(self.stations(),before)
        self.assertEqual(len(self.engine.directory_calls),2);self.assertNotIn('fixture-secret',response.text)

    def test_legacy_directory_fetch_does_not_extract_or_save_the_gateway_key(self):
        self.engine.channels[1]={'id':1,'name':'Legacy','base_url':'https://legacy.example','type':1,'key':'legacy-private-fixture','models':'existing','status':1}
        self.engine.next_id=2;station=self.stations()[0];key=station['keys'][0]['id']
        response=self.client.post(f"{BASE}/{station['id']}/discover",json={'key_ids':[key]})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.engine.directory_calls[0],('/api/channel/fetch_models/1',{}))
        self.assertFalse(self.stations()[0]['keys'][0]['has_saved_key']);self.assertNotIn('legacy-private-fixture',response.text)

    def test_imported_models_preview_and_bulk_save_preserve_alias_price_status_and_old_keys(self):
        station=self.station();one=self.key(station,'One');two=self.key(station,'Two')
        self.model(station,[one],name='our-alias',upstream_model='existing',enabled=False)
        old=self.stations()[0]['models'][0]
        content=json.dumps({'models':[{'id':'existing','base_url':'https://new.example/v1'},{'id':'new-model'}]})
        response=self.client.post(f'{BASE}/{station}/discover',json={'key_ids':[two],'content':content})
        self.assertEqual(response.status_code,200,response.text);preview=response.json()
        self.assertEqual(preview['items'][0]['state'],'changed')
        models=[{key:r[key] for key in ('name','upstream_model','base_url','type','key_ids','source','existing_id')} for r in preview['items']]
        models[0]['rule']={'mode':'request','request_price':'999'}
        models[1]['rule']={'mode':'request','request_price':'0.2'}
        payload={'request_id':secrets.token_hex(16),'revision':preview['revision'],'key_ids':[two],'models':models,'accept_prices':True}
        saved=self.client.post(f'{BASE}/{station}/models/batch',json=payload)
        self.assertEqual(saved.status_code,200,saved.text);self.assertEqual(saved.json()['added'],1)
        rows={r['upstream_model']:r for r in self.stations()[0]['models']}
        kept=rows['existing'];self.assertEqual((kept['name'],kept['base_url'],kept['enabled']),(old['name'],old['base_url'],0))
        self.assertEqual(set(kept['key_ids']),{one,two});self.assertEqual(kept['price'],old['price'])
        self.assertEqual(rows['new-model']['price']['rule']['request_price'],'0.2')
        self.assertEqual(len(self.engine.channels),1)
        with self.store._connect() as db:activations=db.execute('SELECT COUNT(*) FROM api_supplier_price_activations').fetchone()[0]
        self.assertEqual(self.client.post(f'{BASE}/{station}/models/batch',json=payload).json(),saved.json())
        with self.store._connect() as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM api_supplier_price_activations').fetchone()[0],activations)
        fresh=self.stations()[0];models=[{**models[0],'update_existing':True}]
        payload.update(request_id=secrets.token_hex(16),revision=fresh['revision'],models=models)
        self.assertEqual(self.client.post(f'{BASE}/{station}/models/batch',json=payload).status_code,200)
        changed=next(m for m in self.stations()[0]['models'] if m['upstream_model']=='existing')
        self.assertEqual(changed['base_url'],'https://new.example/v1');self.assertEqual(changed['price'],old['price'])

    def test_bulk_models_rollback_invalid_rows_and_preserve_unknown_prices(self):
        station=self.station();key=self.key(station);before=self.stations()[0]
        row={'upstream_model':'good','name':'good','base_url':'https://relay.example/v1','type':1}
        payload={'request_id':secrets.token_hex(16),'revision':before['revision'],'key_ids':[key],'models':[row,{**row,'upstream_model':'bad','base_url':'http://outside.example'}]}
        self.assertEqual(self.client.post(f'{BASE}/{station}/models/batch',json=payload).status_code,400)
        self.assertEqual(self.stations()[0],before);self.assertEqual(self.engine.channels,{})
        payload.update(request_id=secrets.token_hex(16),models=[row,row],accept_prices=True)
        response=self.client.post(f'{BASE}/{station}/models/batch',json=payload)
        self.assertEqual(response.status_code,200,response.text);self.assertEqual(response.json()['added'],1)
        self.assertIsNone(self.stations()[0]['models'][0]['price'])
        self.assertEqual((len(self.stations()[0]['models']),len(self.engine.channels)),(1,1))

    def test_autodl_public_directory_maps_protocols_without_claiming_key_access_or_unselected_prices(self):
        station=self.client.post(BASE,json={'request_id':secrets.token_hex(16),'name':'AutoDL','base_url':'https://www.autodl.art'}).json()['id']
        key=self.key(station)
        self.engine.catalogs['fixture-secret-Key 1']=[]
        class Sources:
            async def fetch(self,account,**kwargs):
                return [{'model':name,'raw':{'status':'enabled'},'rule':{'mode':'request','request_price':'1'}} for name in ['claude-fixture','gemini-fixture','gpt-fixture','sora-video']], 'public-'+account['billing_group']
            async def close(self):pass
        with patch('mailapi_shared.api_stations.PriceSources',Sources):
            r=self.client.post(f'{BASE}/{station}/discover',json={'key_ids':[key]})
            self.assertEqual(r.status_code,200,r.text);rows={m['upstream_model']:m for m in r.json()['items']}
            self.assertEqual(len(rows),4);self.assertEqual(rows['claude-fixture']['type'],14)
            self.assertEqual(rows['gemini-fixture']['base_url'],'https://www.autodl.art/api/v1/gemini')
            self.assertFalse(rows['sora-video']['supported']);self.assertTrue(all(m['rule'] is None for m in rows.values()))
            self.assertTrue(r.json()['warnings']);self.assertEqual(len(self.engine.directory_calls),1)
            priced=self.client.post(f'{BASE}/{station}/discover',json={'key_ids':[key],'billing_group':'discount'})
            self.assertEqual(priced.json()['items'][0]['rule']['request_price'],'1')
            self.engine.catalogs['fixture-secret-Key 1']=['claude-fixture','gemini-fixture','gpt-private']
            scoped=self.client.post(f'{BASE}/{station}/discover',json={'key_ids':[key]})
            self.assertEqual({m['upstream_model'] for m in scoped.json()['items']},{'claude-fixture','gemini-fixture','gpt-private'})
            self.assertEqual({m['type'] for m in scoped.json()['items']},{1,14,24})

    def test_new_batch_and_discovery_permissions_revisions_and_station_boundaries(self):
        station=self.station();key=self.key(station);other=self.station();foreign=self.key(other)
        for user in ('alice-id','finance'):
            for suffix in ('discover','keys/batch','models/batch'):
                self.assertEqual(self.client.post(f'{BASE}/{station}/{suffix}',json={},headers={'x-test-user':user}).status_code,403)
        self.assertEqual(self.client.post(f'{BASE}/{station}/discover',json={'key_ids':[foreign]}).status_code,400)
        self.assertEqual(self.client.post(f'{BASE}/{station}/keys/batch',json={'request_id':secrets.token_hex(16),'revision':0,'keys':[{'api_key':'stale'}]}).status_code,409)
        preview=self.client.post(f'{BASE}/{station}/discover',json={'key_ids':[key],'content':'one\ntwo'}).json()
        payload={'request_id':secrets.token_hex(16),'revision':preview['revision'],'key_ids':[foreign],
                 'models':[{'upstream_model':'one','base_url':'https://relay.example/v1'}]}
        self.assertEqual(self.client.post(f'{BASE}/{station}/models/batch',json=payload).status_code,400)

    def test_protocol_routes_enable_conversion_while_plain_openai_preserves_passthrough(self):
        station=self.station();key=self.key(station)
        for adapter,name in [(1,'openai'),(14,'claude'),(24,'gemini')]:
            self.model(station,[key],name=name,base=f'https://relay.example/{name}/v1',type=adapter)
        channels={row['type']:row for row in self.engine.channels.values()}
        self.assertTrue(json.loads(channels[1]['setting'])['pass_through_body_enabled'])
        for adapter in (14,24):self.assertFalse(json.loads(channels[adapter]['setting'])['pass_through_body_enabled'])
        broken=channels[24];broken['setting']=json.dumps({'pass_through_body_enabled':True,'preserve_this':True})
        self.engine.channels[broken['id']]=broken
        self.client.post(f'{BASE}/{station}/apply')
        fixed=json.loads(self.engine.channels[broken['id']]['setting'])
        self.assertEqual(fixed,{'pass_through_body_enabled':False,'preserve_this':True})

    def test_batch_quotes_remain_pending_until_explicitly_confirmed_and_are_deduplicated(self):
        station=self.station();key=self.key(station)
        payload={'request_id':secrets.token_hex(16),'revision':self.stations()[0]['revision'],'key_ids':[key],
            'models':[{'upstream_model':'quoted','base_url':'https://relay.example/v1','rule':{'mode':'request','request_price':'0.1'},'source':'public source'}]}
        result=self.client.post(f'{BASE}/{station}/models/batch',json=payload)
        self.assertEqual(result.status_code,200,result.text);self.assertIsNone(self.stations()[0]['models'][0]['price'])
        self.client.post(f'{BASE}/{station}/models/batch',json=payload)
        with self.store._connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM api_supplier_prices').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM api_supplier_price_activations').fetchone()[0],0)
