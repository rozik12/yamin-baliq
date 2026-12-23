import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import run_clients


class Specs(unittest.TestCase):
    BASE = {"BOT_TOKEN": "A", "CLIENT": "yamin-baliq", "ADMIN_CHAT_ID": "1", "CARD_NUMBER": "5614", "CARD_HOLDER": "X",
            "COURIER_CHAT_ID": "-100", "DB_PATH": "/data/bot.db", "YANDEX_DELIVERY_TOKEN": "yd"}

    def test_single_bot_when_no_second_token(self):
        s = run_clients.specs(self.BASE)
        self.assertEqual([n for n, _ in s], ["main"])
        self.assertEqual(s[0][1]["BOT_TOKEN"], "A")

    def test_second_bot_is_isolated(self):
        env = dict(self.BASE, SHABBODA_BOT_TOKEN="B", SHABBODA_ADMIN_CHAT_ID="8219891075")
        s = dict(run_clients.specs(env))
        m, c = s["main"], s["shabboda"]
        self.assertEqual(m["BOT_TOKEN"], "A")
        self.assertEqual(m["CARD_NUMBER"], "5614")
        self.assertEqual((c["BOT_TOKEN"], c["CLIENT"], c["DB_PATH"]), ("B", "shabboda", "/data/shabboda.db"))
        self.assertEqual(c["ADMIN_CHAT_ID"], "8219891075")
        for k in ("CARD_NUMBER", "CARD_HOLDER", "COURIER_CHAT_ID", "YANDEX_DELIVERY_TOKEN"):
            self.assertNotIn(k, c)

    def test_pazanda_client_isolated_and_keeps_shabboda(self):
        env = dict(self.BASE, SHABBODA_BOT_TOKEN="B", PAZANDA_BOT_TOKEN="P", PAZANDA_ADMIN_CHAT_ID="8219891075")
        s = dict(run_clients.specs(env))
        p = s["pazanda"]
        self.assertEqual((p["BOT_TOKEN"], p["CLIENT"], p["DB_PATH"], p["ADMIN_CHAT_ID"]), ("P", "pazanda", "/data/pazanda.db", "8219891075"))
        for k in ("CARD_NUMBER", "COURIER_CHAT_ID", "YANDEX_DELIVERY_TOKEN"):
            self.assertNotIn(k, p)
        self.assertEqual(s["shabboda"]["BOT_TOKEN"], "B")
        self.assertEqual(s["main"]["BOT_TOKEN"], "A")

    def test_db_follows_volume_mount(self):
        env = dict(self.BASE, SHABBODA_BOT_TOKEN="B", RAILWAY_VOLUME_MOUNT_PATH="/vol")
        self.assertEqual(dict(run_clients.specs(env))["shabboda"]["DB_PATH"], "/vol/shabboda.db")

    def test_second_bot_own_card(self):
        env = dict(self.BASE, SHABBODA_BOT_TOKEN="B", SHABBODA_CARD_NUMBER="9860", SHABBODA_CARD_HOLDER="Ali")
        c = dict(run_clients.specs(env))["shabboda"]
        self.assertEqual((c["CARD_NUMBER"], c["CARD_HOLDER"]), ("9860", "Ali"))

    def test_aicall_gets_only_its_own_vars(self):
        env = dict(self.BASE, AICALL_TG_SESSION="S", AICALL_GEMINI_API_KEY="g", AICALL_TG_API_ID="1")
        a = dict(run_clients.specs(env))["aicall"]
        self.assertEqual((a["TG_SESSION"], a["GEMINI_API_KEY"], a["TG_API_ID"]), ("S", "g", "1"))
        for k in ("BOT_TOKEN", "CARD_NUMBER", "DB_PATH", "ADMIN_CHAT_ID", "YANDEX_DELIVERY_TOKEN"):
            self.assertNotIn(k, a)

    def test_aicall_starts_for_first_login(self):
        env = dict(self.BASE, AICALL_PHONE="+998", AICALL_LOGIN_SECRET="x")
        a = dict(run_clients.specs(env))["aicall"]
        self.assertEqual((a["PHONE"], a["LOGIN_SECRET"]), ("+998", "x"))

    def test_no_aicall_without_session(self):
        self.assertNotIn("aicall", dict(run_clients.specs(self.BASE)))


class ConverterSpec(unittest.TestCase):
    def test_converter_is_isolated(self):
        env = {"BOT_TOKEN": "A", "CARD_NUMBER": "5614", "SHABBODA_BOT_TOKEN": "B", "ADMIN_CHAT_ID": "1",
               "CONVERTER_BOT_TOKEN": "C", "RAILWAY_VOLUME_MOUNT_PATH": "/vol", "AICALL_API_KEY": "secret"}
        s = dict(run_clients.specs(env))
        c = s["converter"]
        self.assertEqual((c["BOT_TOKEN"], c["DB_PATH"], c["ADMIN_IDS"]), ("C", "/vol/converter.db", "8219891075"))
        for k in ("CARD_NUMBER", "SHABBODA_BOT_TOKEN", "ADMIN_CHAT_ID", "AICALL_API_KEY", "CONVERTER_BOT_TOKEN"):
            self.assertNotIn(k, c)
        self.assertEqual(s["main"]["BOT_TOKEN"], "A")

    def test_no_converter_without_token(self):
        self.assertNotIn("converter", dict(run_clients.specs({"BOT_TOKEN": "A"})))


class RunOnly(unittest.TestCase):
    ENV = {"BOT_TOKEN": "A", "SHABBODA_BOT_TOKEN": "B", "CONVERTER_BOT_TOKEN": "C"}

    def test_run_only_converter(self):
        self.assertEqual([n for n, _ in run_clients.specs(dict(self.ENV, RUN_ONLY="converter"))], ["converter"])

    def test_run_only_unset_runs_all(self):
        self.assertEqual([n for n, _ in run_clients.specs(self.ENV)], ["main", "shabboda", "converter"])

    def test_run_only_several(self):
        names = [n for n, _ in run_clients.specs(dict(self.ENV, RUN_ONLY="main, converter"))]
        self.assertEqual(names, ["main", "converter"])


class AgzsSpec(unittest.TestCase):
    def test_agzs_is_isolated_and_optional(self):
        env = {"BOT_TOKEN": "A", "CARD_NUMBER": "5614", "CONVERTER_BOT_TOKEN": "C", "AGZS_BOT_TOKEN": "G", "AGZS_ADMIN_IDS": "1,2",
               "RAILWAY_VOLUME_MOUNT_PATH": "/vol", "AICALL_API_KEY": "secret"}
        s = dict(run_clients.specs(env))
        g = s["agzs"]
        self.assertEqual((g["BOT_TOKEN"], g["ADMIN_IDS"], g["DB_PATH"]), ("G", "1,2", "/vol/agzs.db"))
        for k in ("CARD_NUMBER", "CONVERTER_BOT_TOKEN", "AGZS_BOT_TOKEN", "AICALL_API_KEY", "AGZS_ADMIN_IDS"):
            self.assertNotIn(k, g)
        self.assertNotIn("agzs", dict(run_clients.specs({"BOT_TOKEN": "A"})))
        self.assertEqual(g["OWNER_USERNAMES"], "")
        owners = dict(run_clients.specs(dict(env, AGZS_OWNER_USERNAMES="baxshillayevr_03")))["agzs"]
        self.assertEqual(owners["OWNER_USERNAMES"], "baxshillayevr_03")
        self.assertEqual([n for n, _ in run_clients.specs(dict(env, RUN_ONLY="converter,agzs"))], ["converter", "agzs"])
        self.assertEqual(g["PYTHONUNBUFFERED"] if "PYTHONUNBUFFERED" in g else "", "")


    def test_db_dirs_created_before_start(self):
        """Render free: папки /data нет, без неё SQLite не открывает базу и бот падает."""
        import tempfile
        root = tempfile.mkdtemp()
        env = {"PAZANDA_BOT_TOKEN": "1:p", "AGZS_BOT_TOKEN": "2:a", "RAILWAY_VOLUME_MOUNT_PATH": os.path.join(root, "data"), "RUN_ONLY": "agzs,pazanda"}
        jobs = run_clients.specs(env)
        self.assertEqual({n for n, _ in jobs}, {"agzs", "pazanda"})
        run_clients.ensure_db_dirs(jobs)
        self.assertTrue(os.path.isdir(os.path.join(root, "data")))
        import sqlite3
        for _, e in jobs:
            sqlite3.connect(e["DB_PATH"]).close()

if __name__ == "__main__":
    unittest.main()
