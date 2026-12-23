"""Private, versioned working copies; drafts never reserve invoices or notify reviewers."""
from contextlib import closing
import json
import logging
import re

from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from .finance_uploads import MAX_ATTACHMENTS
from .site_accounts import FINANCE_ADMIN_ROLES

COLLECTIONS = {'invoices':'invoice', 'payments':'payment', 'notes':'note'}


SCHEMA = """
CREATE TABLE IF NOT EXISTS finance_drafts (
    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, revision INTEGER NOT NULL,
    fields_json TEXT NOT NULL, files_json TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_finance_drafts_user ON finance_drafts(user_id, updated_at);
"""


def owned_draft(db, draft_id, user_id, revision=None):
    row = db.execute('SELECT * FROM finance_drafts WHERE id=? AND user_id=?', (draft_id, user_id)).fetchone()
    if not row:
        raise HTTPException(404, '未找到草稿，可能已提交或删除')
    if revision is not None and row['revision'] != revision:
        raise HTTPException(409, '草稿已在其他页面更新，请关闭后重新打开草稿')
    return {**dict(row), 'fields': json.loads(row['fields_json']), 'files': json.loads(row['files_json'])}


def consume_draft(db, draft, application_id):
    if not draft:
        return []
    item = owned_draft(db, *draft)
    if item['fields']['application_id'] != application_id:
        raise HTTPException(409, '草稿与当前申请不匹配')
    db.execute('DELETE FROM finance_drafts WHERE id=?', (item['id'],))
    return item['files']


def public_draft(item):
    return {key: item[key] for key in ('id', 'revision', 'fields', 'updated_at')} | {
        'files': [{k: v for k, v in file.items() if k not in {'stored_name', 'sha256'}} for file in item['files']]}


def remove_draft_files(store, files):
    for file in files:
        try:
            (store.files / file['stored_name']).unlink(missing_ok=True)
        except OSError:
            # A cleanup failure must not invalidate an already committed application/save.
            logging.getLogger(__name__).exception('Could not remove obsolete draft attachment')


def install_finance_drafts(router, store, current_user, save_uploads, now):
    with closing(store._connect()) as db, db:
        db.executescript(SCHEMA)

    def fields_for_save(request, raw):
        try:
            value = json.loads(raw)
            if not isinstance(value, dict) or len(raw) > 65536:
                raise ValueError()
            mode = value.get('application_type', 'invoice')
            if mode not in ('invoice', 'no_invoice'):
                raise ValueError()
            fields = {'application_type':mode}
            for key, limit in {'project': 1000, 'application_note': 500, 'expense_group_id': 128,
                               'payer_user_id': 128, 'application_id': 128, 'version': 20, 'amount': 32}.items():
                text = value.get(key, '')
                if not isinstance(text, str) or len(text) > limit:
                    raise ValueError()
                fields[key] = text
            invoice = value.get('invoice_fields', {})
            if not isinstance(invoice, dict):
                raise ValueError()
            fields['invoice_fields'] = {}
            for key in ('number', 'code', 'date', 'total', 'check_code'):
                text = invoice.get(key, '')
                if not isinstance(text, str) or len(text) > 80:
                    raise ValueError()
                fields['invoice_fields'][key] = text
            for collection in COLLECTIONS:
                if collection not in value:
                    continue
                entries = value[collection]
                if not isinstance(entries,list) or len(entries)>MAX_ATTACHMENTS:
                    raise ValueError()
                fields[collection] = []
                keys = set()
                for entry in entries:
                    if not isinstance(entry,dict) or set(entry)-{'key','file_id','fields'}:
                        raise ValueError()
                    key, file_id = entry.get('key'), entry.get('file_id','')
                    if not isinstance(key,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',key) or key in keys or not isinstance(file_id,str) or len(file_id)>128:
                        raise ValueError()
                    keys.add(key)
                    row = {'key':key,'file_id':file_id}
                    if collection=='invoices':
                        invoice = entry.get('fields',{})
                        if not isinstance(invoice,dict) or set(invoice)-{'number','code','date','total','check_code'}:
                            raise ValueError()
                        row['fields'] = {}
                        for name in ('number','code','date','total','check_code'):
                            text = invoice.get(name,'')
                            if not isinstance(text,str) or len(text)>80:
                                raise ValueError()
                            row['fields'][name] = text
                    fields[collection].append(row)
            fields['on_behalf'] = value.get('on_behalf') is True
        except (ValueError, TypeError):
            raise HTTPException(400, '草稿内容格式无效或过长') from None
        user = current_user(request)
        if fields['on_behalf'] or fields['payer_user_id']:
            if user.get('role') not in FINANCE_ADMIN_ROLES or fields['application_id']:
                raise HTTPException(403, '需要管理员权限')
            if fields['payer_user_id'] and not request.app.state.site_accounts.get_user(fields['payer_user_id']):
                raise HTTPException(400, '付款人已不存在，请重新选择')
        if fields['application_id']:
            app = store.finance_application(fields['application_id'])
            if not app or app['user_id'] != user['id']:
                raise HTTPException(404, '未找到报销申请')
            if app['status'] not in {'pending', 'rejected'} or str(app['version']) != fields['version']:
                raise HTTPException(409, '申请已变化，请重新查看申请后编辑；草稿仍保留')
            if app['application_type'] != mode:
                raise HTTPException(400, '草稿报销类型与原申请不一致')
            allowed = {file['id']:file['kind'] for file in app['files']}
            for collection,kind in COLLECTIONS.items():
                if any(entry['file_id'] and allowed.get(entry['file_id'])!=kind for entry in fields.get(collection,[])):
                    raise HTTPException(400,'草稿引用的申请附件无效')
        elif any(entry['file_id'] for collection in COLLECTIONS for entry in fields.get(collection,[])):
            raise HTTPException(400,'新申请草稿不能引用其他申请的附件')
        return fields

    @router.get('/api/finance/drafts')
    def list_drafts(request: Request):
        user = current_user(request)
        with closing(store._connect()) as db:
            rows = db.execute('SELECT id FROM finance_drafts WHERE user_id=? ORDER BY updated_at DESC,id', (user['id'],)).fetchall()
            return {'items': [public_draft(owned_draft(db, row['id'], user['id'])) for row in rows]}

    @router.get('/api/finance/drafts/{draft_id}')
    def get_draft(draft_id: str, request: Request):
        with closing(store._connect()) as db:
            return {'item': public_draft(owned_draft(db, draft_id, current_user(request)['id']))}

    @router.put('/api/finance/drafts/{draft_id}')
    async def save_draft(draft_id: str, request: Request, fields: str = Form(...), revision: int = Form(...),
                         invoice: list[UploadFile] | None = File(None), payment_record: list[UploadFile] | None = File(None),
                         invoice_keys: str | None = Form(None), payment_keys: str | None = Form(None),
                         note_images: list[UploadFile] | None = File(None), note_keys: str | None = Form(None)):
        user = current_user(request)
        if not re.fullmatch(r'[a-zA-Z0-9-]{16,64}', draft_id) or revision < 0:
            raise HTTPException(400, '草稿编号或版本无效')
        payload = fields_for_save(request, fields)
        # Check ownership/version before reading attachments, and again inside the write transaction.
        with closing(store._connect()) as db:
            if revision:
                owned_draft(db, draft_id, user['id'], revision)
            elif db.execute('SELECT 1 FROM finance_drafts WHERE id=?', (draft_id,)).fetchone():
                raise HTTPException(409, '草稿已存在，请重新打开草稿')
        uploads, slots = [], []
        for kind,part,raw in (('invoice',invoice or [],invoice_keys),('payment',payment_record or [],payment_keys),('note',note_images or [],note_keys)):
            try:
                keys = json.loads(raw) if raw is not None else [kind] * len(part)
                if not isinstance(keys,list) or len(keys)!=len(part) or len(set(keys))!=len(keys) or any(not isinstance(key,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',key) for key in keys):
                    raise ValueError()
                collection = kind + 's'
                if collection in payload and any(key not in {entry['key'] for entry in payload[collection]} for key in keys):
                    raise ValueError()
            except (ValueError,TypeError):
                raise HTTPException(400,'草稿附件与信息不匹配') from None
            uploads.extend((kind,file) for file in part);slots.extend(keys)
        saved = await save_uploads(uploads)
        for file,key in zip(saved,slots):
            file['slot'] = key
        obsolete = []
        try:
            with store._lock, closing(store._connect()) as db, db:
                db.execute('BEGIN IMMEDIATE')
                previous = owned_draft(db, draft_id, user['id'], revision) if revision else None
                if not previous and db.execute('SELECT 1 FROM finance_drafts WHERE id=?', (draft_id,)).fetchone():
                    raise HTTPException(409, '草稿已存在，请重新打开草稿')
                files = {(file['kind'],file.get('slot',file['kind'])):file for file in previous['files']} if previous else {}
                for collection,kind in COLLECTIONS.items():
                    if collection in payload:
                        allowed = {entry['key'] for entry in payload[collection]}
                        for key in list(files):
                            if key[0]==kind and key[1] not in allowed:
                                obsolete.append(files.pop(key))
                for file in saved:
                    key = (file['kind'],file['slot'])
                    if key in files:
                        obsolete.append(files[key])
                    files[key] = file
                if any(sum(key[0]==kind for key in files)>MAX_ATTACHMENTS for kind in COLLECTIONS.values()):
                    raise HTTPException(400, '草稿每类附件最多 20 个')
                db.execute('INSERT INTO finance_drafts VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision, fields_json=excluded.fields_json, files_json=excluded.files_json, updated_at=excluded.updated_at',
                           (draft_id, user['id'], revision + 1, json.dumps(payload, ensure_ascii=False), json.dumps(list(files.values())), now()))
                result = public_draft(owned_draft(db, draft_id, user['id']))
        except Exception:
            remove_draft_files(store, saved)
            raise
        remove_draft_files(store, obsolete)
        return {'item': result}

    @router.get('/api/finance/drafts/{draft_id}/files/{kind}')
    def download_draft_file(draft_id: str, kind: str, request: Request, revision: int, file_id: str | None = None):
        with closing(store._connect()) as db:
            item = owned_draft(db, draft_id, current_user(request)['id'], revision)
        file = next((file for file in item['files'] if file['kind']==kind and (not file_id or file['id']==file_id)),None)
        if not file or not (store.files / file['stored_name']).is_file():
            raise HTTPException(404, '未找到草稿附件')
        return FileResponse(store.files / file['stored_name'], media_type=file['content_type'],
                            filename=file['original_name'], headers={'Cache-Control': 'private, no-store'})

    @router.delete('/api/finance/drafts/{draft_id}')
    def delete_draft(draft_id: str, request: Request, revision: int):
        with store._lock, closing(store._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            item = owned_draft(db, draft_id, current_user(request)['id'], revision)
            db.execute('DELETE FROM finance_drafts WHERE id=?', (draft_id,))
        remove_draft_files(store, item['files'])
        return {'ok': True}
