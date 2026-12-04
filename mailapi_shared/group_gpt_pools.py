"""Group-owned GPT accounts, isolated from the administrator's resource pool."""
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time

from cryptography.fernet import Fernet

from .account_credentials import AccountCredentialStore
from .gpt_history import describe_change
from .site_accounts import SiteAccountError


DIRECTORY = "group_gpt_pools"


class EncryptedGroupDocument:
    """An atomic encrypted document adapter for the existing credential store."""

    def __init__(self, directory, group_id, keyring=None):
        if not re.fullmatch(r"[0-9a-f]{32}", group_id):
            raise SiteAccountError("未找到小组", 404)
        self.directory = Path(directory) / group_id
        self.group_id = group_id
        self.keyring = keyring
        self.path = self.directory / "accounts.encrypted.json"

    def _fernet(self, *, create=False):
        path = self.directory / "accounts.key"
        if path.is_symlink():
            raise ValueError("小组凭据密钥不能为符号链接")
        if not create:
            return Fernet(path.read_bytes())
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(descriptor, "wb") as output:
                output.write(Fernet.generate_key())
                output.flush()
                os.fsync(output.fileno())
        return Fernet(path.read_bytes())

    def load(self, _name):
        if self.directory.is_symlink() or self.path.is_symlink():
            raise ValueError("小组凭据目录不能为符号链接")
        if not self.path.exists():
            return None
        envelope = json.loads(self.path.read_text(encoding="utf-8"))
        if envelope["scheme"] == "keyring" and self.keyring:
            value = self.keyring.open(envelope["value"], "group-gpt", self.group_id)
        elif envelope["scheme"] == "fernet":
            value = json.loads(self._fernet().decrypt(envelope["value"].encode()))
        else:
            raise ValueError("无法读取小组凭据，请检查凭据密钥配置")
        if value["group_id"] != self.group_id:
            raise ValueError("小组凭据归属不匹配")
        return value["document"]

    def save(self, _name, document):
        if self.directory.is_symlink() or self.path.is_symlink():
            raise ValueError("小组凭据目录不能为符号链接")
        if self.directory.parent.is_symlink():
            raise ValueError("小组凭据目录不能为符号链接")
        self.directory.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.directory.parent.chmod(0o700)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.directory.chmod(0o700)
        value = {"group_id": self.group_id, "document": document}
        if self.keyring:
            envelope = {"scheme": "keyring", "value": self.keyring.seal(value, "group-gpt", self.group_id)}
        else:
            envelope = {"scheme": "fernet", "value": self._fernet(create=True).encrypt(json.dumps(value).encode()).decode()}
        descriptor, temporary = tempfile.mkstemp(dir=self.directory, prefix=".accounts-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(envelope, output)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.path)
            descriptor = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        finally:
            Path(temporary).unlink(missing_ok=True)


class GroupGPTAccountStore(AccountCredentialStore):
    def __init__(self, directory, group_id, keyring=None):
        database = EncryptedGroupDocument(directory, group_id, keyring)
        super().__init__(database.directory / "accounts.json", database=database)
        self._quota_running = set()
        self._quota_attempts = {}

    def _save_account_change(self, old_identity, previous, record, actor, **_options):
        identity = self.email_key(record["login"])
        items = dict(self._data["items"])
        if identity != old_identity:
            items.pop(old_identity, None)
        items[identity] = record
        descriptions = [describe_change(field, previous.get(field) or "", record.get(field) or "")
                        for field in ("login", "password", "secret", "subscription_started_on", "subscription_expires_on")
                        if (previous.get(field) or "") != (record.get(field) or "")]
        if previous.get("mailbox_ids", []) != record.get("mailbox_ids", []):
            descriptions.append("更新了本组接码邮箱关联")
        self._save_change({**self._data, "items": items}, record["key"], actor, descriptions)
        return self._public(identity, record)

    def begin_quota_refresh(self, key, codex_id):
        with self._lock:
            identity = (key, codex_id)
            if identity in self._quota_running or time.monotonic() - self._quota_attempts.get(identity, float('-inf')) < 60:
                return False
            self._quota_running.add(identity)
            self._quota_attempts[identity] = time.monotonic()
            return True

    def finish_quota_refresh(self, key, codex_id):
        with self._lock:
            self._quota_running.discard((key, codex_id))

    def require_account(self, key, revision=None):
        account = self.account_by_key(key)
        if account is None:
            raise SiteAccountError("未找到小组 GPT 账号", 404)
        if revision is not None and revision != account["revision"]:
            raise SiteAccountError("账号已被其他成员修改，请重新打开编辑窗口", 409)
        return account

    def codex_records(self, key):
        with self._lock:
            self.require_account(key)
            return deepcopy(self._data.get("group_codex", {}).get(key, {}))

    def put_codex(self, key, revision, record, actor):
        with self._lock:
            account = self.require_account(key, revision)
            records = deepcopy(self._data.get("group_codex", {}))
            owned = records.setdefault(key, {})
            email = self.email_key(record["email"])
            if not email:
                raise SiteAccountError("无法识别 Codex 授权邮箱")
            if not owned and "@" in account["login"] and self.email_key(account["login"]) != email:
                raise SiteAccountError("授权邮箱与当前 GPT 账号不匹配", 409)
            if any(self.email_key(item["email"]) != email for item in owned.values()):
                raise SiteAccountError("授权邮箱与已关联的 Codex 账号不匹配", 409)
            if any(self.email_key(item["email"]) == email for owner, values in records.items()
                   if owner != key for item in values.values()):
                raise SiteAccountError("该 Codex 邮箱已关联本组其他 GPT 账号", 409)
            previous = owned.get(record["id"])
            if previous and previous.get("subject") != record.get("subject"):
                raise SiteAccountError("Codex 授权身份与已有账号不一致", 409)
            owned[record["id"]] = deepcopy(record)
            self._save_change({**self._data, "group_codex": records}, key, actor,
                              [describe_change("codex", (previous or {}).get("token"), record.get("token"))])

    def update_codex_snapshot(self, key, codex_id, before, updated):
        with self._lock:
            self.require_account(key)
            records = deepcopy(self._data.get("group_codex", {}))
            if records.get(key, {}).get(codex_id) != before:
                raise SiteAccountError("Codex 授权已变化，请重新刷新", 409)
            records[key][codex_id] = updated
            self._save({**self._data, "group_codex": records})

    def remove_account(self, key, revision):
        with self._lock:
            account = self.require_account(key, revision)
            data = deepcopy(self._data)
            data["items"].pop(self.email_key(account["login"]))
            for field in ("group_codex", "history", "restore_points"):
                data.get(field, {}).pop(key, None)
            self._save(data)

    def remove_codex(self, key, codex_id, revision, actor):
        with self._lock:
            self.require_account(key, revision)
            records = deepcopy(self._data.get("group_codex", {}))
            if codex_id not in records.get(key, {}):
                raise SiteAccountError("未找到小组 Codex 授权", 404)
            del records[key][codex_id]
            self._save_change({**self._data, "group_codex": records}, key, actor, ["移除了小组 Codex 授权"])

    def clear_credential(self, key, field, revision, actor):
        if field not in {"password", "secret"}:
            raise SiteAccountError("无效的凭据字段")
        with self._lock:
            account = self.require_account(key, revision)
            identity = self.email_key(account["login"])
            before = self._data["items"][identity]
            record = {**before, field: ""}
            self._save_account_change(identity, before, record, actor)


class GroupGPTPools:
    def __init__(self, directory, keyring=None):
        self.directory = Path(directory) / DIRECTORY
        self.keyring = keyring
        self._stores = {}
        self._lock = threading.RLock()

    def get(self, group_id):
        with self._lock:
            if group_id not in self._stores:
                self._stores[group_id] = GroupGPTAccountStore(self.directory, group_id, self.keyring)
            return self._stores[group_id]


def copy_group_pools(source, destination, *, reader_keyring=None, writer_keyring=None):
    """Copy/rotate isolated pools without reusing source encryption keys."""
    root = Path(source) / DIRECTORY
    if not root.exists():
        return
    if root.is_symlink():
        raise ValueError("小组凭据目录不能为符号链接")
    for directory in root.iterdir():
        if not re.fullmatch(r"[0-9a-f]{32}", directory.name):
            continue
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("小组凭据目录无效")
        original = EncryptedGroupDocument(root, directory.name, reader_keyring)
        document = original.load("accounts.json")
        if document is None:
            continue
        target = EncryptedGroupDocument(Path(destination) / DIRECTORY, directory.name, writer_keyring)
        target.save("accounts.json", document)
        restore_key = directory / "accounts.restore.key"
        if restore_key.is_symlink():
            raise ValueError("小组恢复密钥不能为符号链接")
        if restore_key.exists():
            target_key = target.directory / restore_key.name
            descriptor = os.open(target_key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as output:
                output.write(restore_key.read_bytes())
