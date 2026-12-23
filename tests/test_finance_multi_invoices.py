"""One application owns several invoices; totals and claims remain atomic."""
import io
import csv
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from mailapi_shared.test_features import INVOICE_DETAILS_SCHEMA, TestFeatureStore
from tests import test_test_features_http as fixtures


def fields(index, total='123.45'):
    return {'number':f'2026121000000000{index:04d}', 'code':'', 'date':'2026-12-10',
            'total':total, 'check_code':''}


class MultipleInvoiceTests(unittest.TestCase):
    def setUp(self):
        fixtures.FinanceFeatureHttpTests.setUp(self)
        self.site.users['bob-id']={'id':'bob-id','username':'bob','role':'user','note':''}
        self.recognizer=self.enterContext(patch('mailapi_shared.finance_invoices.recognize_file', return_value={
            'fields':fields(1), 'method':'pdf_text', 'multiple':False, 'message':'请核对识别信息'}))

    def create(self, entries, *, payment=False, contents=None):
        uploads=[('invoice', ('发票.pdf', (contents or [f'invoice-{i}'.encode() for i in range(len(entries))])[i], 'application/pdf')) for i in range(len(entries))]
        for index in range(int(payment)):
            uploads.append(('payment_record', ('支付记录.png', f'payment-{index}'.encode(), 'image/png')))
        return self.client.post('/api/finance/applications', headers={'x-test-user':'alice-id'},
            data={'project':'多发票报销', 'invoice_fields':json.dumps([{'fields':entry} for entry in entries]), 'amount':'0.01'}, files=uploads)

    def test_twenty_files_per_category_and_reject_extra_retained_note(self):
        data={'project':'批量','invoice_fields':json.dumps([{'fields':fields(i)} for i in range(20)])}
        files=[(kind,('file',f'payment-{kind}-{i}'.encode())) for kind in ('invoice','payment_record','note_images') for i in range(20)]
        response=self.client.post('/api/finance/applications',headers={'x-test-user':'alice-id'},data=data,files=files)
        self.assertEqual(response.status_code,201,response.text)
        item=response.json()['item']
        self.assertEqual(len(item['files']),60)
        self.assertEqual(item['amount'],'2469.00')
        ids=[file['id'] for file in item['files'] if file['kind']=='note']
        response=self.client.put('/api/finance/applications/'+item['id'],headers={'x-test-user':'alice-id'},
            data={'project':'超限','note_ids':json.dumps(ids)},files={'note_images':('新.png',b'payment-new')})
        self.assertEqual(response.status_code,400)
        self.assertEqual(len(list(self.store.files.iterdir())),60)

    def test_no_invoice_requires_note_screenshot_and_exact_positive_amount(self):
        data={'project':'交通','application_type':'no_invoice','amount':'5000.00','application_note':'已申请'}
        photo=[('note_images',('截图.png',b'payment-chat'))]
        for changes,files in [({'amount':x},photo) for x in ('0','-1','5000.01','5000.001','NaN','')] + [
            ({'application_note':' '},photo), ({'project':''},photo), ({},[]), ({},[('note_images',('假.png',b'%PDF-'))]),
            ({},photo+[('invoice',('票.pdf',b'invoice'))]), ({'application_type':'invoice'},photo),
            ({'application_type':'unknown'},photo), ({},photo*21)]:
            response=self.client.post('/api/finance/applications',headers={'x-test-user':'alice-id'},data={**data,**changes},files=files)
            self.assertIn(response.status_code,(400,422),response.text)
            self.assertEqual(list(self.store.files.iterdir()),[])
        response=self.client.post('/api/finance/applications',headers={'x-test-user':'alice-id'},data=data,files=photo)
        self.assertEqual(response.status_code,201,response.text)
        item=response.json()['item']
        self.assertEqual((item['application_type'],item['amount'],item['invoices']),('no_invoice','5000.00',[]))
        self.recognizer.assert_not_called()
        url='/api/finance/applications/'+item['id']
        self.assertEqual(self.client.get(url+'/attachment-preview?kind=note',headers={'x-test-user':'bob-id'}).status_code,404)
        for changes in ({'amount':'5001'},{'application_type':'invoice'},{'note_ids':'[]'},{'note_ids':'["foreign"]'},{'application_note':''}):
            result=self.client.put(url,headers={'x-test-user':'alice-id'},data={**data,**changes})
            self.assertEqual(result.status_code,400,result.text)
        result=self.client.put(url,headers={'x-test-user':'alice-id'},data={**data,'amount':'0.01'})
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()['item']['amount_cents'],1)
        self.assertEqual(result.json()['item']['files'],item['files'])
        review='/api/admin/finance/applications/'+item['id']+'/review'
        self.assertEqual(self.client.post(review,json={'version':2,'status':'rejected','note':'请补充'}).status_code,200)
        resubmitted=self.client.put(url,headers={'x-test-user':'alice-id'},data={**data,'version':'2','amount':'3000.00'})
        self.assertEqual(resubmitted.json()['item']['status'],'pending')
        self.assertEqual(self.client.post(review,json={'version':3,'status':'approved','note':''}).status_code,200)
        with zipfile.ZipFile(io.BytesIO(self.client.get(url+'/download.zip').content)) as bundle:
            self.assertEqual(len(bundle.namelist()),1)
            self.assertIn('备注图片',bundle.namelist()[0])
        report=self.client.post('/api/finance/reports/export',headers={'x-test-user':'alice-id'},
            json={'report':'applications','format':'csv','scope':'mine','filters':{}})
        row=next(csv.DictReader(io.StringIO(report.content.decode('utf-8-sig'))))
        self.assertEqual(row['税务查验登记'],'无发票')

    def test_no_invoice_draft_retains_then_removes_private_screenshot(self):
        url='/api/finance/drafts/no-invoice-123456789'
        headers={'x-test-user':'alice-id'}
        fields={'application_type':'no_invoice','amount':'25.30','notes':[{'key':'s1','file_id':''}]}
        response=self.client.put(url,headers=headers,data={'fields':json.dumps(fields),'revision':0,'note_keys':'["s1"]'},
            files={'note_images':('截图.png',b'payment-chat')})
        self.assertEqual(response.status_code,200,response.text)
        item=response.json()['item']
        for key in fields:
            self.assertEqual(item['fields'][key],fields[key])
        path=url+'/files/note?revision=1'
        self.assertEqual(self.client.get(path,headers=headers).content,b'payment-chat')
        self.assertEqual(self.client.get(path,headers={'x-test-user':'bob-id'}).status_code,404)
        fields['notes']=[]
        updated=self.client.put(url,headers=headers,data={'fields':json.dumps(fields),'revision':1})
        self.assertEqual(updated.json()['item']['files'],[])

    def test_all_invoices_are_saved_and_total_uses_exact_cents(self):
        response=self.create([fields(1,'100.01'),fields(2,'200.02')])
        self.assertEqual(response.status_code,201,response.text)
        item=response.json()['item']
        self.assertEqual(item['amount_cents'],30003)
        self.assertEqual(item['amount'],'300.03')
        self.assertEqual([row['fields']['total'] for row in item['invoices']],['100.01','200.02'])
        self.assertEqual(len([file for file in item['files'] if file['kind']=='invoice']),2)
        self.assertEqual(self.store.finance_history(item['id'])[0]['snapshot']['invoices'],item['invoices'])

    def test_recognition_of_each_file_is_reused_when_submitting_the_batch(self):
        for index in range(2):
            response=self.client.post('/api/finance/invoices/analyze',headers={'x-test-user':'alice-id'},
                files={'invoice':('invoice.pdf',f'invoice-{index}'.encode(),'application/pdf')})
            self.assertEqual(response.status_code,200)
        self.assertEqual(self.recognizer.call_count,2)
        self.assertEqual(self.create([fields(1),fields(2)]).status_code,201)
        self.assertEqual(self.recognizer.call_count,2)

    def test_report_keeps_one_application_row_and_includes_every_invoice(self):
        item=self.create([fields(1,'100.01'),fields(2,'200.02')]).json()['item']
        response=self.client.post('/api/finance/reports/export',headers={'x-test-user':'alice-id'},
            json={'report':'applications','format':'csv','scope':'mine','filters':{}})
        self.assertEqual(response.status_code,200,response.text)
        rows=list(csv.DictReader(io.StringIO(response.content.decode('utf-8-sig'))))
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['申请编号'],item['id'])
        self.assertEqual(rows[0]['发票号码'].splitlines(),[fields(1)['number'],fields(2)['number']])
        self.assertEqual(rows[0]['价税合计（元）'].splitlines(),['100.01','200.02'])

    def test_payment_rule_applies_to_each_invoice_instead_of_the_combined_total(self):
        response=self.create([fields(1,'600.00'),fields(2,'600.00')])
        self.assertEqual(response.status_code,201,response.text)
        self.assertEqual(response.json()['item']['amount'],'1200.00')
        before=set(self.store.files.iterdir())
        response=self.create([fields(3,'1000.00'),fields(4,'1.00')],contents=[b'new-3',b'new-4'])
        self.assertEqual(response.status_code,400,response.text)
        self.assertIn('支付记录',response.json()['detail'])
        self.assertEqual(set(self.store.files.iterdir()),before)
        response=self.create([fields(3,'1000.00'),fields(4,'1.00')],payment=True,contents=[b'new-3',b'new-4'])
        self.assertEqual(response.status_code,201,response.text)

    def test_total_limit_includes_exactly_ten_thousand_and_rejects_one_more_cent_atomically(self):
        response=self.create([fields(1,'6000.00'),fields(2,'4000.00')],payment=True)
        self.assertEqual(response.status_code,201,response.text)
        item=response.json()['item']
        self.assertEqual(item['amount_cents'],1_000_000)
        before=set(self.store.files.iterdir())
        response=self.create([fields(3,'6000.00'),fields(4,'4000.01')],payment=True,contents=[b'limit-3',b'limit-4'])
        self.assertEqual(response.status_code,400,response.text)
        self.assertEqual(response.json()['detail'],'申请总金额不能超过 10000 元')
        self.assertEqual(set(self.store.files.iterdir()),before)
        history=self.store.finance_history(item['id'])
        response=self.client.put(f"/api/finance/applications/{item['id']}",headers={'x-test-user':'alice-id'},
            data={'project':'超额修改','version':'1','invoice_fields':json.dumps([
                {'file_id':row['file_id'],'fields':{**row['fields'],'total':total}}
                for row,total in zip(item['invoices'],['6000.00','4000.01'])])})
        self.assertEqual(response.status_code,400,response.text)
        self.assertEqual(response.json()['detail'],'申请总金额不能超过 10000 元')
        self.assertEqual(self.store.finance_application(item['id'])['version'],1)
        self.assertEqual(self.store.finance_history(item['id']),history)
        self.assertEqual(set(self.store.files.iterdir()),before)

    def test_duplicate_in_the_same_application_or_in_a_secondary_invoice_is_rejected(self):
        for entries, contents in (([fields(1),fields(1)],[b'a',b'b']),([fields(1),fields(2)],[b'a',b'a'])):
            response=self.create(entries,contents=contents)
            self.assertEqual(response.status_code,409,response.text)
            self.assertEqual(list(self.store.files.iterdir()),[])
        item=self.create([fields(1),fields(2)]).json()['item']
        response=self.create([fields(3),fields(2)],contents=[b'other-3',b'other-2'])
        self.assertEqual(response.status_code,409,response.text)
        self.client.post(f"/api/admin/finance/applications/{item['id']}/review",json={'version':1,'status':'rejected','note':'退回'})
        replacement=self.create([fields(3),fields(2)],contents=[b'other-3',b'other-2'])
        self.assertEqual(replacement.status_code,201,replacement.text)
        rejected=next(row for row in self.store.finance_history(item['id']) if row['action']=='rejected')
        response=self.client.post(f"/api/admin/finance/applications/{item['id']}/re-review",json={'version':1,'event_id':rejected['id'],'status':'approved','note':'复核'})
        self.assertEqual(response.status_code,409,response.text)

    def test_edit_can_keep_and_remove_invoices_without_rewriting_history(self):
        item=self.create([fields(1),fields(2)]).json()['item']
        old=self.store.finance_history(item['id'])[0]['snapshot']
        kept=item['invoices'][1]
        response=self.client.put(f"/api/finance/applications/{item['id']}",headers={'x-test-user':'alice-id'},
            data={'project':'保留第二张','version':'1','invoice_fields':json.dumps([{'file_id':kept['file_id'],'fields':{**kept['fields'],'total':'300.03'}}])})
        self.assertEqual(response.status_code,200,response.text)
        updated=response.json()['item']
        self.assertEqual(updated['amount'],'300.03')
        self.assertEqual([row['file_id'] for row in updated['invoices']],[kept['file_id']])
        self.assertEqual(self.store.finance_history(item['id'])[-1]['snapshot'],old)
        old_file=old['files'][0]
        self.assertTrue((self.store.files/old_file['stored_name']).is_file())
        forged=self.client.put(f"/api/finance/applications/{item['id']}",headers={'x-test-user':'alice-id'},
            data={'project':'伪造附件','version':'2','invoice_fields':json.dumps([{'file_id':'foreign-file','fields':fields(9)}])})
        self.assertIn(forged.status_code,(400,404))
        self.assertEqual(self.store.finance_application(item['id'])['version'],2)

    def test_verification_is_bound_to_one_invoice_and_has_independent_revisions(self):
        item=self.create([fields(1),fields(2)]).json()['item']
        url=f"/api/admin/finance/applications/{item['id']}/invoice/verify"
        payload={'status':'verified','note':'人工查验','version':1,'revision':0}
        self.assertEqual(self.client.post(url,json=payload).status_code,400)
        payload['file_id']=item['invoices'][1]['file_id']
        response=self.client.post(url,json=payload)
        self.assertEqual(response.status_code,200,response.text)
        invoices=response.json()['item']['invoices']
        self.assertEqual([row['verification']['status'] for row in invoices],['unverified','verified'])
        self.assertEqual(self.client.post(url,json=payload).status_code,409)
        payload['file_id']=item['invoices'][0]['file_id']
        self.assertEqual(self.client.post(url,json=payload).status_code,200)
        self.assertEqual(len(self.store.invoice_verifications(item['id'])),2)

    def test_count_limit_and_mismatched_fields_leave_no_partial_uploads(self):
        response=self.create([fields(i) for i in range(1,22)])
        self.assertEqual(response.status_code,400,response.text)
        self.assertEqual(list(self.store.files.iterdir()),[])
        response=self.client.post('/api/finance/applications',headers={'x-test-user':'alice-id'},
            data={'project':'缺少逐票资料','invoice_fields':json.dumps([{'fields':fields(1)}])},
            files=[('invoice',('a.pdf',b'a','application/pdf')),('invoice',('b.pdf',b'b','application/pdf'))])
        self.assertEqual(response.status_code,400,response.text)
        self.assertEqual(list(self.store.files.iterdir()),[])

    def test_multiple_payments_download_and_preview_select_exact_owned_files(self):
        response=self.create([fields(1),fields(2)],payment=3)
        self.assertEqual(response.status_code,201,response.text)
        item=response.json()['item'];url=f"/api/finance/applications/{item['id']}"
        payments=[file for file in item['files'] if file['kind']=='payment']
        self.assertEqual(len(payments),3)
        for index,file in enumerate(payments):
            download=self.client.get(url+f"/download?kind=payment&file_id={file['id']}",headers={'x-test-user':'alice-id'})
            self.assertEqual(download.content,f'payment-{index}'.encode())
        self.assertEqual(self.client.get(url+'/download?kind=payment').status_code,400)
        with tempfile.TemporaryDirectory() as directory, patch('mailapi_shared.finance_previews.attachment_preview',return_value=(Path(directory),[{'width':100,'height':50}])) as preview:
            response=self.client.get(url+f"/attachment-preview?kind=payment&file_id={payments[1]['id']}")
            self.assertEqual(response.status_code,200,response.text)
            self.assertIn(payments[1]['id'],response.json()['pages'][0]['src'])
            self.assertEqual(preview.call_args.args[0].name,next(file['stored_name'] for file in self.store.finance_application(item['id'])['files'] if file['id']==payments[1]['id']))
        self.assertEqual(self.client.get(url+'/attachment-preview?kind=payment&file_id=foreign').status_code,404)
        archive=self.client.get(url+'/download.zip',headers={'x-test-user':'alice-id'})
        with zipfile.ZipFile(io.BytesIO(archive.content)) as bundle:
            self.assertEqual(len(bundle.namelist()),5)
            self.assertEqual(len(set(bundle.namelist())),5)
        ids=[file['id'] for file in payments[1:]]
        response=self.client.put(url,headers={'x-test-user':'alice-id'},data={'project':'删除一张支付记录','version':'1','payment_ids':json.dumps(ids)})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual([file['id'] for file in response.json()['item']['files'] if file['kind']=='payment'],ids)
        self.assertEqual(len([file for file in self.store.finance_history(item['id'])[-1]['snapshot']['files'] if file['kind']=='payment']),3)
        self.assertEqual(self.create([fields(9)],payment=21).status_code,400)

    def test_all_draft_files_restore_privately_and_removed_slots_do_not_reappear(self):
        url='/api/finance/drafts/multi-0123456789abcdef'
        payload={'invoices':[{'key':f'i{i}','file_id':'','fields':fields(i)} for i in (1,2)],
                 'payments':[{'key':f'p{i}','file_id':''} for i in (1,2)]}
        uploads=[('invoice',('票.pdf',f'invoice-{i}'.encode(),'application/pdf')) for i in (1,2)]
        uploads += [('payment_record',('支付.png',f'payment-{i}'.encode(),'image/png')) for i in (1,2)]
        data={'fields':json.dumps(payload),'revision':'0','invoice_keys':'["i1","i2"]','payment_keys':'["p1","p2"]'}
        response=self.client.put(url,headers={'x-test-user':'alice-id'},data=data,files=uploads)
        self.assertEqual(response.status_code,200,response.text)
        draft=response.json()['item'];self.assertEqual(len(draft['files']),4)
        for file in draft['files']:
            path=url+f"/files/{file['kind']}?revision=1&file_id={file['id']}"
            own=self.client.get(path,headers={'x-test-user':'alice-id'})
            self.assertEqual(own.status_code,200)
            self.assertEqual(self.client.get(path).status_code,404)
        payload['invoices'].pop();payload['payments'].pop()
        response=self.client.put(url,headers={'x-test-user':'alice-id'},data={'fields':json.dumps(payload),'revision':'1'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual({file['slot'] for file in response.json()['item']['files']},{'i1','p1'})
        self.assertEqual(len(list(self.store.files.iterdir())),2)
        stale=self.client.put(url,headers={'x-test-user':'alice-id'},data={'fields':json.dumps(payload),'revision':'1'})
        self.assertEqual(stale.status_code,409)
        self.assertEqual(len(self.client.get(url,headers={'x-test-user':'alice-id'}).json()['item']['files']),2)

    def test_single_invoice_migration_and_failed_migration_preserve_checks_and_snapshots(self):
        item=self.create([fields(1)]).json()['item'];app_id=item['id']
        self.client.post(f'/api/admin/finance/applications/{app_id}/invoice/verify',json={'status':'verified','note':'迁移前记录','version':1,'revision':0})
        before=self.store.finance_application(app_id);history=self.store.finance_history(app_id);checks=self.store.invoice_verifications(app_id)
        with self.store._connect() as db:
            db.execute('ALTER TABLE finance_invoice_details RENAME TO finance_invoice_details_multi')
            db.execute(INVOICE_DETAILS_SCHEMA.replace('PRIMARY KEY(application_id,file_id)','PRIMARY KEY(application_id)'))
            db.execute('INSERT INTO finance_invoice_details SELECT * FROM finance_invoice_details_multi')
            db.execute('DROP TABLE finance_invoice_details_multi')
        connection=self.store._connect()
        class FailedCopy:
            def __getattr__(self,name):return getattr(connection,name)
            def __enter__(self):connection.__enter__();return self
            def __exit__(self,*args):return connection.__exit__(*args)
            def execute(self,sql,*args):
                if sql.startswith('INSERT INTO finance_invoice_details SELECT'):
                    raise sqlite3.OperationalError('synthetic copy failure')
                return connection.execute(sql,*args)
        with patch.object(TestFeatureStore,'_connect',return_value=FailedCopy()), self.assertRaises(sqlite3.OperationalError):
            TestFeatureStore(self.directory,None)
        with self.store._connect() as db:
            self.assertEqual([row['name'] for row in db.execute('PRAGMA table_info(finance_invoice_details)') if row['pk']],['application_id'])
        reopened=TestFeatureStore(self.directory,None)
        self.assertEqual(reopened.finance_application(app_id),before)
        self.assertEqual(reopened.finance_history(app_id),history)
        self.assertEqual(reopened.invoice_verifications(app_id),checks)
        self.store=reopened
        self.assertEqual(self.create([fields(3),fields(4)],contents=[b'new3',b'new4']).status_code,201)


if __name__=='__main__':
    unittest.main()
