"""Mini App: проверка подписи Telegram и весь путь заказа (в отдельном процессе, чтобы не мешать окружению других тестов)."""
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import webapp  # noqa: E402


class Sign(unittest.TestCase):
    def test_rejects_garbage(self):
        self.assertIsNone(webapp.check_init_data("", "1:t"))
        self.assertIsNone(webapp.check_init_data("hash=abc&auth_date=1&user=%7B%7D", "1:t"))


class EndToEnd(unittest.TestCase):
    def test_order_flow(self):
        env = dict(os.environ, CLIENT="pazanda", DB_PATH=":memory:", BOT_TOKEN="1:testtoken", ADMIN_CHAT_ID="111")
        r = subprocess.run([sys.executable, str(ROOT / "tests" / "webapp_e2e.py")], env=env, capture_output=True, text=True, timeout=120)
        self.assertIn("ALL OK", r.stdout, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
