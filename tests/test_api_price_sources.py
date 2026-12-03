from datetime import datetime, timezone
import json
import unittest

import httpx

from mailapi_shared.api_operations import ApiOperationsError, amount, calculate
from mailapi_shared.api_price_sources import AUTODL, PriceSources, autodl_rule, qianwen_rows


class PriceParsingTests(unittest.TestCase):
    def test_autodl_internal_price_units_do_not_become_a_thousand_times_yuan(self):
        row={'price_type':'simple_token','price_config':{'simple_token':{'input_price':6000,'output_price':18000,'input_cached_price':300,'member_price':{'input_price':3000}}}}
        price=autodl_rule(row)
        self.assertEqual(amount(calculate(price,{'input':1_000_000})),'6')
        self.assertEqual(amount(calculate(price,{'cache_read':1_000_000})),'0.3')

    def test_qianwen_rowspans_and_whole_request_context_tier(self):
        data='''<table><tr><th>模型 ID（Model ID）</th><th>单次请求的输入Token数</th><th>输入单价（每百万Token）</th><th>输出单价（每百万Token）</th></tr>
        <tr><td rowspan="2">qwen-test<p>上下文缓存享有折扣</p></td><td>0&lt;Token≤32K</td><td>1元</td><td>2元</td></tr>
        <tr><td>32K&lt;Token≤128K</td><td>4元</td><td>8元</td></tr></table>'''
        rows=qianwen_rows(data)
        self.assertEqual(len(rows),1)
        self.assertEqual(amount(calculate(rows[0]['rule'],{'input':100000,'output':1000})),'0.408')
        self.assertIsNone(calculate(rows[0]['rule'],{'input':100,'cache_read':10}))

    def test_ambiguous_prices_and_unsupported_modes_are_not_zero_cost(self):
        data='''<table><tr><th>Model ID</th><th>输入单价（每百万Token）</th><th>输出单价（每百万Token）</th></tr>
          <tr><td>same-model</td><td>1元</td><td>2元</td></tr><tr><td>same-model</td><td>3元</td><td>4元</td></tr></table>'''
        rows=qianwen_rows(data)
        self.assertEqual(rows[0]['rule']['mode'],'unpriced')
        self.assertEqual(autodl_rule({'price_type':'json_unit','price_config':{'json_unit':{'script':'do_not_execute()'}}})['mode'],'unpriced')

    def test_scheduled_quotes_use_request_time_and_exclusive_boundaries(self):
        row={'price_type':'json_unit','price_config':{'json_unit':{'price_type':'simple_token','timezone':'Asia/Shanghai','tiers':[
            {'windows':[{'weekdays':[1,2,3,4,5],'start_minute':900,'end_minute':1200}], 'price':{'input_price':2000,'output_price':8000}},
            {'price':{'input_price':1000,'output_price':4000}}]}}}
        price=autodl_rule(row)
        self.assertEqual(amount(calculate(price,{'input':1_000_000},at=datetime(2026,12,2,7,tzinfo=timezone.utc))),'2')
        self.assertEqual(amount(calculate(price,{'input':1_000_000},at=datetime(2026,12,2,12,tzinfo=timezone.utc))),'1')
        row['price_config']['json_unit']['tiers'][0]['windows'][0]['end_minute']=1800
        self.assertEqual(autodl_rule(row)['mode'],'unpriced')


class PriceFetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_directories_are_allowed_only_when_explicitly_reading_model_metadata(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req:httpx.Response(200,json={'code':'Success','data':{'result_total':0,'list':[]}}))) as client:
            source=PriceSources(client)
            with self.assertRaises(ApiOperationsError):await source.fetch({'kind':'autodl','billing_group':'enterprise'})
            rows,_=await source.fetch({'kind':'autodl','billing_group':'enterprise'},allow_empty=True)
            self.assertEqual(rows,[])
    async def test_pagination_preserves_exact_group_and_stops_at_total(self):
        calls=[]
        def response(request):
            payload=json.loads(request.content);calls.append(payload)
            self.assertEqual(str(request.url),AUTODL)
            self.assertNotIn('authorization',request.headers)
            index=payload['page_index']
            return httpx.Response(200,json={'code':'Success','data':{'result_total':2,'list':[
                {'model_name':f'model-{index}','token_group':'discount','price_type':'simple_token',
                 'price_config':{'simple_token':{'input_price':1000,'output_price':2000}}}]}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            rows,_=await PriceSources(client).fetch({'kind':'autodl','billing_group':'discount'})
        self.assertEqual(len(calls),2);self.assertEqual(len(rows),2)

    async def test_unauthorized_and_partial_sources_do_not_import_silent_empty_results(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req:httpx.Response(401))) as client:
            with self.assertRaises(ApiOperationsError):await PriceSources(client).fetch({'kind':'qianwen'})
            with self.assertRaises(ApiOperationsError):await PriceSources(client).fetch({'kind':'qiqi'})
            with self.assertRaises(ApiOperationsError):await PriceSources(client).fetch({'kind':'autodl','billing_group':'private'})
