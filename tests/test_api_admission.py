from copy import deepcopy
import json
import unittest

import httpx

from tests import test_newapi_gateway as gateway_tests


class AdmissionHttpTests(unittest.TestCase):
    setUp = gateway_tests.GatewayHttpTests.setUp
    create = gateway_tests.GatewayHttpTests.create

    def prepare(self):
        self.create('alice')
        origin = self.app.state.newapi_gateway.config()['base_url'][:-3]
        identity = self.store.gateway_user(origin,'alice',create=False)
        self.remote = str(identity['remote_id'])
        self.document = {'revision':2,'config':{'enabled':True,'user_limit':4,'queue_limit':64,
            'user_queue_limit':4,'wait_ms':5000,'pools':[{'id':'shared','name':'Shared','limit':8,'channels':[1,2]}],
            'user_limits':{self.remote:2,'99999':3}},'active':1,'waiting':2,
            'users':{self.remote:{'active':1,'waiting':2}},'pools':{'shared':{'active':1,'waiting':2}},
            'counters':{'admitted':1,'rejected':0,'timeouts':0,'cancelled':0,'wait_ms':0,'max_wait_ms':0}}
        self.saved=[];self.status=200
        original=self.engine.__call__
        async def engine(request):
            if request.url.path=='/api/option/milvlg_admission':
                self.assertEqual(request.headers['authorization'],'Bearer auth-1')
                if self.status!=200:return httpx.Response(self.status,json={'success':False,'message':'private native diagnostic'})
                if request.method=='PUT':
                    payload=json.loads(request.content)
                    if payload['expected_revision']!=self.document['revision']:
                        return httpx.Response(409,json={'success':False})
                    self.saved.append(payload);self.document['config']=payload['config'];self.document['revision']+=1
                return self.engine.response(deepcopy(self.document))
            return await original(request)
        self.app.state.newapi_gateway.client=httpx.AsyncClient(transport=httpx.MockTransport(engine))

    def test_admin_only_and_current_site_identity_mapping(self):
        self.prepare()
        self.assertEqual(self.client.get('/api/admin/api2api/admission').status_code,403)
        self.assertEqual(self.client.get('/api/admin/api2api/admission',headers={'x-test-user':'anonymous'}).status_code,401)
        response=self.client.get('/api/admin/api2api/admission',headers={'x-test-user':'admin'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['config']['user_limits'],{'alice':2})
        self.assertEqual(response.json()['users'][0]['id'],'alice')
        self.assertNotIn('99999',response.text)
        self.assertIn('no-store',response.headers['cache-control'])

    def test_save_preserves_unmanaged_native_users_and_checks_revision(self):
        self.prepare()
        current=self.client.get('/api/admin/api2api/admission',headers={'x-test-user':'admin'}).json()
        config=current['config'];config['user_limits']={'alice':5};config['queue_limit']=10
        response=self.client.put('/api/admin/api2api/admission',headers={'x-test-user':'admin'},json={'expected_revision':2,'config':config})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.saved[0]['config']['user_limits'],{self.remote:5,'99999':3})
        self.assertEqual(response.json()['config']['user_limits'],{'alice':5})
        self.assertEqual(self.client.put('/api/admin/api2api/admission',headers={'x-test-user':'admin'},json={'expected_revision':2,'config':config}).status_code,409)

    def test_invalid_types_foreign_users_and_unexpected_fields_cannot_be_saved(self):
        self.prepare()
        base=self.client.get('/api/admin/api2api/admission',headers={'x-test-user':'admin'}).json()['config']
        for change in ({'user_limits':{'bob':2}},{'user_limits':{'alice':True}},{'user_limits':{'alice':-1}},{'user_limit':True},{'enabled':'true'},{'unexpected':1}):
            with self.subTest(change=change):
                response=self.client.put('/api/admin/api2api/admission',headers={'x-test-user':'admin'},json={'expected_revision':2,'config':{**base,**change}})
                self.assertEqual(response.status_code,400,response.text)
        self.assertEqual(self.saved,[])

    def test_zero_default_and_personal_override_mean_no_concurrency_cap(self):
        self.prepare()
        config=self.client.get('/api/admin/api2api/admission',headers={'x-test-user':'admin'}).json()['config']
        config.update(user_limit=0,user_limits={'alice':0})
        response=self.client.put('/api/admin/api2api/admission',headers={'x-test-user':'admin'},json={'expected_revision':2,'config':config})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.saved[0]['config']['user_limit'],0)
        self.assertEqual(self.saved[0]['config']['user_limits'][self.remote],0)

    def test_unsupported_or_failed_extension_does_not_disclose_native_diagnostics(self):
        self.prepare()
        for status,want in ((404,503),(409,409),(500,503),(400,400)):
            self.status=status
            response=self.client.get('/api/admin/api2api/admission',headers={'x-test-user':'admin'})
            self.assertEqual(response.status_code,want)
            self.assertNotIn('private native diagnostic',response.text)

    def test_channels_for_pool_assignment_load_all_pages_without_credentials(self):
        original=self.engine.__call__
        async def engine(request):
            if request.url.path=='/api/channel/':
                self.assertEqual(request.url.params['page_size'],'100')
                page=int(request.url.params['p']);ids=range(1,101) if page==1 else range(101,106)
                return self.engine.response({'items':[{'id':i,'name':'Channel '+str(i),'key':'secret'} for i in ids],'total':105})
            return await original(request)
        self.app.state.newapi_gateway.client=httpx.AsyncClient(transport=httpx.MockTransport(engine))
        response=self.client.get('/api/admin/api2api/channels',headers={'x-test-user':'admin'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(len(response.json()['items']),105)
        self.assertNotIn('secret',response.text)
