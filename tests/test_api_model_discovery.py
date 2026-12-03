import unittest

from mailapi_shared.api_model_discovery import connection, normalise_endpoint, parse_import, autodl_entry
from mailapi_shared.api_operations import ApiOperationsError


class ModelDiscoveryParsingTests(unittest.TestCase):
    def test_documented_presets_preserve_custom_paths_and_require_qianwen_plan(self):
        self.assertEqual(connection('https://www.autodl.art')[0],'https://www.autodl.art/api/v1')
        self.assertEqual(connection('https://api.key77qiqi.xyz')[0],'https://api.key77qiqi.xyz/v1')
        self.assertEqual(connection('https://custom.example/custom/v1')[0],'https://custom.example/custom/v1')
        with self.assertRaises(ApiOperationsError):connection('https://platform.qianwenai.com')
        self.assertIn('token-plan.',connection('https://platform.qianwenai.com','subscription')[0])
        self.assertNotIn('token-plan.',connection('https://platform.qianwenai.com','payg')[0])
        self.assertEqual(connection('https://maas.qianwenaiapi.com/apps/anthropic')[1],14)

    def test_autodl_protocols_and_unconfirmed_task_routes_are_not_guessed(self):
        for name,path,adapter in [('claude-test','/anthropic',14),('gemini-test','/gemini',24),('gpt-test','',1)]:
            row=autodl_entry({'model':name,'raw':{},'rule':None},['key'])
            self.assertEqual(row['base_url'],'https://www.autodl.art/api/v1'+path)
            self.assertEqual(row['type'],adapter)
        for name in ['sora-video','unknown-protocol','gpt-image-test']:
            self.assertFalse(autodl_entry({'model':name,'raw':{},'rule':None},['key'])['supported'])

    def test_json_csv_lines_and_curl_extract_models_without_returning_secrets(self):
        examples=[
            ('{"baseURL":"https://relay.example/v1","models":[{"id":"one"},{"id":"two"}]}',2),
            ('model,base_url,protocol\none,https://relay.example/v1,openai\ntwo,https://other.example/anthropic,anthropic',2),
            ('模型名称\tBase URL\t调用方式\none\thttps://relay.example/v1\tOpenAI 兼容',1),
            ('one\ntwo',2),
            ('''curl --location 'https://relay.example/v1/responses' --header 'Authorization: Bearer synthetic-secret' --data-raw '{"model":"one","input":"test"}' ''',1),
        ]
        for content,count in examples:
            rows=parse_import(content,'https://relay.example/v1')
            self.assertEqual(len(rows),count);self.assertNotIn('synthetic-secret',str(rows))
            self.assertEqual(rows[0]['base_url'],'https://relay.example/v1')
        gemini='''curl 'https://relay.example/gemini/v1beta/models/gemini-test:generateContent?key=synthetic-secret&alt=sse' -d '{"contents":[]}' '''
        row=parse_import(gemini,'https://unused.example')[0]
        self.assertEqual((row['type'],row['upstream_model'],row['base_url']),(24,'gemini-test','https://relay.example/gemini'))
        self.assertNotIn('synthetic-secret',str(row))

    def test_bad_input_and_unresolved_shell_variables_are_not_executed_or_accepted(self):
        for content in ['{"models":[null]}','{"models":42}','${MODEL}','bad,name', 'curl https://relay.example -d not-json']:
            with self.subTest(content=content),self.assertRaises(ApiOperationsError):parse_import(content,'https://relay.example/v1')
        self.assertEqual(normalise_endpoint('https://relay.example/anthropic/v1/messages',14),'https://relay.example/anthropic')
        self.assertEqual(normalise_endpoint('https://relay.example/v1/chat/completions',1),'https://relay.example/v1')
