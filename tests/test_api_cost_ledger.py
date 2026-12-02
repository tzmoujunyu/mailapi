from base64 import b64encode
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from mailapi_shared.api_cost_ledger import CostLedger, normalized_usage
from mailapi_shared.api_operations import ApiOperations, ApiOperationsError
from mailapi_shared.credential_crypto import CredentialKeyring
from mailapi_shared.test_features import TestFeatureStore
from tests.test_api_operations import rule


class CostLedgerTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        key=self.root/'key.json'
        key.write_text(json.dumps({'namespace':'cost-test','active':'one','keys':{'one':b64encode(AESGCM.generate_key(bit_length=256)).decode()}}));key.chmod(0o600)
        self.store=TestFeatureStore(self.root/'data',CredentialKeyring(key,data_dirs=(self.root/'data',)))
        self.ops=ApiOperations(self.store);self.ledger=CostLedger(self.ops)
        supplier=self.ops.supplier('admin',{'name':'Fixture','kind':'manual'})
        self.account=self.ops.account('admin',{'supplier_id':supplier['id'],'name':'采购'})
        self.ops.bind('admin','http://engine',1,self.account['id'],0)
        self.ops.add_price('admin',self.account['id'],'model',rule(),'supplier-page',approve=True)
        self.ledger.configure('admin','http://engine',True,0,'test-secret-'+'x'*40)
        self.key={'user_id':'alice','id':'key-a','remote_id':7}
        self.channels=[{'id':1,'status':1,'models':'model','model_mapping':''}]

    def begin(self,key=None,channels=None):
        return self.ledger.begin(key or self.key,'http://engine','model',self.channels if channels is None else channels,2)

    def row(self,trace,identifier=10,**fields):
        return {'id':identifier,'channel':1,'user_id':2,'token_id':7,'request_id':trace['id'],'type':2,
                'prompt_tokens':1000000,'completion_tokens':500000,'created_at':int(datetime.now(timezone.utc).timestamp()),'other':'{}',**fields}

    def test_price_snapshot_deduplication_and_key_independent_lifetime(self):
        trace=self.begin();self.ledger.finish(trace['id'],200)
        self.ops.add_price('admin',self.account['id'],'model',rule('9'),'new-price',approve=True)
        self.assertEqual(self.ledger.ingest(trace['id'],[self.row(trace)]),1)
        self.assertEqual(self.ledger.ingest(trace['id'],[self.row(trace)]),0)
        self.assertEqual(self.ledger.summary('alice')['lifetime']['amount'],'6')
        self.assertEqual(self.ledger.page('alice')['items'][0]['source'],'supplier-page')
        self.assertEqual(self.ledger.page('bob')['total'],0)
        self.assertEqual(CostLedger(ApiOperations(TestFeatureStore(self.store.root,self.store.keyring))).summary('alice')['lifetime']['tokens'],1500000)
        self.assertNotIn('test-secret-',b''.join(p.read_bytes() for p in self.store.root.iterdir() if p.is_file()).decode(errors='ignore'))

    def test_dual_limits_stop_new_requests_but_existing_can_finish(self):
        self.ops.set_limits('admin','alice',{'token_limit':1,'amount_limit':'10','revision':0})
        first,second=self.begin(),self.begin()
        self.ledger.finish(first['id'],200);self.ledger.ingest(first['id'],[self.row(first)])
        with self.assertRaises(ApiOperationsError) as failure:self.begin()
        self.assertEqual(failure.exception.status_code,429)
        self.ledger.finish(second['id'],200);self.ledger.ingest(second['id'],[self.row(second,11)])
        self.assertEqual(self.ledger.summary('alice')['lifetime']['amount'],'12')
        self.ops.set_limits('admin','alice',{'token_limit':None,'amount_limit':'20','revision':1})
        self.assertTrue(self.begin())

    def test_unknown_price_restriction_and_zero_limit(self):
        self.ops.set_limits('admin','alice',{'token_limit':None,'amount_limit':'1','revision':0})
        trace=self.begin();self.assertEqual(trace['headers']['X-Milvlg-Priced-Channels'],'1')
        with self.assertRaises(ApiOperationsError) as failure:self.begin(channels=[])
        self.assertEqual(failure.exception.status_code,503)
        self.ops.set_limits('admin','alice',{'token_limit':0,'amount_limit':None,'revision':1})
        with self.assertRaises(ApiOperationsError):self.begin()

    def test_foreign_log_rejected_unknown_usage_retained_and_append_only_reconciliation(self):
        trace=self.begin();self.ledger.finish(trace['id'],502)
        with self.assertRaises(ApiOperationsError):self.ledger.ingest(trace['id'],[self.row(trace),self.row(trace,11,user_id=999)])
        self.assertEqual(self.ledger.page('alice')['total'],0)
        self.ledger.ingest(trace['id'],[self.row(trace,type=5,prompt_tokens=0,completion_tokens=0)])
        self.assertIsNone(self.ledger.page('alice')['items'][0]['amount'])
        self.ops.set_limits('admin','alice',{'token_limit':None,'amount_limit':'1','revision':0})
        with self.assertRaises(ApiOperationsError):self.begin()
        self.ledger.reconcile('admin','http://engine',10,{'amount':'0.1','total_tokens':20,'note':'供应商账单核对'})
        self.ledger.reconcile('admin','http://engine',10,{'amount':'0.2','total_tokens':30,'note':'供应商修正账单'})
        self.assertEqual(self.ledger.summary('alice')['lifetime']['amount'],'0.2')
        with self.store._connect() as db:
            self.assertIsNone(db.execute('SELECT amount FROM api_channel_costs').fetchone()[0])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM api_cost_reconciliations').fetchone()[0],2)
        self.assertTrue(self.begin())

    def test_cache_semantics_count_input_once_and_unknown_ttl_is_not_free(self):
        row={'prompt_tokens':100,'completion_tokens':10}
        usage,total,unsupported=normalized_usage(row,{'cache_tokens':20,'cache_write_tokens':30,'cache_creation_tokens_5m':30})
        self.assertEqual((usage['input'],total,unsupported),(50,110,False))
        usage,total,unsupported=normalized_usage(row,{'usage_semantic':'anthropic','cache_tokens':20,'cache_write_tokens':30,'cache_creation_tokens_1h':30})
        self.assertEqual((usage['input'],total,unsupported),(100,160,False))
        self.assertTrue(normalized_usage(row,{'cache_write_tokens':30})[2])

    def test_restart_recovers_pending_requests_without_erasing_usage(self):
        trace=self.begin();self.ledger.recover()
        self.assertEqual(self.ledger.pending('http://engine')[0]['id'],trace['id'])
        self.ledger.ingest(trace['id'],[self.row(trace)])
        self.assertEqual(self.ledger.summary('alice')['active'],0)
        self.assertEqual(self.ledger.summary('alice')['pending'],0)

    def test_missing_logs_do_not_starve_new_requests(self):
        first=self.begin();self.ledger.finish(first['id'],502);self.ledger.checked(first['id'])
        second=self.begin();self.ledger.finish(second['id'],200)
        self.assertEqual(self.ledger.pending('http://engine',1)[0]['id'],second['id'])
        self.assertEqual(self.ledger.summary('alice')['pending'],2)

    def test_cross_month_usage_and_scheduled_price_belong_to_request_start(self):
        schedule={'mode':'scheduled','timezone':'Asia/Shanghai','default':rule('2'),'periods':[
            {'weekdays':[1,2,3,4,5,6,7],'start_minute':0,'end_minute':60,'rule':rule('9')}]}
        self.ops.add_price('admin',self.account['id'],'model',schedule,'confirmed-clock-rule',approve=True)
        with patch('mailapi_shared.api_cost_ledger.now',return_value='2026-12-31T15:59:59.999999Z'):trace=self.begin()
        with patch('mailapi_shared.api_cost_ledger.now',return_value='2026-12-31T16:10:00.000000Z'):self.ledger.finish(trace['id'],200)
        completed=int(datetime(2026,12,31,16,10,tzinfo=timezone.utc).timestamp())
        self.ledger.ingest(trace['id'],[self.row(trace,created_at=completed)])
        december=self.ledger.summary('alice',at=datetime(2026,12,31,15,59,tzinfo=timezone.utc))
        january=self.ledger.summary('alice',at=datetime(2027,1,1,tzinfo=timezone.utc))
        self.assertEqual(december['monthly']['amount'],'6');self.assertEqual(december['monthly']['tokens'],1500000)
        self.assertEqual(january['monthly']['amount'],'0');self.assertEqual(january['monthly']['tokens'],0)
        record=self.ledger.page('alice')['items'][0]
        self.assertEqual(record['occurred_at'],'2026-12-31T15:59:59.999999Z')
        self.assertEqual(record['completed_at'],'2026-12-31T16:10:00.000000Z')

    def test_changed_upstream_model_is_not_billed_using_the_old_snapshot(self):
        trace=self.begin();self.ledger.finish(trace['id'],200)
        self.ledger.ingest(trace['id'],[self.row(trace,other=json.dumps({'upstream_model_name':'different-model'}))])
        record=self.ledger.page('alice')['items'][0]
        self.assertIsNone(record['amount']);self.assertEqual(record['state'],'source_changed')

    def test_metering_switch_waits_for_existing_calls(self):
        trace=self.begin()
        intent={'secret':'test-secret-'+'x'*40,'expected_hash':'','next_hash':'','enabled':False,'revision':1}
        with self.assertRaises(ApiOperationsError) as failure:self.ledger.bridge_intent('http://engine',intent)
        self.assertEqual(failure.exception.status_code,409)
        self.ledger.finish(trace['id'],200)
        self.ledger.bridge_intent('http://engine',intent)
        with self.assertRaises(ApiOperationsError) as failure:self.begin()
        self.assertEqual(failure.exception.status_code,503)
