"""Копия базы в Telegram: отправка при изменениях, восстановление из закреплённого сообщения."""
import gzip
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import dbsync  # noqa: E402


class FakeTg:
    def __init__(self):
        self.calls, self.files, self.pinned, self.n = [], {}, None, 0

    def call(self, token, method, fields=None, files=None, timeout=60):
        self.calls.append(method)
        if method == "sendDocument":
            self.n += 1
            self.files[f"f{self.n}"] = files["document"][1]
            self.last = {"message_id": self.n, "document": {"file_id": f"f{self.n}"}, "caption": fields["caption"]}
            return {"message_id": self.n}
        if method == "pinChatMessage":
            self.pinned = self.last
            return True
        if method == "getChat":
            return {"pinned_message": self.pinned} if self.pinned else {}
        if method == "getFile":
            return {"file_path": fields["file_id"]}
        return True

    def download(self, token, path, timeout=60):
        return self.files[path]


class Sync(unittest.TestCase):
    def setUp(self):
        self.tg = FakeTg()
        self._c, self._d = dbsync.call, dbsync.download
        dbsync.call, dbsync.download = self.tg.call, self.tg.download
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "agzs.db")
        c = sqlite3.connect(self.db)
        c.execute("CREATE TABLE t(x)")
        c.execute("INSERT INTO t VALUES('привет')")
        c.commit()
        c.close()

    def tearDown(self):
        dbsync.call, dbsync.download = self._c, self._d

    def test_backup_only_when_changed_and_restore(self):
        b = dbsync.Backup("agzs", self.db, "tok", "1")
        self.assertTrue(b.run())
        self.assertFalse(b.run())  # без изменений ничего не шлём
        c = sqlite3.connect(self.db)
        c.execute("INSERT INTO t VALUES('ещё')")
        c.commit()
        c.close()
        self.assertTrue(b.run())
        self.assertIn("deleteMessage", self.tg.calls)  # старая копия убрана
        os.unlink(self.db)  # «диск стёрся»
        self.assertTrue(dbsync.restore("agzs", self.db, "tok", "1"))
        rows = [r[0] for r in sqlite3.connect(self.db).execute("SELECT x FROM t")]
        self.assertEqual(rows, ["привет", "ещё"])

    def test_restore_skipped_when_db_exists_or_no_pin(self):
        self.assertFalse(dbsync.restore("agzs", self.db, "tok", "1"))  # файл есть
        os.unlink(self.db)
        self.assertFalse(dbsync.restore("agzs", self.db, "tok", "1"))  # закрепа нет
        self.assertFalse(os.path.exists(self.db))

    def test_wrong_tag_is_ignored(self):
        b = dbsync.Backup("pazanda", self.db, "tok", "1")
        b.run()
        os.unlink(self.db)
        self.assertFalse(dbsync.restore("agzs", self.db, "tok", "1"))  # чужая копия не подходит

    def test_failure_does_not_raise(self):
        def boom(*a, **k):
            raise RuntimeError("net down")
        dbsync.call = boom
        self.assertFalse(dbsync.Backup("agzs", self.db, "t", "1").run())


if __name__ == "__main__":
    unittest.main()
