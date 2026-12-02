from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from mailapi_shared.api_operations import ApiOperations, ApiOperationsError, amount, calculate, month_window, normalize_rule
from mailapi_shared.test_features import TestFeatureStore


def rule(price='2'):
    return {'mode':'token','tiers':[{'max_input_tokens':None,'rates':{'input':price,'output':'8','cache_read':'0.2'}}]}


class ApiOperationsTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store=TestFeatureStore(self.root,None)
        self.ops=ApiOperations(self.store)
        self.supplier=self.ops.supplier('admin',{'name':'测试来源','kind':'manual','website':'https://example.com'})
        self.account=self.ops.account('admin',{'supplier_id':self.supplier['id'],'name':'内部采购','billing_group':'standard'})
        self.ops.bind('admin','http://engine',1,self.account['id'],0)

    def test_supplier_account_binding_and_limits_survive_reopen(self):
        self.ops.set_limits('admin','alice',{'token_limit':1000,'amount_limit':'12.345678901','revision':0})
        reopened=ApiOperations(TestFeatureStore(self.root,None))
        self.assertEqual(reopened.overview('http://engine')['bindings'][0]['account_id'],self.account['id'])
        self.assertEqual(reopened.overview('http://other')['bindings'],[])
        self.assertEqual(reopened.limits('alice')['amount_limit'],'12.345678901')
        self.assertIsNone(reopened.limits('bob')['amount_limit'])

    def test_stale_edits_and_simultaneous_edits_do_not_silently_overwrite(self):
        payload={'token_limit':10,'amount_limit':None,'revision':0}
        def save(_):
            try:self.ops.set_limits('admin','alice',payload);return 200
            except ApiOperationsError as e:return e.status_code
        with ThreadPoolExecutor(max_workers=2) as pool:self.assertEqual(sorted(pool.map(save,range(2))),[200,409])
        with self.assertRaises(ApiOperationsError):self.ops.bind('admin','http://engine',1,self.account['id'],0)

    def test_prices_need_confirmation_and_history_is_immutable(self):
        account=self.account['id']
        first=self.ops.add_price('admin',account,'test-model',rule(),'https://example.com/prices')
        self.assertIsNone(self.ops.price('http://engine',1,'test-model'))
        self.ops.add_price('admin',account,'test-model',rule(),'https://example.com/prices',approve=True)
        captured=self.ops.price('http://engine',1,'test-model')
        self.assertEqual(captured['id'],first)
        second=self.ops.add_price('admin',account,'test-model',rule('5'),'https://example.com/prices',approve=True)
        self.assertNotEqual(first,second)
        self.assertEqual(captured['rule']['tiers'][0]['rates']['input'],'2')
        self.assertEqual(self.ops.price('http://engine',1,'test-model')['id'],second)
        self.ops.add_price('admin',account,'test-model',rule(),'https://example.com/prices',approve=True)
        self.assertEqual(self.ops.price('http://engine',1,'test-model')['id'],first)
        self.assertEqual(len(self.ops.prices(account)),2)
        with self.assertRaises(ApiOperationsError):
            self.ops.account('admin',{'supplier_id':self.supplier['id'],'name':'内部采购','billing_group':'member','revision':1},account)

    def test_yuan_token_cache_and_tier_accounting(self):
        price=normalize_rule(rule())
        self.assertEqual(amount(calculate(price,{'input':1_000_000,'output':500_000,'cache_read':100_000})),'6.02')
        self.assertIsNone(calculate(price,{'input':1,'cache_write_5m':1}))
        tiers=normalize_rule({'mode':'token','tiers':[{'max_input_tokens':32000,'rates':{'input':'1','output':'2'}},
             {'max_input_tokens':128000,'rates':{'input':'4','output':'8'}}]})
        self.assertEqual(amount(calculate(tiers,{'input':100000,'output':1000})),'0.408')
        self.assertIsNone(calculate(tiers,{'input':128001}))
        self.assertIsNone(calculate(normalize_rule({'mode':'subscription'}),{}))

    def test_month_reset_uses_beijing_and_handles_year_boundary(self):
        self.assertEqual(month_window(datetime(2026,12,31,16,tzinfo=timezone.utc)),
                         ('2026-12-31T16:00:00.000000Z','2027-01-31T16:00:00.000000Z'))

    def test_invalid_money_rules_and_unknown_fields_are_rejected(self):
        for value in ('NaN','Infinity',-1,True):
            with self.subTest(value=value),self.assertRaises(ApiOperationsError):normalize_rule(rule(value))
        with self.assertRaises(ApiOperationsError):normalize_rule({'mode':'eval','expression':'arbitrary()'})
        with self.assertRaises(ApiOperationsError):self.ops.set_limits('admin','alice',{'token_limit':-1,'amount_limit':None,'revision':0})
        with self.assertRaises(ApiOperationsError):self.ops.supplier('admin',{'name':'x','kind':'manual','website':'https://secret:password@example.com'})
        with self.assertRaises(ApiOperationsError):self.ops.account('admin',{'supplier_id':self.supplier['id'],'name':'No public source','sync_enabled':True})
