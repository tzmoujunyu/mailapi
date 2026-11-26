import json
import unittest

import httpx

from mailapi_shared.api_flow import build_flow
from mailapi_shared.newapi_gateway import NewAPIError
from tests import test_newapi_gateway as gateway_tests


class FlowBuilderTests(unittest.TestCase):
    def setUp(self):
        self.origin = 'http://127.0.0.1:3001'
        self.identities = [{'user_id':'alice', 'username':'native-alice', 'remote_id':2, 'initialized':1},
                           {'user_id':'bob', 'username':'native-bob', 'remote_id':3, 'initialized':1}]
        self.keys = [{'id':'alice-key', 'user_id':'alice', 'name':'Development', 'key_prefix':'sk-prefix123',
                      'revoked':False, 'provider':'newapi', 'remote_id':10, 'engine_origin':self.origin},
                     {'id':'bob-key', 'user_id':'bob', 'name':'Development', 'key_prefix':'sk-prefix456',
                      'revoked':True, 'provider':'newapi', 'remote_id':11, 'engine_origin':self.origin}]
        self.channels = [{'id':1, 'name':'Upstream A', 'base_url':'https://user:private-password@relay.example/v1?key=secret'},
                         {'id':2, 'name':'Upstream B', 'base_url':'https://relay.example/v1'}]
        self.rows = [self.row(2,10,1,3,60), self.row(2,10,2,2,40), self.row(3,11,1,4,80)]

    def row(self, user, key, channel, count, tokens):
        return {'user_id':user, 'username':'native-alice' if user==2 else 'native-bob',
                'token_id':key, 'channel_id':channel, 'count':count, 'token_used':tokens}

    def build(self, rows=None):
        return build_flow(self.rows if rows is None else rows, self.channels, self.keys, self.identities,
                          lambda uid: {'username':uid}, self.origin)

    def test_four_stages_preserve_volume_merge_services_and_distinguish_equal_key_names(self):
        data = self.build()
        self.assertEqual(data['totals'], {'requests':9, 'tokens':180})
        self.assertEqual(len([n for n in data['nodes'] if n['kind']=='provider']), 1)
        self.assertEqual(len([n for n in data['nodes'] if n['kind']=='user_key']), 2)
        self.assertEqual(len(data['paths']), 3)
        nodes = {n['id']:n for n in data['nodes']}
        for path in data['paths']:
            self.assertEqual([nodes[n]['kind'] for n in path['nodes']], ['provider','upstream_key','user_key','user'])
        self.assertTrue(nodes['user-key:bob-key']['revoked'])
        text = json.dumps(data)
        for secret in ('private-password','?key=secret','native-alice','native-bob'):
            self.assertNotIn(secret, text)

    def test_duplicate_aggregate_dimensions_merge_without_double_counting_links(self):
        data = self.build([self.rows[0], self.rows[0]])
        self.assertEqual(len(data['paths']), 1)
        self.assertEqual(data['paths'][0]['requests'], 6)
        self.assertEqual(data['totals']['tokens'], 120)

    def test_missing_historical_links_and_multi_key_pools_are_explicit(self):
        self.channels[0]['channel_info'] = {'is_multi_key':True}
        data = self.build([self.row(2,0,1,2,0), self.row(2,99,999,1,4)])
        self.assertEqual(data['totals'], {'requests':3, 'tokens':4})
        self.assertEqual(data['limitations'], ['historical_keys','missing_channels','multi_key_pools'])
        self.assertTrue(any(n.get('multi_key') for n in data['nodes']))

    def test_foreign_native_accounts_and_keys_from_other_engines_are_not_adopted(self):
        foreign = {**self.rows[0], 'user_id':999, 'username':'not-a-site-user'}
        self.assertEqual(self.build([foreign])['totals']['requests'], 0)
        self.keys[0]['engine_origin'] = 'https://different-engine.example'
        data = self.build([self.rows[0]])
        self.assertEqual(data['totals']['requests'], 3)
        self.assertNotIn('user-key:alice-key', [n['id'] for n in data['nodes']])

    def test_ownership_mismatches_and_invalid_numeric_data_are_rejected(self):
        for row in ({**self.rows[0], 'username':'different'}, {**self.rows[0], 'token_id':11},
                    {**self.rows[0], 'count':True}, {**self.rows[0], 'token_used':-1},
                    {**self.rows[0], 'token_used':2**53}, {**self.rows[0], 'count':0}):
            with self.subTest(row=row), self.assertRaises(NewAPIError):
                self.build([row])

    def test_key_like_names_are_redacted_and_zero_quota_does_not_remove_usage(self):
        self.channels[0]['name'] = 'API sk-secret-key-that-must-not-be-shared'
        data = self.build([{**self.rows[0], 'quota':0}])
        self.assertEqual(data['totals']['tokens'], 60)
        self.assertNotIn('sk-secret-key-that-must-not-be-shared', json.dumps(data))


class FlowHttpTests(unittest.TestCase):
    setUp = gateway_tests.GatewayHttpTests.setUp
    create = gateway_tests.GatewayHttpTests.create

    def prepare(self):
        alice, bob = self.create('alice'), self.create('bob')
        self.flow_calls = 0
        self.root_role = 100
        self.corrupt = False
        origin = self.app.state.newapi_gateway.config()['base_url'][:-3]
        rows = []
        for user_id, key in [('alice',alice), ('bob',bob)]:
            user = self.store.gateway_user(origin,user_id,create=False)
            local = self.store.gateway_key(key['id'])
            rows.append({'user_id':user['remote_id'], 'username':user['username'], 'token_id':local['remote_id'],
                         'channel_id':1, 'count':3, 'token_used':42, 'node_name':'private-server', 'quota':0})
        original = self.engine.__call__
        async def engine(request):
            if request.url.path=='/api/data/flow':
                self.assertEqual(request.headers['authorization'], 'Bearer auth-1')
                self.flow_calls += 1
                data = [dict(row) for row in rows]
                if self.corrupt:
                    data[0]['username'] = 'wrong'
                return self.engine.response(data)
            if request.url.path=='/api/user/self' and request.headers['authorization']=='Bearer auth-1':
                return self.engine.response({'role':self.root_role})
            if request.url.path=='/api/channel/':
                return self.engine.response({'items':[{'id':1, 'name':'Relay', 'base_url':'https://relay.example',
                                                       'key':'upstream-secret-never-exported'}], 'total':1})
            return await original(request)
        self.app.state.newapi_gateway.client = httpx.AsyncClient(transport=httpx.MockTransport(engine))
        return alice, bob

    def test_all_site_users_share_the_graph_but_no_native_privileges_or_secrets(self):
        alice, bob = self.prepare()
        response = self.client.get('/api/api2api/flow')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['totals'], {'requests':6,'tokens':84})
        self.assertEqual({n['label'] for n in response.json()['nodes'] if n['kind']=='user'}, {'alice','bob'})
        other = self.client.get('/api/api2api/flow', headers={'x-test-user':'bob'})
        self.assertEqual(other.json(), response.json())
        self.assertEqual(self.flow_calls, 1, 'Concurrent users should reuse the short aggregate cache')
        for secret in ('management-secret','upstream-secret-never-exported','private-server',alice['api_key'],bob['api_key']):
            self.assertNotIn(secret,response.text)
        self.assertIn('no-store',response.headers['cache-control'])
        self.assertEqual(self.client.get('/api/admin/api2api/channels').status_code,403)
        self.assertEqual(self.client.get('/api/api2api/flow',headers={'x-test-user':'anonymous'}).status_code,401)

    def test_period_validation_rejects_identity_overrides_and_does_not_provision_viewers(self):
        self.prepare()
        for query in ('period=all','user_id=bob','username=bob','start_timestamp=0'):
            self.assertEqual(self.client.get('/api/api2api/flow?'+query).status_code,400)
        self.assertEqual(self.flow_calls,0)
        self.users['charlie'] = {'id':'charlie','username':'charlie','role':'user','status':'active'}
        users_before = len(self.engine.users)
        self.assertEqual(self.client.get('/api/api2api/flow?period=24h',headers={'x-test-user':'charlie'}).status_code,200)
        self.assertEqual(len(self.engine.users),users_before)
        origin = self.app.state.newapi_gateway.config()['base_url'][:-3]
        self.assertIsNone(self.store.gateway_user(origin,'charlie',create=False))

    def test_invalid_ownership_and_insufficient_gateway_permissions_return_safe_failures(self):
        self.prepare()
        self.corrupt = True
        self.assertEqual(self.client.get('/api/api2api/flow').status_code,502)
        self.corrupt = False
        self.root_role = 10
        self.assertEqual(self.client.get('/api/api2api/flow').status_code,503)
