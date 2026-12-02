import unittest
from unittest.mock import AsyncMock, patch

from mailapi_shared.api_operations import ApiOperationsError
from tests.test_api_operations import rule
from tests import test_test_features_http as http_tests


BASE='/api/admin/api2api/operations'


class ApiOperationsHTTPTests(unittest.TestCase):
    def setUp(self):
        http_tests.FinanceFeatureHttpTests.setUp(self)
        self.site.users['finance']={'id':'finance','username':'finance','role':'finance_manager'}
        self.site.users['manager']={'id':'manager','username':'manager','role':'manager'}

    def create(self):
        r=self.client.post(BASE+'/suppliers',json={'name':'测试','kind':'autodl','website':'https://www.autodl.art'})
        self.assertEqual(r.status_code,201,r.text)
        supplier=r.json()['item']
        r=self.client.post(BASE+'/accounts',json={'supplier_id':supplier['id'],'name':'测试采购','billing_group':'discount'})
        self.assertEqual(r.status_code,201,r.text)
        return supplier,r.json()['item']

    def test_finance_role_and_other_users_cannot_manage_suppliers_or_limits(self):
        for role in ('alice-id','finance'):
            for method,path,body in [('GET','',None),('POST','/suppliers',{}),('PUT','/users/alice-id/limits',{}),('POST','/accounts/missing/sync',{})]:
                r=self.client.request(method,BASE+path,headers={'x-test-user':role},json=body)
                self.assertEqual(r.status_code,403,(role,path,r.text))
        self.assertEqual(self.client.get(BASE,headers={'x-test-user':'manager'}).status_code,200)

    def test_admin_workflow_quote_confirmation_limits_and_audit(self):
        supplier,account=self.create()
        rows=[{'model':'safe-model','rule':rule(),'raw':{'price':2}}]
        with patch.object(self.app.state.api_price_sources,'fetch',AsyncMock(return_value=(rows,'https://www.autodl.art/price'))):
            r=self.client.post(BASE+'/accounts/'+account['id']+'/sync')
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()['models'],1)
        r=self.client.get(BASE+'/accounts/'+account['id']+'/prices')
        quote=r.json()['items'][0]
        self.assertFalse(quote['approved'])
        self.assertEqual(self.client.post(BASE+'/prices/'+quote['id']+'/confirm',json={'track':True}).status_code,200)
        payload={'token_limit':1000,'amount_limit':'12.34','revision':0}
        r=self.client.put(BASE+'/users/alice-id/limits',json=payload)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()['amount_limit'],'12.34')
        self.assertEqual(self.client.put(BASE+'/users/alice-id/limits',json=payload).status_code,409)
        self.assertEqual(self.client.get(BASE+'/users/missing/limits').status_code,404)
        with self.store._connect() as db:
            events=db.execute('SELECT actor_id,action FROM api_operations_audit').fetchall()
        self.assertTrue(all(row['actor_id']=='admin-id' for row in events))

    def test_source_error_preserves_price_and_binding_requires_real_gateway_channel(self):
        _,account=self.create()
        self.app.state.api_operations.add_price('admin-id',account['id'],'safe-model',rule(),'manual',approve=True)
        with patch.object(self.app.state.api_price_sources,'fetch',AsyncMock(side_effect=ApiOperationsError('报价暂不可用',502))):
            self.assertEqual(self.client.post(BASE+'/accounts/'+account['id']+'/sync').status_code,502)
        self.assertEqual(len(self.app.state.api_operations.prices(account['id'])),1)
        with patch.object(self.app.state.newapi_gateway,'channels',AsyncMock(return_value=[{'id':1}])):
            self.assertEqual(self.client.put(BASE+'/channels/99/binding',json={'account_id':account['id'],'revision':0}).status_code,404)
            self.assertEqual(self.client.put(BASE+'/channels/1/binding',json={'account_id':account['id'],'revision':0}).status_code,200)

    def test_automatic_sync_requires_explicit_model_tracking_and_does_not_change_manual_override(self):
        _,account=self.create();ops=self.app.state.api_operations
        rows=[{'model':'safe-model','rule':rule(),'raw':{}}]
        ops.import_quotes('admin-id',account['id'],rows,'public-source')
        first=ops.prices(account['id'])[0]
        ops.confirm_price('admin-id',first['id'],track=True)
        rows[0]['rule']=rule('5');ops.import_quotes('system',account['id'],rows,'public-source')
        self.assertEqual(next(p for p in ops.prices(account['id']) if p['current'])['rule']['tiers'][0]['rates']['input'],'5')
        r=self.client.post(BASE+'/accounts/'+account['id']+'/prices',json={'model':'safe-model','rule':rule('3'),'source':'account-specific'})
        self.assertEqual(r.status_code,200,r.text)
        rows[0]['rule']=rule('8');ops.import_quotes('system',account['id'],rows,'public-source')
        self.assertEqual(next(p for p in ops.prices(account['id']) if p['current'])['rule']['tiers'][0]['rates']['input'],'3')
