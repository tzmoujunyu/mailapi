"""Actual browser-library/server contract, using isolated software credentials only."""
import json
from pathlib import Path
import select
import subprocess
import time

from mailapi_shared.account_security import AccountSecurity
from tests.test_account_profile import AccountProfileFixture
from tests.test_account_security import Authenticator


class PasskeyFrontendContractTests(AccountProfileFixture):
    def test_create_login_reauth_and_cleanup_without_a_personal_authenticator(self):
        AccountSecurity(self.site, 'http://localhost:8001')
        client=self.clients['alice']
        client.base_url='http://localhost:8001'
        authenticator=Authenticator()
        process=subprocess.Popen(['node','frontend/test/fixtures/passkey-contract.cjs'],
            cwd=Path(__file__).resolve().parents[1],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,text=True,bufsize=1)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        completed=False
        deadline=time.monotonic()+30
        try:
            while time.monotonic()<deadline:
                ready,_,_=select.select([process.stdout],[],[],max(0,deadline-time.monotonic()))
                if not ready:
                    self.fail('Browser/server contract timed out')
                line=process.stdout.readline()
                if not line:
                    break
                message=json.loads(line)
                if message['op']=='done':
                    self.assertTrue(message.get('ok'),message.get('error'))
                    completed=True
                    break
                try:
                    if message['op']=='request':
                        response=client.request(message['method'],message['url'],json=message.get('body'))
                        result={'status':response.status_code,'body':response.json()}
                    elif message['op']=='authenticator':
                        result=authenticator.credential(message['options'],register=message['register'],user=self.users['alice']['id'])
                    else:
                        self.fail('Unexpected fixture operation')
                    answer={'id':message['id'],'result':result}
                except Exception as error:
                    answer={'id':message['id'],'error':str(error)}
                process.stdin.write(json.dumps(answer)+'\n')
                process.stdin.flush()
            self.assertTrue(completed,'Browser/server contract did not finish')
            process.stdin.close()
            self.assertEqual(process.wait(timeout=5),0)
            user=self.site._data['users'][self.users['alice']['id']]
            self.assertEqual(user['account_security']['passkeys'],[])
        finally:
            if process.poll() is None:
                process.kill(); process.wait(timeout=5)
            process.stdout.close(); process.stderr.close()
