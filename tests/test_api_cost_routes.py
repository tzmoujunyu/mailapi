import asyncio
import hashlib
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from mailapi_shared.api_operations import ApiOperationsError
from tests import test_newapi_gateway as fixtures
from tests.test_api_operations import rule


BASE='/api/admin/api2api/operations'


class CostRoutesTests(unittest.TestCase):
    setUp=fixtures.GatewayHttpTests.setUp
    create=fixtures.GatewayHttpTests.create

    def enable(self):
        self.app.state.api_cost_ledger.configure('admin','http://127.0.0.1:3001',True,0,'fixture-secret-'+'a'*40)

    def test_metering_activation_permissions_cas_and_rollback(self):
        self.users['finance']={'id':'finance','username':'finance','role':'finance_manager'}
        for user in ('alice','finance'):
            self.assertEqual(self.client.put(BASE+'/metering',headers={'x-test-user':user},json={'enabled':True,'revision':0}).status_code,403)
        native={'version':1,'token_hash':''};calls=[]
        async def bridge(payload=None):
            calls.append(payload)
            if payload:
                self.assertEqual(payload['expected_hash'],native['token_hash']);native['token_hash']=payload['token_hash']
            return dict(native)
        with patch.object(self.app.state.newapi_gateway,'cost_bridge',bridge):
            response=self.client.put(BASE+'/metering',headers={'x-test-user':'admin'},json={'enabled':True,'revision':0})
            self.assertEqual(response.status_code,200,response.text)
            self.assertNotIn('secret',response.text);self.assertNotIn('token_hash',response.text)
            self.assertEqual(self.client.put(BASE+'/metering',headers={'x-test-user':'admin'},json={'enabled':True,'revision':0}).status_code,409)
            previous=native['token_hash']
            with patch.object(self.app.state.api_cost_ledger,'configure',side_effect=ApiOperationsError('模拟保存失败',503)):
                response=self.client.put(BASE+'/metering',headers={'x-test-user':'admin'},json={'enabled':False,'revision':1})
            self.assertEqual(response.status_code,503,response.text);self.assertEqual(native['token_hash'],previous)
            self.assertTrue(self.app.state.api_cost_ledger.settings('http://127.0.0.1:3001')['enabled'])

    def test_relay_uses_trusted_snapshot_private_costs_and_limits_survive_key_delete(self):
        key=self.create();self.enable();ops=self.app.state.api_operations;ledger=self.app.state.api_cost_ledger
        supplier=ops.supplier('admin',{'name':'Purchase','kind':'manual'})
        account=ops.account('admin',{'supplier_id':supplier['id'],'name':'Account'})
        ops.bind('admin','http://127.0.0.1:3001',1,account['id'],0)
        ops.add_price('admin',account['id'],'gpt-4o-mini',rule(),'verified-price',approve=True)
        ops.set_limits('admin','alice',{'token_limit':None,'amount_limit':'1','revision':0})
        seen=[]
        async def upstream(request):
            seen.append(request)
            self.assertNotEqual(request.headers['X-Milvlg-Metering-Proof'],'caller-forgery')
            self.assertEqual(json.loads(request.content)['messages'][0]['content'],'never-store-prompt')
            return httpx.Response(200,json={'usage':{'prompt_tokens':3,'completion_tokens':5,'total_tokens':8}})
        relay=httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        channels=[{'id':1,'status':1,'models':'gpt-4o-mini'}]
        with patch.object(self.app.state.newapi_gateway,'cost_channels',AsyncMock(return_value=channels)),patch('mailapi_shared.test_features.httpx.AsyncClient',return_value=relay):
            response=self.client.post('/v1/chat/completions',headers={'Authorization':'Bearer '+key['api_key'],'X-Milvlg-Metering-Proof':'caller-forgery'},json={'model':'gpt-4o-mini','messages':[{'role':'user','content':'never-store-prompt'}]})
        self.assertEqual(response.status_code,200,response.text)
        pending=ledger.pending('http://127.0.0.1:3001');trace=pending[0]
        row={'id':1,'channel':1,'type':2,'request_id':trace['id'],'user_id':trace['remote_user_id'],'token_id':trace['remote_token_id'],
             'prompt_tokens':3,'completion_tokens':5,'created_at':int(__import__('time').time()),'other':'{}'}
        with patch.object(self.app.state.newapi_gateway,'cost_logs',AsyncMock(return_value=[row])):
            self.client.portal.call(self.app.state.api_cost_settle)
        own=self.client.get('/api/api2api/costs').json()
        self.assertEqual(own['summary']['lifetime']['amount'],'0.000046')
        self.assertEqual(self.client.get('/api/api2api/costs',headers={'x-test-user':'bob'}).json()['records']['items'],[])
        self.assertEqual(self.client.delete('/api/api2api/keys/'+key['id']).status_code,200)
        self.assertEqual(self.client.get('/api/api2api/costs').json()['summary']['lifetime']['tokens'],8)
        with self.store._connect() as db:
            contents=' '.join(row[0] for row in db.execute('SELECT detail_json FROM api_channel_costs'))
        self.assertNotIn('never-store-prompt',contents)
        asyncio.run(relay.aclose())

    def test_channel_update_preserves_credentials_and_checks_revision(self):
        gateway=self.app.state.newapi_gateway
        row={'id':9,'name':'Old','type':14,'base_url':'https://example.com','models':'claude-model','group':'private',
             'status':1,'priority':2,'weight':3,'model_mapping':'{}'}
        calls=[]
        async def native(credential,method,path,**kw):
            calls.append((method,path,kw.get('json')))
            return dict(row) if method=='GET' else None
        payload={k:row[k] for k in ('name','type','base_url','priority','weight')}
        payload.update(models=['claude-model'],model_mapping={},api_key='',revision=gateway.channel_revision(row))
        with patch.object(gateway,'request',native):
            response=self.client.put(BASE+'/channels/9',headers={'x-test-user':'admin'},json=payload)
            self.assertEqual(response.status_code,200,response.text)
            written=calls[-1][2];self.assertEqual(written['group'],'private');self.assertEqual(written['key'],'')
            self.assertNotIn('setting',written);self.assertNotIn('status',written)
            payload['revision']='stale'
            self.assertEqual(self.client.put(BASE+'/channels/9',headers={'x-test-user':'admin'},json=payload).status_code,409)

    def test_activation_recovers_persisted_intent_after_lost_gateway_response(self):
        ledger=self.app.state.api_cost_ledger;origin='http://127.0.0.1:3001';secret='saved-intent-'+'b'*40
        desired=hashlib.sha256(secret.encode()).hexdigest()
        ledger.bridge_intent(origin,{'secret':secret,'expected_hash':'','next_hash':desired,'enabled':True,'revision':0})
        bridge=AsyncMock(return_value={'version':1,'token_hash':desired})
        with patch.object(self.app.state.newapi_gateway,'cost_bridge',bridge):
            response=self.client.put(BASE+'/metering',headers={'x-test-user':'admin'},json={'enabled':True,'revision':0})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(bridge.await_count,1)
        self.assertEqual(ledger.settings(origin,private=True)['secret'],secret)
        self.assertIsNone(ledger.bridge_intent(origin))
