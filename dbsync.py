"""Сохранение баз SQLite в Telegram: на хостингах с «стирающимся» диском (Render free) базу не потерять.
Копия (сжатый .db) отправляется владельцу в личный чат с ботом и закрепляется там; при старте, если файла базы нет,
бот находит закреплённое сообщение и скачивает копию. Включается переменной DBSYNC=1 (см. run_clients.py).
Только стандартная библиотека: работает в процессе-надзирателе."""
import gzip
import hashlib
import json
import logging
import os
import sqlite3
import tempfile
import time
import urllib.error
import urllib.request
import uuid

log = logging.getLogger("dbsync")
API = "https://api.telegram.org"
TAG = "dbsync"


def call(token, method, fields=None, files=None, timeout=60):
    """Вызов Telegram Bot API; возвращает result или бросает RuntimeError."""
    url = f"{API}/bot{token}/{method}"
    if files:
        b = uuid.uuid4().hex
        body = b""
        for k, v in (fields or {}).items():
            body += f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
        for k, (name, data) in files.items():
            body += f'--{b}\r\nContent-Disposition: form-data; name="{k}"; filename="{name}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode() + data + b"\r\n"
        body += f"--{b}--\r\n".encode()
        req = urllib.request.Request(url, body, {"Content-Type": f"multipart/form-data; boundary={b}"})
    else:
        req = urllib.request.Request(url, json.dumps(fields or {}).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read())
    except urllib.error.HTTPError as e:
        d = json.loads(e.read() or b"{}")
    if not d.get("ok"):
        raise RuntimeError(d.get("description", "telegram error"))
    return d["result"]


def download(token, file_path, timeout=60):
    with urllib.request.urlopen(f"{API}/file/bot{token}/{file_path}", timeout=timeout) as r:
        return r.read()


def snapshot(db_path):
    """Согласованная копия базы (работает и при активной записи) в сжатом виде."""
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        src = sqlite3.connect(db_path)
        dst = sqlite3.connect(tmp)
        src.backup(dst)
        dst.close()
        src.close()
        with open(tmp, "rb") as f:
            return gzip.compress(f.read(), 6)
    finally:
        os.unlink(tmp)


def restore(name, db_path, token, chat):
    """Если файла базы нет, забирает закреплённую копию. Возвращает True, если восстановили."""
    if os.path.exists(db_path) and os.path.getsize(db_path) > 0:
        return False
    try:
        pin = call(token, "getChat", {"chat_id": chat}).get("pinned_message") or {}
        doc = pin.get("document") or {}
        if not doc or not str(pin.get("caption", "")).startswith(f"{TAG}:{name}"):
            log.info("no pinned backup for %s", name)
            return False
        data = gzip.decompress(download(token, call(token, "getFile", {"file_id": doc["file_id"]})["file_path"]))
        if not data.startswith(b"SQLite format 3"):
            return False
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        with open(db_path, "wb") as f:
            f.write(data)
        log.info("restored %s from Telegram (%d bytes)", name, len(data))
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("restore %s failed: %s", name, e)
        return False


class Backup:
    def __init__(self, name, db_path, token, chat):
        self.name, self.db_path, self.token, self.chat = name, db_path, token, chat
        self.last = None
        self.msg = None

    def run(self, force=False):
        """Отправляет копию, если база изменилась. Возвращает True, если отправили."""
        if not os.path.exists(self.db_path):
            return False
        try:
            data = snapshot(self.db_path)
            raw = gzip.decompress(data)
            digest = hashlib.sha256(_content_signature(raw)).hexdigest()
            if digest == self.last and not force:
                return False
            m = call(self.token, "sendDocument", {"chat_id": self.chat, "disable_notification": "true", "caption": f"{TAG}:{self.name} {time.strftime('%d.%m %H:%M')}"},
                     {"document": (f"{self.name}.db.gz", data)})
            call(self.token, "pinChatMessage", {"chat_id": self.chat, "message_id": m["message_id"], "disable_notification": True})
            if self.msg:
                try:
                    call(self.token, "deleteMessage", {"chat_id": self.chat, "message_id": self.msg})
                except RuntimeError:
                    pass
            self.msg, self.last = m["message_id"], digest
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("backup %s failed: %s", self.name, e)
            return False


def _content_signature(raw):
    """Подпись содержимого без шумных заголовочных полей (счётчик изменений), чтобы не слать копию без правок."""
    return raw[:24] + raw[40:]
